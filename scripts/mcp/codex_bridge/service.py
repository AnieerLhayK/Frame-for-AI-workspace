"""Run governed bridge operations independently of the MCP transport."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator
from uuid import uuid4

from scripts.mcp.codex_bridge.backend import CodexBackend, ProgressCallback, TurnRequest, TurnResult
from scripts.mcp.codex_bridge.governance_guard import (
    WORKSPACE_ROOT,
    GovernanceGuard,
    PostflightAudit,
    PreflightResult,
)
from scripts.mcp.codex_bridge.prompts import (
    ReasoningEffort,
    ReviewKind,
    _build_implement_prompt,
    _build_review_prompt,
)
from scripts.mcp.codex_bridge.session_store import SessionStore, SessionStoreError
from scripts.mcp.codex_bridge.worktree_lock import _worktree_write_lock
from scripts.workspace.runtime_logging import BoundedLog

SCHEMAS_DIR = Path(__file__).resolve().parent / "schemas"


REVIEW_SCHEMA_PATH = SCHEMAS_DIR / "review_output.schema.json"


IMPLEMENT_SCHEMA_PATH = SCHEMAS_DIR / "implement_output.schema.json"


_VALID_REASONING_EFFORTS = frozenset(("low", "medium", "high", "xhigh"))


class CodexBridgeService:
    """Core orchestration service shared by MCP tool handlers and unit tests."""

    def __init__(
        self,
        *,
        caller_agent: str,
        backend: CodexBackend,
        session_store: SessionStore,
        guard: GovernanceGuard,
        default_worktree: Path = WORKSPACE_ROOT,
        audit_log_path: Path | None = None,
    ) -> None:
        self.caller_agent = caller_agent
        self.write_lock = asyncio.Lock()
        self._session_locks: dict[str, asyncio.Lock] = {}
        self.backend = backend
        self.session_store = session_store
        self.guard = guard
        self.default_worktree = default_worktree
        self._audit_log = BoundedLog(audit_log_path) if audit_log_path else None

    def _worktree_lock_path(self, worktree: Path) -> Path:
        digest = hashlib.sha256(str(worktree.resolve()).casefold().encode("utf-8")).hexdigest()[:12]
        return self.session_store.state_file.parent / f"write-{digest}.lock"

    def _session_lock_path(self, session_id: str) -> Path:
        digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:12]
        return self.session_store.state_file.parent / f"session-{digest}.lock"

    @asynccontextmanager
    async def _session_lock(
        self, session_id: str | None, *, deadline: float
    ) -> AsyncIterator[None]:
        """Serialize resumed turns for the same session across tools and processes."""
        if not session_id:
            yield
            return
        async_lock = self._session_locks.setdefault(session_id, asyncio.Lock())
        lock_path = self._session_lock_path(session_id)
        remaining = min(30.0, deadline - time.monotonic())
        if remaining <= 0:
            raise TimeoutError(f"Timed out waiting for session lock: {session_id}")
        try:
            await asyncio.wait_for(async_lock.acquire(), timeout=remaining)
        except asyncio.TimeoutError as exc:
            raise TimeoutError(f"Timed out waiting for session lock: {session_id}") from exc
        try:
            file_remaining = min(30.0, deadline - time.monotonic())
            if file_remaining <= 0:
                raise TimeoutError(f"Timed out waiting for cross-process session lock: {lock_path}")
            async with _worktree_write_lock(lock_path, timeout_sec=file_remaining):
                yield
        finally:
            async_lock.release()

    @staticmethod
    def _exception_turn_result(exc: Exception) -> TurnResult:
        return TurnResult(
            ok=False,
            session_id=None,
            structured_output=None,
            raw_text="",
            exit_code=-1,
            error_message=str(exc),
            error_kind="process_error",
            retryable=False,
            session_verified=False,
        )

    def _record_audit(
        self,
        *,
        invocation_id: str,
        tool: str,
        mode: str,
        worktree: str,
        record_id: str | None,
        session_id: str | None,
        resumed: bool,
        model: str | None,
        reasoning_effort: str | None,
        response: dict[str, Any],
    ) -> None:
        if self._audit_log is None:
            return
        meta = response.get("meta") if isinstance(response.get("meta"), dict) else {}
        entry = {
            "invocation_id": invocation_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "caller_agent": self.caller_agent,
            "tool": tool,
            "mode": mode,
            "worktree": worktree,
            "record_id": record_id,
            "session_id": response.get("session_id") or session_id,
            "resumed": resumed,
            "model": model,
            "reasoning_effort": reasoning_effort,
            "ok": bool(response.get("ok")),
            "status": response.get("status")
            or ("completed" if response.get("ok") else "failed"),
            "exit_code": meta.get("exit_code"),
            "timed_out": bool(meta.get("timed_out", False)),
            "schema_fallback": bool(response.get("schema_fallback", False)),
            "duration_ms": meta.get("duration_ms"),
            "changed_files": response.get("changed_files", []),
            "out_of_scope_files": response.get("out_of_scope_files", []),
            "governance_hits": response.get("governance_hits", []),
            "error_kind": response.get("error_kind", "none"),
            "retryable": bool(response.get("retryable", False)),
            "error": response.get("error"),
        }
        try:
            self._audit_log.append(json.dumps(entry, ensure_ascii=False))
        except (OSError, ValueError):
            # Audit logging must never abort a tool invocation.
            pass

    async def discuss_and_review(
        self,
        *,
        prompt: str,
        worktree: str | None = None,
        scope_paths: list[str] | None = None,
        session_id: str | None = None,
        review_kind: ReviewKind = "defensive_review",
        model: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        timeout_sec: int = 150,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        invocation_id = uuid4().hex[:12]
        target_wt = Path(worktree).resolve() if worktree else self.default_worktree.resolve()
        resumed = bool(session_id)
        final_resp: dict[str, Any] | None = None

        try:
            if reasoning_effort is not None and reasoning_effort not in _VALID_REASONING_EFFORTS:
                final_resp = {
                    "ok": False,
                    "status": "invalid_arguments",
                    "caller_agent": self.caller_agent,
                    "mode": "read-only",
                    "session_id": session_id,
                    "error": f"Invalid reasoning_effort: '{reasoning_effort}'",
                }
                return final_resp

            if target_wt != self.default_worktree.resolve() or not target_wt.is_dir():
                final_resp = {
                    "ok": False,
                    "status": "invalid_arguments",
                    "caller_agent": self.caller_agent,
                    "mode": "read-only",
                    "session_id": session_id,
                    "error": f"Expected the configured worktree root: '{target_wt}'",
                }
                return final_resp

            deadline = time.monotonic() + max(1, int(timeout_sec))
            try:
                async with self._session_lock(session_id, deadline=deadline):
                    if session_id:
                        try:
                            await asyncio.to_thread(
                                self.session_store.validate_resume,
                                session_id,
                                mode="read-only",
                                worktree=target_wt,
                                caller_agent=self.caller_agent,
                            )
                        except (SessionStoreError, TimeoutError, OSError) as exc:
                            final_resp = {
                                "ok": False,
                                "status": "session_denied",
                                "caller_agent": self.caller_agent,
                                "mode": "read-only",
                                "session_id": session_id,
                                "error_kind": "none",
                                "retryable": False,
                                "error": str(exc),
                            }
                            return final_resp

                    remaining_sec = math.ceil(deadline - time.monotonic())
                    if remaining_sec <= 0:
                        final_resp = {
                            "ok": False,
                            "status": "timed_out",
                            "caller_agent": self.caller_agent,
                            "mode": "read-only",
                            "session_id": session_id,
                            "error_kind": "timed_out",
                            "retryable": False,
                            "error": "Timeout budget exhausted waiting for session lock",
                            "meta": {"timed_out": True},
                        }
                        return final_resp

                    full_prompt = _build_review_prompt(
                        prompt=prompt,
                        review_kind=review_kind,
                        scope_paths=scope_paths,
                    )
                    req = TurnRequest(
                        prompt=full_prompt,
                        worktree=target_wt,
                        sandbox_mode="read-only",
                        output_schema_path=REVIEW_SCHEMA_PATH,
                        session_id=session_id,
                        model=model,
                        timeout_sec=remaining_sec,
                        reasoning_effort=reasoning_effort,
                    )
                    try:
                        res = await self.backend.run_turn(req, progress_cb=progress_cb)
                    except Exception as exc:
                        res = self._exception_turn_result(exc)

                    persisted = False
                    if res.session_id and res.session_verified:
                        try:
                            await asyncio.to_thread(
                                self.session_store.record_turn,
                                res.session_id,
                                mode="read-only",
                                worktree=target_wt,
                                caller_agent=self.caller_agent,
                                record_id=None,
                            )
                            persisted = True
                        except (SessionStoreError, TimeoutError, OSError) as exc:
                            returned_sid = (
                                res.session_id
                                if (res.session_id is not None and res.session_id == session_id)
                                else None
                            )
                            final_resp = {
                                "ok": False,
                                "status": "session_store_failed",
                                "caller_agent": self.caller_agent,
                                "mode": "read-only",
                                "session_id": returned_sid,
                                "review": res.structured_output,
                                "raw_text": res.raw_text,
                                "schema_fallback": res.schema_fallback,
                                "error_kind": res.error_kind,
                                "retryable": False,
                                "error": f"Failed to persist session record: {exc}",
                                "meta": {
                                    "exit_code": res.exit_code,
                                    "timed_out": res.timed_out,
                                    "event_count": res.event_count,
                                    "duration_ms": res.duration_ms,
                                    "stderr_excerpt": res.stderr_excerpt,
                                    "reasoning_effort": reasoning_effort,
                                },
                            }
                            return final_resp

                    returned_sid = (
                        res.session_id
                        if persisted
                        or (res.session_id is not None and res.session_id == session_id)
                        else None
                    )
                    review_status = (
                        "timed_out"
                        if res.timed_out
                        else (
                            res.error_kind
                            if res.error_kind in ("quota_exhausted", "rate_limited")
                            else ("completed" if res.ok else "failed")
                        )
                    )
                    final_resp = {
                        "ok": res.ok,
                        "status": review_status,
                        "caller_agent": self.caller_agent,
                        "mode": "read-only",
                        "session_id": returned_sid,
                        "review": res.structured_output,
                        "raw_text": res.raw_text if (res.schema_fallback or not res.ok) else "",
                        "schema_fallback": res.schema_fallback,
                        "error_kind": res.error_kind,
                        "retryable": res.retryable,
                        "error": res.error_message,
                        "meta": {
                            "exit_code": res.exit_code,
                            "timed_out": res.timed_out,
                            "event_count": res.event_count,
                            "duration_ms": res.duration_ms,
                            "stderr_excerpt": res.stderr_excerpt,
                            "reasoning_effort": reasoning_effort,
                        },
                    }
                    return final_resp
            except TimeoutError as exc:
                final_resp = {
                    "ok": False,
                    "status": "timed_out",
                    "caller_agent": self.caller_agent,
                    "mode": "read-only",
                    "session_id": session_id,
                    "error_kind": "timed_out",
                    "retryable": False,
                    "error": str(exc),
                    "meta": {"timed_out": True},
                }
                return final_resp
        except asyncio.CancelledError:
            final_resp = {
                "ok": False,
                "status": "cancelled",
                "caller_agent": self.caller_agent,
                "mode": "read-only",
                "session_id": session_id,
                "error": "Invocation cancelled",
            }
            raise
        finally:
            self._record_audit(
                invocation_id=invocation_id,
                tool="codex_discuss_and_review",
                mode="read-only",
                worktree=str(target_wt),
                record_id=None,
                session_id=session_id,
                resumed=resumed,
                model=model,
                reasoning_effort=reasoning_effort,
                response=final_resp
                or {
                    "ok": False,
                    "status": "failed",
                    "session_id": session_id,
                    "error": "Unexpected termination",
                },
            )

    async def implement(
        self,
        *,
        record_id: str,
        worktree: str,
        allowed_paths: list[str],
        plan: str,
        acceptance_criteria: list[str],
        checks: list[str] | None = None,
        session_id: str | None = None,
        model: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        timeout_sec: int = 600,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        invocation_id = uuid4().hex[:12]
        resumed = bool(session_id)
        deadline = time.monotonic() + max(1, int(timeout_sec))
        resolved_wt_str = worktree
        final_resp: dict[str, Any] | None = None
        last_audit_changed: list[str] = []

        try:
            if reasoning_effort is not None and reasoning_effort not in _VALID_REASONING_EFFORTS:
                final_resp = {
                    "ok": False,
                    "status": "invalid_arguments",
                    "caller_agent": self.caller_agent,
                    "record_id": record_id,
                    "mode": "workspace-write",
                    "session_id": session_id,
                    "error": f"Invalid reasoning_effort: '{reasoning_effort}'",
                }
                return final_resp

            lock_path = self._worktree_lock_path(Path(worktree))
            lock_budget = min(30.0, deadline - time.monotonic())
            if lock_budget <= 0:
                raise TimeoutError(f"Timed out waiting for worktree write lock: {lock_path}")
            try:
                try:
                    await asyncio.wait_for(self.write_lock.acquire(), timeout=lock_budget)
                except asyncio.TimeoutError as exc:
                    raise TimeoutError(
                        f"Timed out waiting for worktree write lock: {lock_path}"
                    ) from exc
                try:
                    wt_file_budget = min(30.0, deadline - time.monotonic())
                    if wt_file_budget <= 0:
                        raise TimeoutError(
                            f"Timed out waiting for cross-process worktree write lock: {lock_path}"
                        )
                    async with _worktree_write_lock(lock_path, timeout_sec=wt_file_budget):
                        async with self._session_lock(session_id, deadline=deadline):
                            try:
                                preflight = await asyncio.to_thread(
                                    self.guard.check_write_preflight,
                                    caller_agent=self.caller_agent,
                                    record_id=record_id,
                                    worktree=worktree,
                                    allowed_paths=allowed_paths,
                                )
                            except Exception as exc:
                                final_resp = {
                                    "ok": False,
                                    "status": "audit_failed",
                                    "caller_agent": self.caller_agent,
                                    "record_id": record_id,
                                    "mode": "workspace-write",
                                    "session_id": session_id,
                                    "error_kind": "process_error",
                                    "retryable": False,
                                    "error": f"Pre-flight governance check failed: {exc}",
                                }
                                return final_resp

                            if (
                                not preflight.ok
                                or preflight.worktree is None
                                or preflight.baseline is None
                            ):
                                final_resp = {
                                    "ok": False,
                                    "status": "authorization_denied",
                                    "caller_agent": self.caller_agent,
                                    "record_id": record_id,
                                    "mode": "workspace-write",
                                    "session_id": session_id,
                                    "error_kind": "none",
                                    "retryable": False,
                                    "error": preflight.reason,
                                }
                                return final_resp

                            resolved_wt_str = str(preflight.worktree)
                            if session_id:
                                try:
                                    await asyncio.to_thread(
                                        self.session_store.validate_resume,
                                        session_id,
                                        mode="workspace-write",
                                        worktree=preflight.worktree,
                                        caller_agent=self.caller_agent,
                                        record_id=record_id,
                                    )
                                except (SessionStoreError, TimeoutError, OSError) as exc:
                                    final_resp = {
                                        "ok": False,
                                        "status": "session_denied",
                                        "caller_agent": self.caller_agent,
                                        "record_id": record_id,
                                        "mode": "workspace-write",
                                        "session_id": session_id,
                                        "error_kind": "none",
                                        "retryable": False,
                                        "error": str(exc),
                                    }
                                    return final_resp

                            remaining_sec = math.ceil(deadline - time.monotonic())
                            if remaining_sec <= 0:
                                final_resp = {
                                    "ok": False,
                                    "status": "timed_out",
                                    "caller_agent": self.caller_agent,
                                    "record_id": record_id,
                                    "mode": "workspace-write",
                                    "session_id": session_id,
                                    "error_kind": "timed_out",
                                    "retryable": False,
                                    "error": "Timeout budget exhausted during pre-flight checks",
                                    "meta": {"timed_out": True},
                                }
                                return final_resp

                            full_prompt = _build_implement_prompt(
                                plan=plan,
                                allowed_paths=preflight.normalized_allowed_paths,
                                acceptance_criteria=acceptance_criteria,
                                checks=checks,
                                record_id=record_id,
                            )
                            req = TurnRequest(
                                prompt=full_prompt,
                                worktree=preflight.worktree,
                                sandbox_mode="workspace-write",
                                output_schema_path=IMPLEMENT_SCHEMA_PATH,
                                session_id=session_id,
                                model=model,
                                timeout_sec=remaining_sec,
                                reasoning_effort=reasoning_effort,
                            )
                            audit = None
                            audit_error: str | None = None
                            try:
                                res = await self.backend.run_turn(req, progress_cb=progress_cb)
                            except Exception as exc:
                                res = self._exception_turn_result(exc)
                            finally:
                                try:
                                    audit = await asyncio.to_thread(
                                        self.guard.audit_write_postflight,
                                        caller_agent=self.caller_agent,
                                        record_id=record_id,
                                        baseline=preflight.baseline,
                                        allowed_paths=preflight.normalized_allowed_paths,
                                    )
                                    last_audit_changed = list(audit.changed_files)
                                except Exception as exc:
                                    audit_error = str(exc)

                            final_resp = await self._finish_implementation(
                                res=res,
                                preflight=preflight,
                                audit=audit,
                                audit_error=audit_error,
                                record_id=record_id,
                                checks=checks,
                                acceptance_criteria=acceptance_criteria,
                                reasoning_effort=reasoning_effort,
                                resumed_session_id=session_id,
                            )
                            return final_resp
                finally:
                    self.write_lock.release()
            except TimeoutError as exc:
                final_resp = {
                    "ok": False,
                    "status": "timed_out",
                    "caller_agent": self.caller_agent,
                    "record_id": record_id,
                    "mode": "workspace-write",
                    "session_id": session_id,
                    "error_kind": "timed_out",
                    "retryable": False,
                    "error": str(exc),
                    "meta": {"timed_out": True},
                }
                return final_resp
        except asyncio.CancelledError:
            final_resp = {
                "ok": False,
                "status": "cancelled",
                "caller_agent": self.caller_agent,
                "record_id": record_id,
                "mode": "workspace-write",
                "session_id": session_id,
                "changed_files": last_audit_changed,
                "error": "Invocation cancelled",
            }
            raise
        finally:
            self._record_audit(
                invocation_id=invocation_id,
                tool="codex_implement",
                mode="workspace-write",
                worktree=resolved_wt_str,
                record_id=record_id,
                session_id=session_id,
                resumed=resumed,
                model=model,
                reasoning_effort=reasoning_effort,
                response=final_resp
                or {
                    "ok": False,
                    "status": "failed",
                    "session_id": session_id,
                    "changed_files": last_audit_changed,
                    "error": "Unexpected termination",
                },
            )

    async def _finish_implementation(
        self, *, res: TurnResult, preflight: PreflightResult,
        audit: PostflightAudit | None, audit_error: str | None,
        record_id: str, checks: list[str] | None,
        acceptance_criteria: list[str], reasoning_effort: ReasoningEffort | None,
        resumed_session_id: str | None = None,
    ) -> dict[str, Any]:
        """Report postflight failures before recording any successful session."""
        unpersisted_sid = (
            res.session_id
            if (res.session_id is not None and res.session_id == resumed_session_id)
            else None
        )
        if audit is None:
            final_resp = {
                "ok": False,
                "status": "audit_failed",
                "caller_agent": self.caller_agent,
                "record_id": record_id,
                "mode": "workspace-write",
                "session_id": unpersisted_sid,
                "error_kind": res.error_kind,
                "retryable": False,
                "error": f"Post-flight audit failed: {audit_error}",
                "meta": {
                    "exit_code": res.exit_code,
                    "timed_out": res.timed_out,
                    "event_count": res.event_count,
                    "duration_ms": res.duration_ms,
                    "stderr_excerpt": res.stderr_excerpt,
                    "reasoning_effort": reasoning_effort,
                },
            }
            return final_resp

        if not audit.ok:
            final_resp = {
                "ok": False,
                "status": "scope_violation",
                "caller_agent": self.caller_agent,
                "record_id": record_id,
                "mode": "workspace-write",
                "session_id": unpersisted_sid,
                "error_kind": res.error_kind,
                "retryable": False,
                "error": (
                    "Codex modified files outside allowed_paths or hit unauthorized "
                    "governance_structure paths. Working tree was preserved without "
                    "auto-revert."
                ),
                "changed_files": audit.changed_files,
                "out_of_scope_files": audit.out_of_scope_files,
                "governance_hits": audit.governance_hits,
                "unauthorized_files": audit.unauthorized_files,
                "diff_stat": audit.diff_stat,
                "implementation": res.structured_output,
                "raw_text": res.raw_text
                if (res.schema_fallback or not res.ok)
                else "",
                "schema_fallback": res.schema_fallback,
                "meta": {
                    "exit_code": res.exit_code,
                    "timed_out": res.timed_out,
                    "event_count": res.event_count,
                    "duration_ms": res.duration_ms,
                    "stderr_excerpt": res.stderr_excerpt,
                    "reasoning_effort": reasoning_effort,
                },
            }
            return final_resp

        output = res.structured_output or {}
        derived_status = output.get("status", "failed") if res.ok else "failed"
        results = output.get("acceptance_results", [])
        runs = output.get("checks_run", [])
        success = bool(
            derived_status == "completed"
            and audit.changed_files
            and acceptance_criteria
            and {r["criterion"] for r in results} == set(acceptance_criteria)
            and all(r["met"] is True and r["evidence"].strip() for r in results)
            and set(checks or []).issubset({r["command"] for r in runs})
            and all(r["exit_code"] == 0 for r in runs)
        )
        persisted = False
        if res.session_id and res.session_verified and preflight.worktree is not None:
            try:
                await asyncio.to_thread(
                    self.session_store.record_turn,
                    res.session_id,
                    mode="workspace-write",
                    worktree=preflight.worktree,
                    caller_agent=self.caller_agent,
                    record_id=record_id,
                )
                persisted = True
            except (SessionStoreError, TimeoutError, OSError) as exc:
                final_resp = {
                    "ok": False,
                    "status": "session_store_failed",
                    "caller_agent": self.caller_agent,
                    "record_id": record_id,
                    "mode": "workspace-write",
                    "session_id": unpersisted_sid,
                    "changed_files": audit.changed_files,
                    "governance_hits": audit.governance_hits,
                    "diff_stat": audit.diff_stat,
                    "implementation": res.structured_output,
                    "error_kind": res.error_kind,
                    "retryable": res.retryable,
                    "error": f"Failed to persist session record: {exc}",
                    "meta": {
                        "exit_code": res.exit_code,
                        "timed_out": res.timed_out,
                        "event_count": res.event_count,
                        "duration_ms": res.duration_ms,
                        "stderr_excerpt": res.stderr_excerpt,
                        "reasoning_effort": reasoning_effort,
                    },
                }
                return final_resp

        returned_sid = res.session_id if persisted else unpersisted_sid
        final_status = (
            "timed_out"
            if res.timed_out
            else (
                res.error_kind
                if res.error_kind in ("quota_exhausted", "rate_limited")
                else (
                    "partial"
                    if not success and derived_status == "completed"
                    else derived_status
                )
            )
        )
        final_resp = {
            "ok": success,
            "status": final_status,
            "caller_agent": self.caller_agent,
            "record_id": record_id,
            "mode": "workspace-write",
            "session_id": returned_sid,
            "changed_files": audit.changed_files,
            "governance_hits": audit.governance_hits,
            "diff_stat": audit.diff_stat,
            "implementation": res.structured_output,
            "raw_text": res.raw_text
            if (res.schema_fallback or not res.ok)
            else "",
            "schema_fallback": res.schema_fallback,
            "error_kind": res.error_kind,
            "retryable": res.retryable,
            "error": res.error_message,
            "meta": {
                "exit_code": res.exit_code,
                "timed_out": res.timed_out,
                "event_count": res.event_count,
                "duration_ms": res.duration_ms,
                "stderr_excerpt": res.stderr_excerpt,
                "reasoning_effort": reasoning_effort,
            },
        }
        return final_resp

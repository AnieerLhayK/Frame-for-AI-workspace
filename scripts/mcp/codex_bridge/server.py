"""Local stdio MCP server bridging Antigravity surfaces to Codex CLI."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Literal
from uuid import uuid4

from mcp.server.fastmcp import Context, FastMCP

from scripts.mcp.codex_bridge.backend import CodexBackend, ProgressCallback, TurnRequest, TurnResult
from scripts.mcp.codex_bridge.backend_exec import ExecJsonBackend
from scripts.mcp.codex_bridge.governance_guard import WORKSPACE_ROOT, GovernanceGuard
from scripts.mcp.codex_bridge.session_store import SessionStore, SessionStoreError
from scripts.workspace.runtime_logging import BoundedLog

SCHEMAS_DIR = Path(__file__).resolve().parent / "schemas"
REVIEW_SCHEMA_PATH = SCHEMAS_DIR / "review_output.schema.json"
IMPLEMENT_SCHEMA_PATH = SCHEMAS_DIR / "implement_output.schema.json"

ReviewKind = Literal["debate", "defensive_review", "followup"]
ReasoningEffort = Literal["low", "medium", "high", "xhigh"]
_VALID_REASONING_EFFORTS = frozenset(("low", "medium", "high", "xhigh"))


def _resolve_manifest_runtime_dirs() -> tuple[Path, Path]:
    """Resolve state and log dirs from workspace_manifest.yaml (with env overrides)."""
    state_override = os.environ.get("CODEX_BRIDGE_STATE_DIR")
    log_override = os.environ.get("CODEX_BRIDGE_LOG_DIR")
    if state_override and log_override:
        return Path(state_override), Path(log_override)

    manifest_path = WORKSPACE_ROOT / "workspace_manifest.yaml"
    roots = json.loads(manifest_path.read_text(encoding="utf-8-sig"))["runtime_roots"]
    mcp_root = Path(roots["mcp"]) / "state"
    log_root = Path(roots["workspace_logs"])

    state_dir = Path(state_override) if state_override else (mcp_root / "codex-bridge")
    log_dir = Path(log_override) if log_override else (log_root / "codex-bridge")
    return state_dir, log_dir


def _build_review_prompt(
    *,
    prompt: str,
    review_kind: ReviewKind,
    scope_paths: list[str] | None,
) -> str:
    mode_instructions = {
        "debate": (
            "Mode: Architecture & design debate (strictly read-only). "
            "Challenge assumptions, highlight hidden risks, and propose concrete alternatives."
        ),
        "defensive_review": (
            "Mode: Defensive code & security review (strictly read-only). "
            "Focus on locating real bugs, privilege/boundary gaps, race conditions, "
            "and concrete fix recommendations with file/line evidence."
        ),
        "followup": (
            "Mode: Multi-turn follow-up discussion (strictly read-only). "
            "Build on the existing session context and address the new questions directly."
        ),
    }
    lines = [
        f"[codex-bridge | read-only | {review_kind}]",
        mode_instructions[review_kind],
        "Do NOT modify any files. Return a JSON object matching the provided output schema.",
    ]
    if scope_paths:
        lines.append("Focus paths: " + ", ".join(scope_paths))
    lines.append("")
    lines.append(prompt)
    return "\n".join(lines)


def _build_implement_prompt(
    *,
    plan: str,
    allowed_paths: list[str],
    acceptance_criteria: list[str],
    checks: list[str] | None,
    record_id: str,
) -> str:
    lines = [
        f"[codex-bridge | implement | {record_id}]",
        f"Mode: Authorized code implementation (TASK: {record_id}).",
        "Strict file boundary: ONLY create or modify files matching these allowed_paths:",
        *[f"  - {p}" for p in allowed_paths],
        "Do NOT touch files outside allowed_paths or any governance/config files not listed.",
        "",
        "Implementation plan:",
        plan,
        "",
        "Acceptance criteria:",
        *[f"  - {c}" for c in acceptance_criteria],
    ]
    if checks:
        lines.append("")
        lines.append("Required verification commands to run and report:")
        lines.extend(f"  - {cmd}" for cmd in checks)
    lines.append("")
    lines.append(
        "Copy criterion and command strings verbatim into the result. "
        "After implementing and running checks, return a JSON object matching the output schema."
    )
    return "\n".join(lines)


@asynccontextmanager
async def _worktree_write_lock(lock_path: Path, *, timeout_sec: float) -> AsyncIterator[None]:
    """Cross-process exclusive lock for a worktree without blocking the asyncio event loop."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    try:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"\0")
            handle.flush()
        deadline = time.monotonic() + max(0.1, timeout_sec)
        acquired = False
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Timed out waiting for cross-process worktree write lock: {lock_path}"
                    )
                await asyncio.sleep(0.05)
        try:
            yield
        finally:
            if acquired:
                try:
                    handle.seek(0)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
    finally:
        handle.close()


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
        self.backend = backend
        self.session_store = session_store
        self.guard = guard
        self.default_worktree = default_worktree
        self._audit_log = BoundedLog(audit_log_path) if audit_log_path else None

    def _worktree_lock_path(self, worktree: Path) -> Path:
        digest = hashlib.sha256(str(worktree.resolve()).casefold().encode("utf-8")).hexdigest()[:12]
        return self.session_store.state_file.parent / f"write-{digest}.lock"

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
        timeout_sec: int = 300,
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
                        "error": str(exc),
                    }
                    return final_resp

            extra_config: dict[str, str] = {}
            if reasoning_effort is not None:
                extra_config["model_reasoning_effort"] = f'"{reasoning_effort}"'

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
                timeout_sec=timeout_sec,
                extra_config=extra_config,
            )
            try:
                res = await self.backend.run_turn(req, progress_cb=progress_cb)
            except Exception as exc:
                res = TurnResult(False, session_id, None, "", error_message=str(exc))

            if res.ok and res.session_id:
                try:
                    await asyncio.to_thread(
                        self.session_store.record_turn,
                        res.session_id,
                        mode="read-only",
                        worktree=target_wt,
                        caller_agent=self.caller_agent,
                        record_id=None,
                    )
                except (SessionStoreError, TimeoutError, OSError) as exc:
                    final_resp = {
                        "ok": False,
                        "status": "session_store_failed",
                        "caller_agent": self.caller_agent,
                        "mode": "read-only",
                        "session_id": res.session_id,
                        "review": res.structured_output,
                        "raw_text": res.raw_text,
                        "schema_fallback": res.schema_fallback,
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

            final_resp = {
                "ok": res.ok,
                "status": "timed_out"
                if res.timed_out
                else ("completed" if res.ok else "failed"),
                "caller_agent": self.caller_agent,
                "mode": "read-only",
                "session_id": res.session_id,
                "review": res.structured_output,
                "raw_text": res.raw_text if (res.schema_fallback or not res.ok) else "",
                "schema_fallback": res.schema_fallback,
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
            lock_budget = max(0.5, min(30.0, deadline - time.monotonic()))
            try:
                async with self.write_lock:
                    async with _worktree_write_lock(lock_path, timeout_sec=lock_budget):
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
                                    "error": str(exc),
                                }
                                return final_resp

                        remaining_sec = int(deadline - time.monotonic())
                        if remaining_sec <= 0:
                            final_resp = {
                                "ok": False,
                                "status": "timed_out",
                                "caller_agent": self.caller_agent,
                                "record_id": record_id,
                                "mode": "workspace-write",
                                "session_id": session_id,
                                "error": "Timeout budget exhausted during pre-flight checks",
                                "meta": {"timed_out": True},
                            }
                            return final_resp

                        extra_config: dict[str, str] = {}
                        if reasoning_effort is not None:
                            extra_config["model_reasoning_effort"] = f'"{reasoning_effort}"'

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
                            extra_config=extra_config,
                        )
                        audit = None
                        audit_error: str | None = None
                        try:
                            res = await self.backend.run_turn(req, progress_cb=progress_cb)
                        except Exception as exc:
                            res = TurnResult(False, None, None, "", error_message=str(exc))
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

                        if audit is None:
                            final_resp = {
                                "ok": False,
                                "status": "audit_failed",
                                "caller_agent": self.caller_agent,
                                "record_id": record_id,
                                "mode": "workspace-write",
                                "session_id": res.session_id,
                                "error": f"Post-flight audit failed: {audit_error}",
                            }
                            return final_resp

                        if not audit.ok:
                            final_resp = {
                                "ok": False,
                                "status": "scope_violation",
                                "caller_agent": self.caller_agent,
                                "record_id": record_id,
                                "mode": "workspace-write",
                                "session_id": res.session_id,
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
                        if success and res.session_id:
                            try:
                                await asyncio.to_thread(
                                    self.session_store.record_turn,
                                    res.session_id,
                                    mode="workspace-write",
                                    worktree=preflight.worktree,
                                    caller_agent=self.caller_agent,
                                    record_id=record_id,
                                )
                            except (SessionStoreError, TimeoutError, OSError) as exc:
                                final_resp = {
                                    "ok": False,
                                    "status": "session_store_failed",
                                    "caller_agent": self.caller_agent,
                                    "record_id": record_id,
                                    "mode": "workspace-write",
                                    "session_id": res.session_id,
                                    "changed_files": audit.changed_files,
                                    "governance_hits": audit.governance_hits,
                                    "diff_stat": audit.diff_stat,
                                    "implementation": res.structured_output,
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

                        final_status = (
                            "timed_out"
                            if res.timed_out
                            else (
                                "partial"
                                if not success and derived_status == "completed"
                                else derived_status
                            )
                        )
                        final_resp = {
                            "ok": success,
                            "status": final_status,
                            "caller_agent": self.caller_agent,
                            "record_id": record_id,
                            "mode": "workspace-write",
                            "session_id": res.session_id,
                            "changed_files": audit.changed_files,
                            "governance_hits": audit.governance_hits,
                            "diff_stat": audit.diff_stat,
                            "implementation": res.structured_output,
                            "raw_text": res.raw_text
                            if (res.schema_fallback or not res.ok)
                            else "",
                            "schema_fallback": res.schema_fallback,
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
                    "record_id": record_id,
                    "mode": "workspace-write",
                    "session_id": session_id,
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


def create_mcp_server(service: CodexBridgeService) -> FastMCP:
    """Create and configure the FastMCP server exposing the two bridge tools."""
    mcp = FastMCP("codex-bridge")

    @mcp.tool()
    async def codex_discuss_and_review(
        prompt: str,
        worktree: str | None = None,
        scope_paths: list[str] | None = None,
        session_id: str | None = None,
        review_kind: ReviewKind = "defensive_review",
        model: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        timeout_sec: int = 300,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Run a strictly read-only design debate or defensive code review via Codex CLI.

        Pass `session_id` returned from a previous read-only turn to continue the same thread.
        Caller should pick `reasoning_effort` (`low`|`medium`|`high`|`xhigh`) based on task difficulty.
        """
        progress_cb: ProgressCallback | None = None
        if ctx is not None:

            async def _notify(msg: str, progress: int, total: int | None) -> None:
                await ctx.report_progress(progress=float(progress), total=total, message=msg)

            progress_cb = _notify

        return await service.discuss_and_review(
            prompt=prompt,
            worktree=worktree,
            scope_paths=scope_paths,
            session_id=session_id,
            review_kind=review_kind,
            model=model,
            reasoning_effort=reasoning_effort,
            timeout_sec=timeout_sec,
            progress_cb=progress_cb,
        )

    @mcp.tool()
    async def codex_implement(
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
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Delegate an authorized code change to Codex CLI with TASK & scope governance.

        Requires an active Workspace TASK `record_id`, valid Git `worktree`, and exact relative file names in
        `allowed_paths` (no globs). Post-turn diff auditing flags out-of-scope edits as `scope_violation`
        without auto-reverting the working tree. Caller should pick `reasoning_effort` (`low`|`medium`|`high`|`xhigh`)
        based on task difficulty.
        """
        progress_cb: ProgressCallback | None = None
        if ctx is not None:

            async def _notify(msg: str, progress: int, total: int | None) -> None:
                await ctx.report_progress(progress=float(progress), total=total, message=msg)

            progress_cb = _notify

        return await service.implement(
            record_id=record_id,
            worktree=worktree,
            allowed_paths=allowed_paths,
            plan=plan,
            acceptance_criteria=acceptance_criteria,
            checks=checks,
            session_id=session_id,
            model=model,
            reasoning_effort=reasoning_effort,
            timeout_sec=timeout_sec,
            progress_cb=progress_cb,
        )

    return mcp


def build_default_service(caller_agent: str, codex_bin: str | None = None) -> CodexBridgeService:
    state_dir, log_dir = _resolve_manifest_runtime_dirs()
    backend = ExecJsonBackend(codex_bin=codex_bin, log_dir=log_dir)
    store = SessionStore(state_dir / "sessions.json")
    guard = GovernanceGuard()
    return CodexBridgeService(
        caller_agent=caller_agent,
        backend=backend,
        session_store=store,
        guard=guard,
        audit_log_path=log_dir / "invocations.ndjson",
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the Workspace local stdio MCP bridge for Codex CLI."
    )
    parser.add_argument(
        "--caller-agent",
        required=True,
        choices=(
            "auto",
            "antigravity-app",
            "antigravity-ide",
            "antigravity-vscode",
            "antigravity-cli",
        ),
        help="Registered Workspace caller agent identity (e.g. antigravity-cli, antigravity-app).",
    )
    parser.add_argument(
        "--codex-bin",
        default=os.environ.get("CODEX_BIN"),
        help="Optional explicit path to the codex executable.",
    )
    return parser.parse_args(argv)


def detect_caller() -> str:
    """Map the immediate MCP launcher to its registered surface, never tool input."""
    import psutil

    parent = psutil.Process().parent()
    if parent is None:
        raise RuntimeError("Cannot identify MCP launcher")
    exe = Path(parent.exe()).resolve()
    programs = Path(os.environ["LOCALAPPDATA"]) / "Programs"
    if exe in (
        programs / "antigravity/resources/bin/language_server.exe",
        programs / "antigravity/Antigravity.exe",
    ):
        return "antigravity-app"
    if exe.is_relative_to(programs / "Antigravity IDE"):
        return "antigravity-ide"
    if (
        exe.name.lower() == "agy.exe"
        and shutil.which("agy")
        and exe == Path(shutil.which("agy")).resolve()
    ):
        return "antigravity-cli"
    if (
        exe.is_relative_to(Path.home() / ".vscode/extensions")
        and "antigravity" in exe.parts[-3].lower()
    ):
        return "antigravity-vscode"
    raise RuntimeError("Unrecognized Antigravity launcher. Use a dedicated client configuration.")


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    os.environ["PYTHONUTF8"] = "1"
    service = build_default_service(
        caller_agent=detect_caller() if args.caller_agent == "auto" else args.caller_agent,
        codex_bin=args.codex_bin,
    )
    server = create_mcp_server(service)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()

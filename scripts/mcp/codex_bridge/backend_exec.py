"""Codex CLI `exec --json` / `exec resume --json` backend orchestrator."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from scripts.mcp.codex_bridge.backend import (
    CodexBackend,
    ProgressCallback,
    TurnRequest,
    TurnResult,
)
from scripts.mcp.codex_bridge.codex_cli import (
    build_codex_env,
    build_command,
    resolve_codex_binary,
)
from scripts.mcp.codex_bridge.codex_events import (
    extract_assistant_text,
    extract_session_id,
    parse_json_object as _parse_json_object,
)
from scripts.mcp.codex_bridge.diagnostics import (
    classify_turn_failure,
    extract_event_codes,
    extract_event_error,
)
from scripts.mcp.codex_bridge.proc_lifecycle import (
    cleanup_subprocess,
    kill_process_tree as _kill_process_tree,
    terminate_process as _terminate_process,
)
from scripts.workspace.runtime_logging import MAX_BYTES, BoundedLog

_MAX_STDERR_MEMORY_BYTES = 256 * 1024

__all__ = [
    "ExecJsonBackend",
    "build_codex_env",
    "extract_assistant_text",
    "extract_session_id",
    "resolve_codex_binary",
    "_kill_process_tree",
    "_parse_json_object",
    "_terminate_process",
]


def _resolve_staging_dir() -> str:
    env_dir = os.environ.get("CODEX_BRIDGE_STAGING_DIR")
    if env_dir:
        return env_dir
    manifest = Path(__file__).resolve().parents[3] / "workspace_manifest.yaml"
    return json.loads(manifest.read_text(encoding="utf-8-sig"))["runtime_roots"]["staging"]


class ExecJsonBackend(CodexBackend):
    """CodexBackend backed by `codex exec --json` and `codex exec resume --json`."""

    def __init__(
        self,
        codex_bin: str | None = None,
        log_dir: Path | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self._codex_bin = codex_bin
        self._log_dir = log_dir
        self._extra_env = extra_env or {}

    def build_command(self, request: TurnRequest, last_message_file: Path) -> list[str]:
        return build_command(request, last_message_file, codex_bin=self._codex_bin)

    def _append_stderr_log(self, text: str) -> None:
        if not self._log_dir or not text:
            return
        try:
            bounded = BoundedLog(self._log_dir / "codex_stderr.log")
            encoded = text.encode("utf-8", errors="replace")
            if len(encoded) >= MAX_BYTES:
                text = encoded[-(MAX_BYTES - 1024) :].decode("utf-8", errors="replace")
            bounded.append(text)
        except (OSError, ValueError):
            # Logging failure must never abort an MCP tool call.
            pass

    def _make_failure(
        self,
        *,
        session_id: str | None,
        raw_text: str,
        exit_code: int,
        timed_out: bool,
        base_msg: str,
        stderr_excerpt: str,
        event_errors: list[str],
        event_codes: list[str],
        session_verified: bool,
        event_count: int,
        duration_ms: int,
    ) -> TurnResult:
        err_tuple = tuple(event_errors)
        code_tuple = tuple(event_codes)
        classification = classify_turn_failure(
            ok=False,
            timed_out=timed_out,
            schema_fallback=False,
            exit_code=exit_code,
            error_message=base_msg,
            stderr_excerpt=stderr_excerpt,
            event_errors=err_tuple,
            event_codes=code_tuple,
        )
        return TurnResult(
            ok=False,
            session_id=session_id if session_verified else None,
            structured_output=None,
            raw_text=raw_text,
            exit_code=exit_code,
            timed_out=timed_out,
            error_message=classification.summary or base_msg,
            error_kind=classification.error_kind,
            retryable=classification.retryable,
            event_errors=err_tuple,
            event_codes=code_tuple,
            session_verified=session_verified,
            stderr_excerpt=stderr_excerpt,
            event_count=event_count,
            duration_ms=duration_ms,
        )

    async def run_turn(
        self,
        request: TurnRequest,
        progress_cb: ProgressCallback | None = None,
    ) -> TurnResult:
        started = time.monotonic()
        staging = _resolve_staging_dir()
        try:
            tmp_ctx = tempfile.TemporaryDirectory(
                prefix="codex-bridge-",
                dir=staging,
                ignore_cleanup_errors=True,
            )
        except OSError as exc:
            return TurnResult(
                ok=False,
                session_id=request.session_id,
                structured_output=None,
                raw_text="",
                exit_code=-1,
                error_message=f"Staging directory is not writable ({staging}): {exc}",
                error_kind="process_error",
                retryable=False,
                session_verified=False,
            )

        with tmp_ctx as tmp_dir:
            last_msg_path = Path(tmp_dir) / "last_message.txt"
            try:
                cmd = self.build_command(request, last_msg_path)
            except (FileNotFoundError, ValueError) as exc:
                return TurnResult(
                    ok=False,
                    session_id=request.session_id,
                    structured_output=None,
                    raw_text="",
                    exit_code=-1,
                    error_message=str(exc),
                    error_kind="process_error",
                    retryable=False,
                    session_verified=False,
                )

            spawn_kwargs: dict[str, Any] = {
                "stdin": asyncio.subprocess.PIPE,
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
                "cwd": str(request.worktree),
                "env": build_codex_env(self._extra_env),
                "limit": 8 * 1024 * 1024,
            }
            if sys.platform != "win32":
                spawn_kwargs["start_new_session"] = True
            proc = await asyncio.create_subprocess_exec(*cmd, **spawn_kwargs)
            assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

            async def _send_prompt() -> None:
                try:
                    proc.stdin.write(request.prompt.encode("utf-8"))
                    await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass

            session_id: str | None = None
            thread_started_count = 0
            thread_id_mismatch = False
            completed = invalid = False
            last_assistant_text = ""
            event_count = 0
            event_errors: list[str] = []
            event_codes: list[str] = []
            stderr_buf = bytearray()

            async def _read_stdout() -> None:
                nonlocal completed, invalid, session_id, thread_started_count, thread_id_mismatch, last_assistant_text, event_count
                assert proc.stdout is not None
                while True:
                    raw_line = await proc.stdout.readline()
                    if not raw_line:
                        break
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        invalid = True
                        continue
                    if not isinstance(event, dict):
                        invalid = True
                        continue
                    event_count += 1
                    found_sid = extract_session_id(event)
                    ev_type = event.get("type")
                    if ev_type == "turn.completed":
                        completed = True
                    if ev_type in ("turn.failed", "error"):
                        invalid = True
                        for code in extract_event_codes(event):
                            if code not in event_codes and len(event_codes) < 20:
                                event_codes.append(code)
                        ev_err = extract_event_error(event)
                        if ev_err and len(event_errors) < 10:
                            event_errors.append(ev_err)
                    if ev_type == "thread.started":
                        thread_started_count += 1
                        if found_sid is None or thread_started_count > 1 or (
                            request.session_id and request.session_id != found_sid
                        ):
                            thread_id_mismatch = True
                            invalid = True
                        else:
                            session_id = found_sid
                    found_text = extract_assistant_text(event)
                    if found_text is not None:
                        last_assistant_text = found_text
                    if progress_cb is not None:
                        try:
                            await progress_cb(f"codex:{ev_type or 'event'}", event_count, None)
                        except Exception:
                            pass

            async def _read_stderr() -> None:
                assert proc.stderr is not None
                while True:
                    chunk = await proc.stderr.read(4096)
                    if not chunk:
                        break
                    stderr_buf.extend(chunk)
                    if len(stderr_buf) > _MAX_STDERR_MEMORY_BYTES:
                        del stderr_buf[: len(stderr_buf) - _MAX_STDERR_MEMORY_BYTES]

            timed_out = False
            tasks = [
                asyncio.create_task(_send_prompt()),
                asyncio.create_task(_read_stdout()),
                asyncio.create_task(_read_stderr()),
                asyncio.create_task(proc.wait()),
            ]
            stderr_full = ""
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks), timeout=float(max(1, int(request.timeout_sec)))
                )
            except asyncio.TimeoutError:
                timed_out = True
                await cleanup_subprocess(proc, tasks, on_warning=self._append_stderr_log)
            except BaseException:
                await cleanup_subprocess(proc, tasks, on_warning=self._append_stderr_log)
                raise
            finally:
                stderr_full = stderr_buf.decode("utf-8", errors="replace")
                self._append_stderr_log(stderr_full)

            duration_ms = int((time.monotonic() - started) * 1000)
            stderr_excerpt = stderr_full[-2000:]
            session_verified = (
                thread_started_count == 1
                and not thread_id_mismatch
                and session_id is not None
            )

            if timed_out:
                return self._make_failure(
                    session_id=session_id,
                    raw_text=last_assistant_text,
                    exit_code=-1,
                    timed_out=True,
                    base_msg=f"Codex execution timed out after {request.timeout_sec}s",
                    stderr_excerpt=stderr_excerpt,
                    event_errors=event_errors,
                    event_codes=event_codes,
                    session_verified=session_verified,
                    event_count=event_count,
                    duration_ms=duration_ms,
                )

            if last_msg_path.exists():
                file_text = last_msg_path.read_text(encoding="utf-8", errors="replace").strip()
                if file_text:
                    last_assistant_text = file_text

            exit_code = proc.returncode if proc.returncode is not None else -1
            if exit_code != 0 or invalid or not completed or not session_verified:
                return self._make_failure(
                    session_id=session_id,
                    raw_text=last_assistant_text,
                    exit_code=exit_code,
                    timed_out=False,
                    base_msg=f"Codex failed or incomplete JSONL stream (exit {exit_code})",
                    stderr_excerpt=stderr_excerpt,
                    event_errors=event_errors,
                    event_codes=event_codes,
                    session_verified=session_verified,
                    event_count=event_count,
                    duration_ms=duration_ms,
                )

            structured: dict[str, Any] | None = None
            schema_fallback = False
            if request.output_schema_path is not None:
                structured = _parse_json_object(last_assistant_text)
                from jsonschema import Draft202012Validator

                schema = json.loads(request.output_schema_path.read_text(encoding="utf-8"))
                if not Draft202012Validator(schema).is_valid(structured):
                    structured = None
                    schema_fallback = True

            classification = classify_turn_failure(
                ok=not schema_fallback,
                timed_out=False,
                schema_fallback=schema_fallback,
                exit_code=0,
                error_message=None,
                stderr_excerpt=stderr_excerpt,
                event_errors=tuple(event_errors),
                event_codes=tuple(event_codes),
            )
            return TurnResult(
                ok=not schema_fallback,
                session_id=session_id,
                structured_output=structured,
                raw_text=last_assistant_text,
                schema_fallback=schema_fallback,
                exit_code=0,
                error_message=classification.summary if schema_fallback else None,
                error_kind=classification.error_kind,
                retryable=classification.retryable,
                event_errors=tuple(event_errors),
                event_codes=tuple(event_codes),
                session_verified=session_verified,
                stderr_excerpt=stderr_excerpt,
                event_count=event_count,
                duration_ms=duration_ms,
            )

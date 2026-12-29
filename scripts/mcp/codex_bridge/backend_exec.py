"""Codex CLI `exec --json` / `exec resume --json` backend implementation."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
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
from scripts.mcp.codex_bridge.diagnostics import (
    classify_turn_failure,
    extract_event_codes,
    extract_event_error,
)
from scripts.workspace.runtime_logging import MAX_BYTES, BoundedLog

# Env keys explicitly preserved for Windows + Codex CLI authentication.
_PRESERVED_ENV_KEYS = (
    "CODEX_HOME",
    "USERPROFILE",
    "HOME",
    "APPDATA",
    "LOCALAPPDATA",
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "COMSPEC",
    "TEMP",
    "TMP",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
)


def resolve_codex_binary(explicit_bin: str | None = None) -> str:
    """Resolve the Codex CLI executable path without invoking a shell."""
    candidate = explicit_bin or os.environ.get("CODEX_BIN")
    if candidate:
        return candidate
    found = shutil.which("codex")
    if not found:
        raise FileNotFoundError(
            "Codex CLI binary 'codex' not found in PATH; set CODEX_BIN or install @openai/codex."
        )
    if sys.platform == "win32" and Path(found).suffix.lower() != ".exe":
        vendor = (
            Path(found).parent
            / "node_modules/@openai/codex/node_modules/@openai/codex-win32-x64/vendor"
        )
        native = vendor / "x86_64-pc-windows-msvc/bin/codex.exe"
        if not native.is_file():
            raise FileNotFoundError("Configure CODEX_BIN to the native codex.exe")
        return str(native)
    return found


def build_codex_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build subprocess environment preserving Codex auth and Windows essentials."""
    env: dict[str, str] = {}
    for key in _PRESERVED_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    # Keep color off and force UTF-8 I/O on Windows.
    env["NO_COLOR"] = "1"
    env["PYTHONUTF8"] = "1"
    if extra_env:
        env.update(extra_env)
    return env


def extract_session_id(event: dict[str, Any]) -> str | None:
    value = event.get("thread_id")
    if (
        event.get("type") == "thread.started"
        and isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value)
    ):
        return value
    return None


def extract_assistant_text(event: dict[str, Any]) -> str | None:
    """Extract assistant message text from a Codex JSONL event if present."""
    event_type = str(event.get("type", ""))
    if event_type in ("item.completed", "item.updated"):
        item = event.get("item")
        if isinstance(item, dict) and item.get("phase", "final_answer") == "final_answer":
            item_type = str(item.get("type", ""))
            if item_type in ("agent_message", "assistant_message", "message"):
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    return text
                content = item.get("content")
                if isinstance(content, list):
                    parts = [
                        part.get("text", "")
                        for part in content
                        if isinstance(part, dict) and isinstance(part.get("text"), str)
                    ]
                    joined = "\n".join(p for p in parts if p)
                    if joined.strip():
                        return joined
    if event_type in ("agent_message", "assistant_message", "final_message"):
        for key in ("text", "message", "content"):
            val = event.get(key)
            if isinstance(val, str) and val.strip():
                return val
    return None


def _parse_json_object(raw_text: str) -> dict[str, Any] | None:
    """Parse raw assistant text into a JSON dict, tolerating fenced JSON blocks."""
    stripped = raw_text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    # Fallback: strip ```json ... ``` fences if present.
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            inner = "\n".join(lines[1:-1]).strip()
            try:
                parsed = json.loads(inner)
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
    return None


_MAX_STDERR_MEMORY_BYTES = 256 * 1024


def _kill_process_tree(pid: int) -> None:
    """Terminate a process tree (Windows `taskkill /T /F` or POSIX process group)."""
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def _terminate_process(proc: asyncio.subprocess.Process) -> None:
    """Sweep the full process tree while parent PID is live, then fallback to proc.kill()."""
    if proc.pid is not None:
        _kill_process_tree(proc.pid)
    if proc.returncode is None:
        try:
            proc.kill()
        except OSError:
            pass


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

    def build_command(
        self,
        request: TurnRequest,
        last_message_file: Path,
    ) -> list[str]:
        """Build the exact argv list (no shell interpolation)."""
        binary = resolve_codex_binary(self._codex_bin)
        if request.model and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", request.model):
            raise ValueError("Invalid model")
        if request.session_id and not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", request.session_id
        ):
            raise ValueError("Invalid session")
        flags = ["--ignore-user-config", "-c", 'approval_policy="never"']
        if sys.platform == "win32":
            flags.extend(["-c", 'windows.sandbox="unelevated"'])
        if request.session_id:
            # `codex exec resume` has no `-s` or `-C` flags: enforce sandbox via `-c`
            # and working directory via subprocess `cwd`.
            cmd = [
                binary,
                "exec",
                "resume",
                "--json",
                *flags,
                "-c",
                f'sandbox_mode="{request.sandbox_mode}"',
                "-o",
                str(last_message_file),
            ]
            if request.model:
                cmd.extend(["-m", request.model])
            if request.output_schema_path:
                cmd.extend(["--output-schema", str(request.output_schema_path)])
            for key, value in request.extra_config.items():
                cmd.extend(["-c", f"{key}={value}"])
            cmd.extend([request.session_id, "-"])
            return cmd

        cmd = [
            binary,
            "exec",
            "--json",
            *flags,
            "--color",
            "never",
            "-s",
            request.sandbox_mode,
            "-C",
            str(request.worktree),
            "-o",
            str(last_message_file),
        ]
        if request.model:
            cmd.extend(["-m", request.model])
        if request.output_schema_path:
            cmd.extend(["--output-schema", str(request.output_schema_path)])
        for key, value in request.extra_config.items():
            cmd.extend(["-c", f"{key}={value}"])
        cmd.append("-")
        return cmd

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

    async def run_turn(
        self,
        request: TurnRequest,
        progress_cb: ProgressCallback | None = None,
    ) -> TurnResult:
        started = time.monotonic()
        manifest = Path(__file__).resolve().parents[3] / "workspace_manifest.yaml"
        staging = os.environ.get("CODEX_BRIDGE_STAGING_DIR") or json.loads(
            manifest.read_text(encoding="utf-8-sig")
        )["runtime_roots"]["staging"]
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

            env = build_codex_env(self._extra_env)
            spawn_kwargs: dict[str, Any] = {
                "stdin": asyncio.subprocess.PIPE,
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
                "cwd": str(request.worktree),
                "env": env,
                "limit": 8 * 1024 * 1024,
            }
            if sys.platform != "win32":
                spawn_kwargs["start_new_session"] = True
            proc = await asyncio.create_subprocess_exec(*cmd, **spawn_kwargs)

            assert proc.stdin is not None
            assert proc.stdout is not None
            assert proc.stderr is not None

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
                    if event.get("type") == "turn.completed":
                        completed = True
                    if event.get("type") in ("turn.failed", "error"):
                        invalid = True
                        for code in extract_event_codes(event):
                            if code not in event_codes and len(event_codes) < 20:
                                event_codes.append(code)
                        ev_err = extract_event_error(event)
                        if ev_err and len(event_errors) < 10:
                            event_errors.append(ev_err)
                    if event.get("type") == "thread.started":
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
                        ev_type = str(event.get("type", "event"))
                        try:
                            await progress_cb(f"codex:{ev_type}", event_count, None)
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

            async def _cleanup(tasks_to_cancel: list[asyncio.Task[Any]]) -> None:
                _terminate_process(proc)
                for task in tasks_to_cancel:
                    if not task.done():
                        task.cancel()
                try:
                    await asyncio.wait_for(
                        asyncio.gather(*tasks_to_cancel, return_exceptions=True), timeout=3.0
                    )
                except asyncio.TimeoutError:
                    pass
                if proc.returncode is None:
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        pass

            timed_out = False
            timeout_sec = max(1, int(request.timeout_sec))
            tasks = [
                asyncio.create_task(_send_prompt()),
                asyncio.create_task(_read_stdout()),
                asyncio.create_task(_read_stderr()),
                asyncio.create_task(proc.wait()),
            ]
            stderr_full = ""
            try:
                await asyncio.wait_for(asyncio.gather(*tasks), timeout=float(timeout_sec))
            except asyncio.TimeoutError:
                timed_out = True
                await _cleanup(tasks)
            except BaseException:
                await _cleanup(tasks)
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

            code_tuple = tuple(event_codes)

            if timed_out:
                err_tuple = tuple(event_errors)
                timeout_msg = f"Codex execution timed out after {request.timeout_sec}s"
                classification = classify_turn_failure(
                    ok=False,
                    timed_out=True,
                    schema_fallback=False,
                    exit_code=-1,
                    error_message=timeout_msg,
                    stderr_excerpt=stderr_excerpt,
                    event_errors=err_tuple,
                    event_codes=code_tuple,
                )
                return TurnResult(
                    ok=False,
                    session_id=session_id if session_verified else None,
                    structured_output=None,
                    raw_text=last_assistant_text,
                    exit_code=-1,
                    timed_out=True,
                    error_message=classification.summary or timeout_msg,
                    error_kind=classification.error_kind,
                    retryable=classification.retryable,
                    event_errors=err_tuple,
                    event_codes=code_tuple,
                    session_verified=session_verified,
                    stderr_excerpt=stderr_excerpt,
                    event_count=event_count,
                    duration_ms=duration_ms,
                )

            # Prefer `-o` last-message file if written, else JSONL-extracted text.
            if last_msg_path.exists():
                file_text = last_msg_path.read_text(encoding="utf-8", errors="replace").strip()
                if file_text:
                    last_assistant_text = file_text

            exit_code = proc.returncode if proc.returncode is not None else -1
            if exit_code != 0 or invalid or not completed or not session_verified:
                err_tuple = tuple(event_errors)
                base_msg = f"Codex failed or incomplete JSONL stream (exit {exit_code})"
                classification = classify_turn_failure(
                    ok=False,
                    timed_out=False,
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
                    raw_text=last_assistant_text,
                    exit_code=exit_code,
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
                event_codes=code_tuple,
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
                event_codes=code_tuple,
                session_verified=session_verified,
                stderr_excerpt=stderr_excerpt,
                event_count=event_count,
                duration_ms=duration_ms,
            )

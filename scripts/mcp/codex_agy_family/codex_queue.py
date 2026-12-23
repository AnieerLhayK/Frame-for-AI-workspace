"""Antigravity -> Codex shared thread / Desktop GUI queue transport via `codex queue`."""

from __future__ import annotations

import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from scripts.mcp.codex_bridge.backend_exec import build_codex_env, resolve_codex_binary

MAX_MESSAGE_CHARS = 12_000
MAX_THREAD_CHARS = 128
WINDOWS_CMDLINE_UTF16_LIMIT = 32_767
QUEUED_OUTPUT_RE = re.compile(r"Queued message\s+(\S+)\s+for thread\s+(\S+?)\.?(?:\s|$)")


def _validate_windows_cmdline_length(cmd: list[str]) -> None:
    cmdline = subprocess.list2cmdline(cmd)
    utf16_units = (len(cmdline.encode("utf-16-le")) // 2) + 1
    if utf16_units > WINDOWS_CMDLINE_UTF16_LIMIT:
        raise ValueError(
            f"Windows command line exceeds {WINDOWS_CMDLINE_UTF16_LIMIT} UTF-16 code units ({utf16_units})"
        )


def _validate_thread(thread: Any) -> str:
    if not isinstance(thread, str):
        raise ValueError("thread must be a string")
    if "\x00" in thread or "\r" in thread or "\n" in thread:
        raise ValueError("thread must not contain NUL or newline characters")
    stripped = thread.strip()
    if not stripped:
        raise ValueError("thread must not be empty")
    if stripped.startswith("-"):
        raise ValueError("thread must not start with '-'")
    if len(stripped) > MAX_THREAD_CHARS:
        raise ValueError(f"thread exceeds {MAX_THREAD_CHARS} chars")
    return stripped


def _format_agy_message(message: Any) -> str:
    if not isinstance(message, str):
        raise ValueError("message must be a string")
    if "\x00" in message:
        raise ValueError("message must not contain NUL bytes")
    stripped = message.strip()
    if not stripped:
        raise ValueError("message must not be empty")
    if len(stripped) > MAX_MESSAGE_CHARS:
        raise ValueError(f"message exceeds {MAX_MESSAGE_CHARS} chars")
    if stripped.startswith("[from-agy]"):
        return stripped
    return f"[from-agy] {stripped}"


def resolve_native_codex_binary(codex_bin: str | None = None) -> str:
    """Resolve and validate that the Codex executable exists and is a native .exe on Windows."""
    exe = resolve_codex_binary(codex_bin)
    exe_path = Path(exe)
    if not exe_path.is_file():
        raise FileNotFoundError(f"Codex executable not found: {exe!r}")
    if sys.platform == "win32" and exe_path.suffix.lower() != ".exe":
        raise ValueError(f"Windows requires a native .exe codex binary, got: {exe!r}")
    return str(exe_path)


def queue_message(
    thread: str,
    message: str,
    *,
    resume: bool = True,
    remote: str | None = None,
    cd: str | None = None,
    timeout_sec: float = 30.0,
    codex_bin: str | None = None,
) -> dict[str, Any]:
    """Queue a message into an existing Codex session/thread via `codex queue`."""
    try:
        clean_thread = _validate_thread(thread)
        formatted_msg = _format_agy_message(message)
        if not isinstance(resume, bool):
            raise ValueError("resume must be a boolean")
        if remote is not None:
            if not isinstance(remote, str) or "\x00" in remote or remote.strip().startswith("-"):
                raise ValueError("remote must be a valid endpoint string")
            remote = remote.strip() or None
        if cd is not None:
            if not isinstance(cd, str) or "\x00" in cd or cd.strip().startswith("-"):
                raise ValueError("cd must be a valid directory string")
            cd = cd.strip() or None
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or not math.isfinite(timeout_sec):
            raise ValueError("timeout_sec must be a finite number")
        clamped_timeout = max(5.0, min(float(timeout_sec), 120.0))
    except ValueError as exc:
        return {"status": "validation_error", "error": str(exc)}

    try:
        exe = resolve_native_codex_binary(codex_bin)
    except FileNotFoundError as exc:
        return {"status": "binary_not_found", "error": str(exc)}
    except ValueError as exc:
        return {"status": "validation_error", "error": str(exc)}

    cmd = [exe, "queue", f"--thread={clean_thread}", f"--message={formatted_msg}"]
    if resume:
        cmd.append("--resume")
    if remote:
        cmd.append(f"--remote={remote}")
    elif cd:
        cmd.append(f"--cd={cd}")

    try:
        _validate_windows_cmdline_length(cmd)
    except ValueError as exc:
        return {"status": "validation_error", "error": str(exc)}

    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=build_codex_env(),
            timeout=clamped_timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "status": "timeout",
            "thread": clean_thread,
            "error": f"codex queue timed out after {clamped_timeout:.1f}s",
        }
    except OSError as exc:
        return {"status": "failed", "thread": clean_thread, "error": str(exc)}

    stdout = proc.stdout.strip()
    stderr = proc.stderr.strip()
    if proc.returncode != 0:
        return {
            "status": "failed",
            "thread": clean_thread,
            "exit_code": proc.returncode,
            "stdout": stdout,
            "stderr": stderr,
        }

    queued_message_id: str | None = None
    resolved_thread = clean_thread
    match = QUEUED_OUTPUT_RE.search(stdout)
    if match:
        queued_message_id = match.group(1)
        resolved_thread = match.group(2)

    return {
        "status": "queued",
        "thread": resolved_thread,
        "queued_message_id": queued_message_id,
        "resume": resume,
        "stdout": stdout,
        "stderr": stderr,
    }

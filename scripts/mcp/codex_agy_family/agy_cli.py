"""Codex -> Antigravity CLI headless transport via `agy -p --output-format json`."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,127}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
ALLOWED_EFFORTS = {"none", "low", "medium", "high", "xhigh", "max"}
MAX_PROMPT_CHARS = 12_000
WINDOWS_CMDLINE_UTF16_LIMIT = 32_767
_PRESERVED_AGY_ENV_KEYS = (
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
    "ANTIGRAVITY_APP_DATA_DIR",
    "ANTIGRAVITY_LS_ADDRESS",
    "ANTIGRAVITY_CSRF_TOKEN",
    "GOOGLE_CLOUD_PROJECT",
)
def _is_valid_agy_result(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    return "response" in obj or ("conversation_id" in obj and "status" in obj)


def _parse_agy_stdout(stdout: str) -> dict[str, Any] | None:
    try:
        whole = json.loads(stdout)
        if _is_valid_agy_result(whole):
            return whole
    except json.JSONDecodeError:
        pass

    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if _is_valid_agy_result(obj):
                return obj
        except json.JSONDecodeError:
            continue
    return None


def build_agy_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build a minimal allowlisted environment for `agy` CLI subprocesses."""
    env: dict[str, str] = {}
    for key in _PRESERVED_AGY_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    env["NO_COLOR"] = "1"
    env["PYTHONUTF8"] = "1"
    if extra_env:
        env.update(extra_env)
    return env


def _validate_windows_cmdline_length(cmd: list[str]) -> None:
    cmdline = subprocess.list2cmdline(cmd)
    utf16_units = (len(cmdline.encode("utf-16-le")) // 2) + 1
    if utf16_units > WINDOWS_CMDLINE_UTF16_LIMIT:
        raise ValueError(
            f"Windows command line exceeds {WINDOWS_CMDLINE_UTF16_LIMIT} UTF-16 code units ({utf16_units})"
        )


def _validate_native_executable(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Antigravity CLI executable not found: {path}")
    if sys.platform == "win32" and path.suffix.lower() != ".exe":
        raise ValueError(f"Windows requires a native .exe agy binary, got: {path}")
    return str(path)


def resolve_agy_binary(explicit_bin: str | None = None) -> str:
    """Resolve native `agy` CLI executable. Explicit overrides fail closed if invalid."""
    if explicit_bin:
        return _validate_native_executable(Path(explicit_bin))
    env_bin = os.environ.get("AGY_BIN")
    if env_bin:
        return _validate_native_executable(Path(env_bin))

    candidates: list[str] = []
    found = shutil.which("agy")
    if found:
        candidates.append(found)
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(str(Path(local_app_data) / "agy" / "bin" / "agy.exe"))

    for candidate in candidates:
        p = Path(candidate)
        if not p.is_file():
            continue
        if sys.platform == "win32" and p.suffix.lower() != ".exe":
            continue
        return str(p)
    raise FileNotFoundError(
        "Native Antigravity CLI 'agy' (.exe on Windows) not found in PATH or standard install dirs; set AGY_BIN."
    )


def send_prompt(
    prompt: str,
    *,
    conversation_id: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    timeout_sec: float = 120.0,
    agy_bin: str | None = None,
) -> dict[str, Any]:
    """Send a prompt to Antigravity CLI (`agy -p`) and optionally continue a conversation."""
    try:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")
        if "\x00" in prompt:
            raise ValueError("prompt must not contain NUL bytes")
        clean_prompt = prompt.strip()
        if len(clean_prompt) > MAX_PROMPT_CHARS:
            raise ValueError(f"prompt exceeds {MAX_PROMPT_CHARS} chars")

        clean_conv: str | None = None
        if conversation_id is not None and conversation_id != "":
            if not isinstance(conversation_id, str) or not CONVERSATION_ID_RE.fullmatch(conversation_id):
                raise ValueError(f"Invalid conversation_id: {conversation_id!r}")
            clean_conv = conversation_id

        clean_model: str | None = None
        if model is not None and model != "":
            if not isinstance(model, str) or not MODEL_RE.fullmatch(model):
                raise ValueError(f"Invalid model: {model!r}")
            clean_model = model

        clean_effort: str | None = None
        if effort is not None and effort != "":
            if not isinstance(effort, str) or effort not in ALLOWED_EFFORTS:
                raise ValueError(f"effort must be one of {sorted(ALLOWED_EFFORTS)}")
            clean_effort = effort

        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or not math.isfinite(timeout_sec):
            raise ValueError("timeout_sec must be a finite number")
        clamped_timeout = int(max(10, min(round(float(timeout_sec)), 300)))
    except ValueError as exc:
        return {"status": "validation_error", "error": str(exc)}

    try:
        exe = resolve_agy_binary(agy_bin)
    except FileNotFoundError as exc:
        return {"status": "binary_not_found", "error": str(exc)}
    except ValueError as exc:
        return {"status": "validation_error", "error": str(exc)}

    formatted_prompt = clean_prompt if clean_prompt.startswith("[from-codex]") else f"[from-codex] {clean_prompt}"
    cmd = [
        exe,
        f"-p={formatted_prompt}",
        "--output-format=json",
        "--disable-slash-commands",
        f"--print-timeout={clamped_timeout}s",
    ]
    if clean_conv:
        cmd.append(f"--conversation={clean_conv}")
    if clean_model:
        cmd.append(f"--model={clean_model}")
    if clean_effort:
        cmd.append(f"--effort={clean_effort}")

    try:
        _validate_windows_cmdline_length(cmd)
    except ValueError as exc:
        return {"status": "validation_error", "error": str(exc)}

    env = build_agy_env()

    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=clamped_timeout + 15,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "status": "timeout",
            "conversation_id": clean_conv,
            "error": f"agy CLI timed out after {clamped_timeout + 15}s",
        }
    except OSError as exc:
        return {"status": "failed", "conversation_id": clean_conv, "error": str(exc)}

    stdout = proc.stdout.strip()
    stderr = proc.stderr.strip()
    if proc.returncode != 0:
        return {
            "status": "failed",
            "conversation_id": clean_conv,
            "exit_code": proc.returncode,
            "stdout": stdout,
            "stderr": stderr,
        }

    parsed = _parse_agy_stdout(stdout)

    if parsed is None:
        return {
            "status": "parse_error",
            "conversation_id": clean_conv,
            "raw_stdout": stdout,
            "stderr": stderr,
        }

    return {
        "status": "ok" if str(parsed.get("status", "")).upper() == "SUCCESS" else str(parsed.get("status", "unknown")),
        "conversation_id": parsed.get("conversation_id") or clean_conv,
        "response": parsed.get("response", ""),
        "duration_seconds": parsed.get("duration_seconds"),
        "num_turns": parsed.get("num_turns"),
        "usage": parsed.get("usage"),
    }

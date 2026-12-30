"""Codex CLI executable resolution, environment setup, and argv construction."""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

from scripts.mcp.codex_bridge.backend import TurnRequest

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


_VALID_REASONING_EFFORTS = frozenset(("low", "medium", "high", "xhigh"))


def build_command(
    request: TurnRequest,
    last_message_file: Path,
    codex_bin: str | None = None,
) -> list[str]:
    """Build the exact argv list (no shell interpolation)."""
    binary = resolve_codex_binary(codex_bin)
    if request.model and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", request.model):
        raise ValueError("Invalid model")
    if request.session_id and not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", request.session_id
    ):
        raise ValueError("Invalid session")
    if request.reasoning_effort is not None and request.reasoning_effort not in _VALID_REASONING_EFFORTS:
        raise ValueError(f"Invalid reasoning_effort: '{request.reasoning_effort}'")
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
        if request.reasoning_effort:
            cmd.extend(["--effort", request.reasoning_effort])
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
    if request.reasoning_effort:
        cmd.extend(["--effort", request.reasoning_effort])
    if request.output_schema_path:
        cmd.extend(["--output-schema", str(request.output_schema_path)])
    for key, value in request.extra_config.items():
        cmd.extend(["-c", f"{key}={value}"])
    cmd.append("-")
    return cmd

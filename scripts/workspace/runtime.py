"""Shared runtime seams for workspace scripts."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Sequence


WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_ROOT = WORKSPACE_ROOT / "scripts"


def workspace_root() -> Path:
    return WORKSPACE_ROOT


def scripts_root() -> Path:
    return SCRIPTS_ROOT


def staging_root(root: Path | None = None) -> Path:
    """Resolve the staging root: AI_TOOL_STAGING_DIR first, manifest fallback."""
    base = (root or WORKSPACE_ROOT).resolve()
    env_value = os.environ.get("AI_TOOL_STAGING_DIR", "").strip()
    if env_value:
        candidate = Path(env_value)
    else:
        manifest = json.loads((base / "workspace_manifest.yaml").read_text(encoding="utf-8-sig"))
        declared = manifest.get("runtime_roots", {}).get("staging")
        if not isinstance(declared, str) or not declared or "${" in declared:
            raise ValueError("Declare runtime_roots.staging or set AI_TOOL_STAGING_DIR")
        candidate = Path(declared)
    if not candidate.is_absolute() or candidate.resolve().is_relative_to(base):
        raise ValueError("Staging root must be an absolute path outside the workspace")
    return candidate


def module_path(module: str) -> Path:
    if not module.startswith("scripts."):
        raise ValueError(f"Module escapes scripts package: {module}")
    candidate = WORKSPACE_ROOT.joinpath(*module.split(".")).with_suffix(".py").resolve()
    if not candidate.is_relative_to(SCRIPTS_ROOT.resolve()):
        raise ValueError(f"Module escapes scripts root: {module}")
    return candidate


def powershell_executable() -> str:
    return shutil.which("powershell.exe") or shutil.which("pwsh") or "powershell.exe"


def run_python_module(module: str, arguments: Sequence[str]) -> int:
    return subprocess.run(
        [sys.executable, "-m", module, *arguments],
        cwd=WORKSPACE_ROOT,
        check=False,
    ).returncode

def run_powershell_script(name: str, arguments: Sequence[str]) -> int:
    return subprocess.run(
        [powershell_executable(), "-ExecutionPolicy", "Bypass", "-File", str((SCRIPTS_ROOT / name).resolve()), *arguments],
        cwd=WORKSPACE_ROOT,
        check=False,
    ).returncode

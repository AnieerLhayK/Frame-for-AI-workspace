"""Load the policy, manifest and registry from the current checkout."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import yaml

from scripts.workspace.manifest_loader import load_manifest as load_workspace_manifest
from scripts.workspace.runtime import WORKSPACE_ROOT

POLICY_PATH = WORKSPACE_ROOT / "shared" / "governance" / "agent_governance.yaml"


REGISTRY_PATH = WORKSPACE_ROOT / "shared" / "governance" / "agent_registry.yaml"


MANIFEST_PATH = WORKSPACE_ROOT / "workspace_manifest.yaml"


def current_git_branch() -> str:
    result = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=WORKSPACE_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else "(detached)"


def load_yaml(path: Path) -> dict[str, Any]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError(f"Expected a mapping in {path}")
    return payload


def load_manifest() -> dict[str, Any]:
    return load_workspace_manifest(MANIFEST_PATH)


def load_registry() -> dict[str, Any]:
    return load_yaml(REGISTRY_PATH)

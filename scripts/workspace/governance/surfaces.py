"""Map physical and private storage paths to policy surfaces."""
from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from scripts.workspace.governance.paths import (
    absolute_path_relative_to,
    is_absolute_path,
    is_within,
    normalize_relative,
    path_matches,
)
from scripts.workspace.runtime import WORKSPACE_ROOT


def managed_platform_publisher(
    policy: dict[str, Any], publisher_id: str
) -> dict[str, Any] | None:
    """Return one declared external platform publisher, if it is valid enough to use."""
    publishers = policy.get("managed_platform_publishers", {})
    if not isinstance(publishers, dict):
        return None
    publisher = publishers.get(publisher_id)
    if not isinstance(publisher, dict):
        return None
    return publisher


PRIVATE_RECORD_MAPPINGS = (
    ("records/tasks", "PROJECT_CONTEXT/tasks/records", "workflow_record"),
    ("records/plans", "PROJECT_CONTEXT/tasks/records", "workflow_record"),
    ("ledgers/tasks", "PROJECT_CONTEXT/tasks/ledger", "workflow_record"),
    ("records/character-system/diagnoses", "packages/character-system/reports/runtime-loop/diagnoses", "runtime_record"),
    ("records/character-system/handoffs", "packages/character-system/reports/runtime-loop/handoffs", "runtime_record"),
    ("records/character-system/patches", "packages/character-system/reports/runtime-loop/patches", "runtime_record"),
    ("records/character-system/validations", "packages/character-system/reports/runtime-loop/validations", "runtime_record"),
    ("ledgers/character-system", "packages/character-system/reports/runtime-loop/ledgers", "runtime_record"),
)


def private_record_mapping(manifest: dict[str, Any], value: str) -> tuple[str, str] | None:
    private = manifest.get("private_storage", {})
    root = manifest.get("runtime_roots", {}).get("workspace_private", "")
    if not isinstance(private, dict) or private.get("active") is not True or not root or not is_absolute_path(value):
        return None
    if ".." in PureWindowsPath(value).parts or ".." in PurePosixPath(value).parts:
        return None
    native_value = Path(value)
    native_root = Path(str(root))
    if native_value.is_absolute() and native_root.is_absolute():
        value = str(native_value.resolve())
        root = str(native_root.resolve())
    for source in (str(WORKSPACE_ROOT), str(manifest.get("workspace", {}).get("source_of_truth", ""))):
        if source and absolute_path_relative_to(str(root), source) is not None:
            return None
    for suffix, original, surface in PRIVATE_RECORD_MAPPINGS:
        relative = absolute_path_relative_to(value, str(root).rstrip("\\/") + "/" + suffix)
        if relative is not None:
            return original + ("/" + relative if relative else ""), surface
    return None


def classify_path(
    policy: dict[str, Any],
    manifest: dict[str, Any],
    raw_path: str,
) -> dict[str, Any]:
    value = raw_path.strip().strip("\"'")
    # Only direct Markdown files in the manifest-owned private todo directory
    # receive the lightweight maintenance surface. Resolve links before
    # comparing so a junction or symlink cannot escape the private root.
    private_root = manifest.get("runtime_roots", {}).get("workspace_private", "")
    if (private_root and is_absolute_path(str(private_root))
            and is_absolute_path(value) and ".." not in PureWindowsPath(value).parts):
        candidate = Path(value)
        todo_root = Path(str(private_root)).resolve() / "todo"
        protected_roots = [str(WORKSPACE_ROOT),
                           str(manifest.get("workspace", {}).get("source_of_truth", "")),
                           *map(str, manifest.get("platform_roots", {}).values())]
        protected_roots.extend(str(item.get("staging_path", "")) for item in
                               policy.get("managed_platform_publishers", {}).values()
                               if isinstance(item, dict))
        protected_roots += [str(Path(root).resolve()) for root in protected_roots
                            if root and Path(root).is_absolute()]
        core = next((item for item in policy.get("surface_classes", [])
                     if item.get("id") == "governance_structure"), None)
        if not core:
            raise ValueError("Missing surface classification: governance_structure")
        logical_path = "PROJECT_CONTEXT/todo/" + candidate.name
        core_instruction = any(path_matches(logical_path, str(pattern))
                               for pattern in core.get("path_patterns", []))
        if (candidate.suffix.casefold() == ".md"
                and candidate.name.casefold() != "skill.md" and not core_instruction
                and not candidate.is_symlink()
                and todo_root.is_dir()
                and todo_root.resolve() == todo_root
                and candidate.resolve().parent == todo_root.resolve()
                and not candidate.is_dir()
                and all(not root or absolute_path_relative_to(str(todo_root), root) is None
                        for root in protected_roots)):
            surface = next((item for item in policy.get("surface_classes", [])
                            if item.get("id") == "private_todo"), None)
            if not surface or not surface.get("required_capability"):
                raise ValueError("Missing surface classification: private_todo")
            return {"surface": "private_todo", "required_capability": str(surface["required_capability"]),
                    "path": str(candidate.resolve()), "workspace_relative": "",
                    "platform": "", "publisher": "", "requires_external_write": False}
    for publisher_id, publisher in policy.get("managed_platform_publishers", {}).items():
        if not isinstance(publisher, dict):
            continue
        staging_path = str(publisher.get("staging_path", ""))
        if staging_path and absolute_path_relative_to(value, staging_path) is not None:
            return {
                "surface": "platform_projection",
                "required_capability": "platform_write",
                "path": value,
                "workspace_relative": "",
                "platform": "managed_public_publisher",
                "publisher": str(publisher_id),
                "requires_external_write": True,
            }
    for platform, root_value in manifest.get("platform_roots", {}).items():
        if absolute_path_relative_to(value, str(root_value)) is not None:
            return {
                "surface": "platform_projection",
                "required_capability": "platform_write",
                "path": value,
                "workspace_relative": "",
                "platform": str(platform),
                "publisher": "",
                "requires_external_write": False,
            }

    private_mapping = private_record_mapping(manifest, value)
    if private_mapping:
        _, surface_id = private_mapping
        surface = next((item for item in policy.get("surface_classes", []) if item.get("id") == surface_id), None)
        if not surface:
            raise ValueError(f"Missing surface classification: {surface_id}")
        return {"surface": surface_id, "required_capability": str(surface["required_capability"]),
                "path": value, "workspace_relative": "", "platform": "", "publisher": "",
                "requires_external_write": False}

    relative: str | None = None
    if is_absolute_path(value):
        workspace_roots = (
            str(manifest.get("workspace", {}).get("source_of_truth", "")),
            str(WORKSPACE_ROOT),
        )
        for root in workspace_roots:
            if not root:
                continue
            relative = absolute_path_relative_to(value, root)
            if relative is not None:
                break
        if relative is None:
            return {
                "surface": "external_environment",
                "required_capability": "environment_write",
                "path": value,
                "workspace_relative": "",
                "platform": "",
                "publisher": "",
                "requires_external_write": False,
            }
    else:
        absolute = (WORKSPACE_ROOT / Path(value)).resolve()
        if not is_within(absolute, WORKSPACE_ROOT):
            return {
                "surface": "external_environment",
                "required_capability": "environment_write",
                "path": str(absolute),
                "workspace_relative": "",
                "platform": "",
                "publisher": "",
                "requires_external_write": False,
            }
        relative = absolute.relative_to(WORKSPACE_ROOT).as_posix()

    relative = normalize_relative(relative or "")
    absolute = (WORKSPACE_ROOT / Path(relative)).resolve()
    if not is_within(absolute, WORKSPACE_ROOT):
        return {
            "surface": "external_environment",
            "required_capability": "environment_write",
            "path": str(absolute),
            "workspace_relative": "",
            "platform": "",
            "publisher": "",
            "requires_external_write": False,
        }

    for surface in policy.get("surface_classes", []):
        for pattern in surface.get("path_patterns", []):
            if path_matches(relative, str(pattern)):
                return {
                    "surface": str(surface.get("id", "")),
                    "required_capability": str(
                        surface.get("required_capability", "")
                    ),
                    "path": str(absolute),
                    "workspace_relative": relative,
                    "platform": "",
                    "publisher": "",
                    "requires_external_write": False,
                }
    raise ValueError(f"No surface classification for {relative}")

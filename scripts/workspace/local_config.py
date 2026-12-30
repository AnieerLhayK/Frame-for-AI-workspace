"""Machine-local workspace path override loading and strict validation.

Separates machine-specific root paths (``workspace.local.yaml``, gitignored)
from the tracked workspace manifest while strictly rejecting unknown keys,
policy overrides, and unresolved required path placeholders.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import yaml

LOCAL_CONFIG_FILENAME = "workspace.local.yaml"
LOCAL_CONFIG_TEMPLATE_FILENAME = "workspace.local.yaml.template"

ALLOWED_LOCAL_TOP_KEYS: frozenset[str] = frozenset({
    "source_of_truth",
    "platform_roots",
    "session_stores",
    "output_roots",
    "runtime_roots",
    "external_roots",
})

ALLOWED_SESSION_STORE_KEYS: frozenset[str] = frozenset({
    "data_root",
    "projects_path",
})

_PLACEHOLDER_RE = re.compile(r"\$\{[^}]+\}")


class LocalConfigError(ValueError):
    """Raised when workspace.local.yaml is invalid or required paths are unresolved."""


def has_unresolved_placeholder(value: str) -> bool:
    """Return True if ``value`` contains an unexpanded ``${...}`` token."""
    return bool(_PLACEHOLDER_RE.search(value))


def _validate_path_string(value: Any, *, field: str, allow_placeholders: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LocalConfigError(f"local config field {field!r} must be a non-empty string")
    if not allow_placeholders and has_unresolved_placeholder(value):
        raise LocalConfigError(
            f"local config field {field!r} contains an unresolved placeholder: {value!r}"
        )
    return value


def _validate_string_map(
    value: Any,
    *,
    section: str,
    allow_placeholders: bool = False,
) -> dict[str, str]:
    if not isinstance(value, dict):
        raise LocalConfigError(f"local config section {section!r} must be an object")
    validated: dict[str, str] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key.strip():
            raise LocalConfigError(f"local config section {section!r} contains an invalid key: {key!r}")
        validated[key] = _validate_path_string(
            raw,
            field=f"{section}.{key}",
            allow_placeholders=allow_placeholders,
        )
    return validated


def _validate_session_stores(
    value: Any,
    *,
    allow_placeholders: bool = False,
) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict):
        raise LocalConfigError("local config section 'session_stores' must be an object")
    validated: dict[str, dict[str, str]] = {}
    for tool, entry in value.items():
        if not isinstance(tool, str) or not tool.strip():
            raise LocalConfigError(f"local config 'session_stores' has invalid tool key: {tool!r}")
        if not isinstance(entry, dict):
            raise LocalConfigError(f"local config 'session_stores.{tool}' must be an object")
        unknown_nested = sorted(set(entry) - ALLOWED_SESSION_STORE_KEYS)
        if unknown_nested:
            raise LocalConfigError(
                f"local config 'session_stores.{tool}' contains disallowed keys: "
                f"{', '.join(unknown_nested)}. Allowed: {', '.join(sorted(ALLOWED_SESSION_STORE_KEYS))}"
            )
        tool_map: dict[str, str] = {}
        for nested_key, nested_val in entry.items():
            tool_map[nested_key] = _validate_path_string(
                nested_val,
                field=f"session_stores.{tool}.{nested_key}",
                allow_placeholders=allow_placeholders,
            )
        validated[tool] = tool_map
    return validated


def validate_local_config(
    payload: Any,
    *,
    allow_placeholders: bool = False,
) -> dict[str, Any]:
    """Validate a parsed ``workspace.local.yaml`` payload against the strict allowlist."""
    if not isinstance(payload, dict):
        raise LocalConfigError("workspace.local.yaml must contain a mapping object")

    unknown_keys = sorted(set(payload) - ALLOWED_LOCAL_TOP_KEYS)
    if unknown_keys:
        raise LocalConfigError(
            f"workspace.local.yaml contains disallowed or unknown keys: {', '.join(unknown_keys)}. "
            f"Allowed keys: {', '.join(sorted(ALLOWED_LOCAL_TOP_KEYS))}"
        )

    validated: dict[str, Any] = {}
    if "source_of_truth" in payload:
        validated["source_of_truth"] = _validate_path_string(
            payload["source_of_truth"],
            field="source_of_truth",
            allow_placeholders=allow_placeholders,
        )
    for map_section in ("platform_roots", "output_roots", "runtime_roots", "external_roots"):
        if map_section in payload:
            validated[map_section] = _validate_string_map(
                payload[map_section],
                section=map_section,
                allow_placeholders=allow_placeholders,
            )
    if "session_stores" in payload:
        validated["session_stores"] = _validate_session_stores(
            payload["session_stores"],
            allow_placeholders=allow_placeholders,
        )
    return validated


def load_local_config(
    path: Path,
    *,
    allow_placeholders: bool = False,
) -> dict[str, Any]:
    """Load and validate ``workspace.local.yaml`` (JSON-compatible YAML)."""
    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise LocalConfigError(f"cannot read local config {path}: {exc}") from exc
    try:
        parsed = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise LocalConfigError(f"cannot parse local config {path}: {exc}") from exc
    return validate_local_config(parsed, allow_placeholders=allow_placeholders)


def apply_local_config(
    manifest: dict[str, Any],
    local_config: dict[str, Any],
) -> dict[str, Any]:
    """Return a new manifest dict with validated machine-local overrides applied."""
    validated = validate_local_config(local_config, allow_placeholders=False)
    merged = copy.deepcopy(manifest)

    if "source_of_truth" in validated:
        workspace = merged.setdefault("workspace", {})
        if not isinstance(workspace, dict):
            raise LocalConfigError("manifest.workspace must be an object")
        workspace["source_of_truth"] = validated["source_of_truth"]

    for map_section in ("platform_roots", "output_roots", "runtime_roots", "external_roots"):
        if map_section in validated:
            existing = merged.get(map_section)
            if existing is None:
                merged[map_section] = dict(validated[map_section])
            elif isinstance(existing, dict):
                merged[map_section] = {**existing, **validated[map_section]}
            else:
                raise LocalConfigError(f"manifest.{map_section} must be an object")

    if "session_stores" in validated:
        existing_stores = merged.get("session_stores")
        if existing_stores is None:
            existing_stores = {}
        elif not isinstance(existing_stores, dict):
            raise LocalConfigError("manifest.session_stores must be an object")
        updated_stores = copy.deepcopy(existing_stores)
        for tool, overrides in validated["session_stores"].items():
            existing_tool = updated_stores.get(tool)
            if existing_tool is None:
                updated_stores[tool] = dict(overrides)
            elif isinstance(existing_tool, dict):
                updated_stores[tool] = {**existing_tool, **overrides}
            else:
                raise LocalConfigError(f"manifest.session_stores.{tool} must be an object")
        merged["session_stores"] = updated_stores

    return merged


def validate_resolved_machine_paths(
    manifest: dict[str, Any],
    *,
    required_platforms: tuple[str, ...] | None = None,
) -> None:
    """Verify all required machine-path fields are present and have no unresolved placeholders."""
    missing_or_unresolved: list[str] = []

    workspace = manifest.get("workspace")
    sot = workspace.get("source_of_truth") if isinstance(workspace, dict) else None
    if not isinstance(sot, str) or not sot.strip() or has_unresolved_placeholder(sot):
        missing_or_unresolved.append("workspace.source_of_truth")

    platform_roots = manifest.get("platform_roots")
    if not isinstance(platform_roots, dict) or not platform_roots:
        missing_or_unresolved.append("platform_roots")
    else:
        targets = required_platforms if required_platforms is not None else tuple(platform_roots.keys())
        for platform in targets:
            val = platform_roots.get(platform)
            if not isinstance(val, str) or not val.strip() or has_unresolved_placeholder(val):
                missing_or_unresolved.append(f"platform_roots.{platform}")

    output_roots = manifest.get("output_roots")
    out_ws = output_roots.get("workspace") if isinstance(output_roots, dict) else None
    if not isinstance(out_ws, str) or not out_ws.strip() or has_unresolved_placeholder(out_ws):
        missing_or_unresolved.append("output_roots.workspace")

    session_stores = manifest.get("session_stores")
    if isinstance(session_stores, dict):
        for tool, entry in session_stores.items():
            if not isinstance(entry, dict):
                missing_or_unresolved.append(f"session_stores.{tool}")
                continue
            data_root = entry.get("data_root")
            if not isinstance(data_root, str) or not data_root.strip() or has_unresolved_placeholder(data_root):
                missing_or_unresolved.append(f"session_stores.{tool}.data_root")

    for optional_section in ("runtime_roots", "external_roots"):
        section_val = manifest.get(optional_section)
        if isinstance(section_val, dict):
            for key, val in section_val.items():
                if not isinstance(val, str) or not val.strip() or has_unresolved_placeholder(val):
                    missing_or_unresolved.append(f"{optional_section}.{key}")

    if missing_or_unresolved:
        raise LocalConfigError(
            "Unresolved or missing required machine paths: "
            + ", ".join(missing_or_unresolved)
            + ". Provide concrete paths in workspace.local.yaml (see workspace.local.yaml.template)."
        )


def resolve_machine_manifest(
    manifest: dict[str, Any],
    *,
    workspace_root: Path | None = None,
    local_config_path: Path | None = None,
    require_resolved: bool = True,
) -> dict[str, Any]:
    """Merge optional ``workspace.local.yaml`` into ``manifest`` and optionally verify resolution."""
    resolved_local_path = local_config_path
    if resolved_local_path is None and workspace_root is not None:
        candidate = workspace_root / LOCAL_CONFIG_FILENAME
        if candidate.is_file():
            resolved_local_path = candidate

    if resolved_local_path is not None:
        local_override = load_local_config(resolved_local_path, allow_placeholders=False)
        result = apply_local_config(manifest, local_override)
    else:
        result = copy.deepcopy(manifest)

    if require_resolved:
        validate_resolved_machine_paths(result)
    return result

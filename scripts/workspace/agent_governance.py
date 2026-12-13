from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from uuid import uuid4

import yaml

from scripts.workspace.runtime import WORKSPACE_ROOT
from scripts.workspace.manifest_loader import load_manifest as load_workspace_manifest
from scripts.workspace.task_record_store import active_registration, read_record
from scripts.workspace import task_record_store
from scripts.workspace.governance.hermes_approval import (
    HERMES_GUARD_EVENTS,
    approve_hermes_guard as _approve_hermes_guard,
    inspect_hermes_guard_approval as _inspect_hermes_guard_approval,
)
POLICY_PATH = WORKSPACE_ROOT / "shared" / "governance" / "agent_governance.yaml"
REGISTRY_PATH = WORKSPACE_ROOT / "shared" / "governance" / "agent_registry.yaml"
MANIFEST_PATH = WORKSPACE_ROOT / "workspace_manifest.yaml"
REQUEST_ROOT = WORKSPACE_ROOT / "reports" / "agent-requests"
HERMES_HOME = Path(os.environ.get("HERMES_HOME", r"${DATA_ROOT}/hermes"))
HERMES_CONFIG_PATH = HERMES_HOME / "config.yaml"
HERMES_ALLOWLIST_PATH = HERMES_HOME / "shell-hooks-allowlist.json"
HERMES_GUARD_SCRIPT = WORKSPACE_ROOT / "scripts" / "workspace" / "hermes_workspace_guard.py"


def external_agent_id(agent: str) -> str:
    """Resolve a registered external actor through the sole authority module."""
    resolved = effective_registration(load_yaml(POLICY_PATH), load_registry(), load_manifest(), agent)
    if not resolved['registered'] or resolved['registration_status'] != 'active' or resolved['degraded']:
        raise ValueError('external task callers must be active registered agents')
    return str(resolved['agent'])


def active_external_registration(task_id: str, *, agent: str, client_root: str) -> dict[str, Any]:
    return task_record_store.active_external_registration(
        task_id, agent=external_agent_id(agent), client_root=client_root
    )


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


def normalize_relative(value: str) -> str:
    return value.replace("\\", "/").strip("/")


def is_absolute_path(value: str) -> bool:
    return PureWindowsPath(value).is_absolute() or PurePosixPath(value).is_absolute()


def absolute_path_is_within(value: str, root: str) -> bool:
    return absolute_path_relative_to(value, root) is not None


def absolute_paths_equal(left: str, right: str) -> bool:
    """Compare Windows or POSIX absolute paths without relying on this host."""
    return (
        absolute_path_relative_to(left, right) == ""
        and absolute_path_relative_to(right, left) == ""
    )


def absolute_path_relative_to(value: str, root: str) -> str | None:
    value_windows = PureWindowsPath(value)
    root_windows = PureWindowsPath(root)
    if value_windows.is_absolute() and root_windows.is_absolute():
        value_parts = tuple(part.casefold() for part in value_windows.parts)
        root_parts = tuple(part.casefold() for part in root_windows.parts)
        if value_parts[: len(root_parts)] == root_parts:
            return "/".join(value_windows.parts[len(root_windows.parts) :])
        return None

    value_posix = PurePosixPath(value)
    root_posix = PurePosixPath(root)
    if value_posix.is_absolute() and root_posix.is_absolute():
        if value_posix.parts[: len(root_posix.parts)] == root_posix.parts:
            return "/".join(value_posix.parts[len(root_posix.parts) :])
        return None
    return None


def is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def path_matches(value: str, pattern: str) -> bool:
    normalized = normalize_relative(value)
    expected = normalize_relative(pattern)
    if expected == "**":
        return True
    if expected.endswith("/**"):
        prefix = expected[:-3].rstrip("/").casefold()
        return normalized.casefold() == prefix or normalized.casefold().startswith(prefix + "/")
    return fnmatch.fnmatchcase(normalized.casefold(), expected.casefold())


def role_capabilities(policy: dict[str, Any], role: str) -> set[str]:
    entry = policy.get("roles", {}).get(role, {})
    return {str(value) for value in entry.get("capabilities", [])}


def all_capabilities(policy: dict[str, Any]) -> set[str]:
    values: set[str] = set()
    for role in policy.get("roles", {}).values():
        values.update(str(value) for value in role.get("capabilities", []))
    values.update(
        str(value)
        for value in policy.get("lease_policy", {}).get("allowed_capabilities", [])
    )
    return values


def registration_alias_map(registry: dict[str, Any]) -> tuple[dict[str, str], list[dict[str, str]]]:
    aliases: dict[str, str] = {}
    diagnostics: list[dict[str, str]] = []
    for agent_id, entry in registry.get("agents", {}).items():
        names = [str(agent_id), *[str(value) for value in entry.get("aliases", [])]]
        for name in names:
            key = name.strip().casefold()
            if not key:
                diagnostics.append(
                    diagnostic("ERROR", "empty_alias", f"{agent_id}: empty id or alias")
                )
            elif key in aliases and aliases[key] != str(agent_id):
                diagnostics.append(
                    diagnostic(
                        "ERROR",
                        "alias_conflict",
                        f"{name!r} resolves to both {aliases[key]} and {agent_id}",
                    )
                )
            else:
                aliases[key] = str(agent_id)
    return aliases, diagnostics


def find_registration(
    registry: dict[str, Any], name: str
) -> tuple[str | None, dict[str, Any] | None]:
    aliases, _ = registration_alias_map(registry)
    agent_id = aliases.get(name.strip().casefold())
    if not agent_id:
        return None, None
    entry = registry.get("agents", {}).get(agent_id)
    return agent_id, entry if isinstance(entry, dict) else None


def diagnostic(severity: str, code: str, message: str) -> dict[str, str]:
    return {"severity": severity, "code": code, "message": message}


def parse_datetime(
    value: Any,
    field: str,
    diagnostics: list[dict[str, str]],
    *,
    required: bool,
) -> datetime | None:
    if value in (None, ""):
        if required:
            diagnostics.append(
                diagnostic("ERROR", "missing_datetime", f"{field} is required")
            )
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        diagnostics.append(
            diagnostic(
                "ERROR",
                "invalid_datetime",
                f"{field} must be an ISO-8601 datetime with timezone",
            )
        )
        return None
    if parsed.tzinfo is None:
        diagnostics.append(
            diagnostic(
                "ERROR",
                "naive_datetime",
                f"{field} must include a timezone",
            )
        )
        return None
    return parsed


def resolve_manifest_ref(manifest: dict[str, Any], reference: str) -> Any:
    current: Any = manifest
    for part in reference.split("."):
        if not isinstance(current, dict) or part not in current:
            raise KeyError(reference)
        current = current[part]
    return current


def declared_capabilities(
    policy: dict[str, Any], entry: dict[str, Any]
) -> set[str]:
    capability_contract = entry.get("capabilities", {})
    if not isinstance(capability_contract, dict):
        return set()
    values = (
        role_capabilities(policy, str(entry.get("role", "consumer")))
        if capability_contract.get("inherit_role") is True
        else set()
    )
    values.update(str(value) for value in capability_contract.get("allow", []))
    return values


def validate_registration(
    policy: dict[str, Any],
    registry: dict[str, Any],
    manifest: dict[str, Any],
    agent_id: str,
    entry: dict[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    diagnostics: list[dict[str, str]] = []
    clock = now or datetime.now().astimezone()
    required_fields = (
        "id",
        "display_name",
        "aliases",
        "identity_kind",
        "host",
        "status",
        "registration_type",
        "role",
        "trust_source",
        "capabilities",
        "path_scopes",
        "platforms",
        "skill_access",
        "storage",
        "session_store",
        "lifecycle",
    )
    for field in required_fields:
        if field not in entry:
            diagnostics.append(
                diagnostic("ERROR", "missing_field", f"{agent_id}: missing {field}")
            )
    if entry.get("id") != agent_id:
        diagnostics.append(
            diagnostic(
                "ERROR",
                "id_mismatch",
                f"{agent_id}: registration id must match its registry key",
            )
        )

    _, alias_diagnostics = registration_alias_map(registry)
    diagnostics.extend(alias_diagnostics)

    statuses = set(str(value) for value in registry.get("allowed_statuses", []))
    registration_types = set(
        str(value) for value in registry.get("allowed_registration_types", [])
    )
    trust_sources = set(
        str(value) for value in registry.get("allowed_trust_sources", [])
    )
    status = str(entry.get("status", ""))
    registration_type = str(entry.get("registration_type", ""))
    trust_source = str(entry.get("trust_source", ""))
    role = str(entry.get("role", ""))
    identity_kind = str(entry.get("identity_kind", ""))

    if status not in statuses:
        diagnostics.append(
            diagnostic("ERROR", "invalid_status", f"{agent_id}: unsupported status {status!r}")
        )
    if registration_type not in registration_types:
        diagnostics.append(
            diagnostic(
                "ERROR",
                "invalid_registration_type",
                f"{agent_id}: unsupported registration_type {registration_type!r}",
            )
        )
    if trust_source not in trust_sources:
        diagnostics.append(
            diagnostic(
                "ERROR",
                "invalid_trust_source",
                f"{agent_id}: unsupported trust_source {trust_source!r}",
            )
        )
    if role not in policy.get("roles", {}):
        diagnostics.append(
            diagnostic("ERROR", "invalid_role", f"{agent_id}: unknown role {role!r}")
        )
    if identity_kind not in {
        "agent",
        "agent_host",
        "tool_client",
        "unknown_candidate",
    }:
        diagnostics.append(
            diagnostic(
                "ERROR",
                "invalid_identity_kind",
                f"{agent_id}: unsupported identity_kind {identity_kind!r}",
            )
        )
    host = entry.get("host", {})
    if not isinstance(host, dict) or not host.get("id") or not host.get("kind"):
        diagnostics.append(
            diagnostic(
                "ERROR",
                "invalid_host",
                f"{agent_id}: host requires id and kind",
            )
        )

    capability_contract = entry.get("capabilities", {})
    if not isinstance(capability_contract, dict):
        diagnostics.append(
            diagnostic("ERROR", "invalid_capabilities", f"{agent_id}: capabilities must be an object")
        )
        capability_contract = {}
    allow = capability_contract.get("allow", [])
    if not isinstance(allow, list):
        diagnostics.append(
            diagnostic("ERROR", "invalid_capabilities", f"{agent_id}: capabilities.allow must be a list")
        )
        allow = []
    invalid_capabilities = sorted(
        set(str(value) for value in allow) - all_capabilities(policy)
    )
    if invalid_capabilities:
        diagnostics.append(
            diagnostic(
                "ERROR",
                "unknown_capability",
                f"{agent_id}: unsupported capabilities: {', '.join(invalid_capabilities)}",
            )
        )

    scopes = entry.get("path_scopes", [])
    if not isinstance(scopes, list) or not scopes:
        diagnostics.append(
            diagnostic("ERROR", "missing_scopes", f"{agent_id}: path_scopes must be non-empty")
        )
        scopes = []
    for scope in scopes:
        normalized = normalize_relative(str(scope))
        if is_absolute_path(str(scope)) or ".." in Path(normalized).parts:
            diagnostics.append(
                diagnostic(
                    "ERROR",
                    "unsafe_scope",
                    f"{agent_id}: scope must stay workspace-relative: {scope}",
                )
            )
        if normalized == "**" and not (
            status == "active" and role in {"structural_maintainer", "development_maintainer"}
        ):
            diagnostics.append(
                diagnostic(
                    "ERROR",
                    "overbroad_scope",
                    f"{agent_id}: only active maintainers may use **",
                )
            )

    declared = declared_capabilities(policy, entry)
    high_risk = set(
        str(value)
        for value in policy.get("registration_policy", {}).get(
            "high_risk_capabilities", []
        )
    )
    if role == "consumer" and declared & high_risk:
        diagnostics.append(
            diagnostic(
                "ERROR",
                "consumer_escalation",
                f"{agent_id}: consumer declares high-risk capabilities: "
                + ", ".join(sorted(declared & high_risk)),
            )
        )
    if status == "testing":
        if capability_contract.get("inherit_role") is True:
            diagnostics.append(
                diagnostic(
                    "ERROR",
                    "testing_inherits_role",
                    f"{agent_id}: testing registrations must enumerate an explicit subset",
                )
            )
        if "structural_write" in declared or "platform_write" in declared:
            diagnostics.append(
                diagnostic(
                    "ERROR",
                    "testing_high_risk",
                    f"{agent_id}: testing may not grant structural_write or platform_write",
                )
            )

    lifecycle = entry.get("lifecycle", {})
    if not isinstance(lifecycle, dict):
        diagnostics.append(
            diagnostic("ERROR", "invalid_lifecycle", f"{agent_id}: lifecycle must be an object")
        )
        lifecycle = {}
    owner = lifecycle.get("owner")
    reviewed_at = parse_datetime(
        lifecycle.get("reviewed_at"),
        f"{agent_id}.lifecycle.reviewed_at",
        diagnostics,
        required=status == "active",
    )
    expiry_required = status == "testing" or registration_type in {
        "experimental",
        "temporary",
    }
    expires_at = parse_datetime(
        lifecycle.get("expires_at"),
        f"{agent_id}.lifecycle.expires_at",
        diagnostics,
        required=expiry_required,
    )
    if status == "active" and not owner:
        diagnostics.append(
            diagnostic("ERROR", "missing_owner", f"{agent_id}: active registration needs owner")
        )
    if expires_at and expires_at <= clock:
        diagnostics.append(
            diagnostic("ERROR", "expired_registration", f"{agent_id}: registration has expired")
        )
    if reviewed_at and expires_at:
        duration_hours = (expires_at - reviewed_at).total_seconds() / 3600
        maximum = (
            float(
                policy.get("registration_policy", {}).get(
                    "testing_max_duration_hours", 168
                )
            )
            if status == "testing"
            else float(
                policy.get("registration_policy", {}).get(
                    "experimental_max_duration_hours", 720
                )
            )
        )
        if duration_hours > maximum:
            diagnostics.append(
                diagnostic(
                    "ERROR",
                    "registration_duration",
                    f"{agent_id}: registration duration exceeds {maximum:g} hours",
                )
            )

    for platform in entry.get("platforms", []):
        if not isinstance(platform, dict):
            diagnostics.append(
                diagnostic("ERROR", "invalid_platform", f"{agent_id}: platform entry must be an object")
            )
            continue
        reference = str(platform.get("manifest_ref", ""))
        try:
            resolve_manifest_ref(manifest, reference)
        except KeyError:
            diagnostics.append(
                diagnostic(
                    "ERROR",
                    "unsupported_platform",
                    f"{agent_id}: manifest does not support {reference!r}",
                )
            )

    for field in ("storage", "session_store"):
        contract = entry.get(field, {})
        if not isinstance(contract, dict):
            diagnostics.append(
                diagnostic("ERROR", f"invalid_{field}", f"{agent_id}: {field} must be an object")
            )
            continue
        if contract.get("boundary") != "external":
            diagnostics.append(
                diagnostic(
                    "ERROR",
                    "source_pollution_boundary",
                    f"{agent_id}: {field} must declare an external boundary",
                )
            )
        for key in ("data_root", "cache_root"):
            value = contract.get(key)
            if value and value != "unconfirmed":
                if not is_absolute_path(str(value)):
                    diagnostics.append(
                        diagnostic(
                            "ERROR",
                            "relative_external_storage",
                            f"{agent_id}: {field}.{key} must be absolute or unconfirmed",
                        )
                    )
                elif absolute_path_is_within(str(value), str(WORKSPACE_ROOT)):
                    diagnostics.append(
                        diagnostic(
                            "ERROR",
                            "source_pollution_boundary",
                            f"{agent_id}: {field}.{key} points inside workspace source",
                        )
                    )
        reference = contract.get("manifest_ref")
        if reference:
            try:
                resolve_manifest_ref(manifest, str(reference))
            except KeyError:
                diagnostics.append(
                    diagnostic(
                        "ERROR",
                        "invalid_manifest_ref",
                        f"{agent_id}: unresolved manifest reference {reference!r}",
                    )
                )

    lease_refs = entry.get("active_lease_refs", [])
    if status in {"suspended", "retired"} and lease_refs:
        diagnostics.append(
            diagnostic(
                "ERROR",
                "inactive_active_lease",
                f"{agent_id}: {status} registration still lists active leases",
            )
        )
    if status == "proposed":
        diagnostics.append(
            diagnostic(
                "WARNING",
                "proposed_consumer",
                f"{agent_id}: proposed registration is restricted to Consumer",
            )
        )
    if entry.get("identity_kind") in {"agent_host", "tool_client", "unknown_candidate"}:
        diagnostics.append(
            diagnostic(
                "INFO",
                "identity_not_agent",
                f"{agent_id}: identity is classified as {entry.get('identity_kind')}",
            )
        )

    errors = [item for item in diagnostics if item["severity"] == "ERROR"]
    warnings = [item for item in diagnostics if item["severity"] == "WARNING"]
    status_value = "ERROR" if errors else "WARNING" if warnings else "PASS"
    return {
        "status": status_value,
        "agent": agent_id,
        "registration_status": status,
        "declared_role": role,
        "diagnostics": diagnostics,
    }


def effective_registration(
    policy: dict[str, Any],
    registry: dict[str, Any],
    manifest: dict[str, Any],
    name: str,
) -> dict[str, Any]:
    agent_id, entry = find_registration(registry, name)
    fallback = policy.get("unregistered_agent", {})
    if not agent_id or not entry:
        role = str(fallback.get("role", "consumer"))
        return {
            "agent": name.strip() or "unregistered",
            "registered": False,
            "registration_status": "unregistered",
            "role": role,
            "capabilities": role_capabilities(policy, role),
            "path_scopes": list(fallback.get("path_scopes", [])),
            "validation": {"status": "WARNING", "diagnostics": []},
            "degraded": True,
        }

    validation = validate_registration(policy, registry, manifest, agent_id, entry)
    lifecycle_status = str(entry.get("status", "proposed"))
    eligible = lifecycle_status in {"active", "testing"} and validation["status"] != "ERROR"
    role = str(entry.get("role", "consumer")) if eligible else str(
        fallback.get("role", "consumer")
    )
    capabilities = (
        declared_capabilities(policy, entry)
        if eligible
        else role_capabilities(policy, role)
    )
    scopes = (
        list(entry.get("path_scopes", []))
        if eligible
        else list(fallback.get("path_scopes", []))
    )
    return {
        "agent": agent_id,
        "registered": True,
        "registration_status": lifecycle_status,
        "role": role,
        "capabilities": capabilities,
        "path_scopes": scopes,
        "validation": validation,
        "degraded": not eligible,
    }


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


def require_task_actor(record_id: str, agent_name: str, operation: str) -> dict[str, Any]:
    """Check attribution as well as liveness; a TASK is not a bearer grant."""
    registration = active_registration(record_id, operation)
    _, record = read_record(record_id)
    actor = find_registration(load_registry(), agent_name)
    owner = record.get("owner", {})
    if not actor[0] or owner.get("agent") != actor[0]:
        raise ValueError("task owner does not match the acting agent")
    return registration


def check_task_write(policy: dict, manifest: dict, *, agent_name: str,
                     record_id: str, raw_path: str, **kwargs: Any) -> dict:
    """The runtime write seam: actor, task scope, then shared path authority."""
    from scripts.workspace.plan_change_surface import resolve_task
    from scripts.workspace.verify_change_scope import scope_matches

    target = classify_path(policy, manifest, raw_path)
    operation = "external_write" if target["surface"] == "external_environment" or target.get("requires_external_write") else "workspace_write"
    registration = require_task_actor(record_id, agent_name, operation)
    _, record = read_record(record_id)
    lease = kwargs.get('lease')
    if lease and ('task_id' in lease or 'session_id' in lease):
        if (lease.get('task_id') != record_id or
                lease.get('session_id') != (record.get('owner') or {}).get('session_id')):
            raise ValueError('lease task or session does not match the active task')
    task = resolve_task(registration["task_type"], record["owner"].get("bindings", []))
    path = target["workspace_relative"] or target["path"]
    scopes = [*task["context"]["write_scope"], registration["path"]]
    if private_record_mapping(manifest, registration["path"]):
        from scripts.workspace.task_records import private_review_receipt_path
        scopes.append(private_review_receipt_path(record_id).relative_to(WORKSPACE_ROOT).as_posix())
    if (target["surface"] == "external_environment"
            and registration["task_type"] == "cleanup_migration"
            and kwargs.get("acting_skill") == "disk-scan-reporter"):
        lease = kwargs.get("lease") or {}
        bindings = record.get("owner", {}).get("bindings", [])
        digest = next((item.partition("=")[2] for item in bindings
                       if item.startswith("cleanup-plan=")), None)
        if (digest and lease.get("cleanup_plan") == digest
                and lease.get("task_id") == record_id
                and lease.get("session_id") == record.get("owner", {}).get("session_id")
                and lease.get("capabilities") == ["environment_write"]
                and validate_lease(policy, lease)["active"]
                and (datetime.fromisoformat(lease["expires_at"]) -
                     datetime.fromisoformat(lease["starts_at"])).total_seconds() <= 3600
                and any(item.get("id") == "disk-scan-reporter" and
                        "environment_cleanup_apply" in item.get("authority", {}).get("allowed", [])
                        for item in manifest.get("skills", []))):
            for binding in bindings:
                key, _, value = binding.partition("=")
                if (key.startswith("cleanup-target-") and key[15:].isdigit()
                        and is_absolute_path(value) and not any(c in value for c in "*?[]")):
                    if normalize_relative(value).casefold() == normalize_relative(path).casefold():
                        scopes.append(path)
    private_mapping = private_record_mapping(manifest, path)
    if not any(scope_matches(path, scope) or (private_mapping and scope_matches(private_mapping[0], scope)) for scope in scopes):
        raise ValueError("target is outside the task write scope")
    result = check_access(policy, manifest, agent_name=agent_name, operation="write", raw_path=raw_path, **kwargs)
    result["task_registration"] = registration
    return result


def check_delivery_access(policy: dict, manifest: dict, *, agent_name: str,
                          paths: list[str], note: dict, registry: dict | None = None) -> dict:
    """Authorize delivery of a reviewed batch, never editing its controls."""
    resolved = effective_registration(policy, registry or load_registry(), manifest, agent_name)
    denial = {"status": "DENY", "reason": "agent lacks delivery authority"}
    if "delivery" not in resolved["capabilities"]:
        return denial
    core = []
    for path in paths:
        target = classify_path(policy, manifest, path)
        if not any(path_matches(path, scope) for scope in resolved["path_scopes"]):
            return {**denial, "reason": "delivery path is outside agent scope"}
        required = target["required_capability"]
        if required not in resolved["capabilities"]:
            if required not in {"structural_write", "platform_write"}:
                return {**denial, "reason": "batch contains an unauthorized surface"}
            core.append(path)
    if core:
        approval = note.get("governance_approval", {})
        allowed = policy.get("git_branch_governance", {}).get("governance_approvers", [])
        if approval.get("approver") not in allowed or not str(approval.get("evidence", "")).strip():
            return {**denial, "reason": "governance batch requires Codex or explicit user approval"}
        if approval.get("scope") != "integrate_and_publish" or any(
            approval.get(key) != note.get(key) or not approval.get(key)
            for key in ("source_commit", "target_commit")
        ):
            return {**denial, "reason": "governance approval scope or commits do not match review"}
        if approval["approver"] == "codex":
            try:
                _, approving_record = read_record(approval.get("record_id", ""))
                if approving_record.get("owner", {}).get("agent") != "codex":
                    raise ValueError("approval TASK is not owned by Codex")
            except (ValueError, OSError):
                return {**denial, "reason": "governance approval requires a Codex-owned TASK"}
    return {"status": "ALLOW", "reason": "reviewed delivery authorized", "governance_paths": core}


def check_managed_platform_publish(
    policy: dict[str, Any],
    manifest: dict[str, Any],
    *,
    publisher_id: str,
    publisher_script: str,
    agent_name: str,
    record_id: str,
    staging_path: str,
    remote_url: str,
    registry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Authorize an exact managed public-repository publication target."""
    publisher = managed_platform_publisher(policy, publisher_id)
    if publisher is None:
        return {
            "status": "DENY",
            "publisher": publisher_id,
            "reason": "publisher is not registered in agent_governance.yaml",
        }

    expected_staging = str(publisher.get("staging_path", ""))
    expected_script = normalize_relative(str(publisher.get("publisher_script", "")))
    allowed_remotes = {
        str(value) for value in publisher.get("remote_urls", []) if str(value)
    }
    if not expected_script or normalize_relative(publisher_script) != expected_script:
        return {
            "status": "DENY",
            "publisher": publisher_id,
            "reason": "publisher script does not match the registered publisher",
        }
    if not expected_staging or not absolute_paths_equal(staging_path, expected_staging):
        return {
            "status": "DENY",
            "publisher": publisher_id,
            "reason": "push staging path must exactly match the registered publisher",
        }
    if remote_url not in allowed_remotes:
        return {
            "status": "DENY",
            "publisher": publisher_id,
            "reason": "push remote URL is not registered for this publisher",
        }

    try:
        registration = active_registration(record_id, "external_write")
    except ValueError as error:
        return {
            "status": "DENY",
            "publisher": publisher_id,
            "reason": f"task registration denied: {error}",
        }

    authorization = check_access(
        policy,
        manifest,
        registry=registry,
        agent_name=agent_name,
        operation="write",
        raw_path=staging_path,
    )
    authorization["publisher"] = publisher_id
    authorization["task_registration"] = registration
    if authorization["status"] != "ALLOW":
        # Delivery is narrower than platform_write: exact registered publisher,
        # owned TASK, integrated clean revision and the same review/approval.
        from scripts.workspace.merge_safety import publication_access
        try:
            require_task_actor(record_id, agent_name, "external_write")
            delivery = publication_access(policy, manifest, agent_name, record_id)
        except (ValueError, RuntimeError, OSError) as error:
            delivery = {"status": "DENY", "reason": str(error)}
        if delivery["status"] == "ALLOW":
            return {**authorization, **delivery, "publisher": publisher_id}
        authorization["reason"] = (
            "managed publisher authorization denied: " + delivery["reason"]
        )
    return authorization


def issue_lease(*, task_id: str, session_id: str, agent: str, capabilities: list[str],
                paths: list[str], hours: float, approval: str, purpose: str,
                isolation: dict[str, Any], policy: dict[str, Any] | None = None,
                lease_id: str | None = None, now: datetime | None = None,
                extra: dict[str, Any] | None = None,
                include_children: bool = False,
                external_client_root: str | None = None,
                issuer_task_id: str | None = None,
                issuer_session_id: str | None = None) -> tuple[Path, dict[str, Any]]:
    """Issue an attributed lease; approval text is an operator attestation."""
    from scripts.workspace.plan_change_surface import resolve_task
    from scripts.workspace.verify_change_scope import scope_matches

    policy = policy or load_yaml(POLICY_PATH)
    if not all(value.strip() for value in (task_id, session_id, agent, approval, purpose)):
        raise ValueError("task, session, agent, approval and purpose are required")
    issuer_task_id = issuer_task_id or (task_id if agent == 'codex' else '')
    issuer_session_id = issuer_session_id or (session_id if agent == 'codex' else '')
    if not issuer_task_id or not issuer_session_id:
        raise ValueError('a Codex issuer task and session are required')
    if agent == 'codex' and issuer_task_id == task_id and issuer_session_id != session_id:
        raise ValueError('issuer session must match the task session')
    if issuer_task_id != task_id or agent != 'codex':
        require_task_actor(issuer_task_id, 'codex', 'workspace_write')
        _, issuer_record = read_record(issuer_task_id)
        if (issuer_record.get('owner') or {}).get('session_id') != issuer_session_id:
            raise ValueError('issuer session does not match Codex task owner')
    if not paths or any(not is_absolute_path(p) or any(c in p for c in '*?[]')
                        or '..' in PureWindowsPath(p).parts or '..' in PurePosixPath(p).parts
                        for p in paths):
        raise ValueError("paths must be exact absolute paths without traversal or wildcards")
    if len(capabilities) != 1:
        raise ValueError('issue one capability per lease')
    _, record = read_record(task_id)
    origin = record.get('origin') or {}
    external = origin.get('kind') == 'external_workspace'
    owner = record.get('owner') or {}
    if external:
        if not external_client_root:
            raise ValueError('external task requires external client root')
        active_external_registration(task_id, agent=agent, client_root=external_client_root)
    elif owner.get('session_id') != session_id:
        raise ValueError('session does not match task owner')
    actor = effective_registration(policy, load_registry(), load_manifest(), agent)
    if not actor['registered'] or actor['registration_status'] != 'active' or actor['degraded']:
        raise ValueError('lease recipient must be an active registered agent')
    bindings = origin.get('bindings', []) if external else owner.get('bindings', [])
    manifest = load_manifest()
    task = resolve_task(record['task_type'], bindings)
    scopes = task['context']['write_scope']
    if capabilities == ['structural_write']:
        branch_policy = policy.get('git_branch_governance', {})
        if isolation.get('branch') in {branch_policy.get('development_branch', 'dev'),
                                        branch_policy.get('integration_branch', 'main')}:
            raise ValueError('structural isolation cannot use the development or integration branch')
    lease_scopes = []
    for path in paths:
        classify_target = path
        if capabilities == ['structural_write']:
            relative = absolute_path_relative_to(path, str(isolation.get('worktree_path', '')))
            if relative is None or not relative:
                raise ValueError('structural lease targets must be inside the isolated worktree')
            classify_target = str(WORKSPACE_ROOT / Path(relative))
        target = classify_path(policy, manifest, classify_target)
        operation = 'external_write' if target['surface'] == 'external_environment' or target.get('requires_external_write') else 'workspace_write'
        if external:
            active_registration(task_id, operation, allow_external_origin=True)
        else:
            require_task_actor(task_id, agent, operation)
        candidate = target['workspace_relative'] or target['path']
        if target['required_capability'] not in capabilities:
            raise ValueError('capability does not cover target surface')
        cleanup = (record['task_type'] == 'cleanup_migration' and
                   capabilities == ['environment_write'] and hours <= 1 and extra and
                   extra.get('cleanup_plan') and
                   f"cleanup-plan={extra['cleanup_plan']}" in bindings and
                   any(key.startswith('cleanup-target-') and absolute_paths_equal(value, path)
                       for key, _, value in (binding.partition('=') for binding in bindings)))
        if not cleanup and not any(scope_matches(candidate, scope) for scope in scopes):
            raise ValueError(f'target is outside task scope: {path}')
        lease_scopes.append(candidate)
    issued = now or datetime.now(timezone.utc)
    if issued.tzinfo is None or not 0 < hours <= float(policy['lease_policy']['maximum_duration_hours']):
        raise ValueError('invalid issue time or duration')
    name = lease_id or f"lease-{uuid4().hex}"
    if not name or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in name):
        raise ValueError('invalid lease id')
    if include_children and record.get('task_type') == 'disk_scan_report_retention':
        report_roots = [value for key, _, value in (binding.partition('=') for binding in bindings)
                        if key == 'report-retention-root']
        lease_paths = [value for key, _, value in (binding.partition('=') for binding in bindings)
                       if key == 'report-retention-lease']
        expected_path = Path(policy['lease_policy']['external_store']) / f'{name}.json'
        if (len(paths) != 1 or len(report_roots) != 1 or len(lease_paths) != 1 or
                not absolute_paths_equal(paths[0], report_roots[0]) or
                not absolute_paths_equal(str(expected_path), lease_paths[0]) or hours > 1 or
                capabilities != ['environment_write']):
            raise ValueError('report retention lease must match the exact task bindings')
    elif include_children and record.get('task_type') == 'disk_scan_checkout_refresh':
        approved = (r'${DATA_ROOT}/codex\worktrees\disk-scan-isolation\workspace',
                    r'${DATA_ROOT}/codex\cache\staging\disk-scan-bootstrap\workspace')
        if (len(paths) != 1 or not any(absolute_paths_equal(paths[0], item) for item in approved)
                or Path(paths[0]).resolve() != Path(paths[0]).absolute()
                or capabilities != ['environment_write'] or hours > 1
                or agent != 'codex' or external or isolation.get('mode') != 'exact_paths'):
            raise ValueError('disk scan checkout lease requires the exact approved checkout for at most one hour')
    elif include_children and record.get('task_type') == 'workspace_private_data_migration':
        private_value = manifest.get('runtime_roots', {}).get('workspace_private')
        if not isinstance(private_value, str) or not Path(private_value).is_absolute():
            raise ValueError('private Git lease requires an absolute declared private root')
        private_root = Path(private_value).resolve()
        git_root = private_root / '.git'
        if (private_root.is_relative_to(WORKSPACE_ROOT.resolve()) or git_root.resolve() != git_root
                or len(paths) != 1 or not absolute_paths_equal(paths[0], str(git_root))
                or Path(paths[0]).resolve() != git_root or capabilities != ['environment_write']
                or hours > 1 or agent != 'codex' or external or isolation.get('mode') != 'exact_paths'):
            raise ValueError('private Git lease requires the exact approved metadata tree for at most one hour')
    elif include_children:
        raise ValueError('recursive scope is reserved for designated bounded workflows')
    if 'structural_write' in capabilities:
        worktree = isolation.get('worktree_path', '')
        branch = isolation.get('branch', '')
        if not is_absolute_path(str(worktree)) or not branch:
            raise ValueError('structural_write requires an absolute worktree path and branch')
        branch_policy = policy.get('git_branch_governance', {})
        if branch in {branch_policy.get('development_branch', 'dev'),
                      branch_policy.get('integration_branch', 'main')}:
            raise ValueError('structural isolation cannot use the development or integration branch')
        result = subprocess.run(['git', 'worktree', 'list', '--porcelain'], cwd=WORKSPACE_ROOT,
                                capture_output=True, text=True, check=True)
        entries = [block.splitlines() for block in result.stdout.strip().split('\n\n')]
        if not any(lines and lines[0].startswith('worktree ') and
                   absolute_paths_equal(lines[0][9:], str(worktree)) and
                   f'branch refs/heads/{branch}' in lines for lines in entries):
            raise ValueError('structural isolation must name a registered worktree and its branch')
        if absolute_paths_equal(str(worktree), str(WORKSPACE_ROOT)):
            raise ValueError('structural isolation cannot use the shared worktree')
    if include_children:
        lease_scopes = [scope for path in lease_scopes
                        for scope in (path, normalize_relative(path).rstrip('/') + '/**')]
    lease = {'schema_version': 1, 'lease_id': name, 'agent': agent, 'issued_by': 'codex',
             'approval': {'approver': 'user', 'approved_at': issued.isoformat(), 'evidence': approval},
             'purpose': purpose, 'capabilities': capabilities, 'path_scopes': lease_scopes,
             'starts_at': issued.isoformat(), 'expires_at': (issued + timedelta(hours=hours)).isoformat(),
             'status': 'active', 'isolation': isolation, 'task_id': task_id, 'session_id': session_id}
    if include_children and record.get('task_type') == 'workspace_private_data_migration':
        lease['private_git_tree'] = True
    if extra:
        if set(extra) & set(lease):
            raise ValueError('extra fields may not override lease fields')
        lease.update(extra)
    lease['issuer_task_id'] = issuer_task_id
    lease['issuer_session_id'] = issuer_session_id
    validation = validate_lease(policy, lease, now=issued)
    if not validation['active']:
        raise ValueError(f"lease rejected: {validation['errors']}")
    path = Path(policy['lease_policy']['external_store']) / f'{name}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8', newline='\n') as handle:
        json.dump(lease, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
    return path, lease


def revoke_issued_lease(path: Path, *, task_id: str, session_id: str, agent: str,
                        policy: dict[str, Any] | None = None) -> bool:
    policy = policy or load_yaml(POLICY_PATH)
    store = Path(policy['lease_policy']['external_store']).resolve()
    if path.resolve().parent != store:
        raise ValueError('lease must be in configured external store')
    lease = json.loads(path.read_text(encoding='utf-8'))
    if (lease.get('task_id'), lease.get('session_id'), lease.get('agent'), lease.get('lease_id')) != (task_id, session_id, agent, path.stem):
        raise PermissionError('lease identity does not match')
    if lease.get('status') == 'revoked':
        return True
    if lease.get('status') != 'active':
        raise ValueError('lease is not active')
    lease['status'] = 'revoked'
    path.write_text(json.dumps(lease, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    return True


def validate_lease(
    policy: dict[str, Any],
    lease: dict[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    required = (
        "lease_id",
        "agent",
        "issued_by",
        "capabilities",
        "path_scopes",
        "starts_at",
        "expires_at",
        "status",
        "isolation",
    )
    for field in required:
        if field not in lease:
            errors.append(f"missing field: {field}")

    lease_policy = policy.get("lease_policy", {})
    issuer = str(lease.get("issued_by", ""))
    if issuer not in lease_policy.get("trusted_issuers", []):
        errors.append(f"untrusted issuer: {issuer}")

    capabilities = lease.get("capabilities", [])
    if not isinstance(capabilities, list) or not capabilities:
        errors.append("capabilities must be a non-empty list")
        capabilities = []
    invalid_capabilities = sorted(
        set(str(value) for value in capabilities)
        - set(
            str(value)
            for value in lease_policy.get("allowed_capabilities", [])
        )
    )
    if invalid_capabilities:
        errors.append(f"unsupported capabilities: {', '.join(invalid_capabilities)}")

    scopes = lease.get("path_scopes", [])
    if not isinstance(scopes, list) or not scopes:
        errors.append("path_scopes must be a non-empty list")

    lease_diagnostics: list[dict[str, str]] = []
    starts_at = parse_datetime(
        lease.get("starts_at"), "starts_at", lease_diagnostics, required=True
    )
    expires_at = parse_datetime(
        lease.get("expires_at"), "expires_at", lease_diagnostics, required=True
    )
    errors.extend(item["message"] for item in lease_diagnostics)
    if starts_at and expires_at:
        if expires_at <= starts_at:
            errors.append("expires_at must be later than starts_at")
        maximum = float(lease_policy.get("maximum_duration_hours", 24))
        duration_hours = (expires_at - starts_at).total_seconds() / 3600
        if duration_hours > maximum:
            errors.append(f"lease duration exceeds {maximum:g} hours")

    isolation = lease.get("isolation", {})
    if not isinstance(isolation, dict):
        errors.append("isolation must be an object")
        isolation = {}
    isolation_mode = str(isolation.get("mode", ""))
    if "structural_write" in capabilities:
        allowed_modes = lease_policy.get(
            "structural_isolation_modes", ["worktree"]
        )
        if isolation_mode not in allowed_modes:
            errors.append("structural_write requires worktree isolation")
        if not isolation.get("branch") or not isolation.get("worktree_path"):
            errors.append(
                "structural_write requires isolation.branch and isolation.worktree_path"
            )

    clock = now or datetime.now().astimezone()
    active = (
        not errors
        and str(lease.get("status")) == "active"
        and starts_at is not None
        and expires_at is not None
        and starts_at <= clock <= expires_at
    )
    return {
        "status": "PASS" if not errors else "ERROR",
        "active": active,
        "lease_id": lease.get("lease_id"),
        "agent": lease.get("agent"),
        "errors": errors,
    }


def lease_allows(
    policy: dict[str, Any],
    registry: dict[str, Any],
    lease: dict[str, Any],
    *,
    agent: str,
    capability: str,
    target: dict[str, str],
    terminal_audit: bool = False,
) -> tuple[bool, dict[str, Any]]:
    validation = validate_lease(policy, lease)
    if not validation["active"]:
        return False, validation
    if lease.get("terminal_audit_only") is True and not terminal_audit:
        validation["errors"].append("terminal audit lease cannot authorize ordinary writes")
        return False, validation
    lease_agent, _ = find_registration(registry, str(lease.get("agent", "")))
    requested_agent, _ = find_registration(registry, agent)
    canonical_lease_agent = lease_agent or str(lease.get("agent", "")).casefold()
    canonical_requested = requested_agent or agent.casefold()
    if canonical_lease_agent != canonical_requested:
        validation["errors"].append("lease agent does not match requested agent")
        return False, validation
    if capability not in lease.get("capabilities", []):
        validation["errors"].append(f"lease does not grant {capability}")
        return False, validation
    comparable = target["workspace_relative"] or target["path"]
    if ".." in PureWindowsPath(comparable).parts or ".." in PurePosixPath(comparable).parts:
        validation["errors"].append("target path contains traversal")
        return False, validation
    if lease.get("private_git_tree") is True:
        scopes = lease.get("path_scopes", [])
        if not scopes:
            validation["errors"].append("private Git metadata root is missing")
            return False, validation
        git_root = Path(str(scopes[0]))
        target_path = Path(comparable)
        if (not git_root.is_absolute() or git_root.name != ".git" or not target_path.is_absolute()
                or git_root.resolve() != git_root.absolute()
                or not target_path.resolve().is_relative_to(git_root.resolve())):
            validation["errors"].append("target escapes the private Git metadata tree")
            return False, validation
    if not any(
        path_matches(comparable, str(scope))
        for scope in lease.get("path_scopes", [])
    ):
        validation["errors"].append("target path is outside lease scopes")
        return False, validation
    return True, validation


def issue_delivery_audit_lease(policy: dict, *, record_id: str, session_id: str,
                               agent: str, approval: str, hours: float,
                               now: datetime | None = None) -> tuple[Path, dict]:
    """Issue a lease usable only by the bounded private task snapshot command."""
    from scripts.workspace.project_context import private_storage_root

    private = private_storage_root()
    path, record = read_record(record_id)
    owner = record.get("owner") or {}
    actor = effective_registration(policy, load_registry(), load_manifest(), agent)
    if (private is None or agent != "codex" or not approval.strip() or not 0 < hours <= 1
            or task_record_store.validate_record(record) or record.get("task_id") != record_id
            or record.get("status") != "in_progress" or owner.get("agent") != agent
            or owner.get("session_id") != session_id
            or not {"workspace_write", "external_write"}.issubset(set((record.get("registration") or {}).get("operations", [])))
            or not actor.get("registered") or actor.get("registration_status") != "active" or actor.get("degraded")):
        raise ValueError("delivery audit lease requires the active owner and explicit approval")
    require_task_actor(record_id, agent, "workspace_write")
    require_task_actor(record_id, agent, "external_write")
    from scripts.workspace.plan_change_surface import resolve_task
    task = resolve_task(record["task_type"], owner.get("bindings", []))
    if task.get("status") not in {"PASS", "WARN", "WARNING"} or task.get("errors"):
        raise ValueError("delivery audit requires a fully resolved registered task")
    private = private.resolve()
    git_root = private / ".git"
    if (private.is_relative_to(WORKSPACE_ROOT.resolve()) or git_root.resolve() != git_root
            or not git_root.is_dir() or path.resolve() != path.absolute()
            or not path.resolve().is_relative_to(private / "records" / "tasks")):
        raise ValueError("delivery audit requires the declared private repository and task record")
    clock = now or datetime.now().astimezone()
    name = f"lease-{uuid4().hex}"
    lease = {"schema_version": 1, "lease_id": name, "agent": agent, "issued_by": "codex",
             "approval": {"approver": "user", "approved_at": clock.isoformat(), "evidence": approval},
             "purpose": "Commit this task's private delivery audit", "task_id": record_id, "session_id": session_id,
             "capabilities": ["environment_write"], "private_git_tree": True, "terminal_audit_only": True,
             "delivery_audit_only": True,
             "path_scopes": [str(git_root), normalize_relative(str(git_root)).rstrip("/") + "/**"],
             "starts_at": clock.isoformat(), "expires_at": (clock + timedelta(hours=hours)).isoformat(),
             "status": "active", "isolation": {"mode": "exact_paths"}}
    if not validate_lease(policy, lease, now=clock)["active"]:
        raise ValueError("invalid delivery audit lease")
    store = Path(policy["lease_policy"]["external_store"]).resolve()
    destination = store / f"{name}.json"
    with destination.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(lease, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return destination, lease


def reissue_terminal_private_audit_lease(policy: dict, *, lease_path: Path, record_id: str,
                                         session_id: str, agent: str, approval: str,
                                         hours: float, now: datetime | None = None) -> tuple[Path, dict]:
    """Renew an expired private Git lease only for its finalized task's terminal audit."""
    from scripts.workspace.project_context import private_storage_root

    store = Path(policy["lease_policy"]["external_store"]).resolve()
    if lease_path.resolve().parent != store or not approval.strip() or not 0 < hours <= 1:
        raise ValueError("terminal renewal requires the registered lease store, approval and at most one hour")
    old = load_yaml(lease_path)
    clock = now or datetime.now().astimezone()
    expiry = parse_datetime(old.get("expires_at"), "expires_at", [], required=True)
    private = private_storage_root()
    path, record = read_record(record_id)
    owner = record.get("owner") or {}
    delivery = old.get("delivery_audit_only") is True
    if (private is None or task_record_store.validate_record(record)
            or record.get("task_id") != record_id
            or (not delivery and record.get("task_type") != "workspace_private_data_migration")
            or (delivery and (old.get("terminal_audit_only") is not True or
                not {"workspace_write", "external_write"}.issubset(set((record.get("registration") or {}).get("operations", [])))))
            or record.get("status") != "successful" or record.get("validation", {}).get("status") != "passed"
            or owner.get("agent") != agent or owner.get("session_id") != session_id or agent != "codex"
            or old.get("lease_id") != lease_path.stem or old.get("task_id") != record_id
            or old.get("session_id") != session_id or old.get("agent") != agent or old.get("issued_by") != "codex"
            or old.get("status") != "active" or old.get("private_git_tree") is not True
            or old.get("capabilities") != ["environment_write"] or old.get("isolation", {}).get("mode") != "exact_paths"
            or validate_lease(policy, old)["status"] != "PASS" or expiry is None or expiry >= clock):
        raise ValueError("expired lease and finalized task do not match terminal renewal requirements")
    private = private.resolve()
    git_root = private / ".git"
    expected = [str(git_root), normalize_relative(str(git_root)).rstrip("/") + "/**"]
    if (private.is_relative_to(WORKSPACE_ROOT.resolve()) or git_root.resolve() != git_root
            or old.get("path_scopes") != expected or not path.resolve().is_relative_to(private)):
        raise ValueError("terminal renewal is restricted to the declared private Git metadata tree")
    name = f"lease-{uuid4().hex}"
    renewed = {**old, "lease_id": name, "approval": {"approver": "user", "approved_at": clock.isoformat(), "evidence": approval},
               "purpose": "Complete the finalized private task audit", "starts_at": clock.isoformat(),
               "expires_at": (clock + timedelta(hours=hours)).isoformat(), "terminal_audit_only": True}
    if validate_lease(policy, renewed, now=clock)["status"] != "PASS":
        raise ValueError("renewed terminal audit lease is invalid")
    destination = store / f"{name}.json"
    with destination.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(renewed, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return destination, renewed


def _private_audit_record_valid(record: dict, record_id: str, agent: str, lease: dict) -> bool:
    owner = record.get("owner") or {}
    common = (record.get("task_id") == record_id and not task_record_store.validate_record(record)
              and record.get("validation", {}).get("status") == "passed"
              and owner.get("agent") == agent and lease.get("task_id") == record_id
              and lease.get("session_id") == owner.get("session_id") and lease.get("private_git_tree") is True)
    if not common:
        return False
    if lease.get("delivery_audit_only") is True:
        return (agent == "codex" and record.get("status") in {"in_progress", "successful"}
                and {"workspace_write", "external_write"}.issubset(set((record.get("registration") or {}).get("operations", []))))
    return record.get("task_type") == "workspace_private_data_migration" and record.get("status") == "successful"


def _delivery_plan_path(record: dict, record_id: str, private: Path) -> Path:
    from scripts.workspace import task_plans
    path, plan = task_plans.read_plan(record["plan_id"])
    if (task_plans.validate_plan(plan) or plan.get("plan_id") != record["plan_id"] or plan.get("status") != "completed"
            or record_id not in plan.get("execution_task_ids", []) or not path.is_file()
            or path.resolve() != path.absolute() or not path.resolve().is_relative_to(private)):
        raise ValueError("delivery audit PLAN must be completed, linked and inside private storage")
    return path


def terminal_private_audit_allowed(record_id: str, agent: str, target: Path, lease: dict[str, Any]) -> bool:
    """Permit the final private Git snapshot only for the closed task's audit paths."""
    from scripts.workspace.project_context import private_storage_root
    from scripts.workspace.task_ledger import record_day
    from scripts.workspace import task_plans, task_record_store

    try:
        private = private_storage_root()
        path, record = read_record(record_id)
        owner = record.get("owner") or {}
        if private is None or not _private_audit_record_valid(record, record_id, agent, lease):
            return False
        private = private.resolve()
        if (not path.is_file() or path.resolve() != path.absolute()
                or not path.resolve().is_relative_to(private / "records" / "tasks")):
            return False
        git_root = private / ".git"
        if git_root.resolve() != git_root or not target.resolve().is_relative_to(git_root):
            return False
        allowed = {path.resolve().relative_to(private).as_posix()}
        if lease.get("delivery_audit_only") is not True or record.get("status") == "successful":
            ledger_name = f"ledgers/tasks/{record_day(record):%Y/%m/%d}.md"
            ledger = private / ledger_name
            if lease.get("delivery_audit_only") is True and (not ledger.is_file() or ledger.resolve() != ledger.absolute()):
                return False
            allowed.add(ledger_name)
        if record.get("plan_id") and (lease.get("delivery_audit_only") is not True or record.get("status") == "successful"):
            plan_path = (_delivery_plan_path(record, record_id, private) if lease.get("delivery_audit_only") is True
                         else task_plans.read_plan(record["plan_id"])[0])
            allowed.add(plan_path.resolve().relative_to(private).as_posix())
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=private,
                             capture_output=True, text=True, check=True).stdout.strip()
        if Path(top).resolve() != private:
            return False
        status = subprocess.run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
                                cwd=private, capture_output=True, check=True).stdout
        entries = [item for item in status.split(b"\0") if item]
        changed = set()
        for entry in entries:
            if len(entry) < 4 or (entry[:2] != b"??" and entry[:1] != b" ") or b"D" in entry[:2]:
                return False
            name = entry[3:].decode("utf-8")
            if lease.get("delivery_audit_only") is not True or name in allowed:
                changed.add(name)
        if not changed or not changed <= allowed:
            return False
        record_name = path.resolve().relative_to(private).as_posix()
        if record_name in changed:
            return True
        if lease.get("delivery_audit_only") is not True or record.get("status") != "successful":
            return False
        recorded = subprocess.run(["git", "show", f"HEAD:{record_name}"], cwd=private,
                                  capture_output=True, check=False)
        return recorded.returncode == 0 and recorded.stdout == path.read_bytes()
    except (ValueError, OSError, UnicodeError, subprocess.CalledProcessError):
        return False


def _private_audit_journal_write(path: Path, data: dict[str, Any]) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(data, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _private_audit_process_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() != 87
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def _private_audit_cleanup(transaction: Path, lock: Path, marker: bytes) -> None:
    allowed = {"journal.json", "journal.tmp", "old-index", "next-index", "lock-marker"}
    if any(child.name not in allowed or child.is_dir() for child in transaction.iterdir()):
        raise ValueError("private audit recovery contains unexpected files")
    for name in ("journal.tmp", "next-index", "lock-marker"):
        (transaction / name).unlink(missing_ok=True)
    if lock.exists():
        if lock.read_bytes() != marker:
            raise ValueError("private Git index lock belongs to another operation")
        lock.unlink()
    for name in ("old-index", "journal.json"):
        (transaction / name).unlink(missing_ok=True)
    transaction.rmdir()


def recover_terminal_private_audit(private: Path, staging: Path, record_id: str,
                                   agent: str, lease: dict[str, Any], *, current: bool = False) -> str | None:
    """Recover only a verifiable interrupted terminal audit, or leave it untouched."""
    from scripts.workspace.task_ledger import record_day
    transaction = staging / f"private-audit-{record_id}"
    if not transaction.exists():
        return None
    if transaction.is_symlink() or transaction.resolve().parent != staging.resolve():
        raise ValueError("private audit recovery directory is unsafe")
    journal_path = transaction / "journal.json"
    if not journal_path.is_file():
        if not any(transaction.iterdir()):
            transaction.rmdir()
            return None
        raise ValueError("private audit recovery journal is missing")
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    path, record = read_record(record_id)
    owner = record.get("owner") or {}
    if (not _private_audit_record_valid(record, record_id, agent, lease)
            or not path.is_file() or path.resolve() != path.absolute()
            or not path.resolve().is_relative_to(private / "records" / "tasks")
            or journal.get("record_id") != record_id or journal.get("private") != str(private)):
        raise ValueError("private audit recovery identity is invalid")
    pid = journal.get("pid")
    if not isinstance(pid, int) or pid <= 0 or (not current and _private_audit_process_alive(pid)):
        raise ValueError("private audit operation may still be running")
    marker = json.dumps({"token": journal.get("token"), "pid": pid, "record_id": record_id}, sort_keys=True).encode("utf-8")
    lock = private / ".git" / "index.lock"
    if lock.exists() and lock.read_bytes() != marker:
        raise ValueError("private Git index lock belongs to another operation")
    index = private / ".git" / "index"
    digest = lambda data: hashlib.sha256(data).hexdigest()
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=private, capture_output=True, text=True, check=True).stdout.strip()
    branch = subprocess.run(["git", "symbolic-ref", "--quiet", "HEAD"], cwd=private, capture_output=True, text=True, check=True).stdout.strip()
    if branch != journal.get("branch"):
        raise ValueError("private audit recovery branch changed")
    current_hash = digest(index.read_bytes())
    baseline, commit = journal.get("baseline"), journal.get("commit")
    if journal.get("state") == "prepared":
        if head != baseline or current_hash != journal.get("old_index_sha256"):
            raise ValueError("private audit recovery state is ambiguous")
    elif journal.get("state") == "armed":
        allowed = {path.resolve().relative_to(private).as_posix()}
        if lease.get("delivery_audit_only") is not True or record.get("status") == "successful":
            allowed.add(f"ledgers/tasks/{record_day(record):%Y/%m/%d}.md")
        if record.get("plan_id") and (lease.get("delivery_audit_only") is not True or record.get("status") == "successful"):
            from scripts.workspace import task_plans
            plan_path = (_delivery_plan_path(record, record_id, private) if lease.get("delivery_audit_only") is True
                         else task_plans.read_plan(record["plan_id"])[0])
            allowed.add(plan_path.resolve().relative_to(private).as_posix())
        changed = subprocess.run(["git", "diff-tree", "-r", "--name-only", "-z", baseline, commit], cwd=private, capture_output=True, check=True).stdout
        parents = subprocess.run(["git", "rev-list", "--parents", "-n", "1", commit], cwd=private, capture_output=True, text=True, check=True).stdout.split()
        changed_paths = set(changed.decode("utf-8").split("\0")) - {""}
        record_name = path.resolve().relative_to(private).as_posix()
        record_in_change = record_name in changed_paths
        if not record_in_change and lease.get("delivery_audit_only") is True and record.get("status") == "successful":
            prior = subprocess.run(["git", "show", f"{baseline}:{record_name}"], cwd=private,
                                   capture_output=True, check=False)
            record_in_change = prior.returncode == 0 and prior.stdout == path.read_bytes()
        if parents != [commit, baseline] or not changed_paths or not changed_paths <= allowed or not record_in_change:
            raise ValueError("private audit recovery commit is invalid")
        if head == baseline and current_hash == journal.get("new_index_sha256"):
            if digest((transaction / "old-index").read_bytes()) != journal.get("old_index_sha256"):
                raise ValueError("private audit recovery index is invalid")
            os.replace(transaction / "old-index", index)
        elif not ((head == baseline and current_hash == journal.get("old_index_sha256")) or
                  (head == commit and current_hash == journal.get("new_index_sha256"))):
            raise ValueError("private audit recovery state is ambiguous")
    else:
        raise ValueError("private audit recovery state is invalid")
    _private_audit_cleanup(transaction, lock, marker)
    return commit if head == commit else None


def commit_terminal_private_audit(policy: dict, manifest: dict, registry: dict, *,
                                  record_id: str, agent: str, lease_path: Path) -> str:
    """Create exactly one reviewed task's terminal audit commit, without general Git access."""
    from scripts.workspace.project_context import private_storage_root

    store = Path(policy["lease_policy"]["external_store"]).resolve()
    if lease_path.resolve().parent != store:
        raise ValueError("lease must be in the registered lease store")
    lease = load_yaml(lease_path)
    if lease.get("lease_id") != lease_path.stem:
        raise ValueError("lease identity does not match its file")
    private = private_storage_root()
    if private is None:
        raise ValueError("private storage is inactive")
    private = private.resolve()
    index = private / ".git" / "index"
    if lease.get("terminal_audit_only") is True:
        actor = effective_registration(policy, registry, manifest, agent)
        allowed, _ = lease_allows(policy, registry, lease, agent=agent, capability="environment_write",
                                  target=classify_path(policy, manifest, str(index)), terminal_audit=True)
        authorized = allowed and actor.get("registered") and actor.get("registration_status") == "active" and not actor.get("degraded")
    else:
        access = check_access(policy, manifest, agent_name=agent, operation="write",
                              raw_path=str(index), lease=lease, registry=registry)
        authorized = access.get("status") == "ALLOW"
    if not authorized:
        raise ValueError("terminal private audit lease is not authorized")
    staging = Path(manifest["runtime_roots"]["staging"]).resolve()
    recovered = recover_terminal_private_audit(private, staging, record_id, agent, lease)
    if recovered:
        if lease.get("delivery_audit_only") is not True:
            return recovered
        from scripts.workspace.task_ledger import record_day
        current_path, current_record = read_record(record_id)
        current_paths = [current_path]
        if current_record.get("status") == "successful":
            current_paths.append(private / f"ledgers/tasks/{record_day(current_record):%Y/%m/%d}.md")
            if current_record.get("plan_id"):
                current_paths.append(_delivery_plan_path(current_record, record_id, private))
        def recorded_bytes(path: Path) -> bool:
            if not path.is_file() or path.resolve() != path.absolute() or not path.resolve().is_relative_to(private):
                return False
            result = subprocess.run(["git", "show", f"{recovered}:{path.relative_to(private).as_posix()}"],
                                    cwd=private, capture_output=True, check=False)
            return result.returncode == 0 and result.stdout == path.read_bytes()
        if all(recorded_bytes(path) for path in current_paths):
            return recovered
    if not terminal_private_audit_allowed(record_id, agent, index, lease):
        raise ValueError("terminal private audit is not authorized or contains unrelated changes")
    status = subprocess.run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
                            cwd=private, capture_output=True, check=True).stdout
    paths = [entry[3:].decode("utf-8") for entry in status.split(b"\0") if entry]
    if lease.get("delivery_audit_only") is True:
        from scripts.workspace.task_ledger import record_day
        record_path, current_record = read_record(record_id)
        allowed = {record_path.resolve().relative_to(private).as_posix()}
        if current_record.get("status") == "successful":
            allowed.add(f"ledgers/tasks/{record_day(current_record):%Y/%m/%d}.md")
            if current_record.get("plan_id"):
                plan_path = _delivery_plan_path(current_record, record_id, private)
                allowed.add(plan_path.resolve().relative_to(private).as_posix())
        paths = [name for name in paths if name in allowed]
        if any((private / name).resolve() != (private / name).absolute() or
               not (private / name).resolve().is_relative_to(private) for name in paths):
            raise ValueError("private audit paths must be regular files inside private storage")
    snapshots = {(private / path).as_posix(): (private / path).read_bytes() for path in paths}
    record_path, _ = read_record(record_id)
    captured_bytes = snapshots.get(record_path.as_posix(), record_path.read_bytes())
    captured = json.loads(captured_bytes)
    if not isinstance(captured, dict):
        raise ValueError("captured private audit record is invalid")
    owner = captured.get("owner") or {}
    if not _private_audit_record_valid(captured, record_id, agent, lease):
        raise ValueError("captured private audit record is invalid")
    if not terminal_private_audit_allowed(record_id, agent, index, lease):
        raise ValueError("private audit changed during validation")
    baseline = subprocess.run(["git", "rev-parse", "HEAD"], cwd=private, capture_output=True,
                              text=True, check=True).stdout.strip()
    branch = subprocess.run(["git", "symbolic-ref", "--quiet", "HEAD"], cwd=private,
                            capture_output=True, text=True, check=True).stdout.strip()
    lock = index.with_name("index.lock")
    transaction = staging / f"private-audit-{record_id}"
    original_index = index.read_bytes()
    token = uuid4().hex
    journal = {"record_id": record_id, "private": str(private), "pid": os.getpid(), "token": token,
               "baseline": baseline, "branch": branch, "state": "prepared",
               "old_index_sha256": hashlib.sha256(original_index).hexdigest()}
    marker = json.dumps({"token": token, "pid": os.getpid(), "record_id": record_id}, sort_keys=True).encode("utf-8")
    preparation = Path(tempfile.mkdtemp(prefix="private-audit-prepare-", dir=staging))
    try:
        (preparation / "old-index").write_bytes(original_index)
        _private_audit_journal_write(preparation / "journal.json", journal)
        (preparation / "lock-marker").write_bytes(marker)
        preparation.rename(transaction)
    except BaseException:
        for name in ("old-index", "journal.json", "journal.tmp", "lock-marker"):
            (preparation / name).unlink(missing_ok=True)
        preparation.rmdir()
        raise
    try:
        os.link(transaction / "lock-marker", lock)
        current_status = subprocess.run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
                                        cwd=private, capture_output=True, check=True).stdout
        if current_status != status or subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=private).returncode:
            raise ValueError("private audit index changed before locking")
        if index.read_bytes() != original_index:
            raise ValueError("private audit index changed before locking")
        temporary_index = transaction / "next-index"
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = str(temporary_index)
        def git(*arguments: str) -> subprocess.CompletedProcess:
            return subprocess.run(["git", *arguments], cwd=private, env=env, capture_output=True, check=True)
        if lease.get("delivery_audit_only") is True:
            temporary_index.write_bytes(original_index)
        else:
            git("read-tree", baseline)
        git("add", "--", *paths)
        staged = git("diff", "--cached", "--name-only", "-z").stdout
        if set(staged.decode("utf-8").split("\0")) - {""} != set(paths):
            raise ValueError("private audit index contains unexpected paths")
        for path in paths:
            saved = snapshots[(private / path).as_posix()]
            if (private / path).read_bytes() != saved or git("show", f":{path}").stdout != saved:
                raise ValueError("private audit changed during validation or staging")
        tree = git("write-tree").stdout.decode().strip()
        changed = git("diff-tree", "-r", "--name-only", "-z", baseline, tree).stdout
        if set(changed.decode("utf-8").split("\0")) - {""} != set(paths):
            raise ValueError("private audit tree contains unexpected paths")
        commit = git("commit-tree", tree, "-p", baseline, "-m", "Close private task audit").stdout.decode().strip()
        if (git("rev-parse", "HEAD").stdout.decode().strip() != baseline or
                git("symbolic-ref", "--quiet", "HEAD").stdout.decode().strip() != branch or
                index.read_bytes() != original_index or
                any((private / path).read_bytes() != snapshots[(private / path).as_posix()] for path in paths) or
                record_path.read_bytes() != captured_bytes):
            raise ValueError("private audit changed before commit")
        journal.update(state="armed", commit=commit,
                       new_index_sha256=hashlib.sha256(temporary_index.read_bytes()).hexdigest())
        _private_audit_journal_write(transaction / "journal.json", journal)
        os.replace(temporary_index, index)
        git("update-ref", "-m", "close private task audit", branch, commit, baseline)
        result = recover_terminal_private_audit(private, staging, record_id, agent, lease, current=True)
        if result != commit:
            raise ValueError("private audit commit could not be verified")
        return result
    except BaseException:
        recovered = recover_terminal_private_audit(private, staging, record_id, agent, lease, current=True)
        if recovered:
            return recovered
        raise


def check_access(
    policy: dict[str, Any],
    manifest: dict[str, Any],
    *,
    agent_name: str,
    operation: str,
    raw_path: str,
    acting_skill: str | None = None,
    lease: dict[str, Any] | None = None,
    registry: dict[str, Any] | None = None,
    integration: bool = False,
    branch: str | None = None,
) -> dict[str, Any]:
    registry = registry or load_registry()
    resolved = effective_registration(
        policy, registry, manifest, agent_name
    )
    target = classify_path(policy, manifest, raw_path)

    branch_payload: dict[str, Any] | None = None
    branch_policy = policy.get("git_branch_governance", {})
    expected_branch = branch_policy.get("development_branch", "dev")
    if operation == "write" and expected_branch and target["workspace_relative"]:
        actual_branch = branch or current_git_branch()
        integration_branch = str(branch_policy.get("integration_branch", "main"))
        allowed_paths = branch_policy.get("integration_paths", [])
        lease_isolation = lease.get("isolation", {}) if isinstance(lease, dict) else {}
        lease_worktree = str(lease_isolation.get("worktree_path", ""))
        lease_branch = str(lease_isolation.get("branch", ""))
        isolated_lease_branch = (
            str(lease_isolation.get("mode", "")) == "worktree"
            and lease_branch == actual_branch
            and lease_worktree
            and absolute_path_relative_to(str(WORKSPACE_ROOT), lease_worktree) == ""
            and lease_allows(
                policy, registry, lease, agent=resolved["agent"],
                capability=target["required_capability"], target=target,
            )[0]
        )
        comparable_path = target["workspace_relative"] or target["path"]
        integration_allowed = (
            integration
            and actual_branch == integration_branch
            and any(path_matches(comparable_path, str(item)) for item in allowed_paths)
        )
        branch_payload = {
            "expected": expected_branch,
            "actual": actual_branch,
            "integration": integration_allowed,
            "isolated_lease": isolated_lease_branch,
        }
        if (
            actual_branch != expected_branch
            and not integration_allowed
            and not isolated_lease_branch
        ):
            return {
                "status": "DENY",
                "agent": resolved["agent"],
                "role": resolved["role"],
                "registration_status": resolved["registration_status"],
                "degraded": resolved["degraded"],
                "operation": operation,
                **target,
                "branch": branch_payload,
                "reason": (
                    f"{resolved['agent']} writes require branch {expected_branch}; "
                    f"current branch is {actual_branch}"
                ),
                "next_action": "Use dev with a distinct TASK per session, or use a valid worktree lease whose branch and root exactly match this checkout; main otherwise permits only integration audit paths.",
            }

    if operation == "read":
        allowed = target["surface"] != "external_environment"
        if target["surface"] == "private_todo":
            logical_path = "PROJECT_CONTEXT/todo/" + Path(target["path"]).name
            allowed = (resolved["registration_status"] == "active"
                       and "read" in resolved["capabilities"]
                       and any(path_matches(logical_path, str(scope))
                               for scope in resolved["path_scopes"]))
        return {
            "status": "ALLOW" if allowed else "DENY",
            "agent": resolved["agent"],
            "role": resolved["role"],
            "registration_status": resolved["registration_status"],
            "degraded": resolved["degraded"],
            "operation": operation,
            **target,
            "reason": (
                "workspace reads are allowed"
                if allowed
                else ("target is outside the effective read scope"
                      if target["surface"] == "private_todo"
                      else "external paths are outside this policy")
            ),
        }

    required = target["required_capability"]
    allowed = required in resolved["capabilities"]
    comparable = target["workspace_relative"] or target["path"]
    private_mapping = private_record_mapping(manifest, comparable)
    scope_allowed = any(
        path_matches(comparable, str(scope)) or (private_mapping and path_matches(private_mapping[0], str(scope)))
        for scope in resolved["path_scopes"]
    )
    if target["surface"] == "private_todo":
        logical_path = "PROJECT_CONTEXT/todo/" + Path(target["path"]).name
        legacy_target = classify_path(policy, manifest, logical_path)
        scope_allowed = (resolved["registration_status"] == "active"
                         and legacy_target["required_capability"] in resolved["capabilities"] and any(
            path_matches(logical_path, str(scope)) for scope in resolved["path_scopes"]))
    if allowed and not scope_allowed:
        allowed = False
        reason = "target is outside the effective registration path scopes"
    elif allowed:
        reason = (
            f"effective {resolved['registration_status']} registration grants "
            f"{required} inside scope"
        )
    else:
        reason = f"effective role {resolved['role']} does not grant {required}"

    lease_result: dict[str, Any] | None = None
    if not allowed and lease is not None:
        allowed, lease_result = lease_allows(
            policy,
            registry,
            lease,
            agent=resolved["agent"],
            capability=required,
            target=target,
        )
        if allowed:
            reason = f"active lease grants {required}"

    skill_authorization: dict[str, Any] | None = None
    if acting_skill:
        skill = next(
            (
                item
                for item in manifest.get("skills", [])
                if str(item.get("id", "")).casefold()
                == acting_skill.casefold()
            ),
            None,
        )
        if skill is None:
            skill = next(
                (
                    item
                    for item in manifest.get("plugin_skills", [])
                    if isinstance(item, dict)
                    and acting_skill.casefold()
                    in {
                        str(item.get("id", "")).casefold(),
                        str(item.get("qualified_id", "")).casefold(),
                    }
                ),
                None,
            )
        if skill is None:
            allowed = False
            skill_authorization = {
                "skill": acting_skill,
                "status": "DENY",
                "reason": "acting skill is not registered in workspace_manifest.yaml",
            }
            reason = skill_authorization["reason"]
        else:
            required_mode = {
                "skill_source": "source_patch",
                "runtime_record": "record_write",
                "generated_snapshot": "record_write",
                "platform_projection": "source_patch",
                "governance_structure": "source_patch",
                "workspace_other": "source_patch",
                "development_source": "source_patch",
                "workflow_record": "record_write",
                "private_todo": "record_write",
                "external_environment": "environment_write",
            }.get(target["surface"])
            allowed_modes = {
                str(value)
                for value in skill.get("execution_modes", {}).get("allowed", [])
            }
            skill_allowed = required_mode is None or required_mode in allowed_modes
            guarded_agent_allowed = (skill.get("discovery_mode") != "guarded_agent_only"
                                     or resolved["agent"] in skill.get("guarded_agents", []))
            if skill.get("discovery_mode") == "guarded_agent_only":
                package = next((item for item in manifest.get("packages", [])
                                if item.get("id") == skill.get("package_id")), {})
                package_root = normalize_relative(str(package.get("source_path", ""))).rstrip("/")
                relative = normalize_relative(str(target.get("workspace_relative") or ""))
                guarded_agent_allowed = (guarded_agent_allowed and bool(package_root)
                                         and relative.casefold().startswith(package_root.casefold() + "/"))
            skill_allowed = skill_allowed and guarded_agent_allowed
            skill_authorization = {
                "skill": skill.get("id"),
                "role": skill.get("role"),
                "required_mode": required_mode,
                "allowed_modes": sorted(allowed_modes),
                "status": "ALLOW" if skill_allowed else "DENY",
                "reason": (
                    "acting skill permits the required execution mode"
                    if skill_allowed
                    else ("agent or target is outside this guarded Skill's scope" if not guarded_agent_allowed else (
                        f"acting skill {skill.get('id')} does not permit "
                        f"{required_mode}"
                    ))
                ),
            }
            if not skill_allowed:
                allowed = False
                reason = skill_authorization["reason"]

    return {
        "status": "ALLOW" if allowed else "DENY",
        "agent": resolved["agent"],
        "role": resolved["role"],
        "registration_status": resolved["registration_status"],
        "degraded": resolved["degraded"],
        "operation": operation,
        **target,
        "reason": reason,
        "lease": lease_result,
        "acting_skill": skill_authorization,
        "branch": branch_payload,
        "next_action": (
            None
            if allowed
            else "Create a change request; structural work requires an active validated registration or valid temporary lease."
        ),
    }


def status_payload(
    policy: dict[str, Any], registry: dict[str, Any], manifest: dict[str, Any]
) -> dict[str, Any]:
    agents = []
    for agent_id in registry.get("agents", {}):
        resolved = effective_registration(policy, registry, manifest, agent_id)
        entry = registry["agents"][agent_id]
        agents.append(
            {
                "agent": agent_id,
                "role": resolved["role"],
                "declared_role": entry.get("role"),
                "registration_status": entry.get("status"),
                "degraded": resolved["degraded"],
                "capabilities": sorted(resolved["capabilities"]),
                "path_scopes": resolved["path_scopes"],
            }
        )
    surfaces = [
        {
            "surface": entry.get("id"),
            "required_capability": entry.get("required_capability"),
            "path_patterns": entry.get("path_patterns", []),
        }
        for entry in policy.get("surface_classes", [])
    ]
    return {
        "status": "PASS",
        "agents": agents,
        "unregistered": policy.get("unregistered_agent"),
        "surfaces": surfaces,
        "lease_policy": policy.get("lease_policy"),
    }


def list_payload(
    policy: dict[str, Any], registry: dict[str, Any], manifest: dict[str, Any]
) -> dict[str, Any]:
    agents = []
    for agent_id, entry in registry.get("agents", {}).items():
        resolved = effective_registration(policy, registry, manifest, agent_id)
        agents.append(
            {
                "agent": agent_id,
                "display_name": entry.get("display_name"),
                "identity_kind": entry.get("identity_kind"),
                "status": entry.get("status"),
                "registration_type": entry.get("registration_type"),
                "declared_role": entry.get("role"),
                "effective_role": resolved["role"],
                "degraded": resolved["degraded"],
                "owner": entry.get("lifecycle", {}).get("owner"),
                "expires_at": entry.get("lifecycle", {}).get("expires_at"),
            }
        )
    return {"status": "PASS", "agents": agents}


def show_payload(
    policy: dict[str, Any],
    registry: dict[str, Any],
    manifest: dict[str, Any],
    name: str,
) -> dict[str, Any]:
    agent_id, entry = find_registration(registry, name)
    if not agent_id or not entry:
        resolved = effective_registration(policy, registry, manifest, name)
        return {
            "status": "WARNING",
            "agent": name,
            "registered": False,
            "effective": {
                **resolved,
                "capabilities": sorted(resolved["capabilities"]),
            },
        }
    resolved = effective_registration(policy, registry, manifest, agent_id)
    return {
        "status": "PASS",
        "agent": agent_id,
        "registered": True,
        "contract": entry,
        "effective": {
            **resolved,
            "capabilities": sorted(resolved["capabilities"]),
        },
    }


def validate_payload(
    policy: dict[str, Any],
    registry: dict[str, Any],
    manifest: dict[str, Any],
    name: str,
) -> dict[str, Any]:
    agent_id, entry = find_registration(registry, name)
    if not agent_id or not entry:
        return {
            "status": "WARNING",
            "agent": name,
            "registration_status": "unregistered",
            "effective_role": "consumer",
            "diagnostics": [
                diagnostic(
                    "WARNING",
                    "unregistered_consumer",
                    f"{name}: no registration; Consumer fallback applies",
                )
            ],
        }
    validation = validate_registration(
        policy, registry, manifest, agent_id, entry
    )
    resolved = effective_registration(policy, registry, manifest, agent_id)
    return {
        **validation,
        "effective_role": resolved["role"],
        "effective_capabilities": sorted(resolved["capabilities"]),
        "degraded": resolved["degraded"],
    }


def doctor_payload(
    policy: dict[str, Any],
    registry: dict[str, Any],
    manifest: dict[str, Any],
    name: str,
) -> dict[str, Any]:
    payload = validate_payload(policy, registry, manifest, name)
    diagnostics = list(payload.get("diagnostics", []))
    agent_id, entry = find_registration(registry, name)
    if not agent_id or not entry:
        return payload

    if policy.get("agents"):
        diagnostics.append(
            diagnostic(
                "ERROR",
                "competing_identity_source",
                "agent_governance.yaml must not retain concrete agent identities",
            )
        )

    for platform in entry.get("platforms", []):
        reference = str(platform.get("manifest_ref", ""))
        try:
            root = Path(str(resolve_manifest_ref(manifest, reference)))
        except KeyError:
            continue
        if root.exists():
            diagnostics.append(
                diagnostic(
                    "INFO",
                    "platform_root_present",
                    f"{agent_id}: {reference} exists",
                )
            )
        else:
            severity = "ERROR" if entry.get("status") == "active" else "WARNING"
            diagnostics.append(
                diagnostic(
                    severity,
                    "platform_root_missing",
                    f"{agent_id}: {reference} does not exist",
                )
            )

    access_platforms = entry.get("skill_access", {}).get("platforms", [])
    declared_platforms = {
        str(item.get("id"))
        for item in entry.get("platforms", [])
        if isinstance(item, dict)
    }
    unsupported_access = sorted(
        set(str(value) for value in access_platforms) - declared_platforms
    )
    if unsupported_access:
        diagnostics.append(
            diagnostic(
                "ERROR",
                "skill_access_platform",
                f"{agent_id}: skill access lacks platform declarations: "
                + ", ".join(unsupported_access),
            )
        )
    for platform in access_platforms:
        exposed = any(
            any(
                exposure.get("platform") == platform
                for exposure in skill.get("exposures", [])
            )
            for skill in manifest.get("skills", [])
        )
        if not exposed:
            diagnostics.append(
                diagnostic(
                    "WARNING",
                    "no_skill_exposure",
                    f"{agent_id}: no manifest skill exposure for {platform}",
                )
            )

    storage = entry.get("storage", {})
    for key in ("data_root", "cache_root"):
        value = storage.get(key)
        if value == "unconfirmed":
            diagnostics.append(
                diagnostic(
                    "WARNING",
                    "unconfirmed_storage",
                    f"{agent_id}: storage.{key} is unconfirmed",
                )
            )
        elif value and not Path(str(value)).exists():
            diagnostics.append(
                diagnostic(
                    "INFO",
                    "storage_not_materialized",
                    f"{agent_id}: {key} is declared but not currently present",
                )
            )
    if entry.get("session_store", {}).get("mode") == "unconfirmed":
        diagnostics.append(
            diagnostic(
                "WARNING",
                "unconfirmed_session_store",
                f"{agent_id}: session store boundary is unconfirmed",
            )
        )

    errors = [item for item in diagnostics if item["severity"] == "ERROR"]
    warnings = [item for item in diagnostics if item["severity"] == "WARNING"]
    return {
        **payload,
        "status": "ERROR" if errors else "WARNING" if warnings else "PASS",
        "diagnostics": diagnostics,
    }


def create_request(
    policy: dict[str, Any],
    manifest: dict[str, Any],
    *,
    agent: str,
    mode: str,
    summary: str,
    paths: list[str],
    output: str | None,
) -> dict[str, Any]:
    allowed_modes = policy.get("request_policy", {}).get("allowed_modes", [])
    if mode not in allowed_modes:
        raise ValueError(f"unsupported request mode: {mode}")
    if not paths:
        raise ValueError("at least one --path is required")

    classifications = [classify_path(policy, manifest, path) for path in paths]
    capabilities = sorted(
        {item["required_capability"] for item in classifications}
    )
    timestamp = datetime.now().astimezone()
    request_id = (
        f"REQ-{timestamp:%Y%m%d-%H%M%S}-{agent.casefold().replace('_', '-')}"
    )
    target = (
        (WORKSPACE_ROOT / output).resolve()
        if output
        else REQUEST_ROOT / f"{request_id}.md"
    )
    if not is_within(target, REQUEST_ROOT):
        raise ValueError("request output must stay under reports/agent-requests")
    if target.exists():
        raise FileExistsError(f"request already exists: {target}")

    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Agent Change Request",
        "",
        f"- Request ID: {request_id}",
        "- Status: requested",
        f"- Requested by: {agent}",
        f"- Requested mode: {mode}",
        f"- Created at: {timestamp.isoformat()}",
        f"- Summary: {summary}",
        "- Requested capabilities:",
        *[f"  - `{capability}`" for capability in capabilities],
        "- Requested paths:",
        *[
            f"  - `{item['workspace_relative'] or item['path']}` ({item['surface']})"
            for item in classifications
        ],
        "- Evidence:",
        "  - Add the missing registration, failure output, or task evidence here.",
        "- Proposed validation:",
        "  - Resolve the exact task and run its routed validation.",
        "- Structural reviewer: codex | claude | user",
        "- Decision: pending",
        "- Decision notes:",
        "",
    ]
    target.write_text("\n".join(lines), encoding="utf-8")
    return {
        "status": "CREATED",
        "request_id": request_id,
        "path": str(target),
        "capabilities": capabilities,
        "mode": mode,
    }


def canonical_hermes_guard_script() -> Path:
    source_root = load_manifest().get("workspace", {}).get("source_of_truth")
    if not source_root:
        raise ValueError("workspace.source_of_truth is required for Hermes approval")
    return (
        Path(str(source_root)).expanduser().resolve()
        / "scripts"
        / "workspace"
        / "hermes_workspace_guard.py"
    )


def inspect_hermes_guard_approval(
    *,
    config_path: Path = HERMES_CONFIG_PATH,
    allowlist_path: Path = HERMES_ALLOWLIST_PATH,
    guard_script: Path | None = None,
) -> dict[str, Any]:
    """Compatibility facade for the Hermes approval deep module."""
    guard_script = guard_script or canonical_hermes_guard_script()
    return _inspect_hermes_guard_approval(
        config_path=config_path,
        allowlist_path=allowlist_path,
        guard_script=guard_script,
        guard_events=HERMES_GUARD_EVENTS,
    )


def approve_hermes_guard(
    *,
    record_id: str | None,
    approve: bool,
    config_path: Path = HERMES_CONFIG_PATH,
    allowlist_path: Path = HERMES_ALLOWLIST_PATH,
    guard_script: Path | None = None,
) -> dict[str, Any]:
    """Compatibility facade for the Hermes approval deep module."""
    guard_script = guard_script or canonical_hermes_guard_script()

    def registration_lookup(task_id: str, operation: str) -> dict[str, Any]:
        try:
            return active_registration(task_id, operation)
        except ValueError:
            _, record = read_record(task_id)
            origin = record.get("origin")
            if not isinstance(origin, dict) or origin.get("kind") != "external_workspace":
                raise
            return active_external_registration(
                task_id,
                agent=str(origin["agent"]),
                client_root=str(origin["client_root"]),
            )

    return _approve_hermes_guard(
        record_id=record_id,
        approve=approve,
        config_path=config_path,
        allowlist_path=allowlist_path,
        guard_script=guard_script,
        registration_lookup=registration_lookup,
        guard_events=HERMES_GUARD_EVENTS,
    )


def render(payload: dict[str, Any], output_format: str) -> None:
    if output_format == "json":
        print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
        return
    if 'error' in payload:
        print(f"Error: {payload['error']}", file=sys.stderr)
        return
    if 'lease_status' in payload or 'lease' in payload or 'commit' in payload:
        print(f"Lease: {payload['status']}")
        print(f"Path: {payload['path']}")
        if 'lease_status' in payload:
            print(f"Status: {payload['lease_status']}")
        if 'commit' in payload:
            print(f"Commit: {payload['commit']}")
        return
    if "agents" in payload:
        title = "Agent Registry" if payload["agents"] and "display_name" in payload["agents"][0] else "Agent Governance"
        print(title)
        for agent in payload["agents"]:
            if "display_name" in agent:
                print(
                    f"- {agent['agent']}: {agent['status']} / "
                    f"{agent['effective_role']} ({agent['identity_kind']})"
                )
            else:
                print(
                    f"- {agent['agent']}: {agent['registration_status']} / "
                    f"{agent['role']} ({', '.join(agent['capabilities'])})"
                )
        if title == "Agent Governance":
            print("- unregistered: consumer (read, invoke, proposal only)")
        return
    if "contract" in payload or payload.get("registered") is False:
        print(f"Agent registration: {payload['status']}")
        print(f"Agent: {payload['agent']}")
        print(f"Registered: {payload.get('registered', True)}")
        effective = payload.get("effective", {})
        if effective:
            print(f"Effective role: {effective.get('role')}")
            print(f"Degraded: {effective.get('degraded')}")
        if payload.get("contract"):
            print(yaml.safe_dump(payload["contract"], sort_keys=False, allow_unicode=True).rstrip())
        return
    if "diagnostics" in payload:
        print(f"Agent validation: {payload['status']}")
        print(f"Agent: {payload['agent']}")
        print(f"Effective role: {payload.get('effective_role')}")
        for item in payload["diagnostics"]:
            print(f"- {item['severity']} [{item['code']}]: {item['message']}")
        return
    if payload.get("request_id"):
        print(f"Agent request: {payload['status']}")
        print(f"Request: {payload['request_id']}")
        print(f"Path: {payload['path']}")
        return
    if "active" in payload:
        print(f"Lease validation: {payload['status']}")
        print(f"Active: {payload['active']}")
        for error in payload["errors"]:
            print(f"- {error}")
        return
    if payload.get("operation") == "hermes_guard_approval":
        print(f"Hermes guard approval: {payload['status']}")
        if payload.get("reason"):
            print(f"Reason: {payload['reason']}")
        for update in payload.get("updates", []):
            print(
                f"- {update['event']}: {update['script_path']} "
                f"({update['script_mtime_at_approval']})"
            )
        return
    print(f"Access: {payload['status']}")
    print(f"Agent: {payload['agent']} ({payload['role']})")
    print(f"Registration: {payload.get('registration_status')}")
    print(f"Surface: {payload['surface']}")
    print(f"Required: {payload['required_capability']}")
    print(f"Reason: {payload['reason']}")
    if payload.get("next_action"):
        print(f"Next: {payload['next_action']}")


def add_lease_commands(commands: Any, *, destination: str) -> None:
    actions = commands.add_subparsers(dest=destination, required=True)
    validate = actions.add_parser('validate', help='Validate a lease.')
    validate.add_argument('lease_file')
    issue = actions.add_parser('issue', help='Issue a lease after explicit user approval.')
    issue.add_argument('--task-id', required=True)
    issue.add_argument('--session-id', required=True)
    issue.add_argument('--agent', required=True)
    issue.add_argument('--capability', required=True)
    issue.add_argument('--path', action='append', required=True)
    issue.add_argument('--hours', type=float, required=True)
    issue.add_argument('--approval', required=True, help='Exact user approval text.')
    issue.add_argument('--purpose', required=True)
    issue.add_argument('--isolation', choices=('none', 'exact_paths', 'worktree'), default='none')
    issue.add_argument('--branch')
    issue.add_argument('--worktree-path')
    issue.add_argument('--cleanup-plan', help='Approved cleanup plan digest, when applicable.')
    issue.add_argument('--private-git-tree', action='store_true', help='Scope this approved migration lease to the declared private Git metadata tree.')
    issue.add_argument('--external-client-root')
    issue.add_argument('--issuer-task-id', help='Active Codex issuer task when granting another agent.')
    issue.add_argument('--issuer-session-id', help='Session owning the Codex issuer task.')
    revoke = actions.add_parser('revoke', help='Revoke an owned lease.')
    revoke.add_argument('lease_file')
    revoke.add_argument('--task-id', required=True)
    revoke.add_argument('--session-id', required=True)
    revoke.add_argument('--agent', required=True)
    close = actions.add_parser('close-private-audit', help='Commit a finalized private task audit with its existing lease.')
    close.add_argument('lease_file')
    close.add_argument('--task-id', required=True)
    close.add_argument('--agent', required=True)
    renew_terminal = actions.add_parser('reissue-private-audit', help='Reissue an expired lease only for a finalized private audit.')
    renew_terminal.add_argument('lease_file')
    renew_terminal.add_argument('--task-id', required=True)
    renew_terminal.add_argument('--session-id', required=True)
    renew_terminal.add_argument('--agent', required=True)
    renew_terminal.add_argument('--approval', required=True)
    renew_terminal.add_argument('--hours', type=float, default=1)
    delivery = actions.add_parser('issue-delivery-audit', help='Issue a command-only lease for this active task private audit.')
    delivery.add_argument('--task-id', required=True)
    delivery.add_argument('--session-id', required=True)
    delivery.add_argument('--agent', required=True)
    delivery.add_argument('--approval', required=True)
    delivery.add_argument('--hours', type=float, default=1)
    for parser in (validate, issue, revoke, close, renew_terminal, delivery):
        parser.add_argument('--format', choices=('text', 'json'), default='text')


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect and route workspace agent authority."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    status = commands.add_parser(
        "status", help="Show effective agents and surface classes."
    )
    status.add_argument("--format", choices=("text", "json"), default="text")

    list_agents = commands.add_parser("list", help="List registration summaries.")
    list_agents.add_argument("--format", choices=("text", "json"), default="text")

    show = commands.add_parser("show", help="Show one resolved registration contract.")
    show.add_argument("agent_id")
    show.add_argument("--format", choices=("text", "json"), default="text")

    validate = commands.add_parser("validate", help="Validate one agent registration.")
    validate.add_argument("agent_id")
    validate.add_argument("--format", choices=("text", "json"), default="text")

    doctor = commands.add_parser(
        "doctor", help="Diagnose registration, policy, manifest, and storage consistency."
    )
    doctor.add_argument("agent_id")
    doctor.add_argument("--format", choices=("text", "json"), default="text")

    check = commands.add_parser(
        "check", help="Check whether an agent may read or write a path."
    )
    check.add_argument("--agent", required=True)
    check.add_argument("--operation", choices=("read", "write"), default="write")
    check.add_argument("--path", required=True)
    check.add_argument("--record-id")
    check.add_argument("--external-client-root")
    check.add_argument("--skill")
    check.add_argument("--lease")
    check.add_argument("--integration", action="store_true")
    check.add_argument("--format", choices=("text", "json"), default="text")

    request = commands.add_parser("request", help="Create a reviewable change request.")
    request.add_argument("--agent", required=True)
    request.add_argument(
        "--mode",
        choices=("review_only", "temporary_lease", "worktree"),
        default="review_only",
    )
    request.add_argument("--summary", required=True)
    request.add_argument("--path", action="append", default=[])
    request.add_argument("--output")
    request.add_argument("--format", choices=("text", "json"), default="text")

    hermes_approval = commands.add_parser(
        "approve-hermes-guard",
        help="Preview or explicitly approve the configured Hermes workspace guard hooks.",
    )
    hermes_approval.add_argument("--approve", action="store_true")
    hermes_approval.add_argument("--record-id")
    hermes_approval.add_argument("--format", choices=("text", "json"), default="text")

    lease = commands.add_parser("lease", help="Manage external capability leases.")
    add_lease_commands(lease, destination='action')
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        policy = load_yaml(POLICY_PATH)
        registry = load_registry()
        manifest = load_manifest()
        if args.command == "status":
            payload = status_payload(policy, registry, manifest)
        elif args.command == "list":
            payload = list_payload(policy, registry, manifest)
        elif args.command == "show":
            payload = show_payload(policy, registry, manifest, args.agent_id)
        elif args.command == "validate":
            payload = validate_payload(policy, registry, manifest, args.agent_id)
        elif args.command == "doctor":
            payload = doctor_payload(policy, registry, manifest, args.agent_id)
        elif args.command == "check":
            lease = load_yaml(Path(args.lease)) if args.lease else None
            registration = None
            registration_error = None
            if args.operation == "write":
                target = classify_path(policy, manifest, args.path)
                if target["surface"] == "private_todo" and not args.external_client_root:
                    # This narrowly scoped daily maintenance surface is
                    # authorized by agent/skill capability, without a TASK.
                    pass
                elif not args.record_id:
                    registration_error = "--record-id is required for a write check"
                else:
                    try:
                        if args.external_client_root:
                            registration = active_external_registration(
                                args.record_id,
                                agent=args.agent,
                                client_root=args.external_client_root,
                            )
                        else:
                            registration = active_registration(
                                args.record_id,
                                (
                                    "external_write"
                                    if (
                                        target["surface"] == "external_environment"
                                        or target.get("requires_external_write")
                                    )
                                    else "workspace_write"
                                ),
                            )
                    except ValueError as error:
                        registration_error = str(error)
            payload = check_access(
                policy,
                manifest,
                agent_name=args.agent,
                operation=args.operation,
                raw_path=args.path,
                acting_skill=args.skill,
                lease=lease,
                registry=registry,
                integration=args.integration,
            )
            if registration:
                payload["task_registration"] = registration
                if args.external_client_root and lease and ('task_id' in lease or 'session_id' in lease):
                    if lease.get('task_id') != args.record_id:
                        registration_error = 'lease task does not match the active external task'
                elif not args.external_client_root:
                    try:
                        payload = check_task_write(
                            policy, manifest, agent_name=args.agent,
                            record_id=args.record_id, raw_path=args.path,
                            acting_skill=args.skill, lease=lease, registry=registry,
                            integration=args.integration,
                        )
                    except ValueError as error:
                        registration_error = str(error)
            if registration_error:
                payload["status"] = "DENY"
                payload["reason"] = f"task registration denied: {registration_error}"
                payload["next_action"] = (
                    "Start an active task record with the required operation, "
                    "then pass it through --record-id."
                )
        elif args.command == "request":
            payload = create_request(
                policy,
                manifest,
                agent=args.agent,
                mode=args.mode,
                summary=args.summary,
                paths=args.path,
                output=args.output,
            )
        elif args.command == "approve-hermes-guard":
            payload = approve_hermes_guard(
                record_id=args.record_id,
                approve=args.approve,
            )
        elif args.command == 'lease' and args.action == 'issue':
            isolation = {'mode': args.isolation}
            if args.branch:
                isolation['branch'] = args.branch
            if args.worktree_path:
                isolation['worktree_path'] = args.worktree_path
            path, lease = issue_lease(task_id=args.task_id, session_id=args.session_id,
                                      agent=args.agent, capabilities=[args.capability], paths=args.path,
                                      hours=args.hours, approval=args.approval, purpose=args.purpose,
                                      isolation=isolation, policy=policy,
                                      extra={'cleanup_plan': args.cleanup_plan} if args.cleanup_plan else None,
                                      include_children=args.private_git_tree,
                                      external_client_root=args.external_client_root,
                                      issuer_task_id=args.issuer_task_id,
                                      issuer_session_id=args.issuer_session_id)
            payload = {'status': 'CREATED', 'path': str(path), 'lease': lease}
        elif args.command == 'lease' and args.action == 'revoke':
            revoke_issued_lease(Path(args.lease_file), task_id=args.task_id,
                                session_id=args.session_id, agent=args.agent, policy=policy)
            payload = {'status': 'PASS', 'path': args.lease_file, 'lease_status': 'revoked'}
        elif args.command == 'lease' and args.action == 'close-private-audit':
            commit = commit_terminal_private_audit(policy, manifest, registry, record_id=args.task_id,
                                                    agent=args.agent, lease_path=Path(args.lease_file))
            payload = {'status': 'PASS', 'path': args.lease_file, 'commit': commit}
        elif args.command == 'lease' and args.action == 'reissue-private-audit':
            path, lease = reissue_terminal_private_audit_lease(policy, lease_path=Path(args.lease_file),
                record_id=args.task_id, session_id=args.session_id, agent=args.agent,
                approval=args.approval, hours=args.hours)
            payload = {'status': 'CREATED', 'path': str(path), 'lease': lease}
        elif args.command == 'lease' and args.action == 'issue-delivery-audit':
            path, lease = issue_delivery_audit_lease(policy, record_id=args.task_id,
                session_id=args.session_id, agent=args.agent, approval=args.approval, hours=args.hours)
            payload = {'status': 'CREATED', 'path': str(path), 'lease': lease}
        else:
            payload = validate_lease(policy, load_yaml(Path(args.lease_file)))
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError,
            yaml.YAMLError, json.JSONDecodeError) as exc:
        payload = {"status": "ERROR", "error": str(exc)}

    render(payload, args.format)
    if payload["status"] in {"PASS", "WARNING", "ALLOW", "CREATED"}:
        return 0
    return 2 if payload["status"] == "DENY" else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Resolve agent identities and validate capability declarations."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from scripts.workspace.governance.paths import (
    absolute_path_is_within,
    is_absolute_path,
    normalize_relative,
)
from scripts.workspace.runtime import WORKSPACE_ROOT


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


def _check_identity(
    registry: dict[str, Any],
    agent_id: str,
    entry: dict[str, Any],
    diagnostics: list[dict[str, str]],
) -> None:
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


def _check_classification(
    policy: dict[str, Any],
    registry: dict[str, Any],
    agent_id: str,
    entry: dict[str, Any],
    diagnostics: list[dict[str, str]],
) -> tuple[str, str, str]:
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
    return status, role, registration_type


def _check_permissions(
    policy: dict[str, Any],
    agent_id: str,
    entry: dict[str, Any],
    role: str,
    status: str,
    diagnostics: list[dict[str, str]],
) -> None:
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


def _check_lifecycle(
    policy: dict[str, Any],
    agent_id: str,
    entry: dict[str, Any],
    status: str,
    registration_type: str,
    clock: datetime,
    diagnostics: list[dict[str, str]],
) -> None:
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


def _check_storage(
    manifest: dict[str, Any],
    agent_id: str,
    entry: dict[str, Any],
    diagnostics: list[dict[str, str]],
) -> None:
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


def _check_restrictions(
    agent_id: str,
    entry: dict[str, Any],
    status: str,
    diagnostics: list[dict[str, str]],
) -> None:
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
    _check_identity(registry, agent_id, entry, diagnostics)
    status, role, registration_type = _check_classification(policy, registry, agent_id, entry, diagnostics)
    _check_permissions(policy, agent_id, entry, role, status, diagnostics)
    _check_lifecycle(policy, agent_id, entry, status, registration_type, clock, diagnostics)
    _check_storage(manifest, agent_id, entry, diagnostics)
    _check_restrictions(agent_id, entry, status, diagnostics)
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

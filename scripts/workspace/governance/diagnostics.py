"""Read-only agent status and registration diagnostics."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from scripts.workspace.governance.registration import (
    diagnostic,
    effective_registration,
    find_registration,
    resolve_manifest_ref,
    validate_registration,
)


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

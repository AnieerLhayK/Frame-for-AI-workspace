"""Validate the lifetime, path scope and capabilities of a lease."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from scripts.workspace.governance.paths import path_matches
from scripts.workspace.governance.registration import find_registration, parse_datetime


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

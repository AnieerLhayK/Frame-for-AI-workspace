"""Evaluate a requested operation against registration, branch and lease rules."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from scripts.workspace.governance.configuration import current_git_branch, load_registry
from scripts.workspace.governance.lease_validation import lease_allows
from scripts.workspace.governance.paths import (
    absolute_path_relative_to,
    normalize_relative,
    path_matches,
)
from scripts.workspace.governance.registration import (
    effective_registration,
)
from scripts.workspace.governance.surfaces import classify_path, private_record_mapping
from scripts.workspace.runtime import WORKSPACE_ROOT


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

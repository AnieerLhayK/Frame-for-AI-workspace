"""Check authority to deliver the reviewed source and target commits."""
from __future__ import annotations

from scripts.workspace import task_record_store
from scripts.workspace.governance.configuration import load_registry
from scripts.workspace.governance.paths import (
    path_matches,
)
from scripts.workspace.governance.registration import (
    effective_registration,
)
from scripts.workspace.governance.surfaces import (
    classify_path,
)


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
                _, approving_record = task_record_store.read_record(approval.get("record_id", ""))
                if approving_record.get("owner", {}).get("agent") != "codex":
                    raise ValueError("approval TASK is not owned by Codex")
            except (ValueError, OSError):
                return {**denial, "reason": "governance approval requires a Codex-owned TASK"}
    return {"status": "ALLOW", "reason": "reviewed delivery authorized", "governance_paths": core}

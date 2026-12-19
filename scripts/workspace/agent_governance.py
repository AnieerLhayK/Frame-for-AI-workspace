from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from scripts.workspace.governance.access import check_access as check_access
from scripts.workspace.governance.actors import (
    active_external_registration as active_external_registration,
)
from scripts.workspace.governance.actors import require_task_actor as require_task_actor
from scripts.workspace.governance.audit import (
    commit_terminal_private_audit,
)
from scripts.workspace.governance.cli import build_parser, render
from scripts.workspace.governance.configuration import POLICY_PATH as POLICY_PATH
from scripts.workspace.governance.configuration import load_manifest as load_manifest
from scripts.workspace.governance.configuration import load_registry as load_registry
from scripts.workspace.governance.configuration import load_yaml as load_yaml
from scripts.workspace.governance.delivery import (
    check_managed_platform_publish as check_managed_platform_publish,
)
from scripts.workspace.governance.delivery import check_task_write as check_task_write
from scripts.workspace.governance.diagnostics import doctor_payload as doctor_payload
from scripts.workspace.governance.diagnostics import list_payload as list_payload
from scripts.workspace.governance.diagnostics import show_payload as show_payload
from scripts.workspace.governance.diagnostics import status_payload
from scripts.workspace.governance.diagnostics import validate_payload as validate_payload
from scripts.workspace.governance.hermes_approval import (
    HERMES_GUARD_EVENTS,
)
from scripts.workspace.governance.hermes_approval import (
    approve_hermes_guard as _approve_hermes_guard,
)
from scripts.workspace.governance.hermes_approval import (
    inspect_hermes_guard_approval as _inspect_hermes_guard_approval,
)
from scripts.workspace.governance.integration import check_delivery_access as check_delivery_access
from scripts.workspace.governance.lease_validation import lease_allows as lease_allows
from scripts.workspace.governance.lease_validation import validate_lease as validate_lease
from scripts.workspace.governance.leases import (
    issue_delivery_audit_lease,
    reissue_terminal_private_audit_lease,
)
from scripts.workspace.governance.leases import issue_lease as issue_lease
from scripts.workspace.governance.leases import revoke_issued_lease as revoke_issued_lease
from scripts.workspace.governance.paths import absolute_path_is_within as absolute_path_is_within
from scripts.workspace.governance.paths import is_absolute_path as is_absolute_path
from scripts.workspace.governance.paths import (
    is_within,
)
from scripts.workspace.governance.paths import normalize_relative as normalize_relative
from scripts.workspace.governance.registration import (
    effective_registration as effective_registration,
)
from scripts.workspace.governance.registration import find_registration as find_registration
from scripts.workspace.governance.registration import validate_registration as validate_registration
from scripts.workspace.governance.surfaces import classify_path as classify_path
from scripts.workspace.runtime import WORKSPACE_ROOT
from scripts.workspace.task_record_store import active_registration, read_record

REQUEST_ROOT = WORKSPACE_ROOT / "reports" / "agent-requests"
HERMES_HOME = Path(os.environ.get("HERMES_HOME", r"${DATA_ROOT}/hermes"))
HERMES_CONFIG_PATH = HERMES_HOME / "config.yaml"
HERMES_ALLOWLIST_PATH = HERMES_HOME / "shell-hooks-allowlist.json"
HERMES_GUARD_SCRIPT = WORKSPACE_ROOT / "scripts" / "workspace" / "hermes_workspace_guard.py"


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
        "- Structural reviewer: codex | user",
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
    if payload["status"] in {"PASS", "WARNING", "ALLOW", "CREATED", "APPROVED"}:
        return 0
    return 2 if payload["status"] == "DENY" else 1


if __name__ == "__main__":
    raise SystemExit(main())

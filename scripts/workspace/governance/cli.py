"""Governance command grammar and terminal presentation."""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import yaml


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

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Sequence

from scripts.workspace.plan_change_surface import resolve_task
from scripts.workspace.task_records import (
    active_external_registration,
    active_registration,
)
from scripts.workspace.verify_change_scope import WORKSPACE_ROOT, verify_changes

CommandRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def registration_scopes(registration: dict[str, Any], record_id: str) -> list[str]:
    scopes = [registration["path"]]
    from scripts.workspace import task_record_store, task_records
    record_path = Path(registration["path"])
    if task_records.PRIVATE_STORAGE_ACTIVE and record_path.is_absolute() and record_path.resolve().is_relative_to(task_record_store.RECORD_ROOT.resolve()):
        from scripts.workspace.task_records import private_review_receipt_path
        scopes.append(private_review_receipt_path(record_id).relative_to(WORKSPACE_ROOT).as_posix())
    return scopes


def run_command(arguments: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(arguments),
        cwd=WORKSPACE_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def path_batches(paths: Sequence[str], limit: int = 6000) -> list[list[str]]:
    """Keep Git path arguments within Windows command-line limits."""
    batches: list[list[str]] = []
    current: list[str] = []
    size = 0
    for path in paths:
        cost = len(path) + 4
        if current and size + cost > limit:
            batches.append(current)
            current, size = [], 0
        current.append(path)
        size += cost
    if current:
        batches.append(current)
    return batches


def batch_member_metadata(record_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read historical attribution only; never return an active write permit."""
    from scripts.workspace.task_records import read_record, validate_record

    record_path, record = read_record(record_id)
    if record.get("status") == "in_progress":
        return active_registration(record_id, "workspace_write", allow_external_origin=True), record
    errors = validate_record(record)
    if errors:
        raise ValueError(f"invalid batch TASK {record_id}: {'; '.join(errors)}")
    if record.get("task_id") != record_id or record.get("status") != "successful":
        raise ValueError("batch TASK must be active or successfully completed")
    ended_at = record.get("ended_at")
    if not isinstance(ended_at, str) or not ended_at:
        raise ValueError("completed batch TASK requires ended_at")
    try:
        datetime.fromisoformat(ended_at.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("completed batch TASK requires valid ended_at") from error
    if "workspace_write" not in (record.get("registration") or {}).get("operations", []):
        raise ValueError("batch TASK must declare workspace_write")
    record_path = Path(record_path)
    if record_path.is_absolute() and record_path.is_relative_to(WORKSPACE_ROOT):
        record_path = record_path.relative_to(WORKSPACE_ROOT)
    return {"task_type": record.get("task_type"), "git_baseline": record.get("git_baseline"),
            "path": record_path.as_posix()}, record


def load_worktree_leases(paths: Sequence[Path], record_id: str, owner: dict[str, Any]) -> list[dict[str, Any]]:
    from scripts.workspace.governance import configuration, lease_validation

    if not owner.get("agent") or not owner.get("session_id"):
        raise ValueError("worktree lease verification requires a TASK with a Workspace session owner")
    policy = configuration.load_yaml(configuration.POLICY_PATH)
    store = Path(policy["lease_policy"]["external_store"]).resolve(strict=True)
    leases = []
    for path in paths:
        if not path.is_absolute() or path.parent != store or path.resolve() != path or path.suffix != ".json":
            raise ValueError("supply an absolute lease file in the registered lease store")
        lease = configuration.load_yaml(path)
        if (lease.get("lease_id") != path.stem
                or lease.get("task_id") != record_id
                or lease.get("agent") != owner["agent"]
                or lease.get("session_id") != owner["session_id"]):
            raise ValueError("lease must belong to the active TASK, actor and session")
        validation = lease_validation.validate_lease(policy, lease)
        if not validation["active"]:
            raise ValueError("lease is inactive or invalid: " + "; ".join(validation["errors"]))
        if lease.get("isolation", {}).get("mode") != "worktree":
            raise ValueError("workflow check accepts only isolated worktree leases")
        leases.append(lease)
    return leases


def check_workflow(
    task_id: str,
    bindings: list[str],
    *,
    record_id: str | None = None,
    include_staged: bool = True,
    include_untracked: bool = True,
    agent_id: str | None = None,
    acting_skill: str | None = None,
    external_client_root: str | None = None,
    include_committed: bool = False,
    coordinated_paths: Sequence[str] = (),
    batch_task_ids: Sequence[str] = (),
    lease_files: Sequence[Path] = (),
    command_runner: CommandRunner = run_command,
) -> dict[str, Any]:
    task = resolve_task(task_id, bindings)
    registration: dict[str, Any] | None = None
    registration_error: str | None = None
    write_leases: list[dict[str, Any]] = []
    if record_id:
        try:
            registration = active_registration(
                record_id, "workspace_write", allow_external_origin=True,
                expected_task_type=task_id, expected_bindings=bindings,
            )
            from scripts.workspace.governance.configuration import load_registry
            from scripts.workspace.governance.registration import find_registration
            from scripts.workspace.task_records import read_record
            _, owned_record = read_record(record_id)
            owner_agent = (owned_record.get("owner") or owned_record.get("origin") or {}).get("agent")
            if owner_agent:
                if agent_id and find_registration(load_registry(), agent_id)[0] != owner_agent:
                    raise ValueError("workflow actor does not match TASK owner")
                agent_id = owner_agent
            origin = registration.get("origin")
            if isinstance(origin, dict) and origin.get("kind") == "external_workspace":
                if not agent_id or not external_client_root:
                    raise ValueError(
                        "external task records require both --agent and "
                        "--external-client-root"
                    )
                registration = active_external_registration(
                    record_id,
                    agent=agent_id,
                    client_root=external_client_root,
                )
            if lease_files:
                write_leases = load_worktree_leases(lease_files, record_id, owned_record.get("owner") or {})
        except ValueError as error:
            registration_error = str(error)
    else:
        registration_error = "--record-id is required for a mutating workspace task"
    batch_owners = []
    baseline = registration.get("git_baseline") if registration else None
    if batch_task_ids:
        if not include_committed or not baseline:
            raise ValueError("batch validation requires --include-committed and a TASK baseline")
        bases = [baseline["head_commit"]]
        for batch_id in sorted(set(batch_task_ids)):
            member, member_record = batch_member_metadata(batch_id)
            owner = member_record.get("owner") or member_record.get("origin") or {}
            if not owner.get("agent") or not member.get("git_baseline"):
                raise ValueError("batch TASK requires recorded agent ownership and Git baseline")
            if member["git_baseline"]["branch"] != baseline["branch"]:
                raise ValueError("batch TASKs must share the same development branch")
            member_bindings = owner.get("bindings")
            if not isinstance(member_bindings, list) or any(
                not isinstance(value, str) or not value for value in member_bindings
            ):
                raise ValueError("batch TASK requires recorded string bindings; renew legacy registration")
            member_task = resolve_task(member["task_type"], member_bindings)
            batch_owners.append({"task_id": batch_id, "agent": owner["agent"],
                                 "write_scope": [*member_task["context"]["write_scope"], *registration_scopes(member, batch_id)]})
            bases.append(member["git_baseline"]["head_commit"])
        common = command_runner(["git", "merge-base", "--octopus", *bases])
        if common.returncode or not common.stdout.strip():
            raise ValueError("cannot resolve a shared batch baseline")
        baseline = {**baseline, "head_commit": common.stdout.strip()}
    verification = verify_changes(
        task_id,
        bindings,
        include_staged=include_staged,
        include_untracked=include_untracked,
        agent_id=agent_id,
        acting_skill=acting_skill,
        task_resolver=lambda *_: task,
        additional_write_scope=registration_scopes(registration, record_id) if registration and record_id else [],
        git_baseline=baseline,
        warn_on_missing_baseline=bool(registration) and not registration.get("git_baseline"),
        include_committed=include_committed,
        coordinated_paths=coordinated_paths,
        batch_owners=batch_owners,
        write_leases=write_leases,
    )
    actual_paths = [item["path"] for item in verification.get("actual_changes", [])]
    if registration and registration.get("git_baseline") is not None:
        diff_checks = []
        for batch in path_batches(actual_paths):
            diff_checks.append(
                command_runner(["git", "diff", "--check", "--", *batch])
            )
            if include_staged:
                diff_checks.append(
                    command_runner(
                        ["git", "diff", "--cached", "--check", "--", *batch]
                    )
                )
    else:
        diff_checks = [command_runner(["git", "diff", "--check"])]
        if include_staged:
            diff_checks.append(
                command_runner(["git", "diff", "--cached", "--check"])
            )
    if include_committed and registration and registration.get("git_baseline"):
        diff_checks.append(command_runner([
            "git", "diff", "--check", baseline["head_commit"], "HEAD"
        ]))
    diff_check_passed = all(check.returncode == 0 for check in diff_checks)
    diff_check_output = "\n".join(
        output
        for check in diff_checks
        if (output := (check.stdout.strip() or check.stderr.strip()))
    )

    errors = list(verification.get("errors", []))
    warnings = list(verification.get("warnings", []))
    if registration_error:
        errors.append(registration_error)
    if not diff_check_passed:
        errors.append(
            diff_check_output or "git diff --check failed"
        )

    status = "ERROR" if errors else "WARNING" if warnings else "PASS"
    actual_changes = verification.get("actual_changes", [])
    return {
        "status": status,
        "task_id": task_id,
        "record_id": record_id,
        "registration": registration,
        "branch": verification.get("branch"),
        "agent_id": agent_id,
        "acting_skill": acting_skill,
        "external_client_root": external_client_root,
        "risk_level": verification.get("risk_level", "normal"),
        "risk_reasons": verification.get("risk_reasons", []),
        "affected_surfaces": verification.get("affected_surfaces", []),
        "confirmation_required": verification.get(
            "confirmation_required", False
        ),
        "worktree_recommended": verification.get(
            "worktree_recommended", False
        ),
        "scope_verification": verification,
        "diff_check": {
            "status": "PASS" if diff_check_passed else "ERROR",
            "output": diff_check_output,
        },
        "validation_commands": task["context"].get("validation", []),
        "validation_commands_executed": False,
        "actual_change_count": len(actual_changes),
        "ready_to_commit": status == "PASS" and bool(actual_changes),
        "warnings": warnings,
        "errors": errors,
        "next_steps": (
            verification["recommended_next_steps"]
            if status == "ERROR"
            else [
                "Run only the task validation commands relevant to the change.",
                "Inspect git diff before staging or committing.",
                (
                    "Use existing authorization and the standing Git delivery policy; obtain confirmation for other destructive, migration, "
                    "external-environment, projection, or history-rewrite operations."
                ),
            ]
        ),
        "actions_performed": [
            "resolved task context",
            "read Git change state",
            "verified task write scope",
            "ran git diff --check",
            "checked active task registration",
        ],
        "write_actions_performed": [],
    }


def render_text(payload: dict[str, Any]) -> None:
    print(f"Workflow check: {payload['status']}")
    print(f"Task: {payload['task_id']}")
    print(f"Task record: {payload.get('record_id') or 'missing'}")
    print(f"Branch: {payload['branch']}")
    if payload.get("agent_id"):
        print(f"Agent: {payload['agent_id']}")
    if payload.get("acting_skill"):
        print(f"Acting skill: {payload['acting_skill']}")
    print(f"Risk: {payload['risk_level']}")
    print(f"Confirmation required: {payload['confirmation_required']}")
    print(f"Worktree recommended: {payload['worktree_recommended']}")
    print(f"Scope verification: {payload['scope_verification']['status']}")
    print(f"Git diff check: {payload['diff_check']['status']}")
    print(f"Actual changes: {payload['actual_change_count']}")
    print(f"Ready to commit: {payload['ready_to_commit']}")
    print("Task validation commands (not executed):")
    for command in payload["validation_commands"]:
        print(f"  - {command}")
    for warning in payload["warnings"]:
        print(f"WARNING: {warning}")
    for error in payload["errors"]:
        print(f"ERROR: {error}")
    print("Next:")
    for step in payload["next_steps"]:
        print(f"  - {step}")
    print("No files or Git state were modified.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a read-only pre-commit workflow check for one task."
    )
    parser.add_argument("task_id")
    parser.add_argument("--record-id", required=True)
    parser.add_argument("--bind", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--agent")
    parser.add_argument("--skill")
    parser.add_argument("--external-client-root")
    parser.add_argument("--lease", type=Path, action="append", default=[],
                        help="Absolute active lease file for this TASK and isolated worktree, repeatable.")
    parser.add_argument("--include-committed", action="store_true", help="Verify all changes since the TASK baseline, requiring fast-forward history.")
    parser.add_argument("--coordinated-path", action="append", default=[], help="Exact already-dirty file whose concurrent edits were coordinated.")
    parser.add_argument("--batch-task", action="append", default=[], help="Attribute an explicitly coordinated batch to active or successfully completed TASK scopes and owners; grants no write authority.")
    parser.add_argument(
        "--include-staged",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    parser.add_argument(
        "--include-untracked",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        payload = check_workflow(
            args.task_id,
            args.bind,
            record_id=args.record_id,
            include_staged=args.include_staged,
            include_untracked=args.include_untracked,
            agent_id=args.agent,
            acting_skill=args.skill,
            external_client_root=args.external_client_root,
            include_committed=args.include_committed,
            coordinated_paths=args.coordinated_path,
            batch_task_ids=args.batch_task,
            lease_files=args.lease,
        )
    except (RuntimeError, KeyError, OSError, ValueError) as exc:
        payload = {
            "status": "ERROR",
            "task_id": args.task_id,
            "error": str(exc),
            "write_actions_performed": [],
        }

    if args.format == "json":
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    elif "error" in payload:
        print("Workflow check: ERROR")
        print(f"Task: {payload['task_id']}")
        print(f"ERROR: {payload['error']}")
        print("No files or Git state were modified.")
    else:
        render_text(payload)

    if payload["status"] == "ERROR":
        return 1
    if payload["status"] == "WARNING" and args.strict:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

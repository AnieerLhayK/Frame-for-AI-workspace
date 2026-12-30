"""Translate parsed CLI flags into child process argument lists."""
import argparse
import sys
from pathlib import Path

from scripts.workspace.runtime import WORKSPACE_ROOT, powershell_executable


def bootstrap_command(args: argparse.Namespace) -> list[str]:
    start_path = str(Path(args.start).resolve())
    command = [
        sys.executable,
        "-m", "scripts.workspace.bootstrap_workspace",
        "--start",
        start_path,
        "--max-parent-depth",
        str(args.max_parent_depth),
    ]
    if args.print_json:
        command.append("--print-json")
    return command


def health_command(args: argparse.Namespace) -> list[str]:
    command = [sys.executable, "-m", "scripts.workspace.workspace_health"]
    if args.with_tests:
        command.append("--with-tests")
    command.extend(["--format", args.format])
    return command


def summary_command(args: argparse.Namespace) -> list[str]:
    return (
        [
            sys.executable,
            "-m", "scripts.workspace.workspace_summary",
            "--recent",
            str(max(1, args.recent)),
            "--format",
            args.format,
        ]
    )


def sessions_command(args: argparse.Namespace) -> list[str]:
    command = [
        sys.executable,
        "-m", "scripts.workspace.session_continuity",
        "--format",
        args.format,
    ]
    if args.migration_id:
        command.extend(["--migration-id", args.migration_id])
    return command


def agent_command(args: argparse.Namespace) -> list[str]:
    command = [
        sys.executable,
        "-m", "scripts.workspace.agent_governance",
        args.action,
    ]
    if args.action == "check":
        command.extend(
            [
                "--agent",
                args.agent,
                "--operation",
                args.operation,
                "--path",
                args.path,
            ]
        )
        if args.record_id:
            command.extend(["--record-id", args.record_id])
        if args.external_client_root:
            command.extend(["--external-client-root", args.external_client_root])
        if args.skill:
            command.extend(["--skill", args.skill])
        if args.lease:
            command.extend(["--lease", args.lease])
        if args.integration:
            command.append("--integration")
    elif args.action == "request":
        command.extend(
            [
                "--agent",
                args.agent,
                "--mode",
                args.mode,
                "--summary",
                args.summary,
            ]
        )
        for path in args.path:
            command.extend(["--path", path])
        if args.output:
            command.extend(["--output", args.output])
    elif args.action == "approve-hermes-guard":
        if args.approve:
            command.append("--approve")
        if args.record_id:
            command.extend(["--record-id", args.record_id])
    elif args.action in {"show", "validate", "doctor"}:
        command.append(args.agent_id)
    elif args.action == "lease":
        command.append(args.lease_action)
        if args.lease_action in ('validate', 'revoke', 'close-private-audit', 'reissue-private-audit'):
            command.append(args.lease_file)
        if args.lease_action in ('issue', 'revoke', 'reissue-private-audit', 'issue-delivery-audit'):
            for flag, value in (('--task-id', args.task_id), ('--session-id', args.session_id), ('--agent', args.agent)):
                command.extend([flag, value])
        if args.lease_action == 'close-private-audit':
            command.extend(['--task-id', args.task_id, '--agent', args.agent])
        if args.lease_action in ('reissue-private-audit', 'issue-delivery-audit'):
            command.extend(['--approval', args.approval, '--hours', str(args.hours)])
        if args.lease_action == 'issue':
            for flag, value in (('--capability', args.capability), ('--hours', str(args.hours)),
                                ('--approval', args.approval), ('--purpose', args.purpose),
                                ('--isolation', args.isolation)):
                command.extend([flag, value])
            for path in args.path:
                command.extend(['--path', path])
            if args.branch:
                command.extend(['--branch', args.branch])
            if args.worktree_path:
                command.extend(['--worktree-path', args.worktree_path])
            if args.cleanup_plan:
                command.extend(['--cleanup-plan', args.cleanup_plan])
            if args.private_git_tree:
                command.append('--private-git-tree')
            if args.external_client_root:
                command.extend(['--external-client-root', args.external_client_root])
            if args.issuer_task_id:
                command.extend(['--issuer-task-id', args.issuer_task_id])
            if args.issuer_session_id:
                command.extend(['--issuer-session-id', args.issuer_session_id])
    command.extend(["--format", args.format])
    return command


def skill_command(args: argparse.Namespace) -> list[str]:
    command = [
        sys.executable,
        "-m", "scripts.workspace.skill_lifecycle",
        args.action,
    ]
    if args.action == "init":
        command.extend(
            [
                args.skill_id,
                "--source-path",
                args.source_path,
                "--description",
                args.description,
            ]
        )
    elif args.action == "validate":
        command.append(args.target)
    elif args.action == "list":
        if args.platform:
            command.extend(["--platform", args.platform])
    elif args.action == "dsh-preview":
        pass
    elif args.action == "dsh-sync":
        if args.apply:
            command.append('--apply')
        for flag, value in (('--overwrite', args.overwrite), ('--skill', args.skill), ('--record-id', args.record_id), ('--agent', args.agent), ('--lease', args.lease)):
            if value:
                command.extend([flag, value])
    else:
        command.append(args.skill_id)
        if args.platform:
            command.extend(["--platform", args.platform])
        if args.apply:
            command.append("--apply")
    command.extend(["--format", args.format])
    return command


def launcher_command(args: argparse.Namespace) -> list[str]:
    command = [
        sys.executable,
        "-m", "scripts.workspace.workspace_launcher",
        args.action,
        "--format",
        args.format,
    ]
    if args.install_dir:
        command.extend(["--install-dir", args.install_dir])
    if args.dry_run:
        command.append("--dry-run")
    return command


def failure_command(args: argparse.Namespace) -> list[str]:
    command = [
        sys.executable,
        "-m", "scripts.workspace.failure_check",
        args.task_id,
        "--format",
        args.format,
    ]
    for binding in args.bind:
        command.extend(["--bind", binding])
    if args.include_optional:
        command.append("--include-optional")
    return command


def validate_command(args: argparse.Namespace) -> list[str]:
    if args.target in {"manifest", "protocols"}:
        command = [sys.executable, "-m", f"scripts.validation.validate_{args.target}"]
        if args.check:
            command.append("--check")
        return command
    if args.target == "runtime-loop":
        command = [sys.executable, "-m", "scripts.validation.validate_runtime_loop"]
        if args.strict:
            command.append("--strict")
        return command
    if args.target == "future-register":
        return [sys.executable, "-m", "scripts.validation.validate_future_register"]
    if args.target == "project-context":
        return [sys.executable, "-m", "scripts.validation.validate_project_context"]
    command = [
        powershell_executable(),
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(WORKSPACE_ROOT / "scripts" / "validation" / "check_links.ps1"),
    ]
    if args.manifest_path:
        command.extend(["-ManifestPath", args.manifest_path])
    return command


def knowledge_command(args: argparse.Namespace) -> list[str]:
    if args.action == "trigger":
        return [sys.executable, "-m", "scripts.workspace.task_records", "trigger", args.mode]
    if args.action == "harness-check":
        command = [sys.executable, "-m", "scripts.workspace.harness_library", "check"]
        if args.baseline:
            command.extend(["--baseline", args.baseline])
        if args.online:
            command.append("--online")
        command.extend(["--format", args.format])
        return command
    if args.action.startswith("harness-"):
        command = [sys.executable, "-m", "scripts.workspace.harness_library",
                   args.action.removeprefix("harness-"), "--format", "json"]
        for field in ("version", "task", "reviewer", "reason", "lesson"):
            if getattr(args, field, None) is not None:
                command.append(f"--{field}={getattr(args, field)}")
        return command
    command = [sys.executable, "-m", "scripts.workspace.knowledge_registry"]
    if args.action == "list":
        command.append("--list")
    elif args.action == "validate":
        command.append("--validate")
    command.extend(["--format", args.format])
    return command


def records_command(args: argparse.Namespace) -> list[str]:
    return [sys.executable, "-m", "scripts.workspace.task_records", *args.args]


def plans_command(args: argparse.Namespace) -> list[str]:
    return [sys.executable, "-m", "scripts.workspace.task_plans", *args.args]


def merge_command(args: argparse.Namespace) -> list[str]:
    command = [sys.executable, "-m", "scripts.workspace.merge_safety", args.target, "--head", args.head, "--strategy", args.strategy, "--format", args.format]
    if args.agent:
        command.extend(["--agent", args.agent])
    if args.record_id:
        command.extend(["--record-id", args.record_id])
    return command


def publish_command(args: argparse.Namespace) -> list[str]:
    command = [sys.executable, "-m", "scripts.publishing.sync_public_projections"]
    if args.list:
        command.extend(["--list", "--format", args.format])
        return command
    if args.record_id:
        command.extend(["--record-id", args.record_id])
    command.extend(["--agent", args.agent])
    for target in args.target:
        command.extend(["--publisher", target])
    if args.push:
        command.append("--push")
    elif args.preview:
        command.append("--preview")
    elif args.dry_run:
        command.append("--dry-run")
    if args.skip_tests:
        command.append("--skip-tests")
    if args.force_dirty:
        command.append("--force-dirty")
    return command


def changes_command(args: argparse.Namespace) -> list[str]:
    if args.action == "verify":
        command = [
            sys.executable,
            "-m", "scripts.workspace.verify_change_scope",
            args.task_id,
            "--format",
            args.format,
        ]
        for binding in args.bind:
            command.extend(["--bind", binding])
        if args.strict:
            command.append("--strict")
        if args.agent:
            command.extend(["--agent", args.agent])
        if args.skill:
            command.extend(["--skill", args.skill])
        if not args.include_staged:
            command.append("--no-include-staged")
        if not args.include_untracked:
            command.append("--no-include-untracked")
        return command
    command = [
        sys.executable,
        "-m", "scripts.workspace.plan_change_surface",
        args.task_id,
        "--intent",
        args.intent,
        "--format",
        args.format,
    ]
    if args.goal:
        command.extend(["--goal", args.goal])
    for binding in args.bind:
        command.extend(["--bind", binding])
    for option in args.option:
        command.extend(["--option", option])
    return command


def workflow_command(args: argparse.Namespace) -> list[str]:
    command = [
        sys.executable,
        "-m", "scripts.workspace.workflow_check",
        args.task_id,
        "--record-id",
        args.record_id,
        "--format",
        args.format,
    ]
    for binding in args.bind:
        command.extend(["--bind", binding])
    if args.include_committed:
        command.append("--include-committed")
    for path in args.coordinated_path:
        command.extend(["--coordinated-path", path])
    for record_id in args.batch_task:
        command.extend(["--batch-task", record_id])
    for lease in args.lease:
        command.extend(["--lease", lease])
    if args.strict:
        command.append("--strict")
    if args.agent:
        command.extend(["--agent", args.agent])
    if args.skill:
        command.extend(["--skill", args.skill])
    if args.external_client_root:
        command.extend(["--external-client-root", args.external_client_root])
    if not args.include_staged:
        command.append("--no-include-staged")
    if not args.include_untracked:
        command.append("--no-include-untracked")
    return command


def explain_command(args: argparse.Namespace) -> list[str]:
    output_format = args.format or args.global_format or "text"
    command = [
        sys.executable,
        "-m", "scripts.workspace.workspace_explain",
        "--format",
        output_format,
        args.action,
    ]
    if args.action == "path":
        command.append(args.path)
    else:
        command.append(args.name)
    return command


def far_browse_command(args: argparse.Namespace) -> list[str]:
    command = [
        sys.executable,
        "-m", "scripts.publishing.launch_projection_dashboard",
        "--theme", args.theme,
    ]
    if args.demo:
        command.append("--demo")
    if args.record_id:
        command.extend(["--record-id", args.record_id])
    return command


COMMANDS = {
    "bootstrap": bootstrap_command,
    "health": health_command,
    "summary": summary_command,
    "far-browse": far_browse_command,
    "sessions": sessions_command,
    "agent": agent_command,
    "skill": skill_command,
    "launcher": launcher_command,
    "failure": failure_command,
    "validate": validate_command,
    "knowledge": knowledge_command,
    "records": records_command,
    "plans": plans_command,
    "merge": merge_command,
    "publish": publish_command,
    "changes": changes_command,
    "workflow": workflow_command,
    "explain": explain_command,
}

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Sequence

from scripts.workspace.runtime import WORKSPACE_ROOT
from scripts.workspace.agent_governance import add_lease_commands


def powershell_executable() -> str:
    """Return the preferred PowerShell executable.

    Keep the lookup local as part of the legacy module's public surface: callers
    and existing tests historically patched ``scripts.workspace_cli.shutil``.
    """
    return shutil.which("powershell.exe") or shutil.which("pwsh") or "powershell.exe"


def run_command(command: Sequence[str]) -> int:
    return subprocess.run(list(command), cwd=WORKSPACE_ROOT, check=False).returncode


def resolver_command(args: argparse.Namespace, *, strict_budget: bool = False) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "scripts.workspace.resolve_task_context",
    ]

    if args.action == "list":
        command.append("--list")
    elif args.action == "resolve":
        command.append(args.task_id)
    else:
        raise ValueError(f"Unsupported resolver action: {args.action}")

    command.extend(["--format", args.format])
    for binding in getattr(args, "bind", []):
        command.extend(["--bind", binding])
    if getattr(args, "include_optional", False):
        command.append("--include-optional")
    if getattr(args, "no_token_count", False):
        command.append("--no-token-count")
    if strict_budget or getattr(args, "strict_budget", False):
        command.append("--strict-budget")
    if getattr(args, "encoding", None):
        command.extend(["--encoding", args.encoding])
    return command


def add_output_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--format", choices=("text", "json"), default="text")


def add_resolution_options(parser: argparse.ArgumentParser) -> None:
    add_output_options(parser)
    parser.add_argument("--bind", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument("--include-optional", action="store_true")
    parser.add_argument("--no-token-count", action="store_true")
    parser.add_argument("--strict-budget", action="store_true")
    parser.add_argument("--encoding")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="workspace",
        description=(
            "Unified workspace maintenance console. Use it to discover task context, "
            "check health, inspect reports, and verify change scope before commits."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Common flows:\n"
            "  workspace summary\n"
            "      Show version, Git state, inventory, and recent governance.\n"
            "  workspace health [--with-tests]\n"
            "      Check live workspace health; tests are optional for speed.\n"
            "  workspace task list\n"
            "      Browse registered task ids by area.\n"
            "  workspace task resolve <task-id> [--bind name=value]\n"
            "      Show required context, write scope, validation, and token budget.\n"
            "  workspace preflight <task-id> [--bind name=value]\n"
            "      Resolve a task and fail when the required context budget is too high.\n"
            "  workspace records start --task-type <task-id> --operation workspace_write\n"
            "      Register a task before its first workspace mutation.\n"
            "  workspace knowledge list\n"
            "      List registered knowledge topics.\n"
            "  workspace explain path scripts/workspace/workspace_cli.py\n"
            "      Explain a path's layer, related tasks, topics, and likely tests.\n"
            "  workspace workflow check <task-id> --record-id TASK-YYYYMMDD-001\n"
            "      Verify registered work and current Git changes before finalization.\n"
            "Use `workspace <command> --help` and then "
            "`workspace <command> <subcommand> --help` for details."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)

    task_parser = commands.add_parser("task", help="List or resolve registered tasks.")
    task_commands = task_parser.add_subparsers(dest="action", required=True)
    task_list = task_commands.add_parser("list", help="List exact task ids.")
    add_output_options(task_list)
    task_resolve = task_commands.add_parser("resolve", help="Resolve bounded task context.")
    task_resolve.add_argument("task_id")
    add_resolution_options(task_resolve)

    preflight = commands.add_parser(
        "preflight",
        help="Resolve a task and fail when its token budget is not PASS.",
    )
    preflight.set_defaults(action="resolve")
    preflight.add_argument("task_id")
    add_resolution_options(preflight)

    bootstrap = commands.add_parser(
        "bootstrap",
        help="Discover workspace_manifest.yaml by bounded parent lookup.",
    )
    bootstrap.add_argument("--start", default=".")
    bootstrap.add_argument("--max-parent-depth", type=int, default=8)
    bootstrap.add_argument("--print-json", action="store_true")

    health = commands.add_parser(
        "health",
        help="Run live read-only workspace health checks.",
    )
    health.add_argument("--with-tests", action="store_true")
    health.add_argument("--format", choices=("text", "json"), default="text")

    summary = commands.add_parser(
        "summary",
        help="Show live workspace version and governance facts.",
    )
    summary.add_argument("--recent", type=int, default=5)
    summary.add_argument("--format", choices=("text", "json"), default="text")

    merge = commands.add_parser("merge", help="Run conservative read-only merge preflight.")
    merge.add_argument("target")
    merge.add_argument("--head", default="HEAD")
    merge.add_argument("--agent")
    merge.add_argument("--record-id")
    merge.add_argument("--strategy", choices=("ff-only", "merge-commit"), default="ff-only")
    merge.add_argument("--format", choices=("text", "json"), default="text")

    records = commands.add_parser("records", help="Create, finalize, inspect, and summarize task outcomes.")
    records.add_argument("args", nargs=argparse.REMAINDER)

    plans = commands.add_parser("plans", help="Manage local PLAN records.")
    plans.add_argument("args", nargs=argparse.REMAINDER)

    sessions = commands.add_parser("sessions", help="Audit conversation continuity after path migrations.")
    session_commands = sessions.add_subparsers(dest="action", required=True)
    session_audit = session_commands.add_parser(
        "audit",
        help="Verify live Claude/OpenCode sessions and external migration backups.",
    )
    session_audit.add_argument("--migration-id")
    session_audit.add_argument("--format", choices=("text", "json"), default="text")

    agent = commands.add_parser(
        "agent",
        help="Inspect agent authority, create change requests, or validate leases.",
    )
    agent_commands = agent.add_subparsers(dest="action", required=True)
    agent_status = agent_commands.add_parser("status", help="Show agent roles and surface classes.")
    agent_status.add_argument("--format", choices=("text", "json"), default="text")
    agent_list = agent_commands.add_parser("list", help="List agent registration summaries.")
    agent_list.add_argument("--format", choices=("text", "json"), default="text")
    agent_show = agent_commands.add_parser("show", help="Show one resolved agent registration.")
    agent_show.add_argument("agent_id")
    agent_show.add_argument("--format", choices=("text", "json"), default="text")
    agent_validate = agent_commands.add_parser("validate", help="Validate one agent registration.")
    agent_validate.add_argument("agent_id")
    agent_validate.add_argument("--format", choices=("text", "json"), default="text")
    agent_doctor = agent_commands.add_parser(
        "doctor",
        help="Diagnose agent registry, policy, manifest, platform, and storage consistency.",
    )
    agent_doctor.add_argument("agent_id")
    agent_doctor.add_argument("--format", choices=("text", "json"), default="text")
    agent_check = agent_commands.add_parser("check", help="Check an agent operation against one path.")
    agent_check.add_argument("--agent", required=True)
    agent_check.add_argument("--operation", choices=("read", "write"), default="write")
    agent_check.add_argument("--path", required=True)
    agent_check.add_argument("--record-id")
    agent_check.add_argument("--external-client-root")
    agent_check.add_argument("--skill")
    agent_check.add_argument("--lease")
    agent_check.add_argument("--integration", action="store_true")
    agent_check.add_argument("--format", choices=("text", "json"), default="text")
    agent_request = agent_commands.add_parser("request", help="Create a reviewable change request.")
    agent_request.add_argument("--agent", required=True)
    agent_request.add_argument(
        "--mode",
        choices=("review_only", "temporary_lease", "worktree"),
        default="review_only",
    )
    agent_request.add_argument("--summary", required=True)
    agent_request.add_argument("--path", action="append", default=[])
    agent_request.add_argument("--output")
    agent_request.add_argument("--format", choices=("text", "json"), default="text")
    agent_hermes_approval = agent_commands.add_parser(
        "approve-hermes-guard",
        help="Preview or explicitly approve the configured Hermes workspace guard hooks.",
    )
    agent_hermes_approval.add_argument("--approve", action="store_true")
    agent_hermes_approval.add_argument("--record-id")
    agent_hermes_approval.add_argument("--format", choices=("text", "json"), default="text")
    agent_lease = agent_commands.add_parser("lease", help="Manage temporary capability leases.")
    add_lease_commands(agent_lease, destination='lease_action')

    skill = commands.add_parser("skill", help="Create, inspect, validate, or expose skills.")
    skill_commands = skill.add_subparsers(dest="action", required=True)
    skill_init = skill_commands.add_parser("init", help="Create an unregistered skill source scaffold.")
    skill_init.add_argument("skill_id")
    skill_init.add_argument("--source-path", required=True)
    skill_init.add_argument("--description", required=True)
    skill_init.add_argument("--format", choices=("text", "json"), default="text")
    skill_validate = skill_commands.add_parser("validate", help="Validate a registered id or source path.")
    skill_validate.add_argument("target")
    skill_validate.add_argument("--format", choices=("text", "json"), default="text")
    skill_list = skill_commands.add_parser("list", help="List manifest skills and projection states.")
    skill_list.add_argument("--platform")
    skill_list.add_argument("--format", choices=("text", "json"), default="text")
    skill_dsh_preview = skill_commands.add_parser("dsh-preview", help="Preview the approved DSH skill candidates without enabling them.")
    skill_dsh_preview.add_argument("--format", choices=("text", "json"), default="text")
    skill_dsh_sync = skill_commands.add_parser("dsh-sync", help="Preview or synchronize approved DSH skill pointers.")
    skill_dsh_sync.add_argument("--apply", action="store_true")
    skill_dsh_sync.add_argument("--overwrite")
    skill_dsh_sync.add_argument("--skill")
    skill_dsh_sync.add_argument("--record-id")
    skill_dsh_sync.add_argument("--agent", default="codex")
    skill_dsh_sync.add_argument("--lease")
    skill_dsh_sync.add_argument("--format", choices=("text", "json"), default="text")
    skill_expose = skill_commands.add_parser(
        "expose",
        help="Preview or create one manifest-declared platform projection.",
    )
    skill_expose.add_argument("skill_id")
    skill_expose.add_argument("--platform")
    skill_expose.add_argument("--apply", action="store_true")
    skill_expose.add_argument("--format", choices=("text", "json"), default="text")

    launcher = commands.add_parser("launcher", help="Manage the short workspace command.")
    launcher.add_argument("action", choices=("install", "status", "uninstall"))
    launcher.add_argument("--install-dir")
    launcher.add_argument("--dry-run", action="store_true")
    launcher.add_argument("--format", choices=("text", "json"), default="text")

    failure = commands.add_parser("failure", help="Explain task resource failures.")
    failure_commands = failure.add_subparsers(dest="action", required=True)
    failure_check = failure_commands.add_parser(
        "check",
        help="Classify task resources as ready, degraded, or blocked.",
    )
    failure_check.add_argument("task_id")
    failure_check.add_argument("--bind", action="append", default=[], metavar="NAME=VALUE")
    failure_check.add_argument("--include-optional", action="store_true")
    failure_check.add_argument("--format", choices=("text", "json"), default="text")

    validate = commands.add_parser("validate", help="Run an existing workspace validator.")
    validate_commands = validate.add_subparsers(dest="target", required=True)
    validate_manifest = validate_commands.add_parser(
        "manifest",
        help="Validate the manifest and refresh its snapshot report.",
    )
    validate_manifest.add_argument("--check", action="store_true", help="Validate without updating the report.")
    validate_protocols = validate_commands.add_parser(
        "protocols",
        help="Validate shared protocols and refresh their snapshot report.",
    )
    validate_protocols.add_argument("--check", action="store_true", help="Validate without updating the report.")
    validate_runtime_loop = validate_commands.add_parser(
        "runtime-loop",
        help="Audit runtime-loop packets, links, ledgers, and state evidence without writing.",
    )
    validate_runtime_loop.add_argument("--strict", action="store_true")
    validate_commands.add_parser(
        "future-register",
        help="Validate active and historical potential-for-future registries.",
    )
    validate_commands.add_parser(
        "project-context",
        help="Validate the canonical PROJECT_CONTEXT layout and reject retired root projections.",
    )
    validate_links = validate_commands.add_parser(
        "links",
        help="Check platform projections without changing them.",
    )
    validate_links.add_argument("--manifest-path")

    knowledge = commands.add_parser("knowledge", help="Inspect the bounded knowledge registry.")
    knowledge_commands = knowledge.add_subparsers(dest="action", required=True)
    knowledge_list = knowledge_commands.add_parser("list", help="List knowledge topics.")
    knowledge_list.add_argument("--format", choices=("text", "json"), default="text")
    knowledge_validate = knowledge_commands.add_parser(
        "validate",
        help="Check every indexed knowledge path.",
    )
    knowledge_validate.add_argument("--format", choices=("text", "json"), default="text")
    harness_check = knowledge_commands.add_parser("harness-check", help="Compare harness sources with reviewed snapshots.")
    harness_check.add_argument("--baseline", required=True)
    harness_check.add_argument("--online", action="store_true")
    harness_check.add_argument("--format", choices=("text", "json"), default="text")

    changes = commands.add_parser("changes", help="Plan or verify task change surfaces.")
    change_commands = changes.add_subparsers(dest="action", required=True)
    change_plan = change_commands.add_parser(
        "plan",
        help="Rank candidate file sets without modifying them.",
    )
    change_plan.add_argument("task_id")
    change_plan.add_argument(
        "--intent",
        choices=(
            "behavior",
            "metadata",
            "exposure",
            "routing",
            "tooling",
            "policy",
            "documentation",
            "report",
            "migration",
            "architecture",
            "general",
        ),
        required=True,
    )
    change_plan.add_argument("--goal")
    change_plan.add_argument("--bind", action="append", default=[], metavar="NAME=VALUE")
    change_plan.add_argument("--option", action="append", default=[])
    change_plan.add_argument("--format", choices=("text", "json"), default="text")
    change_verify = change_commands.add_parser(
        "verify",
        help="Compare actual Git changes with a task's resolved write scope.",
    )
    change_verify.add_argument("task_id")
    change_verify.add_argument("--bind", action="append", default=[], metavar="NAME=VALUE")
    change_verify.add_argument("--format", choices=("text", "json"), default="text")
    change_verify.add_argument("--strict", action="store_true")
    change_verify.add_argument("--agent")
    change_verify.add_argument("--skill")
    change_verify.add_argument(
        "--include-staged",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    change_verify.add_argument(
        "--include-untracked",
        action=argparse.BooleanOptionalAction,
        default=True,
    )

    workflow = commands.add_parser(
        "workflow",
        help="Run a read-only task workflow check before commit.",
    )
    workflow_commands = workflow.add_subparsers(dest="action", required=True)
    workflow_check = workflow_commands.add_parser(
        "check",
        help="Resolve, verify scope, run git diff --check, and list validation.",
    )
    workflow_check.add_argument("task_id")
    workflow_check.add_argument("--record-id", required=True)
    workflow_check.add_argument("--bind", action="append", default=[], metavar="NAME=VALUE")
    workflow_check.add_argument("--format", choices=("text", "json"), default="text")
    workflow_check.add_argument("--strict", action="store_true")
    workflow_check.add_argument("--agent")
    workflow_check.add_argument("--skill")
    workflow_check.add_argument("--external-client-root")
    workflow_check.add_argument("--lease", action="append", default=[],
                                help="Absolute active lease file for this TASK and isolated worktree, repeatable.")
    workflow_check.add_argument("--include-committed", action="store_true")
    workflow_check.add_argument("--coordinated-path", action="append", default=[])
    workflow_check.add_argument("--batch-task", action="append", default=[])
    workflow_check.add_argument(
        "--include-staged",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    workflow_check.add_argument(
        "--include-untracked",
        action=argparse.BooleanOptionalAction,
        default=True,
    )

    reports = commands.add_parser("reports", help="Inspect or refresh snapshot reports.")
    report_commands = reports.add_subparsers(dest="action", required=True)
    report_status = report_commands.add_parser(
        "status",
        help="Check report freshness without writing files.",
    )
    report_status.add_argument(
        "--report-id",
        choices=("manifest-validation", "protocol-validation", "workspace"),
        action="append",
        default=[],
    )
    report_status.add_argument("--format", choices=("text", "json"), default="text")
    report_status.add_argument("--strict", action="store_true")
    report_refresh = report_commands.add_parser(
        "refresh",
        help="Explicitly regenerate one current-state report group.",
    )
    report_refresh.add_argument(
        "report_id",
        choices=("manifest-validation", "protocol-validation", "workspace", "all-current"),
    )

    explain = commands.add_parser(
        "explain",
        help="Explain workspace paths or mechanisms.",
    )
    explain.add_argument("--format", dest="global_format", choices=("text", "json"))
    explain_commands = explain.add_subparsers(dest="action", required=True)
    explain_path = explain_commands.add_parser("path", help="Explain one workspace-relative path.")
    explain_path.add_argument("path")
    explain_path.add_argument("--format", choices=("text", "json"))
    explain_mechanism = explain_commands.add_parser("mechanism", help="Explain a named workspace mechanism.")
    explain_mechanism.add_argument("name")
    explain_mechanism.add_argument("--format", choices=("text", "json"))

    return parser


def dispatch(args: argparse.Namespace) -> int:
    if args.command == "task":
        return run_command(resolver_command(args))
    if args.command == "preflight":
        return run_command(resolver_command(args, strict_budget=True))
    if args.command == "bootstrap":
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
        return run_command(command)
    if args.command == "health":
        command = [sys.executable, "-m", "scripts.workspace.workspace_health"]
        if args.with_tests:
            command.append("--with-tests")
        command.extend(["--format", args.format])
        return run_command(command)
    if args.command == "summary":
        return run_command(
            [
                sys.executable,
                "-m", "scripts.workspace.workspace_summary",
                "--recent",
                str(max(1, args.recent)),
                "--format",
                args.format,
            ]
        )
    if args.command == "sessions":
        command = [
            sys.executable,
            "-m", "scripts.workspace.session_continuity",
            "--format",
            args.format,
        ]
        if args.migration_id:
            command.extend(["--migration-id", args.migration_id])
        return run_command(command)
    if args.command == "agent":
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
        return run_command(command)
    if args.command == "skill":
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
        return run_command(command)
    if args.command == "launcher":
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
        return run_command(command)
    if args.command == "failure":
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
        return run_command(command)
    if args.command == "validate":
        if args.target in {"manifest", "protocols"}:
            command = [sys.executable, "-m", f"scripts.validation.validate_{args.target}"]
            if args.check:
                command.append("--check")
            return run_command(command)
        if args.target == "runtime-loop":
            command = [sys.executable, "-m", "scripts.validation.validate_runtime_loop"]
            if args.strict:
                command.append("--strict")
            return run_command(command)
        if args.target == "future-register":
            return run_command([sys.executable, "-m", "scripts.validation.validate_future_register"])
        if args.target == "project-context":
            return run_command([sys.executable, "-m", "scripts.validation.validate_project_context"])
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
        return run_command(command)
    if args.command == "knowledge":
        if args.action == "harness-check":
            command = [sys.executable, "-m", "scripts.workspace.harness_library", "check", "--baseline", args.baseline]
            if args.online:
                command.append("--online")
            command.extend(["--format", args.format])
            return run_command(command)
        command = [sys.executable, "-m", "scripts.workspace.knowledge_registry"]
        if args.action == "list":
            command.append("--list")
        elif args.action == "validate":
            command.append("--validate")
        command.extend(["--format", args.format])
        return run_command(command)
    if args.command == "records":
        return run_command([sys.executable, "-m", "scripts.workspace.task_records", *args.args])
    if args.command == "plans":
        return run_command([sys.executable, "-m", "scripts.workspace.task_plans", *args.args])
    if args.command == "merge":
        command = [sys.executable, "-m", "scripts.workspace.merge_safety", args.target, "--head", args.head, "--strategy", args.strategy, "--format", args.format]
        if args.agent:
            command.extend(["--agent", args.agent])
        if args.record_id:
            command.extend(["--record-id", args.record_id])
        return run_command(command)
    if args.command == "changes":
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
            return run_command(command)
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
        return run_command(command)
    if args.command == "workflow":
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
        return run_command(command)
    if args.command == "reports":
        if args.action == "status":
            command = [sys.executable, "-m", "scripts.reporting.report_status"]
            for report_id in args.report_id:
                command.extend(["--report-id", report_id])
            command.extend(["--format", args.format])
            if args.strict:
                command.append("--strict")
            return run_command(command)

        refresh_commands = {
            "manifest-validation": [
                sys.executable,
                "-m", "scripts.validation.validate_manifest",
            ],
            "protocol-validation": [
                sys.executable,
                "-m", "scripts.validation.validate_protocols",
            ],
            "workspace": [
                powershell_executable(),
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(WORKSPACE_ROOT / "scripts" / "reporting" / "sync_report.ps1"),
            ],
        }
        targets = (
            tuple(refresh_commands)
            if args.report_id == "all-current"
            else (args.report_id,)
        )
        for target in targets:
            return_code = run_command(refresh_commands[target])
            if return_code != 0:
                return return_code
        return 0
    if args.command == "explain":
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
        return run_command(command)
    raise ValueError(f"Unsupported command: {args.command}")


def main() -> int:
    return dispatch(build_parser().parse_args())


if __name__ == "__main__":
    raise SystemExit(main())

"""Declare workspace subcommands without launching them."""
from __future__ import annotations

import argparse

from scripts.workspace.governance.cli import add_lease_commands
from scripts.workspace.runtime import WORKSPACE_ROOT


def add_output_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--format", choices=("text", "json"), default="text")


def add_resolution_options(parser: argparse.ArgumentParser) -> None:
    add_output_options(parser)
    parser.add_argument("--bind", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument("--include-optional", action="store_true")
    parser.add_argument("--no-token-count", action="store_true")
    parser.add_argument("--strict-budget", action="store_true")
    parser.add_argument("--encoding")


def _add_navigation(commands) -> None:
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

    if (WORKSPACE_ROOT / "scripts" / "publishing" / "launch_projection_dashboard.py").is_file():
        far_browse = commands.add_parser(
            "far-browse",
            help="Open the AI Workbench projection repository status dashboard.",
        )
        far_browse.add_argument("--demo", action="store_true", help="Open with simulated data.")
        far_browse.add_argument("--theme", choices=("light", "dark"), default="light")
        far_browse.add_argument("--record-id", default="", help="Optional active TASK ID to pre-fill.")


def _add_delivery(commands) -> None:
    merge = commands.add_parser("merge", help="Run conservative read-only merge preflight.")
    merge.add_argument("target")
    merge.add_argument("--head", default="HEAD")
    merge.add_argument("--agent")
    merge.add_argument("--record-id")
    merge.add_argument("--strategy", choices=("ff-only", "merge-commit"), default="ff-only")
    merge.add_argument("--format", choices=("text", "json"), default="text")

    publish = commands.add_parser(
        "publish",
        help="List, dry-run, preview, or push registered public projections.",
    )
    publish.add_argument(
        "--list",
        action="store_true",
        help="List registered public projection targets and exit.",
    )
    publish.add_argument(
        "--target",
        action="append",
        default=[],
        metavar="PUBLISHER_ID",
        help="Target a specific registered publisher (repeatable).",
    )
    publish_mode = publish.add_mutually_exclusive_group()
    publish_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify generated projections without pushing (default).",
    )
    publish_mode.add_argument(
        "--push",
        action="store_true",
        help="Commit and push verified projections to registered remotes.",
    )
    publish_mode.add_argument(
        "--preview",
        action="store_true",
        help="Preview selected projection on a temporary remote branch.",
    )
    publish.add_argument(
        "--record-id",
        help="Active external_write TASK record ID (required unless --list).",
    )
    publish.add_argument(
        "--agent",
        default="codex",
        help="Registered publishing agent (default: codex).",
    )
    publish.add_argument(
        "--skip-tests",
        action="store_true",
        help="Pass the publisher's fast verification option.",
    )
    publish.add_argument(
        "--force-dirty",
        action="store_true",
        help="Allow preview from a dirty source worktree.",
    )
    publish.add_argument("--format", choices=("text", "json"), default="text")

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


def _add_agent(commands) -> None:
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


def _add_skills(commands) -> None:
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


def _add_tools(commands) -> None:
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
    trigger = knowledge_commands.add_parser("trigger", help="Control deferred knowledge maintenance.")
    trigger.add_argument("mode", choices=("on", "off", "status"))
    knowledge_list = knowledge_commands.add_parser("list", help="List knowledge topics.")
    knowledge_list.add_argument("--format", choices=("text", "json"), default="text")
    knowledge_validate = knowledge_commands.add_parser(
        "validate",
        help="Check every indexed knowledge path.",
    )
    knowledge_validate.add_argument("--format", choices=("text", "json"), default="text")
    harness_check = knowledge_commands.add_parser("harness-check", help="Compare harness sources with reviewed snapshots.")
    harness_check.add_argument("--baseline", help="Override the reviewed Workspace private baseline")
    harness_check.add_argument("--online", action="store_true")
    harness_check.add_argument("--format", choices=("text", "json"), default="text")
    for operation in ("capture", "approve", "rollback", "history", "audit", "writeback"):
        sub = knowledge_commands.add_parser("harness-" + operation, help=f"Harness {operation} (JSON)")
        if operation in {"capture", "approve", "rollback"}:
            sub.add_argument("version")
        if operation in {"approve", "rollback"}:
            sub.add_argument("--reviewer", required=True)
            sub.add_argument("--reason", required=True)
        if operation != "history":
            sub.add_argument("--task", required=True)
        if operation == "writeback":
            sub.add_argument("version")
            sub.add_argument("--lesson", required=True)


def _add_changes(commands) -> None:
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


def _add_workflow(commands) -> None:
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


def _add_reports(commands) -> None:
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

    _add_navigation(commands)
    _add_delivery(commands)
    _add_agent(commands)
    _add_skills(commands)
    _add_tools(commands)
    _add_changes(commands)
    _add_workflow(commands)
    _add_reports(commands)
    return parser

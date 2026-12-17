"""Format resolved context and grouped task lists."""
from __future__ import annotations

import json
import textwrap
from typing import Any

TASK_GROUPS = (
    (
        "Governance and Runtime Authority",
        (
            "agent_governance_update",
            "agent_registry_update",
            "runtime_guard_update",
            "runtime_authorization_enforcement",
            "governance_workflow_simplification",
            "claude_notification_hooks",
            "claude_project_boundary",
            "platform_exposure_audit",
            "platform_exposure",
        ),
    ),
    (
        "Developer Workflow Tooling",
        (
            "developer_interface_tooling",
            "workspace_developer_experience",
            "workspace_health_tooling",
            "workspace_launcher_tooling",
            "context_resolution_tooling",
            "task_outcome_records",
            "failure_diagnostics_tooling",
            "change_surface_planning",
            "change_scope_verification",
            "governance_summary_tooling",
        ),
    ),
    (
        "Knowledge and Documentation",
        (
            "project_memory_maintenance",
            "startup_context_optimization",
            "knowledge_interface_tooling",
            "workspace_engineering_knowledge",
            "usage_guide_edit",
            "source_of_truth_dedup",
            "task_registry_update",
            "shared_policy_update",
        ),
    ),
    (
        "Skills and Packages",
        (
            "skill_lifecycle_tooling",
            "skill_release_packaging",
            "skill_bundle_release",
            "skill_architecture_update",
            "skill_metadata_update",
            "runtime_drift_fix",
        ),
    ),
    (
        "Reports, Freshness, and Migration",
        (
            "report_regeneration",
            "report_freshness_tooling",
            "report_freshness_status_update",
            "cleanup_migration",
            "cleanup_migration_audit",
            "public_projection_publisher_update",
            "public_projection_synchronization",
            "session_continuity",
        ),
    ),
)


def print_task_list(task_registry: dict[str, Any], output_format: str) -> None:
    rows_by_id = {
        task_id: {
            "id": task_id,
            "use_when": task.get("use_when", []),
            "use_when_zh": task.get("use_when_zh", []),
        }
        for task_id, task in task_registry.get("tasks", {}).items()
    }
    rows = [
        {
            "id": task_id,
            "use_when": task.get("use_when", []),
            "use_when_zh": task.get("use_when_zh", []),
        }
        for task_id, task in task_registry.get("tasks", {}).items()
    ]
    if output_format == "json":
        print(json.dumps({"tasks": rows}, ensure_ascii=False, indent=2))
        return

    printed: set[str] = set()
    print("Registered workspace tasks")
    print("Use `workspace task resolve <task-id>` to inspect context, write scope, and validation.")
    for group_name, task_ids in TASK_GROUPS:
        group_rows = [rows_by_id[task_id] for task_id in task_ids if task_id in rows_by_id]
        if not group_rows:
            continue
        print("")
        print(group_name)
        print_task_table(group_rows)
        printed.update(row["id"] for row in group_rows)
    remaining = [row for row in rows if row["id"] not in printed]
    if remaining:
        print("")
        print("Other")
        print_task_table(remaining)


def print_task_table(rows: list[dict[str, Any]]) -> None:
    id_width = 34
    desc_width = 76
    print(f"{'Task id':<{id_width}}  Use when")
    print(f"{'-' * id_width}  {'-' * 24}")
    for row in rows:
        description = row["use_when"][0] if row["use_when"] else ""
        if row["use_when_zh"]:
            description = f"{description} / {row['use_when_zh'][0]}"
        wrapped = textwrap.wrap(
            description,
            width=desc_width,
            break_long_words=False,
            break_on_hyphens=False,
        ) or [""]
        print(f"{row['id']:<{id_width}}  {wrapped[0]}")
        for line in wrapped[1:]:
            print(f"{'':<{id_width}}  {line}")


def print_text(result: dict[str, Any]) -> None:
    task = result["task"]
    context = result["context"]
    budget = result["token_budget"]
    print(f"Task: {task['id']}")
    print(f"Workspace: {result['workspace_root']}")
    print("")
    print("Required context:")
    for path in context["required_paths"]:
        print(f"- {path}")
    if not context["required_paths"]:
        print("- None.")
    for category in ("required_views", "optional_views"):
        for view in context.get(category, []):
            print(f"\nResolved {category}: {view['path']} (read full source only when expanding scope)")
            print(view["content"])
    if context["resolver_consumed_files"]:
        print("")
        print("Resolved internally; do not reread by default:")
        for path in context["resolver_consumed_files"]:
            print(f"- {path}")
    if context["external_evidence"]:
        print("")
        print("External evidence or commands:")
        for item in context["external_evidence"]:
            print(f"- {item}")
    tool_policy = result["tool_policy"]
    print("")
    print(f"Tool policy: {tool_policy['profile']} ({tool_policy['enforcement']})")
    print(f"- Allow: {', '.join(tool_policy['allow']) or 'None'}")
    print(f"- Confirm: {', '.join(tool_policy['confirm']) or 'None'}")
    print(f"- Deny: {', '.join(tool_policy['deny']) or 'None'}")
    print("")
    print("Token budget:")
    print(f"- Method: {budget['method']}")
    print(f"- Preloaded: {budget['preloaded_tokens']}")
    print(f"- Required files: {budget['required_file_tokens']}")
    print(f"- Initial total: {budget['initial_tokens']} / {budget['required_warn_tokens']}")
    if budget["optional_measured"]:
        print(f"- Optional: {budget['optional_tokens']}")
        print(f"- Expanded total: {budget['expanded_tokens']} / {budget['expanded_warn_tokens']}")
    else:
        print("- Optional: not measured; pass --include-optional to expand")
    print(f"- Status: {budget['status']}")
    if context["unresolved_placeholders"]:
        print("")
        print("Unresolved placeholders:")
        for name in context["unresolved_placeholders"]:
            print(f"- <{name}>")
    if result["warnings"]:
        print("")
        print("Warnings:")
        for warning in result["warnings"]:
            print(f"- {warning}")
    if result["errors"]:
        print("")
        print("Errors:")
        for error in result["errors"]:
            print(f"- {error}")

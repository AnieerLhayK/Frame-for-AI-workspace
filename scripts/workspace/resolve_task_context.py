#!/usr/bin/env python3
"""Resolve one task into bounded context and token estimates."""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path
from typing import Any

from scripts.workspace.context.budget import CountedFile, count_files, merge_budget
from scripts.workspace.context.budget import TokenCounter as TokenCounter
from scripts.workspace.context.budget import budget_status as budget_status
from scripts.workspace.context.entries import expand_placeholders as expand_placeholders
from scripts.workspace.context.entries import (
    expand_text_entries,
    format_resource_finding,
    git_visible_files,
    resolve_entries,
)
from scripts.workspace.context.entries import parse_bindings as parse_bindings
from scripts.workspace.context.presentation import print_task_list as print_task_list
from scripts.workspace.context.presentation import print_text as print_text
from scripts.workspace.manifest_loader import load_manifest as load_workspace_manifest
from scripts.workspace.project_context import load_task_registry
from scripts.workspace.runtime import WORKSPACE_ROOT

try:
    import yaml
except ImportError:  # pragma: no cover - exercised through CLI failure behavior
    yaml = None


DEFAULT_MAX_PARENT_DEPTH = 5
DEFAULT_MANIFEST_FILENAME = "workspace_manifest.yaml"
TASK_REGISTRY_PATH = "PROJECT_CONTEXT/tasks/registry/index.yaml"


def find_manifest(start: Path, filename: str, max_depth: int) -> Path | None:
    current = start.resolve()
    if current.is_file():
        current = current.parent
    for _depth in range(max_depth + 1):
        candidate = current / filename
        if candidate.is_file():
            return candidate
        if current.parent == current:
            break
        current = current.parent
    return None


def load_yaml(path: Path, *, reject_duplicate_keys: bool = False) -> dict[str, Any]:
    if yaml is None:
        raise RuntimeError(
            "PyYAML is required. Install scripts/requirements-context-tools.txt."
        )
    try:
        text = path.read_text(encoding="utf-8-sig")
        if reject_duplicate_keys:
            class UniqueKeyLoader(yaml.SafeLoader):
                pass

            def construct_mapping(loader: Any, node: Any, deep: bool = False) -> dict[Any, Any]:
                mapping: dict[Any, Any] = {}
                for key_node, value_node in node.value:
                    key = loader.construct_object(key_node, deep=deep)
                    if key in mapping:
                        raise yaml.constructor.ConstructorError(
                            "while constructing a mapping",
                            node.start_mark,
                            f"found duplicate key {key!r}",
                            key_node.start_mark,
                        )
                    mapping[key] = loader.construct_object(value_node, deep=deep)
                return mapping

            UniqueKeyLoader.add_constructor(
                yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
                construct_mapping,
            )
            data = yaml.load(text, Loader=UniqueKeyLoader)
        else:
            data = yaml.safe_load(text)
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"failed to load YAML {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"expected a mapping at document root: {path}")
    return data


def resolve_context_views(
    workspace_root: Path, group: dict[str, Any], selections: dict[str, Any],
) -> list[dict[str, str]]:
    """Replace selected YAML files with source-backed, emitted context views."""
    views = []
    for path in list(group["files"]):
        relative = path.relative_to(workspace_root.resolve()).as_posix()
        if relative not in selections:
            continue
        keys = selections[relative]
        if not isinstance(keys, list) or not keys or any(not isinstance(k, str) for k in keys):
            raise ValueError(f"context_views requires nonempty key lists: {relative}")
        payload = load_yaml(path, reject_duplicate_keys=True)
        # Skill registrations now live in owner catalogs. Preserve the existing
        # bounded context-view contract by materializing the same aggregate
        # view used by runtime consumers instead of reading a stale root key.
        if relative == DEFAULT_MANIFEST_FILENAME and "skills" in keys and "skills" not in payload:
            payload = load_workspace_manifest(path)
        missing = set(keys) - payload.keys()
        if missing:
            raise ValueError(f"context view keys missing in {relative}: {sorted(missing)}")
        label = relative + "#" + ",".join(keys)
        content = yaml.safe_dump({key: payload[key] for key in keys}, sort_keys=False, allow_unicode=True)
        views.append({"path": label, "source_path": relative, "content": content})
        group["files"].remove(path)
        group["paths"] = [entry for entry in group["paths"] if entry != relative]
        group["consumed"].append(relative)
    return views


def resolve_tool_policy(defaults: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    config = defaults.get("tool_policy", {})
    profiles = config.get("profiles", {})
    profile_name = str(task.get("tool_profile") or config.get("default_profile", ""))
    profile = profiles.get(profile_name)
    if not isinstance(profile, dict):
        raise ValueError(f"unknown tool profile: {profile_name}")
    return {
        "enforcement": str(config.get("enforcement", "deny_unlisted")),
        "profile": profile_name,
        "allow": [str(item) for item in profile.get("allow", [])],
        "confirm": [str(item) for item in profile.get("confirm", [])],
        "deny": [str(item) for item in profile.get("deny", [])],
    }


def resolve_task(
    workspace_root: Path,
    task_id: str,
    bindings: dict[str, list[str]],
    include_optional: bool,
    count_tokens: bool,
    encoding_override: str | None = None,
) -> dict[str, Any]:
    task_registry = load_task_registry(workspace_root / "PROJECT_CONTEXT")
    tasks = task_registry.get("tasks", {})
    if task_id not in tasks:
        raise KeyError(f"unknown task id: {task_id}")

    task = tasks[task_id]
    defaults = task_registry.get("default_rules", {})
    tool_policy = resolve_tool_policy(defaults, task)
    context_config = defaults.get("context_budget", {})
    resolver_config = context_config.get("resolver", {})
    token_defaults = context_config.get("token_meter", {})
    budget = merge_budget(token_defaults, task)
    encoding_name = encoding_override or str(budget.get("encoding", "o200k_base"))
    counter = TokenCounter(encoding_name)
    visible_files = git_visible_files(workspace_root)

    default_ignore = [str(item) for item in defaults.get("default_ignore", [])]
    task_ignore = [str(item) for item in task.get("ignore", [])]
    ignore_entries = default_ignore + task_ignore
    consumed_files = {
        str(item).replace("\\", "/").rstrip("/")
        for item in resolver_config.get("consumed_files", [])
    }
    retain_consumed = task_id in {
        str(item) for item in resolver_config.get("retain_consumed_for_tasks", [])
    }

    required = resolve_entries(
        workspace_root,
        [str(item) for item in task.get("required", [])],
        bindings,
        visible_files,
        ignore_entries,
        consumed_files,
        retain_consumed,
        "required",
    )
    optional = resolve_entries(
        workspace_root,
        [str(item) for item in task.get("optional", [])],
        bindings,
        visible_files,
        ignore_entries,
        consumed_files,
        retain_consumed,
        "optional",
    )
    selections = task.get("context_views", {})
    if not isinstance(selections, dict):
        raise ValueError("context_views must be a mapping of YAML paths to key lists")
    required_views = resolve_context_views(workspace_root, required, selections)
    optional_views = resolve_context_views(workspace_root, optional, selections) if include_optional else []
    write_scope, write_scope_unresolved = expand_text_entries(
        [str(item) for item in task.get("write_scope", [])],
        bindings,
    )
    validation, validation_unresolved = expand_text_entries(
        [str(item) for item in task.get("validation", [])],
        bindings,
    )

    preloaded_paths = [str(item) for item in resolver_config.get("preloaded_files", [])]
    preloaded = resolve_entries(
        workspace_root,
        preloaded_paths,
        {},
        visible_files,
        ignore_entries,
        set(),
        True,
        "preloaded",
    )
    preloaded_file_set = set(preloaded["files"])
    preloaded_relative = {
        path.relative_to(workspace_root.resolve()).as_posix()
        for path in preloaded_file_set
    }
    required["files"] = [
        path for path in required["files"] if path not in preloaded_file_set
    ]
    required["paths"] = [
        path
        for path in required["paths"]
        if path.replace("\\", "/").rstrip("/") not in preloaded_relative
    ]

    errors: list[str] = []
    max_file_bytes = int(budget.get("max_file_bytes", 2097152))
    counted_preloaded: list[CountedFile] = []
    counted_required: list[CountedFile] = []
    counted_optional: list[CountedFile] = []
    count_warnings: list[str] = []
    if count_tokens:
        counted_preloaded, warnings = count_files(
            workspace_root, preloaded["files"], counter, max_file_bytes, "preloaded"
        )
        count_warnings.extend(warnings)
        counted_required, warnings = count_files(
            workspace_root, required["files"], counter, max_file_bytes, "required"
        )
        count_warnings.extend(warnings)
        if include_optional:
            counted_optional, warnings = count_files(
                workspace_root, optional["files"], counter, max_file_bytes, "optional"
            )
            count_warnings.extend(warnings)
        for views, counted, source in (
            (required_views, counted_required, "required"),
            (optional_views, counted_optional, "optional"),
        ):
            for view in views:
                content = view["content"]
                counted.append(CountedFile(view["path"], len(content.encode("utf-8")), counter.count(content), counter.method, source))

    preloaded_tokens = sum(item.tokens for item in counted_preloaded)
    required_tokens = sum(item.tokens for item in counted_required)
    optional_tokens = sum(item.tokens for item in counted_optional) if include_optional else None
    initial_tokens = preloaded_tokens + required_tokens
    expanded_tokens = initial_tokens + optional_tokens if optional_tokens is not None else None
    status, budget_warnings = budget_status(initial_tokens, expanded_tokens, budget)

    all_counted = counted_preloaded + counted_required + counted_optional
    top_count = int(budget.get("top_file_count", 10))
    largest_files = sorted(all_counted, key=lambda item: item.tokens, reverse=True)[:top_count]
    required_unresolved = set(required["unresolved"])
    optional_unresolved = set(optional["unresolved"])
    safety_unresolved = write_scope_unresolved | validation_unresolved
    active_optional_unresolved = optional_unresolved if include_optional else set()
    unresolved = sorted(
        required_unresolved | active_optional_unresolved | safety_unresolved
    )
    resource_findings = (
        required["findings"]
        + (optional["findings"] if include_optional else [])
        + preloaded["findings"]
    )
    errors.extend(
        format_resource_finding(finding)
        for finding in resource_findings
        if finding.severity == "ERROR"
    )
    errors.extend(
        f"[ERROR]\nUnresolved required placeholder:\n<{name}>\n\nAction:\npass --bind {name}=<workspace-relative-value>"
        for name in sorted(required_unresolved | safety_unresolved)
    )
    warnings = list(
        dict.fromkeys(
            [
                format_resource_finding(finding)
                for finding in resource_findings
                if finding.severity == "WARNING"
            ]
            + count_warnings
            + budget_warnings
            + (
                [
                    f"[WARNING]\nUnresolved optional placeholder:\n<{name}>\n\nImpact:\noptional context was not expanded"
                    for name in sorted(optional_unresolved)
                ]
                if include_optional
                else []
            )
        )
    )
    overall_status = "ERROR" if errors else status

    return {
        "status": overall_status,
        "task": {
            "id": task_id,
            "use_when": task.get("use_when", []),
            "use_when_zh": task.get("use_when_zh", []),
            "ledger": bool(task.get("ledger", False)),
        },
        "workspace_root": str(workspace_root),
        "bindings": bindings,
        "context": {
            "preloaded_paths": preloaded["paths"],
            "required_paths": required["paths"],
            "optional_paths": optional["paths"],
            "required_views": required_views,
            "optional_views": optional_views,
            "external_evidence": required["evidence"],
            "optional_evidence": optional["evidence"],
            "ignored": task_ignore,
            "write_scope": write_scope,
            "validation": validation,
            "resolver_consumed_files": required["consumed"],
            "resolver_internal_reads": [TASK_REGISTRY_PATH],
            "unresolved_placeholders": unresolved,
            "resource_findings": [
                finding.__dict__ for finding in resource_findings
            ],
        },
        "tool_policy": tool_policy,
        "token_budget": {
            "enabled": count_tokens,
            "encoding": encoding_name,
            "method": counter.method,
            "exact": counter.exact,
            "enforcement": budget.get("enforcement", "warn"),
            "required_warn_tokens": budget.get("required_warn_tokens"),
            "expanded_warn_tokens": budget.get("expanded_warn_tokens"),
            "hard_max_tokens": budget.get("hard_max_tokens"),
            "preloaded_tokens": preloaded_tokens,
            "required_file_tokens": required_tokens,
            "optional_tokens": optional_tokens,
            "initial_tokens": initial_tokens,
            "expanded_tokens": expanded_tokens,
            "optional_measured": include_optional,
            "budget_status": status,
            "status": overall_status,
            "largest_files": [item.__dict__ for item in largest_files],
        },
        "warnings": warnings,
        "errors": errors,
    }


def routing_events_path() -> Path:
    """Resolve telemetry through the manifest, with the staging override."""
    from scripts.workspace.runtime_logging import routing_events_path as resolve_path
    return resolve_path(WORKSPACE_ROOT)


def record_routing_event(result: dict[str, Any]) -> None:
    """Append a routing-resolution event to the NDJSON log."""
    task = result.get("task", {})
    ctx = result.get("context", {})
    budget = result.get("token_budget", {})

    # Derive the "files_requested" count from context paths
    files_requested = len(ctx.get("required_paths", []))
    if budget.get("optional_measured"):
        files_requested += len(ctx.get("optional_paths", []))

    intent_en = (task.get("use_when") or [None])[0] or ""
    intent_zh = (task.get("use_when_zh") or [None])[0] or ""

    event = {
        "event_type": "resolution",
        "ts": datetime.datetime.now().isoformat(timespec="seconds"),
        "task_id": task.get("id", ""),
        "intent_en": intent_en,
        "intent_zh": intent_zh,
        "n_preloaded": len(ctx.get("preloaded_paths", [])),
        "n_required": len(ctx.get("required_paths", [])),
        "n_optional": len(ctx.get("optional_paths", [])),
        "n_optional_measured": budget.get("optional_measured", False),
        "tokens_preloaded": budget.get("preloaded_tokens", 0),
        "tokens_required": budget.get("required_file_tokens", 0),
        "tokens_optional": budget.get("optional_tokens", 0),
        "tokens_total_initial": budget.get("initial_tokens", 0),
        "tokens_total_expanded": budget.get("expanded_tokens", 0),
        "budget_status": budget.get("status", ""),
        "budget_enforcement": budget.get("enforcement", ""),
        "has_resource_errors": bool(result.get("errors")),
        "has_resource_warnings": bool(result.get("warnings")),
        "encoding": budget.get("encoding", ""),
    }

    try:
        from scripts.workspace.runtime_logging import BoundedLog
        BoundedLog(routing_events_path()).append(json.dumps(event, ensure_ascii=False))
    except (OSError, ValueError):
        pass  # best-effort recording


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Resolve a registered task into minimal context and token estimates."
    )
    parser.add_argument("task", nargs="?", help="Exact task id from PROJECT_CONTEXT/tasks/registry/index.yaml.")
    parser.add_argument("--list", action="store_true", help="List registered task ids.")
    parser.add_argument("--start", default=".", help="Workspace path or child path.")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--bind", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument("--include-optional", action="store_true")
    parser.add_argument("--no-token-count", action="store_true")
    parser.add_argument("--strict-budget", action="store_true")
    parser.add_argument("--encoding", help="Override token encoding, for example o200k_base.")
    args = parser.parse_args()

    manifest_path = find_manifest(
        Path(args.start),
        DEFAULT_MANIFEST_FILENAME,
        DEFAULT_MAX_PARENT_DEPTH,
    )
    if manifest_path is None:
        print("[ERROR] workspace_manifest.yaml was not found by bounded parent lookup.", file=sys.stderr)
        return 1
    workspace_root = manifest_path.parent.resolve()

    try:
        task_registry = load_task_registry(workspace_root / "PROJECT_CONTEXT")
        if args.list:
            print_task_list(task_registry, args.format)
            return 0
        if not args.task:
            parser.error("task id is required unless --list is used")
        bindings = parse_bindings(args.bind)
        result = resolve_task(
            workspace_root=workspace_root,
            task_id=args.task,
            bindings=bindings,
            include_optional=args.include_optional,
            count_tokens=not args.no_token_count,
            encoding_override=args.encoding,
        )
    except (KeyError, OSError, ValueError, RuntimeError) as exc:
        if args.format == "json":
            print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    record_routing_event(result)

    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_text(result)

    if result["errors"]:
        return 1
    if args.strict_budget and result["token_budget"]["status"] != "PASS":
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

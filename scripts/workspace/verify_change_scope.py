from __future__ import annotations

import argparse
import fnmatch
import json
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

import yaml

from scripts.workspace.agent_governance import check_access, load_manifest, load_registry
from scripts.workspace.plan_change_surface import (
    WORKSPACE_ROOT,
    is_concrete_scope,
    normalize_path,
    resolve_task,
)
from scripts.workspace.task_records import capture_git_baseline


GitRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]
TaskResolver = Callable[[str, list[str]], dict[str, Any]]
BaselineSnapshotter = Callable[[], dict[str, Any]]
POLICY_PATH = WORKSPACE_ROOT / "shared" / "governance" / "agent_governance.yaml"


@dataclass
class Change:
    path: str
    statuses: set[str] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)


def run_git(arguments: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *arguments],
        cwd=WORKSPACE_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def require_git(
    runner: GitRunner,
    arguments: Sequence[str],
) -> str:
    result = runner(arguments)
    if result.returncode != 0:
        raise RuntimeError(
            result.stderr.strip() or f"git {' '.join(arguments)} failed"
        )
    return result.stdout


def normalize_git_path(value: str) -> str:
    return normalize_path(value).casefold()


def scope_matches(path: str, scope: str) -> bool:
    candidate = normalize_git_path(path)
    allowed = normalize_git_path(scope)
    if allowed == "**":
        return True
    if any(character in allowed for character in "*?["):
        return fnmatch.fnmatchcase(candidate, allowed)
    return candidate == allowed or candidate.startswith(f"{allowed}/")


def parse_name_status(output: str) -> list[tuple[str, str]]:
    parsed: list[tuple[str, str]] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split("\t")
        status = parts[0]
        if status.startswith(("R", "C")) and len(parts) >= 3:
            parsed.append((parts[1], status))
            parsed.append((parts[2], status))
        elif len(parts) >= 2:
            parsed.append((parts[1], status))
    return parsed


def collect_changes(
    *,
    include_staged: bool,
    include_untracked: bool,
    runner: GitRunner = run_git,
    committed_base: str | None = None,
) -> tuple[str, list[Change]]:
    branch = require_git(runner, ["branch", "--show-current"]).strip() or "(detached)"
    changes: dict[str, Change] = {}

    def add(path: str, status: str, source: str) -> None:
        normalized = normalize_path(path)
        key = normalize_git_path(normalized)
        record = changes.setdefault(key, Change(path=normalized))
        record.statuses.add(status)
        record.sources.add(source)

    unstaged_names = require_git(runner, ["diff", "--name-only"])
    unstaged_status = require_git(
        runner, ["diff", "--name-status", "--find-renames"]
    )
    status_by_path = {
        normalize_git_path(path): status
        for path, status in parse_name_status(unstaged_status)
    }
    for path in unstaged_names.splitlines():
        if path.strip():
            add(
                path,
                status_by_path.get(normalize_git_path(path), "M"),
                "unstaged",
            )
    for path, status in parse_name_status(unstaged_status):
        add(path, status, "unstaged")

    if include_staged:
        staged_names = require_git(runner, ["diff", "--cached", "--name-only"])
        staged_status = require_git(
            runner, ["diff", "--cached", "--name-status", "--find-renames"]
        )
        status_by_path = {
            normalize_git_path(path): status
            for path, status in parse_name_status(staged_status)
        }
        for path in staged_names.splitlines():
            if path.strip():
                add(
                    path,
                    status_by_path.get(normalize_git_path(path), "M"),
                    "staged",
                )
        for path, status in parse_name_status(staged_status):
            add(path, status, "staged")

    if include_untracked:
        untracked = require_git(
            runner, ["ls-files", "--others", "--exclude-standard"]
        )
        for path in untracked.splitlines():
            if path.strip():
                add(path, "??", "untracked")

    if committed_base:
        require_git(runner, ["merge-base", "--is-ancestor", committed_base, "HEAD"])
        for path, status in parse_name_status(require_git(
            runner, ["diff", "--name-status", "--find-renames", committed_base, "HEAD"]
        )):
            add(path, status, "committed")
    return branch, sorted(changes.values(), key=lambda item: item.path.casefold())


def load_governance_policy(path: Path = POLICY_PATH) -> dict[str, Any]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError("agent governance policy must be a mapping")
    return payload


def classify_surface(path: str, policy: dict[str, Any]) -> str:
    for surface in policy.get("surface_classes", []):
        for pattern in surface.get("path_patterns", []):
            if scope_matches(path, str(pattern)):
                return str(surface.get("id", "workspace_other"))
    return "workspace_other"


def risk_assessment(
    change: Change,
    policy: dict[str, Any],
    *,
    rename_count: int,
) -> dict[str, Any]:
    path = normalize_git_path(change.path)
    risk_policy = policy.get("change_risk_policy", {})
    surface = classify_surface(change.path, policy)
    level = "normal"
    reasons: list[str] = []
    operations: list[str] = []

    if surface in set(risk_policy.get("high_surfaces", [])):
        level = "high"
        reasons.append(f"high-risk surface: {surface}")
    if any(
        scope_matches(change.path, str(pattern))
        for pattern in risk_policy.get("high_path_patterns", [])
    ):
        level = "high"
        reasons.append("high-risk governance or boundary path")
    elif any(
        scope_matches(change.path, str(pattern))
        for pattern in risk_policy.get("elevated_path_patterns", [])
    ):
        level = "elevated"
        reasons.append("elevated always-on boundary path")

    renamed = any(status.startswith("R") for status in change.statuses)
    deleted = any(status.startswith("D") for status in change.statuses)
    if renamed:
        level = "high" if rename_count >= 5 else max_risk(level, "elevated")
        reasons.append("file or directory move/rename")
        if rename_count >= 5:
            operations.append("large_move_or_rename")
    if (renamed or deleted) and path.startswith(("skills/", "packages/")):
        level = "high"
        reasons.append("Skill or package deletion/move")
        operations.append("skill_delete_or_move")
    if surface == "platform_projection":
        operations.append("platform_projection_change")
    confirmation_ops = set(
        risk_policy.get("confirmation_required_operations", [])
    )
    worktree_ops = set(risk_policy.get("worktree_recommended_operations", []))
    return {
        "risk_level": level,
        "risk_reasons": list(dict.fromkeys(reasons)),
        "affected_surfaces": [surface],
        "operations": list(dict.fromkeys(operations)),
        "confirmation_required": bool(set(operations) & confirmation_ops),
        "worktree_recommended": bool(set(operations) & worktree_ops),
    }


def max_risk(left: str, right: str) -> str:
    order = {"normal": 0, "elevated": 1, "high": 2}
    return left if order[left] >= order[right] else right


def verify_changes(
    task_id: str,
    bindings: list[str],
    *,
    include_staged: bool = True,
    include_untracked: bool = True,
    agent_id: str | None = None,
    acting_skill: str | None = None,
    runner: GitRunner = run_git,
    task_resolver: TaskResolver = resolve_task,
    governance_policy: dict[str, Any] | None = None,
    additional_write_scope: Sequence[str] = (),
    git_baseline: dict[str, Any] | None = None,
    warn_on_missing_baseline: bool = False,
    baseline_snapshotter: BaselineSnapshotter = capture_git_baseline,
    include_committed: bool = False,
    coordinated_paths: Sequence[str] = (),
    batch_owners: Sequence[dict[str, Any]] = (),
    write_leases: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    task = task_resolver(task_id, bindings)
    governance_policy = governance_policy or load_governance_policy()
    if include_committed and not git_baseline:
        raise ValueError("committed verification requires a recorded Git baseline")
    branch, changes = collect_changes(
        include_staged=include_staged,
        include_untracked=include_untracked,
        runner=runner,
        committed_base=git_baseline["head_commit"] if include_committed else None,
    )
    baseline_unchanged_files: list[str] = []
    baseline_overlap_conflicts: list[str] = []
    baseline_state_errors: list[str] = []
    if git_baseline is not None:
        current_baseline = baseline_snapshotter()
        if current_baseline.get("branch") != git_baseline.get("branch"):
            baseline_state_errors.append(
                "Git branch changed after the task baseline was captured."
            )
        if not include_committed and current_baseline.get("head_commit") != git_baseline.get("head_commit"):
            baseline_state_errors.append(
                "Git HEAD changed after the task baseline was captured."
            )
        original_by_path = {
            normalize_git_path(str(item["path"])): item
            for item in git_baseline.get("paths", [])
            if isinstance(item, dict) and item.get("path")
        }
        current_by_path = {
            normalize_git_path(str(item["path"])): item
            for item in current_baseline.get("paths", [])
            if isinstance(item, dict) and item.get("path")
        }
        for key, original in original_by_path.items():
            current = current_by_path.get(key)
            path = str(original["path"])
            if current == original:
                baseline_unchanged_files.append(path)
            elif key not in {normalize_git_path(p) for p in coordinated_paths}:
                baseline_overlap_conflicts.append(path)
        task_change_keys = (set(current_by_path) - set(original_by_path)) | {normalize_git_path(p) for p in coordinated_paths}
        changes = [
            change
            for change in changes
            if normalize_git_path(change.path) in task_change_keys or "committed" in change.sources
        ]
    write_scope = [
        *[str(value) for value in task["context"]["write_scope"]],
        *[str(value) for value in additional_write_scope],
    ]
    concrete_scopes = [
        scope for scope in write_scope if is_concrete_scope(scope)
    ]
    declarative_scopes = [
        scope for scope in write_scope if not is_concrete_scope(scope)
    ]

    actual: list[dict[str, Any]] = []
    allowed: list[str] = []
    out_of_scope: list[str] = []
    high_risk: list[dict[str, Any]] = []
    high_risk_undeclared: list[str] = []
    authorization_denied: list[str] = []
    overall_risk = "normal"
    confirmation_required = False
    worktree_recommended = False
    affected_surfaces: set[str] = set()
    rename_count = sum(
        1
        for change in changes
        if any(status.startswith("R") for status in change.statuses)
    )
    manifest = load_manifest() if agent_id or batch_owners else None
    registry = load_registry() if agent_id or batch_owners else None

    for change in changes:
        in_scope = any(
            scope_matches(change.path, scope) for scope in concrete_scopes
        )
        covering_tasks = []
        for owner in batch_owners:
            if any(scope_matches(change.path, scope) for scope in owner["write_scope"]):
                access = check_access(
                    governance_policy, manifest, agent_name=owner["agent"],
                    operation="write", raw_path=change.path, registry=registry, branch=branch,
                )
                if access["status"] == "ALLOW":
                    covering_tasks.append(owner["task_id"])
        in_scope = in_scope or bool(covering_tasks)
        risk = risk_assessment(
            change,
            governance_policy,
            rename_count=rename_count,
        )
        overall_risk = max_risk(overall_risk, risk["risk_level"])
        confirmation_required = (
            confirmation_required or risk["confirmation_required"]
        )
        worktree_recommended = (
            worktree_recommended or risk["worktree_recommended"]
        )
        affected_surfaces.update(risk["affected_surfaces"])
        authorization = None
        if agent_id and manifest is not None and registry is not None:
            request = {
                "agent_name": agent_id,
                "operation": "write",
                "raw_path": change.path,
                "acting_skill": acting_skill,
                "registry": registry,
                "branch": branch,
            }
            authorization = check_access(governance_policy, manifest, **request)
            if authorization["status"] != "ALLOW":
                for lease in write_leases:
                    leased = check_access(governance_policy, manifest, lease=lease, **request)
                    if leased["status"] == "ALLOW":
                        authorization = leased
                        break
        if authorization and authorization["status"] != "ALLOW" and not covering_tasks:
            authorization_denied.append(change.path)
        entry = {
            "path": change.path,
            "statuses": sorted(change.statuses),
            "sources": sorted(change.sources),
            "in_scope": in_scope,
            "batch_scope_owners": covering_tasks,
            "authorization": authorization,
            **risk,
        }
        actual.append(entry)
        if in_scope:
            allowed.append(change.path)
        else:
            out_of_scope.append(change.path)
        if risk["risk_level"] != "normal":
            high_risk.append(
                {
                    "path": change.path,
                    "risk_level": risk["risk_level"],
                    "reasons": risk["risk_reasons"],
                    "affected_surfaces": risk["affected_surfaces"],
                    "confirmation_required": risk["confirmation_required"],
                    "worktree_recommended": risk["worktree_recommended"],
                    "declared": in_scope,
                }
            )
            if not in_scope:
                high_risk_undeclared.append(change.path)

    warnings: list[str] = []
    if warn_on_missing_baseline and git_baseline is None:
        warnings.append(
            "Active record predates Git baselines; the full current worktree was evaluated."
        )
    if task.get("status") not in {None, "PASS"}:
        warnings.append(
            f"Task resolver status is {task.get('status')}; review task readiness."
        )
    if declarative_scopes:
        warnings.append(
            "Task contains declarative write scopes that cannot be verified "
            "as concrete paths: " + ", ".join(declarative_scopes)
        )

    errors: list[str] = []
    errors.extend(baseline_state_errors)
    if baseline_overlap_conflicts:
        errors.append(
            "The task changed paths that were already dirty at baseline capture."
        )
    if out_of_scope:
        errors.append(
            "Actual changes exist outside the resolved write scope."
        )
    if high_risk_undeclared:
        errors.append(
            "High-risk changes are not declared by the task write scope."
        )
    if authorization_denied:
        errors.append(
            "Actual changes exceed the effective Agent or acting-Skill authority."
        )

    status = "ERROR" if errors else "WARNING" if warnings else "PASS"
    recommendations = (
        [
            "Stop expanding the current change set; preserve every file.",
            "Choose a better task id or extend the registered task scope.",
            "Transfer out-of-scope work to a separate task or safety branch.",
            "Use an isolated worktree for destructive migration or concurrent high-risk work.",
        ]
        if errors
        else [
            "Review the listed Git changes, then run the task's routed validation.",
            "Obtain confirmation only for actions outside existing authorization and the standing Git delivery policy.",
        ]
    )
    return {
        "status": status,
        "task_id": task_id,
        "task_status": task.get("status", "PASS"),
        "branch": branch,
        "include_staged": include_staged,
        "include_untracked": include_untracked,
        "agent_id": agent_id,
        "acting_skill": acting_skill,
        "write_scope": write_scope,
        "concrete_write_scope": concrete_scopes,
        "declarative_write_scope": declarative_scopes,
        "actual_changes": actual,
        "baseline_unchanged_files": sorted(
            baseline_unchanged_files, key=str.casefold
        ),
        "baseline_overlap_conflicts": sorted(
            baseline_overlap_conflicts, key=str.casefold
        ),
        "baseline_state_errors": baseline_state_errors,
        "allowed_files": allowed,
        "out_of_scope_files": out_of_scope,
        "high_risk_files": high_risk,
        "authorization_denied_files": authorization_denied,
        "risk_level": overall_risk,
        "risk_reasons": sorted(
            {
                reason
                for item in high_risk
                for reason in item["reasons"]
            }
        ),
        "affected_surfaces": sorted(affected_surfaces),
        "confirmation_required": confirmation_required,
        "worktree_recommended": worktree_recommended,
        "manual_confirmation_operations": list(
            governance_policy.get("change_risk_policy", {}).get(
                "confirmation_required_operations", []
            )
        ),
        "warnings": warnings,
        "errors": errors,
        "recommended_next_steps": recommendations,
        "destructive_actions_performed": [],
    }


def render_text(payload: dict[str, Any]) -> None:
    print(f"Change scope verification: {payload['status']}")
    print(f"Task: {payload['task_id']}")
    print(f"Branch: {payload['branch']}")
    if payload.get("agent_id"):
        print(f"Agent: {payload['agent_id']}")
    if payload.get("acting_skill"):
        print(f"Acting skill: {payload['acting_skill']}")
    print(f"Risk: {payload['risk_level']}")
    print(f"Confirmation required: {payload['confirmation_required']}")
    print(f"Worktree recommended: {payload['worktree_recommended']}")
    print("Declared write scope:")
    for scope in payload["write_scope"]:
        print(f"  - {scope}")
    print("Actual changes:")
    if not payload["actual_changes"]:
        print("  - none")
    for change in payload["actual_changes"]:
        sources = ", ".join(change["sources"])
        statuses = ", ".join(change["statuses"])
        marker = "allowed" if change["in_scope"] else "OUT-OF-SCOPE"
        authorization = change.get("authorization")
        if authorization and authorization["status"] != "ALLOW":
            marker += "; AUTHORITY-DENIED"
        print(f"  - {change['path']} [{sources}; {statuses}] {marker}")
    if payload.get("baseline_unchanged_files"):
        print("Pre-existing unchanged paths (background only):")
        for path in payload["baseline_unchanged_files"]:
            print(f"  - {path}")
    if payload.get("baseline_overlap_conflicts"):
        print("Pre-existing paths changed by this task:")
        for path in payload["baseline_overlap_conflicts"]:
            print(f"  - {path}")
    if payload["high_risk_files"]:
        print("High-risk changes:")
        for item in payload["high_risk_files"]:
            marker = "declared" if item["declared"] else "UNDECLARED"
            print(
                f"  - {item['path']} [{item['risk_level']}; {marker}]: "
                f"{', '.join(item['reasons'])}"
            )
    for warning in payload["warnings"]:
        print(f"WARNING: {warning}")
    for error in payload["errors"]:
        print(f"ERROR: {error}")
    print("Next:")
    for step in payload["recommended_next_steps"]:
        print(f"  - {step}")
    print("No files were reverted, deleted, cleaned, staged, or modified.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compare actual Git changes with a task's resolved write scope."
    )
    parser.add_argument("task_id")
    parser.add_argument("--bind", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--agent")
    parser.add_argument("--skill")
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
        payload = verify_changes(
            args.task_id,
            args.bind,
            include_staged=args.include_staged,
            include_untracked=args.include_untracked,
            agent_id=args.agent,
            acting_skill=args.skill,
        )
    except (RuntimeError, KeyError, OSError) as exc:
        payload = {
            "status": "ERROR",
            "task_id": args.task_id,
            "error": str(exc),
            "destructive_actions_performed": [],
        }

    if args.format == "json":
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        if "error" in payload:
            print(f"Change scope verification: ERROR")
            print(f"Task: {payload['task_id']}")
            print(f"ERROR: {payload['error']}")
            print("No files were reverted, deleted, cleaned, staged, or modified.")
        else:
            render_text(payload)

    if payload["status"] == "ERROR":
        return 1
    if payload["status"] == "WARNING" and args.strict:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

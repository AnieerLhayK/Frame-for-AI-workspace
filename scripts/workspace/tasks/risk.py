"""Classify changed paths and compute scope risk."""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from typing import Any

from scripts.workspace.plan_change_surface import (
    normalize_path,
)


@dataclass
class Change:
    path: str
    statuses: set[str] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)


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

"""Construct bridge requests without executing the backend."""
from __future__ import annotations

from typing import Literal

ReviewKind = Literal["debate", "defensive_review", "followup"]


ReasoningEffort = Literal["low", "medium", "high", "xhigh"]


def _build_review_prompt(
    *,
    prompt: str,
    review_kind: ReviewKind,
    scope_paths: list[str] | None,
) -> str:
    mode_instructions = {
        "debate": (
            "Mode: Architecture & design debate (strictly read-only). "
            "Challenge assumptions, highlight hidden risks, and propose concrete alternatives."
        ),
        "defensive_review": (
            "Mode: Defensive code & security review (strictly read-only). "
            "Focus on locating real bugs, privilege/boundary gaps, race conditions, "
            "and concrete fix recommendations with file/line evidence."
        ),
        "followup": (
            "Mode: Multi-turn follow-up discussion (strictly read-only). "
            "Build on the existing session context and address the new questions directly."
        ),
    }
    lines = [
        f"[codex-bridge | read-only | {review_kind}]",
        mode_instructions[review_kind],
        "Do NOT modify any files. Return a JSON object matching the provided output schema.",
    ]
    if scope_paths:
        lines.append("Focus paths: " + ", ".join(scope_paths))
    lines.append("")
    lines.append(prompt)
    return "\n".join(lines)


def _build_implement_prompt(
    *,
    plan: str,
    allowed_paths: list[str],
    acceptance_criteria: list[str],
    checks: list[str] | None,
    record_id: str,
) -> str:
    lines = [
        f"[codex-bridge | implement | {record_id}]",
        f"Mode: Authorized code implementation (TASK: {record_id}).",
        "Strict file boundary: ONLY create or modify files matching these allowed_paths:",
        *[f"  - {p}" for p in allowed_paths],
        "Do NOT touch files outside allowed_paths or any governance/config files not listed.",
        "",
        "Implementation plan:",
        plan,
        "",
        "Acceptance criteria:",
        *[f"  - {c}" for c in acceptance_criteria],
    ]
    if checks:
        lines.append("")
        lines.append("Required verification commands to run and report:")
        lines.extend(f"  - {cmd}" for cmd in checks)
    lines.append("")
    lines.append(
        "Copy criterion and command strings verbatim into the result. "
        "After implementing and running checks, return a JSON object matching the output schema."
    )
    return "\n".join(lines)

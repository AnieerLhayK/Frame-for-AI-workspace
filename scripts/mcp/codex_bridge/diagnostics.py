"""Pure-function failure classification for Codex CLI turns (quota, rate-limit, process)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

ErrorKind = Literal[
    "none",
    "rate_limited",
    "quota_exhausted",
    "timed_out",
    "schema_fallback",
    "process_error",
]

# Explicit machine-readable codes checked first so structured errors take precedence.
_QUOTA_CODE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\binsufficient_quota\b", re.IGNORECASE),
    re.compile(r"\busage_limit_reached\b", re.IGNORECASE),
    re.compile(r"\bquota_(?:exceeded|exhausted|reached|limit)\b", re.IGNORECASE),
    re.compile(r"\bbilling_hard_limit_reached\b", re.IGNORECASE),
)

_RATE_LIMIT_CODE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\brate_limit_exceeded\b", re.IGNORECASE),
    re.compile(r"\brate_limited\b", re.IGNORECASE),
    re.compile(r"\btoo_many_requests\b", re.IGNORECASE),
    re.compile(r"\boverloaded_error\b", re.IGNORECASE),
)

# Prose patterns scoped tightly to quota/usage exhaustion vs transient throttling.
_QUOTA_EXHAUSTED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\busage[\s_-]+limit\b", re.IGNORECASE),
    re.compile(r"\bquota[\s_-]+(?:exceeded|exhausted|reached|limit)\b", re.IGNORECASE),
    re.compile(r"exceeded\s+your\s+current\s+quota", re.IGNORECASE),
    re.compile(r"out\s+of\s+(?:credits|quota)", re.IGNORECASE),
    re.compile(
        r"\b(?:5\s*-?\s*hour|5h|weekly|daily|monthly|plan|billing|spend)[\s_-]+(?:usage[\s_-]+)?limit\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"hit\s+your\s+(?:usage|quota|5\s*-?\s*hour|5h|weekly|daily|monthly|plan)\s+limit",
        re.IGNORECASE,
    ),
    re.compile(r"credit\s+balance\s+is\s+too\s+low", re.IGNORECASE),
)

_RATE_LIMITED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\brate[\s_-]+limit(?:ed|[\s_-]+(?:reached|exceeded))?\b", re.IGNORECASE),
    re.compile(r"\btoo\s+many\s+requests\b", re.IGNORECASE),
    re.compile(r"\b(?:http|status(?:\s+code)?)\s*[:=]?\s*429\b", re.IGNORECASE),
    re.compile(r"\b429\b.*\b(?:too\s+many|rate|retry|limit)\b", re.IGNORECASE),
    re.compile(r"\btry\s+again\s+in\b", re.IGNORECASE),
    re.compile(r"\btemporarily\s+overloaded\b", re.IGNORECASE),
)


@dataclass(frozen=True)
class FailureClassification:
    """Normalized failure classification shared by backend and MCP service."""

    status: str
    error_kind: ErrorKind
    retryable: bool
    summary: str | None = None


def extract_event_codes(event: dict[str, Any]) -> tuple[str, ...]:
    """Extract structured error code/type fields separately from display text (never truncated)."""
    codes: list[str] = []
    for key in ("code",):
        val = event.get(key)
        if isinstance(val, str) and val.strip():
            codes.append(val.strip())
    err = event.get("error")
    if isinstance(err, dict):
        for key in ("code", "type"):
            val = err.get(key)
            if isinstance(val, str) and val.strip():
                codes.append(val.strip())
    return tuple(dict.fromkeys(codes))


def extract_event_error(event: dict[str, Any]) -> str | None:
    """Extract a concise display error message from a Codex JSONL error/turn.failed event."""
    parts: list[str] = []
    for key in ("code", "message", "detail", "reason"):
        val = event.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    err = event.get("error")
    if isinstance(err, str) and err.strip():
        parts.append(err.strip())
    elif isinstance(err, dict):
        for key in ("code", "type", "message", "detail"):
            val = err.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
    if not parts:
        return None
    joined = " | ".join(dict.fromkeys(parts))
    return joined[:500]


def _make_quota_result(detail: str) -> FailureClassification:
    return FailureClassification(
        status="quota_exhausted",
        error_kind="quota_exhausted",
        retryable=False,
        summary=f"Codex quota exhausted: {detail}"
        if not detail.lower().startswith("codex quota exhausted")
        else detail,
    )


def _make_rate_limit_result(detail: str) -> FailureClassification:
    return FailureClassification(
        status="rate_limited",
        error_kind="rate_limited",
        retryable=True,
        summary=f"Codex rate limited: {detail}"
        if not detail.lower().startswith("codex rate limited")
        else detail,
    )


def classify_turn_failure(
    *,
    ok: bool,
    timed_out: bool,
    schema_fallback: bool,
    exit_code: int,
    error_message: str | None,
    stderr_excerpt: str = "",
    event_errors: tuple[str, ...] = (),
    event_codes: tuple[str, ...] = (),
) -> FailureClassification:
    """Classify a Codex turn outcome into a deterministic status, error_kind, and retryable flag.

    Precedence:
    1. Explicit structured quota codes (`event_codes`, then text) -> `quota_exhausted`
    2. Explicit structured rate-limit codes (`event_codes`, then text) -> `rate_limited`
    3. Quota/usage exhaustion prose -> `quota_exhausted`
    4. Transient throttling prose -> `rate_limited`
    """
    if ok:
        return FailureClassification(
            status="completed",
            error_kind="none",
            retryable=False,
            summary=None,
        )

    if timed_out:
        return FailureClassification(
            status="timed_out",
            error_kind="timed_out",
            retryable=False,
            summary=error_message or "Codex execution timed out",
        )

    first_detail = event_errors[0] if event_errors else None
    code_haystack = "\n".join(event_codes)
    text_haystack = "\n".join(
        piece for piece in (*event_errors, stderr_excerpt, error_message or "") if piece
    )

    # 1. Explicit structured codes (untruncated) take highest precedence.
    if code_haystack:
        if any(pat.search(code_haystack) for pat in _QUOTA_CODE_PATTERNS):
            return _make_quota_result(
                first_detail or error_message or f"Codex quota exhausted (exit {exit_code})"
            )
        if any(pat.search(code_haystack) for pat in _RATE_LIMIT_CODE_PATTERNS):
            return _make_rate_limit_result(
                first_detail or error_message or f"Codex rate limited (exit {exit_code})"
            )

    # 2. Explicit codes embedded in free text, then prose heuristics.
    if text_haystack:
        if any(pat.search(text_haystack) for pat in _QUOTA_CODE_PATTERNS):
            return _make_quota_result(
                first_detail or error_message or f"Codex quota exhausted (exit {exit_code})"
            )
        if any(pat.search(text_haystack) for pat in _RATE_LIMIT_CODE_PATTERNS):
            return _make_rate_limit_result(
                first_detail or error_message or f"Codex rate limited (exit {exit_code})"
            )
        if any(pat.search(text_haystack) for pat in _QUOTA_EXHAUSTED_PATTERNS):
            return _make_quota_result(
                first_detail or error_message or f"Codex quota exhausted (exit {exit_code})"
            )
        if any(pat.search(text_haystack) for pat in _RATE_LIMITED_PATTERNS):
            return _make_rate_limit_result(
                first_detail or error_message or f"Codex rate limited (exit {exit_code})"
            )

    if schema_fallback:
        return FailureClassification(
            status="failed",
            error_kind="schema_fallback",
            retryable=False,
            summary=error_message or "Codex output did not match the required JSON schema",
        )

    return FailureClassification(
        status="failed",
        error_kind="process_error",
        retryable=False,
        summary=error_message or first_detail or f"Codex failed (exit {exit_code})",
    )

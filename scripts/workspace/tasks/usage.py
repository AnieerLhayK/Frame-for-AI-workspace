"""Normalize optional host usage evidence."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def usage_unavailable(reason: str, *, transport: str | None = None) -> dict[str, Any]:
    return {
        "status": "unavailable",
        "source": None,
        "transport": transport,
        "observed_at": None,
        "reason": reason,
    }


def optional_nonnegative_int(payload: dict[str, Any], key: str) -> int | None:
    value = payload.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"usage field {key} must be a non-negative integer")
    return value


def optional_nonnegative_number(payload: dict[str, Any], key: str) -> float | int | None:
    value = payload.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"usage field {key} must be a non-negative number")
    return value


def host_usage(task_id: str) -> dict[str, Any]:
    """Read one explicit host payload; this never contacts a usage provider."""
    raw = os.environ.get("WORKSPACE_TASK_USAGE_JSON")
    file_path = os.environ.get("WORKSPACE_TASK_USAGE_FILE")
    transport: str | None = None
    if raw:
        transport = "environment"
    elif file_path:
        transport = "file"
        try:
            raw = Path(file_path).read_text(encoding="utf-8")
        except OSError:
            return usage_unavailable("usage_file_unreadable", transport=transport)
    else:
        return usage_unavailable("no_host_usage_source")
    return usage_from_json(raw, task_id=task_id, transport=transport)


def usage_from_json(raw: str, *, task_id: str, transport: str) -> dict[str, Any]:
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return usage_unavailable("usage_payload_invalid_json", transport=transport)
    return usage_from_payload(payload, task_id=task_id, transport=transport)


def usage_from_payload(
    payload: object, *, task_id: str, transport: str
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return usage_unavailable("usage_payload_not_object", transport=transport)
    if payload.get("task_id") not in (None, task_id):
        return usage_unavailable("usage_task_id_mismatch", transport=transport)
    try:
        total = optional_nonnegative_int(payload, "total_tokens")
        input_tokens = optional_nonnegative_int(payload, "input_tokens")
        output_tokens = optional_nonnegative_int(payload, "output_tokens")
        if total is None and input_tokens is not None and output_tokens is not None:
            total = input_tokens + output_tokens
        if total is None:
            return usage_unavailable("usage_total_missing", transport=transport)
        cost = optional_nonnegative_number(payload, "currency_cost")
    except ValueError as error:
        return usage_unavailable(str(error), transport=transport)
    source = payload.get("source")
    if not isinstance(source, str) or not source.strip():
        return usage_unavailable("usage_source_missing", transport=transport)
    observed_at = payload.get("observed_at")
    return {
        "status": "recorded",
        "source": source.strip(),
        "transport": transport,
        "observed_at": observed_at if isinstance(observed_at, str) else None,
        "reason": None,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total,
        "currency_cost": cost,
    }

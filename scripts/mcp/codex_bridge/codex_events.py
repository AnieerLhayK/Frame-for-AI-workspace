"""Codex CLI JSONL event and assistant output parsing helpers."""

from __future__ import annotations

import json
import re
from typing import Any


def extract_session_id(event: dict[str, Any]) -> str | None:
    value = event.get("thread_id")
    if (
        event.get("type") == "thread.started"
        and isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value)
    ):
        return value
    return None


def extract_assistant_text(event: dict[str, Any]) -> str | None:
    """Extract assistant message text from a Codex JSONL event if present."""
    event_type = str(event.get("type", ""))
    if event_type in ("item.completed", "item.updated"):
        item = event.get("item")
        if isinstance(item, dict) and item.get("phase", "final_answer") == "final_answer":
            item_type = str(item.get("type", ""))
            if item_type in ("agent_message", "assistant_message", "message"):
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    return text
                content = item.get("content")
                if isinstance(content, list):
                    parts = [
                        part.get("text", "")
                        for part in content
                        if isinstance(part, dict) and isinstance(part.get("text"), str)
                    ]
                    joined = "\n".join(p for p in parts if p)
                    if joined.strip():
                        return joined
    if event_type in ("agent_message", "assistant_message", "final_message"):
        for key in ("text", "message", "content"):
            val = event.get(key)
            if isinstance(val, str) and val.strip():
                return val
    return None


def parse_json_object(raw_text: str) -> dict[str, Any] | None:
    """Parse raw assistant text into a JSON dict, tolerating fenced JSON blocks."""
    stripped = raw_text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    # Fallback: strip ```json ... ``` fences if present.
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            inner = "\n".join(lines[1:-1]).strip()
            try:
                parsed = json.loads(inner)
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
    return None

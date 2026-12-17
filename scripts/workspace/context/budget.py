"""Estimate input size and evaluate context budgets."""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class CountedFile:
    path: str
    bytes: int
    tokens: int
    method: str
    source: str


class TokenCounter:
    def __init__(self, encoding_name: str) -> None:
        self.encoding_name = encoding_name
        self.method = "heuristic"
        self.exact = False
        self._encoding = None
        try:
            import tiktoken

            self._encoding = tiktoken.get_encoding(encoding_name)
            self.method = f"tiktoken:{encoding_name}"
            self.exact = True
        except (ImportError, ValueError):
            self.method = "heuristic:ascii_chars_div_4_plus_non_ascii_chars"

    def count(self, text: str) -> int:
        if self._encoding is not None:
            return len(self._encoding.encode(text))
        ascii_count = sum(1 for char in text if ord(char) < 128)
        non_ascii_count = len(text) - ascii_count
        return math.ceil(ascii_count / 4) + non_ascii_count


def count_file(
    workspace_root: Path,
    path: Path,
    counter: TokenCounter,
    max_file_bytes: int,
    source: str,
) -> tuple[CountedFile | None, str | None]:
    relative = path.relative_to(workspace_root.resolve()).as_posix()
    try:
        size = path.stat().st_size
        if size > max_file_bytes:
            return None, f"skipped oversized file ({size} bytes): {relative}"
        raw = path.read_bytes()
    except OSError as exc:
        return None, f"could not read file {relative}: {exc}"
    if b"\x00" in raw:
        return None, f"skipped probable binary file: {relative}"
    text = raw.decode("utf-8-sig", errors="replace")
    return (
        CountedFile(
            path=relative,
            bytes=size,
            tokens=counter.count(text),
            method=counter.method,
            source=source,
        ),
        None,
    )


def count_files(
    workspace_root: Path,
    files: list[Path],
    counter: TokenCounter,
    max_file_bytes: int,
    source: str,
) -> tuple[list[CountedFile], list[str]]:
    counted: list[CountedFile] = []
    warnings: list[str] = []
    for path in files:
        item, warning = count_file(workspace_root, path, counter, max_file_bytes, source)
        if item:
            counted.append(item)
        if warning:
            warnings.append(warning)
    return counted, warnings


def merge_budget(defaults: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    merged = dict(defaults)
    task_budget = task.get("budget", {})
    if isinstance(task_budget, dict):
        merged.update(task_budget)
    return merged


def budget_status(initial_tokens: int, expanded_tokens: int | None, budget: dict[str, Any]) -> tuple[str, list[str]]:
    warnings: list[str] = []
    hard_max = budget.get("hard_max_tokens")
    selected_total = expanded_tokens if expanded_tokens is not None else initial_tokens
    if isinstance(hard_max, int) and selected_total > hard_max:
        return "HARD_LIMIT", [f"selected context exceeds hard_max_tokens ({selected_total} > {hard_max})"]

    required_warn = int(budget.get("required_warn_tokens", 0) or 0)
    expanded_warn = int(budget.get("expanded_warn_tokens", 0) or 0)
    if required_warn and initial_tokens > required_warn:
        warnings.append(f"initial context exceeds required warning budget ({initial_tokens} > {required_warn})")
    if expanded_tokens is not None and expanded_warn and expanded_tokens > expanded_warn:
        warnings.append(f"expanded context exceeds optional warning budget ({expanded_tokens} > {expanded_warn})")
    return ("WARN" if warnings else "PASS"), warnings

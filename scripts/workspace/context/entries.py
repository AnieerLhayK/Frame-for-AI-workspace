"""Expand bindings and match context entries against visible files."""
from __future__ import annotations

import fnmatch
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

PLACEHOLDER_RE = re.compile(r"<([A-Za-z0-9_-]+)>")
DEFAULT_ARCHIVED_PREFIXES = ("PROJECT_CONTEXT/tasks/review_receipts/archive/",)


PATH_SUFFIXES = {
    ".cfg",
    ".css",
    ".csv",
    ".html",
    ".ini",
    ".js",
    ".json",
    ".md",
    ".ps1",
    ".py",
    ".toml",
    ".ts",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}


COMMAND_PREFIXES = (
    "git ",
    "python ",
    "powershell ",
    "pwsh ",
)


@dataclass
class ResourceFinding:
    severity: str
    resource_class: str
    reason: str
    resource: str
    expected: str
    discovery_attempts: list[str]
    action: str
    impact: str | None = None


def parse_bindings(values: list[str]) -> dict[str, list[str]]:
    bindings: dict[str, list[str]] = {}
    for raw in values:
        if "=" not in raw:
            raise ValueError(f"binding must use name=value: {raw}")
        key, value = raw.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or not value:
            raise ValueError(f"binding must use non-empty name=value: {raw}")
        bindings.setdefault(key, []).append(value)
    return bindings


def expand_placeholders(value: str, bindings: dict[str, list[str]]) -> tuple[list[str], set[str]]:
    placeholders = list(dict.fromkeys(PLACEHOLDER_RE.findall(value)))
    unresolved = {name for name in placeholders if name not in bindings}
    if unresolved:
        return [value], unresolved

    expanded = [value]
    for name in placeholders:
        next_values: list[str] = []
        for current in expanded:
            for replacement in bindings[name]:
                next_values.append(current.replace(f"<{name}>", replacement))
        expanded = next_values
    return expanded, set()


def expand_text_entries(
    entries: Iterable[str],
    bindings: dict[str, list[str]],
) -> tuple[list[str], set[str]]:
    expanded_entries: list[str] = []
    unresolved: set[str] = set()
    for entry in entries:
        expanded, missing = expand_placeholders(str(entry), bindings)
        expanded_entries.extend(expanded)
        unresolved.update(missing)
    return list(dict.fromkeys(expanded_entries)), unresolved


def looks_like_path(value: str) -> bool:
    stripped = value.strip()
    lower = stripped.lower()
    if lower.startswith(COMMAND_PREFIXES):
        return False
    if lower.startswith(("actual ", "explicit ", "all task ", "relevant ")):
        return False
    if stripped.startswith((".", "<")):
        return True
    if "/" in stripped or "\\" in stripped:
        return True
    return Path(stripped).suffix.lower() in PATH_SUFFIXES


def normalize_relative_path(workspace_root: Path, value: str) -> tuple[Path | None, str | None]:
    candidate = Path(value)
    resolved = candidate.resolve() if candidate.is_absolute() else (workspace_root / candidate).resolve()
    try:
        relative = resolved.relative_to(workspace_root.resolve())
    except ValueError:
        return None, f"path escapes workspace: {value}"
    return resolved, relative.as_posix()


def git_visible_files(workspace_root: Path) -> list[Path]:
    try:
        result = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=workspace_root,
            check=True,
            capture_output=True,
        )
        items = result.stdout.decode("utf-8", errors="surrogateescape").split("\0")
        return [
            (workspace_root / item).resolve()
            for item in items
            if item and (workspace_root / item).is_file()
        ]
    except (OSError, subprocess.CalledProcessError):
        return [
            path.resolve()
            for path in workspace_root.rglob("*")
            if path.is_file() and ".git" not in path.parts and "__pycache__" not in path.parts
        ]


def path_pattern(value: str) -> str | None:
    stripped = value.strip().replace("\\", "/")
    if not looks_like_path(stripped):
        return None
    if " unless " in stripped:
        stripped = stripped.split(" unless ", 1)[0]
    return stripped


def matches_ignore(relative: str, ignore_entries: Iterable[str]) -> bool:
    normalized = relative.replace("\\", "/")
    for entry in ignore_entries:
        pattern = path_pattern(str(entry))
        if not pattern:
            continue
        pattern = pattern.lstrip("./")
        if pattern.endswith("/"):
            base = pattern.rstrip("/")
            if fnmatch.fnmatch(normalized, base) or fnmatch.fnmatch(normalized, f"{base}/**"):
                return True
        elif fnmatch.fnmatch(normalized, pattern) or fnmatch.fnmatch(normalized, f"{pattern}/**"):
            return True
    return False


def collect_files_for_entry(
    workspace_root: Path,
    entry: str,
    visible_files: list[Path],
    ignore_entries: list[str],
    resource_class: str,
) -> tuple[list[Path], list[ResourceFinding]]:
    findings: list[ResourceFinding] = []
    severity = "ERROR" if resource_class in {"required", "preloaded"} else "WARNING"
    resolved, relative = normalize_relative_path(workspace_root, entry)
    if resolved is None or relative is None:
        return [], [
            ResourceFinding(
                severity=severity,
                resource_class=resource_class,
                reason="path_escape",
                resource=entry,
                expected=f"a path contained by {workspace_root.resolve()}",
                discovery_attempts=[entry],
                action="correct the registry entry or binding; do not search outside the workspace",
                impact=(
                    "workflow stopped because a required resource escaped the workspace"
                    if severity == "ERROR"
                    else "continuing without this optional resource"
                ),
            )
        ]
    if matches_ignore(relative, ignore_entries):
        return [], [
            ResourceFinding(
                severity=severity,
                resource_class=resource_class,
                reason="ignored",
                resource=relative,
                expected=str(resolved),
                discovery_attempts=[str(resolved)],
                action=(
                    "remove the required path from ignore policy or correct the task registry"
                    if severity == "ERROR"
                    else "review the optional path only if this degraded context is needed"
                ),
                impact=(
                    "workflow stopped because a required resource is excluded by task policy"
                    if severity == "ERROR"
                    else "continuing without this optional resource"
                ),
            )
        ]
    if resolved.is_file():
        return [resolved], findings
    if resolved.is_dir():
        files: list[Path] = []
        normalized_entry = relative.rstrip("/") + "/"
        for path in visible_files:
            try:
                child_relative = path.relative_to(workspace_root.resolve()).as_posix()
                path.relative_to(resolved)
            except ValueError:
                continue
            if any(
                child_relative.startswith(prefix) and not normalized_entry.startswith(prefix)
                for prefix in DEFAULT_ARCHIVED_PREFIXES
            ):
                continue
            if not matches_ignore(child_relative, ignore_entries):
                files.append(path)
        return sorted(set(files)), findings
    return [], [
        ResourceFinding(
            severity=severity,
            resource_class=resource_class,
            reason="missing",
            resource=relative,
            expected=str(resolved),
            discovery_attempts=[str(resolved)],
            action=(
                "restore the missing resource or update the task registry if its location intentionally changed"
            ),
            impact=(
                "workflow stopped because the resource is required"
                if severity == "ERROR"
                else "continuing in degraded mode; related context may be unavailable"
            ),
        )
    ]


def format_resource_finding(finding: ResourceFinding) -> str:
    if finding.reason == "missing":
        label = (
            "Missing required resource"
            if finding.severity == "ERROR"
            else "Missing optional resource"
        )
    elif finding.reason == "ignored":
        label = (
            "Required resource excluded by task policy"
            if finding.severity == "ERROR"
            else "Optional resource excluded by task policy"
        )
    else:
        label = (
            "Required resource path blocked"
            if finding.severity == "ERROR"
            else "Optional resource path blocked"
        )

    lines = [
        f"[{finding.severity}]",
        f"{label}:",
        finding.resource,
        "",
        "Expected:",
        finding.expected,
        "",
        "Discovery attempts:",
        *[f"- {attempt}" for attempt in finding.discovery_attempts],
    ]
    if finding.impact:
        lines.extend(["", "Impact:", finding.impact])
    lines.extend(["", "Action:", finding.action])
    return "\n".join(lines)


def resolve_entries(
    workspace_root: Path,
    entries: list[str],
    bindings: dict[str, list[str]],
    visible_files: list[Path],
    ignore_entries: list[str],
    consumed_files: set[str],
    retain_consumed: bool,
    resource_class: str,
) -> dict[str, Any]:
    paths: list[str] = []
    evidence: list[str] = []
    unresolved: set[str] = set()
    consumed: list[str] = []
    findings: list[ResourceFinding] = []
    files: list[Path] = []

    for entry in entries:
        expanded_values, missing = expand_placeholders(str(entry), bindings)
        if missing:
            unresolved.update(missing)
            paths.append(str(entry))
            continue
        for expanded in expanded_values:
            if not looks_like_path(expanded):
                evidence.append(expanded)
                continue
            normalized = expanded.replace("\\", "/").rstrip("/")
            if normalized in consumed_files and not retain_consumed:
                consumed.append(normalized)
                continue
            paths.append(expanded)
            entry_files, entry_findings = collect_files_for_entry(
                workspace_root,
                expanded,
                visible_files,
                ignore_entries,
                resource_class,
            )
            files.extend(entry_files)
            findings.extend(entry_findings)

    return {
        "paths": list(dict.fromkeys(paths)),
        "evidence": list(dict.fromkeys(evidence)),
        "unresolved": sorted(unresolved),
        "consumed": list(dict.fromkeys(consumed)),
        "findings": findings,
        "files": sorted(set(files)),
    }

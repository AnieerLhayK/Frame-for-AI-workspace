from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import yaml

from scripts.workspace.project_context import KNOWLEDGE_INDEX_PATH, load_knowledge_registry
from scripts.workspace.runtime import WORKSPACE_ROOT

REGISTRY_PATH = KNOWLEDGE_INDEX_PATH
WE_DIRNAME = "WORKSPACE_ENGINEERING"
WE_STALE_REF_EXCLUDE_PREFIXES = (
    "WORKSPACE_ENGINEERING/",
    "reports/",
    "PROJECT_CONTEXT/tasks/records/",
    "PROJECT_CONTEXT/reports/history/",
)
WE_STALE_REF_EXCLUDE_FILES = {
    "scripts/tests/reporting/test_path_portability.py",
}
WE_STALE_REF_SUFFIXES = {
    ".py",
    ".yaml",
    ".yml",
    ".json",
    ".mjs",
    ".js",
    ".ps1",
    ".cmd",
    ".toml",
    ".md",
}
WE_UNINDEXED_ALLOWLIST_FILES = {
    "methods/harness_profiles/sources.yaml",
    "evidence/skill_engineering_setup_report.md",
}
WE_UNINDEXED_ALLOWLIST_PREFIXES = (
    "proposals/",
    "templates/",
)
_MD_LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)]+)\)")
_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
_INLINE_CODE_RE = re.compile(r"`[^`]*`")
_WE_PATH_RE = re.compile(r"WORKSPACE_ENGINEERING/[A-Za-z0-9_./-]+")


def _strip_markdown_code(text: str) -> list[tuple[int, str]]:
    lines: list[tuple[int, str]] = []
    in_fence = False
    for line_no, line in enumerate(text.splitlines(), start=1):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        lines.append((line_no, _INLINE_CODE_RE.sub("", line)))
    return lines


def _list_repo_files(root: Path) -> list[str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise RuntimeError(f"git ls-files failed for {root}: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"git ls-files failed for {root}: {detail}")
    if not proc.stdout:
        return []
    return [entry.replace("\\", "/") for entry in proc.stdout.split("\0") if entry]


def _is_allowlisted_unindexed(we_rel: str) -> bool:
    name = Path(we_rel).name
    if name.startswith("README") or name.endswith(".zh-CN.md"):
        return True
    if we_rel in WE_UNINDEXED_ALLOWLIST_FILES:
        return True
    return we_rel.startswith(WE_UNINDEXED_ALLOWLIST_PREFIXES)


def check_workspace_engineering_hygiene(
    root: Path = WORKSPACE_ROOT,
    registry: dict[str, Any] | None = None,
    *,
    repo_files: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    advisories: list[str] = []
    we_root = root / WE_DIRNAME
    if not we_root.is_dir():
        return errors, advisories

    indexed_paths: set[str] = set()
    if registry is not None:
        for topic in registry.get("topics", {}).values():
            for entry in topic.get("entries", []):
                raw = str(entry.get("path", "")).replace("\\", "/").strip()
                if raw:
                    indexed_paths.add(raw)

    # 1. Broken relative markdown links inside WORKSPACE_ENGINEERING/**/*.md
    for md_path in sorted(we_root.rglob("*.md")):
        rel_md = md_path.relative_to(root).as_posix()
        text = md_path.read_text(encoding="utf-8-sig", errors="replace")
        for line_no, line in _strip_markdown_code(text):
            for match in _MD_LINK_RE.finditer(line):
                raw_target = match.group(1).strip()
                if raw_target.startswith("<") and raw_target.endswith(">"):
                    raw_target = raw_target[1:-1].strip()
                if not raw_target:
                    continue
                target = raw_target.split()[0]
                if target.startswith(("#", "http://", "https://", "mailto:", "file://")):
                    continue
                if any(ch in target for ch in ("<", ">", "{", "}", "*")):
                    continue
                target_path = target.split("#", 1)[0].split("?", 1)[0]
                if not target_path:
                    continue
                resolved = (md_path.parent / target_path).resolve()
                if not resolved.exists():
                    errors.append(
                        f"broken markdown link in {rel_md}:{line_no}: {target_path}"
                    )

    # 2. Stale WORKSPACE_ENGINEERING/... references in tracked files outside WE/
    tracked_files = _list_repo_files(root) if repo_files is None else repo_files
    for rel_file in tracked_files:
        if rel_file in WE_STALE_REF_EXCLUDE_FILES:
            continue
        if rel_file.startswith(WE_STALE_REF_EXCLUDE_PREFIXES):
            continue
        file_path = root / rel_file
        if file_path.suffix.lower() not in WE_STALE_REF_SUFFIXES or not file_path.is_file():
            continue
        try:
            text = file_path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        for line_no, line in enumerate(text.splitlines(), start=1):
            for match in _WE_PATH_RE.finditer(line):
                ref = match.group(0).rstrip(".,:;)")
                if not ref or ref == f"{WE_DIRNAME}/":
                    continue
                if not (root / ref.rstrip("/")).exists():
                    errors.append(
                        f"stale WORKSPACE_ENGINEERING reference in {rel_file}:{line_no}: {ref}"
                    )

    # 3. Unindexed WE files (advisory only)
    if registry is not None:
        for path in sorted(we_root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            we_rel = path.relative_to(we_root).as_posix()
            if rel in indexed_paths or _is_allowlisted_unindexed(we_rel):
                continue
            advisories.append(f"unindexed WORKSPACE_ENGINEERING file: {rel}")

    return sorted(set(errors)), sorted(set(advisories))


def load_registry(path: Path = REGISTRY_PATH) -> dict[str, Any]:
    if path == REGISTRY_PATH:
        return load_knowledge_registry()
    payload = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict) or not isinstance(payload.get("topics"), dict):
        raise ValueError("knowledge registry must contain a topics mapping")
    return payload


def validate_entries(topic: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    entries: list[dict[str, Any]] = []
    warnings: list[str] = []
    for entry in topic.get("entries", []):
        path = str(entry.get("path", ""))
        exists = (WORKSPACE_ROOT / path).exists()
        if not exists:
            warnings.append(f"missing indexed path: {path}")
        entries.append({**entry, "exists": exists})
    return entries, warnings


def list_topics(registry: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "PASS",
        "topics": [
            {
                "topic_id": topic_id,
                "title": topic.get("title"),
                "aliases": topic.get("aliases", []),
            }
            for topic_id, topic in registry["topics"].items()
        ],
    }


def validate_registry(
    registry: dict[str, Any],
    *,
    include_we_hygiene: bool = False,
    root: Path = WORKSPACE_ROOT,
    repo_files: list[str] | None = None,
) -> dict[str, Any]:
    warnings: list[str] = []
    advisories: list[str] = []
    entry_count = 0
    for topic in registry["topics"].values():
        entries, entry_warnings = validate_entries(topic)
        entry_count += len(entries)
        warnings.extend(entry_warnings)
    if include_we_hygiene:
        we_errors, we_advisories = check_workspace_engineering_hygiene(
            root=root,
            registry=registry,
            repo_files=repo_files,
        )
        warnings.extend(we_errors)
        advisories.extend(we_advisories)
    return {
        "status": "PASS" if not warnings else "ERROR",
        "topic_count": len(registry["topics"]),
        "entry_count": entry_count,
        "warnings": sorted(set(warnings)),
        "advisories": sorted(set(advisories)),
    }


def render_text(payload: dict[str, Any]) -> None:
    if "topic_count" in payload:
        print(f"Status: {payload['status']}")
        print(f"Topics: {payload['topic_count']}")
        print(f"Entries: {payload['entry_count']}")
        for warning in payload["warnings"]:
            print(f"ERROR: {warning}")
        for advisory in payload.get("advisories", []):
            print(f"WARNING: {advisory}")
        return
    if "topics" in payload:
        for topic in payload["topics"]:
            print(f"{topic['topic_id']}: {topic['title']}")
        return


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="List and validate the bounded workspace knowledge registry."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="List registered knowledge topics.")
    mode.add_argument("--validate", action="store_true", help="Check every indexed path.")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        registry = load_registry()
        if args.list:
            payload = list_topics(registry)
        elif args.validate:
            payload = validate_registry(registry, include_we_hygiene=True)
    except (OSError, RuntimeError, ValueError, yaml.YAMLError) as exc:
        payload = {"status": "ERROR", "error": str(exc)}
        print(json.dumps(payload, indent=2) if args.format == "json" else f"ERROR: {exc}")
        return 1

    if args.format == "json":
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        render_text(payload)
    return 0 if payload["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())

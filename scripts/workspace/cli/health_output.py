"""Render health results without invoking any checks."""
from __future__ import annotations

import argparse
from typing import Any

HEALTH_GROUPS = (
    (
        "Core Workspace",
        (
            ("bootstrap", "Manifest/source root"),
            ("knowledge", "Knowledge index"),
            ("links", "Platform links"),
            ("python_base", "Anaconda base protection and package drift"),
        ),
    ),
    (
        "Reports (Advisory Snapshots)",
        (
            ("reports", "Snapshot freshness"),
        ),
    ),
    (
        "Claude Code Boundary",
        (
            ("hygiene", "Project boundary files"),
        ),
    ),
    (
        "Agent Runtime Guards",
        (
            ("hermes-guard", "Hermes hooks/MCP guard"),
            ("platform-agent-guards", "Agent roles and platform guards"),
            ("deepseek-harness-desktop", "DeepSeek Desktop declaration (not a runtime guard)"),
            ("codex-bridge", "Codex CLI MCP bridge"),
        ),
    ),
    (
        "Validation",
        (
            ("tests", "Script test suite"),
        ),
    ),
)


def _print_check(checks: dict[str, dict[str, Any]], check_id: str, label: str) -> None:
    check = checks.get(check_id)
    if check is None:
        print(f"  - {label}: SKIPPED - check not configured.")
        return
    print(f"  - {label}: {check['status']} - {check['summary']}")
    if check_id == "reports" and check["status"] in {"WARN", "FAIL", "ERROR"}:
        if check["status"] == "WARN":
            print("    Note: stale snapshots are advisory and do not fail operational health.")
        print("    Remedy: run `workspace reports status --strict`, then `workspace reports refresh all-current` if the stale reports are expected.")
    if check_id == "tests" and check["status"] == "SKIPPED":
        print("    Note: omitted by default to keep `workspace health` fast; run `workspace health --with-tests` for the full suite.")


def render_text(payload: dict[str, Any]) -> None:
    snapshot_status = payload.get("snapshot_status")
    advisories = payload.get("advisories") or []
    if payload["status"] == "PASS" and advisories:
        print(f"Workspace health: {payload['status']} (advisory: {', '.join(advisories)})")
    else:
        print(f"Workspace health: {payload['status']}")
    if snapshot_status:
        operational_status = payload.get("operational_status", payload["status"])
        print(f"Operational status: {operational_status} | Report snapshots: {snapshot_status}")
    checks = {check["check_id"]: check for check in payload["checks"]}
    if not payload["with_tests"]:
        checks["tests"] = {
            "check_id": "tests",
            "status": "SKIPPED",
            "summary": "full script suite not run.",
        }
    for group_name, items in HEALTH_GROUPS:
        print(f"\n{group_name}")
        for check_id, label in items:
            _print_check(checks, check_id, label)
    if not payload["with_tests"]:
        print("")
        print("Tip: `workspace health` is read-only and lightweight. Use `workspace health --with-tests` before commit-sized changes.")
    print(payload["note"])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run live read-only workspace health checks.")
    parser.add_argument("--with-tests", action="store_true")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    return parser

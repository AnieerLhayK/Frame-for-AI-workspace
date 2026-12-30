#!/usr/bin/env python3
"""Synchronize every registered public projection through its own publisher.

The publisher registry in ``shared/governance/agent_governance.yaml`` is the sole list of
public repositories.  Adding a managed publisher there makes it part of this
command without adding another hand-maintained dispatch table.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

from scripts.workspace.governance.configuration import POLICY_PATH, load_yaml
from scripts.workspace.runtime import WORKSPACE_ROOT


def registered_publishers(policy: dict[str, Any]) -> dict[str, str]:
    """Return publisher ids and their registered workspace-relative scripts."""
    publishers = policy.get("managed_platform_publishers", {})
    if not isinstance(publishers, dict):
        raise ValueError("managed_platform_publishers must be a mapping")

    result: dict[str, str] = {}
    for publisher_id, publisher in publishers.items():
        if not isinstance(publisher, dict):
            raise ValueError(f"publisher {publisher_id!r} must be a mapping")
        script = str(publisher.get("publisher_script", "")).replace("\\", "/")
        if not script.startswith("scripts/") or not script.endswith(".py"):
            raise ValueError(f"publisher {publisher_id!r} has an invalid publisher_script")
        script_path = (WORKSPACE_ROOT / script).resolve()
        if not script_path.is_file() or WORKSPACE_ROOT not in script_path.parents:
            raise ValueError(f"publisher {publisher_id!r} script is unavailable: {script}")
        result[str(publisher_id)] = script
    return result


def integrated_main_error(
    head: str | None, main: str | None, remote_main: str | None
) -> str | None:
    """Return why a push is not sourced from the current integrated main."""
    if not head or not main:
        return "cannot resolve both HEAD and refs/heads/main"
    if head != main:
        return "publication requires HEAD to equal refs/heads/main"
    if not remote_main:
        return "cannot resolve refs/remotes/origin/main"
    if main != remote_main:
        return "publication requires local main to equal origin/main"
    return None


def git_ref(ref: str) -> str | None:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", ref],
        cwd=WORKSPACE_ROOT,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def build_parser(publisher_ids: Sequence[str]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Regenerate and verify all registered public projections."
    )
    parser.add_argument("--list", action="store_true", help="List registered public projection targets and exit.")
    parser.add_argument("--format", choices=("text", "json"), default="text", help="Output format for --list.")
    parser.add_argument("--record-id", help="Active external_write task record (required unless --list).")
    parser.add_argument("--agent", default="codex", help="Registered publishing agent.")
    parser.add_argument(
        "--publisher",
        "--target",
        dest="publisher",
        action="append",
        choices=publisher_ids,
        help="Synchronize only this registered publisher; repeat to select several.",
    )
    publish_mode = parser.add_mutually_exclusive_group()
    publish_mode.add_argument("--dry-run", action="store_true", help="Verify generated projections without pushing (default).")
    publish_mode.add_argument("--push", action="store_true", help="Commit and push each generated projection.")
    publish_mode.add_argument("--preview", action="store_true", help="Preview one selected projection on a temporary branch in its registered remote, then delete it.")
    parser.add_argument("--force-dirty", action="store_true", help="Allow a preview from a dirty source worktree.")
    parser.add_argument("--skip-tests", action="store_true", help="Pass the publisher's fast verification option.")
    return parser


def publisher_command(
    script: str, *, record_id: str, agent: str, push: bool, skip_tests: bool,
    preview: bool = False, force_dirty: bool = False,
) -> list[str]:
    module = script.removesuffix(".py").replace("/", ".")
    command = [sys.executable, "-m", module, "--record-id", record_id, "--agent", agent]
    if skip_tests:
        command.append("--skip-tests")
    if push:
        command.append("--push")
    if preview:
        command.append("--preview")
    if force_dirty:
        command.append("--force-dirty")
    return command


def sync_publishers(
    publishers: dict[str, str],
    selected: Sequence[str],
    *,
    record_id: str,
    agent: str,
    push: bool,
    skip_tests: bool,
    preview: bool = False,
    force_dirty: bool = False,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> int:
    """Run every selected publisher through the unified PublishPlan pipeline."""
    from scripts.publishing import publish_pipeline

    mode: publish_pipeline.PublishMode = "preview" if preview else ("push" if push else "dry-run")
    targets = list(selected) if selected else sorted(publishers)
    plan = publish_pipeline.PublishPlan(
        mode=mode,
        record_id=record_id,
        agent=agent,
        skip_tests=skip_tests,
        force_dirty=force_dirty,
        targets=tuple(
            publish_pipeline.ProjectionPlan(
                publisher_id=publisher_id,
                publisher_script=publishers[publisher_id],
                staging_path=Path("."),
                remote_url="",
                mode=mode,
                record_id=record_id,
                agent=agent,
                skip_tests=skip_tests,
                force_dirty=force_dirty,
            )
            for publisher_id in targets
        ),
    )
    return publish_pipeline.execute_publish_plan(
        plan, runner=runner, workspace_root=WORKSPACE_ROOT
    )


def main(argv: Sequence[str] | None = None) -> int:
    from scripts.publishing import publish_pipeline

    policy = load_yaml(POLICY_PATH)
    try:
        publishers = registered_publishers(policy)
    except ValueError as error:
        print(f"[FAIL] public projection registry: {error}", file=sys.stderr)
        return 2
    if not publishers:
        print("[FAIL] public projection registry is empty", file=sys.stderr)
        return 2

    parser = build_parser(sorted(publishers))
    args = parser.parse_args(argv)
    if args.list:
        entries = [
            {
                "publisher_id": pub_id,
                "publisher_script": publishers[pub_id],
            }
            for pub_id in sorted(publishers)
        ]
        if args.format == "json":
            print(json.dumps({"publishers": entries}, ensure_ascii=False, indent=2))
        else:
            print("Registered public projection publishers:")
            for item in entries:
                print(f"  - {item['publisher_id']}: {item['publisher_script']}")
        return 0
    if not args.record_id:
        print("[FAIL] --record-id is required unless --list is specified", file=sys.stderr)
        return 2
    mode: publish_pipeline.PublishMode = (
        "preview" if args.preview else ("push" if args.push else "dry-run")
    )
    if args.preview and not args.publisher:
        print("[FAIL] temporary preview requires one or more explicit --publisher selections", file=sys.stderr)
        return 2
    if args.force_dirty and not args.preview:
        print("[FAIL] --force-dirty is available only for a preview", file=sys.stderr)
        return 2
    if isinstance(policy, dict) and policy.get("managed_platform_publishers"):
        try:
            publish_pipeline.build_publish_plan(
                policy,
                args.publisher or [],
                mode=mode,
                record_id=args.record_id,
                agent=args.agent,
                skip_tests=args.skip_tests,
                force_dirty=args.force_dirty,
                workspace_root=WORKSPACE_ROOT,
            )
        except ValueError as error:
            print(f"[FAIL] publish plan validation: {error}", file=sys.stderr)
            return 2
    if args.push:
        error = integrated_main_error(
            git_ref("HEAD"), git_ref("refs/heads/main"), git_ref("refs/remotes/origin/main")
        )
        if error:
            print(f"[FAIL] public projection source revision: {error}", file=sys.stderr)
            return 2
    print(f"[INFO] Public projection synchronization ({mode})")
    return sync_publishers(
        publishers,
        args.publisher or [],
        record_id=args.record_id,
        agent=args.agent,
        push=args.push,
        skip_tests=args.skip_tests,
        preview=args.preview,
        force_dirty=args.force_dirty,
    )


if __name__ == "__main__":
    raise SystemExit(main())

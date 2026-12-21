"""Shared mechanics for registered, generated GitHub projections."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

from scripts.publishing.projection_storage import _is_link as _is_link
from scripts.publishing.projection_storage import projection_cache_lock as projection_cache_lock
from scripts.publishing.projection_storage import reject_linked_payload

DEFAULT_SSH_COMMAND = (
    "ssh -o BatchMode=yes -o ConnectTimeout=30 "
    "-o ServerAliveInterval=15 -o ServerAliveCountMax=3"
)


def _has_configured_ssh_command(cwd: Path | None) -> bool:
    try:
        probe = subprocess.run(
            ["git", "config", "--get", "core.sshCommand"],
            cwd=cwd, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    if probe.returncode == 1:
        return False
    if probe.returncode == 0:
        return bool(probe.stdout.strip())
    return True


def _git_env(cwd: Path | None = None) -> dict[str, str]:
    """Enforce noninteractive Git/SSH defaults while preserving explicit SSH transports."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    variant = (env.get("GIT_SSH_VARIANT") or "").strip().lower()
    if (
        not env.get("GIT_SSH_COMMAND")
        and not env.get("GIT_SSH")
        and variant in {"", "ssh", "openssh", "auto"}
        and not _has_configured_ssh_command(cwd)
    ):
        env["GIT_SSH_COMMAND"] = DEFAULT_SSH_COMMAND
    return env


def run_git(command: list[str], cwd: Path | None = None, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, env=_git_env(cwd), capture_output=True, text=True, timeout=timeout)


def prepare_initializable_staging(staging: Path, remote_url: str, verify_baseline, branch: str = "main") -> str | None:
    """Opt-in bootstrap after publisher authorization; reject unknown remote contents.

    The caller verifies the
    fetched baseline before any destructive reset of this disposable checkout.
    """
    path = staging.absolute()
    if any(_is_link(part) for part in (path, *path.parents)):
        raise RuntimeError("registered staging must not contain links")
    path = path.resolve()
    metadata = path / ".git"
    if _is_link(metadata) or (metadata.exists() and not metadata.is_dir()):
        raise RuntimeError("registered staging requires ordinary Git metadata")
    if any(os.environ.get(key) for key in (
        "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    )):
        raise RuntimeError("registered staging cannot use Git storage overrides")
    if any(_is_link(metadata / name) for name in ("objects", "refs", "logs", "index", "config", "HEAD", "shallow")):
        raise RuntimeError("registered staging contains linked Git metadata")
    if (path / ".git").exists():
        remote = run_git(["git", "remote", "get-url", "origin"], path)
        if remote.returncode or remote.stdout.strip() != remote_url:
            raise RuntimeError("staging origin does not match registered remote")
    elif path.exists() and any(path.iterdir()):
        raise RuntimeError("registered staging is not empty")
    def checked(*args: str, cwd: Path | None = path, phase: str | None = None) -> subprocess.CompletedProcess[str]:
        started = time.monotonic()
        try:
            result = run_git(["git", *args], cwd)
        except subprocess.TimeoutExpired as error:
            label = phase or args[0]
            raise RuntimeError(f"git {label} timed out after {error.timeout}s") from None
        if phase:
            print(f"[INFO] projection staging phase {phase}: {time.monotonic() - started:.2f}s")
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or f"git {args[0]} failed")
        return result

    if not metadata.exists():
        path.mkdir(parents=True, exist_ok=True)
        checked("init", "--initial-branch", branch)
        checked("remote", "add", "origin", remote_url)
        # Keep commits and trees locally; generated files come from Workspace.
        checked("config", "remote.origin.promisor", "true")
        checked("config", "remote.origin.partialclonefilter", "blob:none")
    if (Path(checked("rev-parse", "--show-toplevel").stdout.strip()).resolve() != path
            or Path(checked("rev-parse", "--absolute-git-dir").stdout.strip()).resolve() != metadata
            or Path(checked("rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()).resolve() != metadata):
        raise RuntimeError("effective Git checkout or metadata escapes registered staging")
    if checked("remote", "get-url", "--push", "--all", "origin").stdout.splitlines() != [remote_url]:
        raise RuntimeError("staging push URL does not match registered remote")
    refs = checked("ls-remote", remote_url, phase="ls-remote")
    empty = not refs.stdout.strip()
    if not empty and not any(line.split()[-1:] == [f"refs/heads/{branch}"] for line in refs.stdout.splitlines()):
        raise RuntimeError("nonempty remote has no expected branch; audit required")
    if empty:
        head = run_git(["git", "rev-parse", "--verify", "HEAD"], path)
        if head.returncode == 0 or any(item.name != ".git" for item in path.iterdir()):
            raise RuntimeError("empty remote has local staging contents; audit required")
        result = run_git(["git", "symbolic-ref", "HEAD", f"refs/heads/{branch}"], path)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "empty branch initialization failed")
        return None
    reject_linked_payload(path)
    if any(item.name != ".git" for item in path.iterdir()):
        if checked("status", "--porcelain", "--untracked-files=all", "--ignored").stdout.strip():
            raise RuntimeError("cached projection checkout has changes; preserve it for review")
    ref = f"refs/remotes/origin/{branch}"
    remote_head = next(line.split()[0] for line in refs.stdout.splitlines()
                       if line.split()[-1:] == [f"refs/heads/{branch}"])
    cached = run_git(["git", "rev-parse", "--verify", ref], path)
    if cached.returncode or cached.stdout.strip() != remote_head:
        checked("fetch", "--depth=2", "--filter=blob:none", "--no-tags", "origin",
                f"+refs/heads/{branch}:{ref}", phase="fetch")
    else:
        print("[INFO] projection staging phase fetch: cache-hit (0.00s)")
    if checked("rev-parse", "--verify", ref).stdout.strip() != remote_head:
        raise RuntimeError("remote changed during baseline preparation; retry publication")
    verify_started = time.monotonic()
    try:
        verify_baseline(path, remote_head)
    except subprocess.TimeoutExpired as error:
        print(f"[INFO] projection staging phase verify_baseline: {time.monotonic() - verify_started:.2f}s (timed out)")
        raise RuntimeError(f"git verify_baseline timed out after {error.timeout}s") from None
    print(f"[INFO] projection staging phase verify_baseline: {time.monotonic() - verify_started:.2f}s")
    checked("rm", "-rf", "--ignore-unmatch", ".")
    checked("read-tree", "--empty")
    checked("symbolic-ref", "HEAD", f"refs/heads/{branch}")
    checked("update-ref", f"refs/heads/{branch}", remote_head)
    return remote_head


def commit_and_push(staging: Path, message: str, branch: str = "main") -> None:
    path = staging.resolve()
    if not (path / ".git").is_dir():
        raise RuntimeError(f"{path} is not a git repository")
    commit_changes(path, message)
    result = run_git(["git", "push", "origin", branch], path, timeout=240)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "git push failed")


def clear_verified_export(staging: Path) -> None:
    """Clear a verified, generated dry-run tree while retaining Git objects."""
    reject_linked_payload(staging)
    for args in (["add", "-f", "-A"], ["rm", "-rf", "--ignore-unmatch", "."]):
        result = run_git(["git", *args], staging)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or f"git {args[0]} failed")


def commit_changes(staging: Path, message: str) -> None:
    """Commit all generated staging changes without selecting a remote target."""
    path = staging.resolve()
    if not (path / ".git").is_dir():
        raise RuntimeError(f"{path} is not a git repository")
    status = run_git(["git", "status", "--porcelain"], path)
    if status.returncode:
        raise RuntimeError(status.stderr.strip() or "git status failed")
    if status.stdout.strip():
        result = run_git(["git", "add", "-A"], path)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "git add failed")
        staged = run_git(["git", "status", "--porcelain"], path)
        if staged.returncode:
            raise RuntimeError(staged.stderr.strip() or "git status failed")
        if staged.stdout.strip():
            result = run_git(["git", "commit", "-m", message], path)
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or "git commit failed")


def require_managed_publish_authorization(
    *, publisher_id: str, publisher_script: str, record_id: str,
    staging_path: str, remote_url: str, agent: str,
) -> None:
    from scripts.workspace.governance.configuration import (
        POLICY_PATH,
        load_manifest,
        load_registry,
        load_yaml,
    )
    from scripts.workspace.governance.delivery import check_managed_platform_publish

    result = check_managed_platform_publish(
        load_yaml(POLICY_PATH), load_manifest(), registry=load_registry(),
        publisher_id=publisher_id, publisher_script=publisher_script,
        agent_name=agent, record_id=record_id,
        staging_path=staging_path, remote_url=remote_url,
    )
    if result["status"] != "ALLOW":
        raise ValueError(result["reason"])


def push_preview_branch(staging: Path, message: str) -> tuple[str, str, str]:
    """Commit generated staging and push to a unique temporary remote branch without blocking stdin.

    Returns ``(branch_name, commit_sha, remote_url)``.
    """
    path = staging.resolve()
    remote = run_git(["git", "remote", "get-url", "origin"], path)
    if remote.returncode or not remote.stdout.strip():
        raise RuntimeError(remote.stderr.strip() or "staging checkout has no origin remote")
    remote_url = remote.stdout.strip()

    branch = f"codex-preview/{uuid.uuid4().hex}"
    refs = run_git(["git", "ls-remote", "--heads", "origin", f"refs/heads/{branch}"], path)
    if refs.returncode:
        raise RuntimeError(refs.stderr.strip() or "could not check temporary preview branch")
    if refs.stdout.strip():
        raise RuntimeError(f"temporary preview branch already exists: {branch}")

    commit_changes(path, message)
    head = run_git(["git", "rev-parse", "HEAD"], path)
    if head.returncode or not head.stdout.strip():
        raise RuntimeError(head.stderr.strip() or "could not resolve preview commit")
    published_head = head.stdout.strip()
    push_error: str | None = None
    try:
        pushed = run_git(
            [
                "git", "push", f"--force-with-lease=refs/heads/{branch}:",
                "origin", f"{published_head}:refs/heads/{branch}",
            ],
            path,
            timeout=240,
        )
        if pushed.returncode:
            push_error = pushed.stderr.strip() or "temporary preview push failed"
    except subprocess.TimeoutExpired:
        push_error = "temporary preview push timed out"

    pushed_ref = run_git(
        ["git", "ls-remote", "--heads", "origin", f"refs/heads/{branch}"], path
    )
    if pushed_ref.returncode:
        cleanup = run_git(
            [
                "git", "push", f"--force-with-lease=refs/heads/{branch}:{published_head}",
                "origin", f":refs/heads/{branch}",
            ],
            path,
            timeout=240,
        )
        if cleanup.returncode:
            print(
                f"[WARN] Preview branch state is unknown and guarded cleanup failed; inspect remote ref: {branch}",
                file=sys.stderr,
            )
        else:
            print(f"[INFO] Removed preview branch after ambiguous push result: {branch}")
        raise RuntimeError(pushed_ref.stderr.strip() or "could not verify temporary preview branch")
    remote_head = pushed_ref.stdout.split(maxsplit=1)[0] if pushed_ref.stdout.strip() else None
    if remote_head != published_head:
        if remote_head:
            print(
                f"[WARN] Preview branch moved to another revision and was left untouched; inspect ref: {branch}",
                file=sys.stderr,
            )
        raise RuntimeError(push_error or "temporary preview branch was not created at the expected revision")
    return branch, published_head, remote_url


def cleanup_preview_branch(staging: Path, branch: str, expected_commit: str) -> None:
    """Delete a temporary preview branch only if it still points to expected_commit."""
    path = staging.resolve()
    deleted = run_git(
        [
            "git", "push", f"--force-with-lease=refs/heads/{branch}:{expected_commit}",
            "origin", f":refs/heads/{branch}",
        ],
        path,
        timeout=240,
    )
    if deleted.returncode:
        print(
            f"[WARN] Temporary preview branch may remain; inspect and clean up if it still points to {expected_commit}: {branch}",
            file=sys.stderr,
        )
        raise RuntimeError(
            deleted.stderr.strip()
            or f"temporary preview branch could not be safely deleted: {branch}"
        )


def preview_staging_remotely(staging: Path, message: str) -> str:
    """Push generated staging to a unique temporary remote branch, then delete it."""
    if not sys.stdin.isatty():
        raise RuntimeError("remote preview requires an interactive terminal")

    branch, published_head, _ = push_preview_branch(staging, message)
    try:
        print(f"[PREVIEW] Inspect registered remote branch: {branch}")
        input("Press Enter after inspecting the preview; the temporary branch will be deleted. ")
        return branch
    finally:
        cleanup_preview_branch(staging, branch, published_head)

def build_parser():
    parser = argparse.ArgumentParser(description="Verify or publish a registered projection")
    parser.add_argument("--record-id", required=True)
    parser.add_argument("--agent", default="codex")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--push", action="store_true")
    mode.add_argument("--preview", action="store_true")
    parser.add_argument("--force-dirty", action="store_true")
    parser.add_argument("--skip-tests", action="store_true")
    return parser


def verify_source(path, ref, publisher_script):
    from scripts.workspace.runtime import WORKSPACE_ROOT

    result = run_git(["git", "show", f"{ref}:PROJECTION_SOURCE.json"], path)
    if result.returncode:
        raise RuntimeError("Missing projection provenance; audit required")
    marker = json.loads(result.stdout)
    revision = marker.get("source_revision") if isinstance(marker, dict) else None
    if (not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{40}", revision)
            or marker.get("publisher") != publisher_script
            or run_git(["git", "merge-base", "--is-ancestor", revision, "HEAD"], WORKSPACE_ROOT).returncode):
        raise RuntimeError("Unrecognized projection provenance; audit required")
    tree = run_git(["git", "ls-tree", "-r", "-z", ref], path)
    if tree.returncode or any(not item.startswith(("100644 blob ", "100755 blob "))
                              for item in tree.stdout.split("\0") if item):
        raise RuntimeError("Unexpected projection tree; audit required")


def publish(publisher_id, script, configure, argv=None):
    from scripts.workspace.governance.configuration import POLICY_PATH, load_yaml
    from scripts.workspace.runtime import WORKSPACE_ROOT
    from scripts.publishing.workspace_state import workspace_clean_for_record

    args = build_parser().parse_args(argv)
    if args.force_dirty and not args.preview:
        raise SystemExit("--force-dirty is available only for a preview")
    try:
        policy = load_yaml(POLICY_PATH)
        entry = policy["managed_platform_publishers"][publisher_id]
        staging = Path(entry["staging_path"])
        remote, = entry["remote_urls"]
        require_managed_publish_authorization(publisher_id=publisher_id, publisher_script=script,
            record_id=args.record_id, agent=args.agent, staging_path=str(staging), remote_url=remote)
        if not args.force_dirty and not workspace_clean_for_record(WORKSPACE_ROOT, args.record_id):
            raise RuntimeError("Workspace must be clean before synchronization")
        result = run_git(["git", "rev-parse", "HEAD"], WORKSPACE_ROOT)
        if result.returncode:
            raise RuntimeError("Cannot resolve Workspace revision")
        revision = result.stdout.strip()
        if args.push:
            from scripts.publishing.sync_public_projections import integrated_main_error, git_ref
            error = integrated_main_error(revision, git_ref("refs/heads/main"), git_ref("refs/remotes/origin/main"))
            if error:
                raise RuntimeError(error)
        export, verifier = configure(policy)
        def verify_baseline(path, ref):
            if verifier:
                verifier(path, ref)
            else:
                verify_source(path, ref, script)
                verify_cached_revision(path, ref)
        with projection_cache_lock(staging):
            if any(item.name not in {"checkout", "publish.lock"} for item in staging.iterdir()):
                raise RuntimeError("Registered staging has unexpected contents; audit required")
            checkout = staging / "checkout"
            baseline = prepare_initializable_staging(checkout, remote, verify_baseline)
            if baseline and not verifier:
                remember_revision(checkout, baseline)
            export(checkout, revision, args)
            reject_linked_payload(checkout)
            current = run_git(["git", "rev-parse", "HEAD"], WORKSPACE_ROOT)
            if current.returncode or current.stdout.strip() != revision or (
                not args.force_dirty and not workspace_clean_for_record(WORKSPACE_ROOT, args.record_id)
            ):
                raise RuntimeError("Workspace changed during generation; inspect the retained checkout")
            if args.preview:
                preview_staging_remotely(checkout, f"preview: {publisher_id}")
                if baseline is None:
                    clear_verified_export(checkout)
                    result = run_git(["git", "update-ref", "-d", "refs/heads/main"], checkout)
                    if result.returncode:
                        raise RuntimeError("Cannot restore empty cache after preview")
            elif args.push:
                commit_and_push(checkout, f"sync: {publisher_id}")
                result = run_git(["git", "rev-parse", "HEAD"], checkout)
                remote_head = run_git(["git", "ls-remote", remote, "refs/heads/main"])
                if (result.returncode or remote_head.returncode
                        or remote_head.stdout.split()[:1] != [result.stdout.strip()]):
                    raise RuntimeError("Cannot confirm published projection revision")
                if not verifier:
                    remember_revision(checkout, result.stdout.strip())
                print(f"[OK] Workspace {revision}; projection {result.stdout.strip()}")
            else:
                clear_verified_export(checkout)
                print(f"[OK] Dry run verified Workspace {revision}; no remote changes")
        print("[INFO] Retained verified Git checkout for incremental publication")
    except (RuntimeError, ValueError, KeyError, OSError, subprocess.TimeoutExpired) as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        return 1
    return 0


def verify_cached_revision(path, ref):
    pin = run_git(["git", "rev-parse", "--verify", "--quiet", "refs/projection/verified"], path)
    if pin.returncode == 0:
        if pin.stdout.strip() != ref:
            raise RuntimeError("Remote changed outside this cache; audit required")
        return
    # Inspect the parent on first contact. A manual edit that merely retained
    # the last publisher's provenance must never become the trusted baseline.
    changed = run_git(["git", "diff-tree", "--root", "--no-commit-id", "--name-only",
                       "-r", ref, "--", "PROJECTION_SOURCE.json"], path)
    if pin.returncode != 1 or changed.returncode or changed.stdout.strip() != "PROJECTION_SOURCE.json":
        raise RuntimeError("Cannot establish a fresh projection baseline; audit required")


def remember_revision(checkout, revision):
    if run_git(["git", "update-ref", "refs/projection/verified", revision], checkout).returncode:
        raise RuntimeError("Unable to record verified remote revision")

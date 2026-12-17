"""Shared mechanics for registered, generated GitHub projections."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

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


@contextmanager
def projection_cache_lock(staging: Path):
    """Serialize use of a retained checkout, including after process failure."""
    lock_path = staging / "publish.lock"
    if any(_is_link(path) for path in (lock_path, *lock_path.parents)):
        raise RuntimeError("registered publisher cache must not contain links")
    staging.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError("registered publisher cache is in use") from error
        yield


def reject_linked_payload(path: Path) -> None:
    """Do not pass linked or redirected payload entries to a mutating Git command."""
    pending = [path]
    while pending:
        parent = pending.pop()
        for entry in parent.iterdir():
            if parent == path and entry.name == ".git":
                continue
            if _is_link(entry):
                raise RuntimeError("registered projection cache contains a linked payload")
            if entry.is_dir():
                pending.append(entry)


def _is_link(path: Path) -> bool:
    """Reject symlinks and Windows reparse points, including on Python 3.11."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise RuntimeError(f"cannot inspect registered staging path: {path}") from exc
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def is_managed_staging_path(path: Path, root: Path, checkout_name: str) -> bool:
    try:
        resolved, expected_root = path.resolve(), root.resolve()
        resolved.relative_to(expected_root)
    except ValueError:
        return False
    return resolved.parent == expected_root and resolved.name == checkout_name


def cleanup_staging(staging: Path, managed_path: Path, keep: bool = False) -> bool:
    path = staging.resolve()
    if keep or not path.exists():
        return True
    if path != managed_path.resolve():
        print(f"[WARN] Custom staging path was not removed automatically: {path}")
        return False

    def remove_readonly(function, filename, _exc_info):
        os.chmod(filename, stat.S_IWRITE)
        function(filename)

    try:
        shutil.rmtree(path, onerror=remove_readonly)
    except OSError as exc:
        print(f"[WARN] Staging cleanup failed: {exc}")
        return False
    return True


def prepare_staging(staging: Path, remote_url: str, branch: str = "main") -> None:
    """Reset an authorized disposable checkout to its remote baseline and empty the tree."""
    path = staging.resolve()
    if not (path / ".git").is_dir():
        if path.exists() and any(path.iterdir()):
            raise RuntimeError(f"staging path is not an empty git checkout: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        result = run_git(["git", "clone", "--branch", branch, remote_url, str(path)], timeout=240)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "git clone failed")

    remote = run_git(["git", "remote", "get-url", "origin"], path)
    command = (
        ["git", "remote", "set-url", "origin", remote_url]
        if remote.returncode == 0
        else ["git", "remote", "add", "origin", remote_url]
    )
    result = run_git(command, path)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"failed: {' '.join(command)}")

    for command in (
        ["git", "fetch", "origin", branch],
        ["git", "checkout", branch],
        ["git", "reset", "--hard", f"origin/{branch}"],
        ["git", "clean", "-fdx"],
        ["git", "rm", "-r", "--ignore-unmatch", "."],
    ):
        result = run_git(command, path)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or f"failed: {' '.join(command)}")


def prepare_initializable_staging(staging: Path, remote_url: str, verify_baseline, branch: str = "main") -> str | None:
    """Opt-in bootstrap after publisher authorization; reject unknown remote contents.

    Existing publishers retain prepare_staging's behavior. The caller verifies the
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
        checked("fetch", "--depth=1", "--filter=blob:none", "--no-tags", "origin",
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
    from scripts.workspace.agent_governance import (
        POLICY_PATH, check_managed_platform_publish, load_manifest, load_registry, load_yaml,
    )

    result = check_managed_platform_publish(
        load_yaml(POLICY_PATH), load_manifest(), registry=load_registry(),
        publisher_id=publisher_id, publisher_script=publisher_script,
        agent_name=agent, record_id=record_id,
        staging_path=staging_path, remote_url=remote_url,
    )
    if result["status"] != "ALLOW":
        raise ValueError(result["reason"])


def preview_staging_remotely(staging: Path, message: str) -> str:
    """Push generated staging to a unique temporary remote branch, then delete it."""
    if not sys.stdin.isatty():
        raise RuntimeError("remote preview requires an interactive terminal")

    path = staging.resolve()
    remote = run_git(["git", "remote", "get-url", "origin"], path)
    if remote.returncode or not remote.stdout.strip():
        raise RuntimeError(remote.stderr.strip() or "staging checkout has no origin remote")

    branch = f"codex-preview/{uuid.uuid4().hex}"
    refs = run_git(["git", "ls-remote", "--heads", "origin", f"refs/heads/{branch}"], path)
    if refs.returncode:
        raise RuntimeError(refs.stderr.strip() or "could not check temporary preview branch")
    if refs.stdout.strip():
        raise RuntimeError(f"temporary preview branch already exists: {branch}")

    published_head: str | None = None
    created = False
    try:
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
        created = remote_head == published_head
        if not created:
            if remote_head:
                print(
                    f"[WARN] Preview branch moved to another revision and was left untouched; inspect ref: {branch}",
                    file=sys.stderr,
                )
            raise RuntimeError(push_error or "temporary preview branch was not created at the expected revision")
        print(f"[PREVIEW] Inspect registered remote branch: {branch}")
        input("Press Enter after inspecting the preview; the temporary branch will be deleted. ")
        return branch
    finally:
        if created and published_head:
            deleted = run_git(
                [
                    "git", "push", f"--force-with-lease=refs/heads/{branch}:{published_head}",
                    "origin", f":refs/heads/{branch}",
                ],
                path,
                timeout=240,
            )
            if deleted.returncode:
                print(
                    f"[WARN] Temporary preview branch may remain; inspect and clean up if it still points to {published_head}: {branch}",
                    file=sys.stderr,
                )
                raise RuntimeError(
                    deleted.stderr.strip()
                    or f"temporary preview branch could not be safely deleted: {branch}"
                )

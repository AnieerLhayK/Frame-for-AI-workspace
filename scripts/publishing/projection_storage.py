"""Validate and lock staging paths before synchronizing a projection."""
from __future__ import annotations

import os
import shutil
import stat
from contextlib import contextmanager
from pathlib import Path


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

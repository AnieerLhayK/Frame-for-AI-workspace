"""Path comparison and matching across Windows and POSIX hosts."""
from __future__ import annotations

import fnmatch
from pathlib import Path, PurePosixPath, PureWindowsPath


def normalize_relative(value: str) -> str:
    return value.replace("\\", "/").strip("/")


def is_absolute_path(value: str) -> bool:
    return PureWindowsPath(value).is_absolute() or PurePosixPath(value).is_absolute()


def absolute_path_is_within(value: str, root: str) -> bool:
    return absolute_path_relative_to(value, root) is not None


def absolute_paths_equal(left: str, right: str) -> bool:
    """Compare Windows or POSIX absolute paths without relying on this host."""
    return (
        absolute_path_relative_to(left, right) == ""
        and absolute_path_relative_to(right, left) == ""
    )


def absolute_path_relative_to(value: str, root: str) -> str | None:
    value_windows = PureWindowsPath(value)
    root_windows = PureWindowsPath(root)
    if value_windows.is_absolute() and root_windows.is_absolute():
        value_parts = tuple(part.casefold() for part in value_windows.parts)
        root_parts = tuple(part.casefold() for part in root_windows.parts)
        if value_parts[: len(root_parts)] == root_parts:
            return "/".join(value_windows.parts[len(root_windows.parts) :])
        return None

    value_posix = PurePosixPath(value)
    root_posix = PurePosixPath(root)
    if value_posix.is_absolute() and root_posix.is_absolute():
        if value_posix.parts[: len(root_posix.parts)] == root_posix.parts:
            return "/".join(value_posix.parts[len(root_posix.parts) :])
        return None
    return None


def is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def path_matches(value: str, pattern: str) -> bool:
    normalized = normalize_relative(value)
    expected = normalize_relative(pattern)
    if expected == "**":
        return True
    if expected.endswith("/**"):
        prefix = expected[:-3].rstrip("/").casefold()
        return normalized.casefold() == prefix or normalized.casefold().startswith(prefix + "/")
    return fnmatch.fnmatchcase(normalized.casefold(), expected.casefold())

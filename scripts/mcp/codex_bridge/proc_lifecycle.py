"""Subprocess tree termination and shielded async cleanup helpers."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any


def kill_process_tree(pid: int, on_warning: Callable[[str], None] | None = None) -> None:
    """Terminate a process tree (Windows `taskkill /T /F` or POSIX process group)."""
    if sys.platform == "win32":
        try:
            res = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                check=False,
                timeout=5,
            )
            if res.returncode != 0 and on_warning is not None:
                detail = (res.stderr or res.stdout or b"").decode("utf-8", errors="replace").strip()
                on_warning(f"[cleanup] taskkill pid={pid} exit={res.returncode} {detail}\n")
        except (OSError, subprocess.SubprocessError) as exc:
            if on_warning is not None:
                on_warning(f"[cleanup] taskkill pid={pid} error={exc}\n")
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def terminate_process(
    proc: asyncio.subprocess.Process,
    on_warning: Callable[[str], None] | None = None,
) -> None:
    """Sweep the full process tree while parent PID is live, then fallback to proc.kill()."""
    if proc.pid is not None:
        kill_process_tree(proc.pid, on_warning=on_warning)
    if proc.returncode is None:
        try:
            proc.kill()
        except OSError:
            pass


async def _run_cleanup_steps(
    proc: asyncio.subprocess.Process,
    tasks_to_cancel: list[asyncio.Task[Any]],
    on_warning: Callable[[str], None] | None = None,
) -> None:
    terminate_process(proc, on_warning=on_warning)
    for task in tasks_to_cancel:
        if not task.done():
            task.cancel()
    try:
        await asyncio.wait_for(
            asyncio.gather(*tasks_to_cancel, return_exceptions=True), timeout=3.0
        )
    except asyncio.TimeoutError:
        if on_warning is not None:
            on_warning("[cleanup] timed out waiting for reader/writer tasks to cancel\n")
    if proc.returncode is None:
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            if on_warning is not None:
                on_warning(f"[cleanup] timed out waiting for pid={proc.pid} to exit\n")


async def cleanup_subprocess(
    proc: asyncio.subprocess.Process,
    tasks_to_cancel: list[asyncio.Task[Any]],
    on_warning: Callable[[str], None] | None = None,
) -> None:
    """Run process cleanup shielded against repeated CancelledError."""
    cleanup_task = asyncio.create_task(_run_cleanup_steps(proc, tasks_to_cancel, on_warning))
    cancelled: asyncio.CancelledError | None = None
    deadline: float | None = None
    while not cleanup_task.done():
        try:
            if deadline is None:
                await asyncio.shield(cleanup_task)
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                await asyncio.wait_for(asyncio.shield(cleanup_task), timeout=remaining)
        except asyncio.CancelledError as exc:
            cancelled = exc
            if deadline is None:
                deadline = time.monotonic() + 5.5
        except asyncio.TimeoutError:
            break
    if cancelled is not None:
        raise cancelled

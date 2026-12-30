"""Governed async Codex CLI ops jobs gated by active `external_write` Workspace TASKs."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from codex_agy_family.native import build_codex_env, extract_assistant_text, extract_session_id
from scripts.mcp.codex_agy_family import codex_queue
from scripts.mcp.codex_bridge.governance_guard import WORKSPACE_ROOT

TASK_ID_RE = re.compile(r"^TASK-[0-9]{8}-[0-9]{3,}$")
JOB_ID_RE = re.compile(r"^job-[0-9a-f]{12}$")
VALID_SANDBOXES = frozenset(("read-only", "workspace-write", "danger-full-access"))
VALID_REASONING_EFFORTS = frozenset(("low", "medium", "high", "xhigh"))

ExternalWriteChecker = Callable[[str, str], None]


def default_check_external_write_task(caller_agent: str, record_id: str) -> None:
    """Verify `record_id` is an active Workspace TASK with `external_write` owned by `caller_agent`."""
    from scripts.workspace.task_record_store import active_registration, read_record

    if not isinstance(record_id, str) or not TASK_ID_RE.fullmatch(record_id.strip()):
        raise PermissionError(f"Invalid TASK record_id: {record_id!r}")
    clean_id = record_id.strip()
    try:
        active_registration(clean_id, "external_write")
    except Exception as exc:
        raise PermissionError(f"TASK {clean_id} is not actively registered for external_write: {exc}") from exc
    _, task = read_record(clean_id)
    owner = task.get("owner") if isinstance(task, dict) else None
    owner_agent = owner.get("agent") if isinstance(owner, dict) else None
    if owner_agent != caller_agent or task.get("ended_at"):
        raise PermissionError(
            f"TASK {clean_id} owner mismatch or already ended (expected {caller_agent!r}, got {owner_agent!r})"
        )


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _terminate_pid_tree(pid: int) -> None:
    if pid <= 0:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=10,
        )
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


class AsyncCodexJobManager:
    """Manages detached, TASK-gated asynchronous Codex CLI operations."""

    def __init__(
        self,
        *,
        caller_agent: str,
        jobs_dir: Path,
        codex_bin: str | None = None,
        default_worktree: Path = WORKSPACE_ROOT,
        task_checker: ExternalWriteChecker | None = None,
    ) -> None:
        self.caller_agent = caller_agent
        self.jobs_dir = Path(jobs_dir)
        self.codex_bin = codex_bin
        self.default_worktree = Path(default_worktree)
        self._check_task = task_checker or default_check_external_write_task
        self._procs: dict[str, subprocess.Popen[Any]] = {}

    def _meta_path(self, job_id: str) -> Path:
        if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id.strip()):
            raise ValueError(f"Invalid job_id: {job_id!r}")
        return self.jobs_dir / f"{job_id.strip()}.json"

    def _read_meta(self, job_id: str) -> dict[str, Any]:
        path = self._meta_path(job_id)
        if not path.is_file():
            raise FileNotFoundError(f"Job not found: {job_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_meta(self, job_id: str, data: dict[str, Any]) -> None:
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        path = self._meta_path(job_id)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    def _parse_log_summary(self, log_path: Path, tail_lines: int) -> dict[str, Any]:
        if not log_path.is_file():
            return {"session_id": None, "latest_message": None, "tail": []}
        raw_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        session_id: str | None = None
        latest_message: str | None = None
        for line in raw_lines:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                event = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                session_id = extract_session_id(event) or session_id
                latest_message = extract_assistant_text(event) or latest_message
        clamped_tail = max(0, min(int(tail_lines), 200))
        tail = raw_lines[-clamped_tail:] if clamped_tail > 0 else []
        return {"session_id": session_id, "latest_message": latest_message, "tail": tail}

    def start_job(
        self,
        *,
        record_id: str,
        prompt: str,
        worktree: str | None = None,
        sandbox: str = "workspace-write",
        model: str | None = None,
        reasoning_effort: str | None = None,
        timeout_sec: int = 1800,
    ) -> dict[str, Any]:
        """Start a governed asynchronous Codex CLI job after verifying external_write TASK authority."""
        self._check_task(self.caller_agent, record_id)

        if not isinstance(prompt, str) or not prompt.strip() or "\x00" in prompt:
            return {"ok": False, "status": "validation_error", "error": "prompt must be a non-empty string"}
        if sandbox not in VALID_SANDBOXES:
            return {
                "ok": False,
                "status": "validation_error",
                "error": f"sandbox must be one of {sorted(VALID_SANDBOXES)}",
            }
        if reasoning_effort is not None and reasoning_effort not in VALID_REASONING_EFFORTS:
            return {
                "ok": False,
                "status": "validation_error",
                "error": f"Invalid reasoning_effort: {reasoning_effort!r}",
            }
        if model is not None and (not isinstance(model, str) or not model.strip() or model.strip().startswith("-")):
            return {"ok": False, "status": "validation_error", "error": "model must be a valid string"}

        target_wt = Path(worktree).resolve() if worktree else self.default_worktree.resolve()
        if not target_wt.is_dir():
            return {"ok": False, "status": "validation_error", "error": f"worktree does not exist: {target_wt}"}

        clamped_timeout = max(30, min(int(timeout_sec), 3600))
        exe = codex_queue.resolve_native_codex_binary(self.codex_bin)

        job_id = f"job-{uuid4().hex[:12]}"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        prompt_path = self.jobs_dir / f"{job_id}.prompt.txt"
        log_path = self.jobs_dir / f"{job_id}.ndjson"
        err_path = self.jobs_dir / f"{job_id}.stderr.log"
        prompt_path.write_text(prompt, encoding="utf-8")

        cmd = [
            exe,
            "--sandbox",
            sandbox,
            "--ask-for-approval",
            "never",
            "exec",
            "--json",
            "--skip-git-repo-check",
        ]
        if model:
            cmd.append(f"--model={model.strip()}")
        if reasoning_effort:
            cmd.extend(["-c", f"model_reasoning_effort={json.dumps(reasoning_effort)}"])
        cmd.append("-")

        popen_kwargs: dict[str, Any] = {
            "cwd": str(target_wt),
            "env": build_codex_env(),
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kwargs["start_new_session"] = True

        with prompt_path.open("rb") as stdin_f, log_path.open("wb") as stdout_f, err_path.open("wb") as stderr_f:
            proc = subprocess.Popen(cmd, stdin=stdin_f, stdout=stdout_f, stderr=stderr_f, **popen_kwargs)

        self._procs[job_id] = proc
        now_epoch = time.time()
        meta = {
            "job_id": job_id,
            "record_id": record_id.strip(),
            "caller_agent": self.caller_agent,
            "worktree": str(target_wt),
            "sandbox": sandbox,
            "model": model.strip() if model else None,
            "reasoning_effort": reasoning_effort,
            "timeout_sec": clamped_timeout,
            "pid": proc.pid,
            "status": "running",
            "exit_code": None,
            "started_at": _utc_now(),
            "started_epoch": now_epoch,
            "ended_at": None,
            "log_path": str(log_path),
            "stderr_path": str(err_path),
        }
        self._write_meta(job_id, meta)
        return {
            "ok": True,
            "status": "running",
            "job_id": job_id,
            "record_id": meta["record_id"],
            "pid": proc.pid,
            "worktree": meta["worktree"],
            "sandbox": sandbox,
            "timeout_sec": clamped_timeout,
            "log_path": str(log_path),
        }

    def job_status(self, job_id: str, *, tail_lines: int = 30) -> dict[str, Any]:
        """Return live status, session_id, latest assistant output, and recent NDJSON lines for a job."""
        try:
            meta = self._read_meta(job_id)
        except (ValueError, FileNotFoundError) as exc:
            return {"ok": False, "status": "not_found", "job_id": job_id, "error": str(exc)}

        status = str(meta.get("status") or "unknown")
        exit_code = meta.get("exit_code")
        started_epoch = float(meta.get("started_epoch") or time.time())
        elapsed_sec = round(max(0.0, time.time() - started_epoch), 2)

        if status == "running":
            proc = self._procs.get(job_id)
            if proc is not None:
                rc = proc.poll()
                if rc is not None:
                    exit_code = rc
                    status = "completed" if rc == 0 else "failed"
                    meta["status"] = status
                    meta["exit_code"] = exit_code
                    meta["ended_at"] = _utc_now()
                    self._procs.pop(job_id, None)
                    self._write_meta(job_id, meta)
                elif elapsed_sec > float(meta.get("timeout_sec") or 1800):
                    _terminate_pid_tree(int(meta.get("pid") or 0))
                    status = "timed_out"
                    meta["status"] = status
                    meta["ended_at"] = _utc_now()
                    self._procs.pop(job_id, None)
                    self._write_meta(job_id, meta)
            else:
                pid = int(meta.get("pid") or 0)
                if not _is_pid_running(pid):
                    status = "completed"
                    meta["status"] = status
                    meta["ended_at"] = _utc_now()
                    self._write_meta(job_id, meta)
                elif elapsed_sec > float(meta.get("timeout_sec") or 1800):
                    _terminate_pid_tree(pid)
                    status = "timed_out"
                    meta["status"] = status
                    meta["ended_at"] = _utc_now()
                    self._write_meta(job_id, meta)

        summary = self._parse_log_summary(Path(meta["log_path"]), tail_lines=tail_lines)
        return {
            "ok": status in ("running", "completed"),
            "job_id": meta["job_id"],
            "record_id": meta["record_id"],
            "status": status,
            "exit_code": exit_code,
            "pid": meta.get("pid"),
            "worktree": meta.get("worktree"),
            "sandbox": meta.get("sandbox"),
            "started_at": meta.get("started_at"),
            "ended_at": meta.get("ended_at"),
            "elapsed_sec": elapsed_sec,
            "session_id": summary["session_id"],
            "latest_message": summary["latest_message"],
            "tail": summary["tail"],
        }

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        """Cancel a running asynchronous Codex CLI job."""
        try:
            meta = self._read_meta(job_id)
        except (ValueError, FileNotFoundError) as exc:
            return {"ok": False, "status": "not_found", "job_id": job_id, "error": str(exc)}

        current_status = str(meta.get("status") or "unknown")
        if current_status != "running":
            return {
                "ok": True,
                "job_id": meta["job_id"],
                "status": current_status,
                "already_finished": True,
            }

        pid = int(meta.get("pid") or 0)
        _terminate_pid_tree(pid)
        proc = self._procs.pop(job_id, None)
        if proc is not None and proc.poll() is None:
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
        meta["status"] = "cancelled"
        meta["ended_at"] = _utc_now()
        self._write_meta(job_id, meta)
        return {
            "ok": True,
            "job_id": meta["job_id"],
            "record_id": meta["record_id"],
            "status": "cancelled",
            "already_finished": False,
        }

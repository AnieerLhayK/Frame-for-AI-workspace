"""Antigravity Sidecar daemon: bridges local Codex inbox messages into live GUI conversations.

Watches `<AGY_INBOX_DIR>/inbox/*.json`, dispatches each message via official
`agentapi send-message --as-user`, optionally waits for the conversation to
return to `RUN_STATE_IDLE`, correlates and extracts the latest untruncated
assistant reply for that exact turn from `transcript_full.jsonl` / `transcript.jsonl`,
and writes an atomic receipt into `<AGY_INBOX_DIR>/outbox/<msg_id>.json`.
"""

from __future__ import annotations

import collections
import concurrent.futures
import json
import logging
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

if sys.platform == "win32":
    import msvcrt

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,127}$")
ALLOWED_MODELS = {"flash_lite", "flash", "pro"}
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
ALLOWED_ACTIONS = {"send_message", "refresh_conversations"}
RESERVED_WINDOWS_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

DEFAULT_INBOX_DIR = Path.home() / ".gemini" / "config" / "sidecars" / "codex-inbox" / "queue"
DEFAULT_LOG_DIR = DEFAULT_INBOX_DIR.parent / "logs"
MAX_PROCESSED_FILES = 200
MAX_REQUEST_FILE_BYTES = 65_536
MAX_CONTENT_CHARS = 12_000
WINDOWS_CMDLINE_UTF16_LIMIT = 32_767
FLUSH_GRACE_SEC = 3.0
TERMINAL_RECEIPT_STATUSES = {
    "sent",
    "replied",
    "replied_truncated",
    "idle_no_reply",
    "reply_timeout",
    "reply_timeout_running",
    "reply_interrupted_after_restart",
    "delivery_unknown",
    "post_delivery_error",
    "send_failed",
    "expired",
    "delivery_unknown_after_restart",
    "error",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso_timestamp(ts: Any) -> float | None:
    if not isinstance(ts, str) or not ts.strip():
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _check_not_reserved_windows_name(value: str) -> None:
    if value.upper() in RESERVED_WINDOWS_NAMES:
        raise ValueError(f"Reserved Windows device name not allowed: {value!r}")


def _check_no_nul(value: str, field_name: str) -> None:
    if "\x00" in value:
        raise ValueError(f"{field_name} must not contain NUL bytes")


def atomic_write_json(target: Path, payload: dict[str, Any], retries: int = 8) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.{time.monotonic_ns()}.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        tmp.write_text(data, encoding="utf-8")
        last_exc: OSError | None = None
        for attempt in range(retries):
            try:
                os.replace(tmp, target)
                return
            except OSError as exc:
                last_exc = exc
                time.sleep(min(0.05 * (attempt + 1), 0.3))
        assert last_exc is not None
        raise last_exc
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def validate_msg_id(msg_id: Any) -> str:
    if not isinstance(msg_id, str) or not SAFE_ID_RE.fullmatch(msg_id):
        raise ValueError(f"Invalid msg_id: {msg_id!r}")
    _check_not_reserved_windows_name(msg_id)
    return msg_id


def validate_conversation_id(conversation_id: Any) -> str:
    if not isinstance(conversation_id, str) or not CONVERSATION_ID_RE.fullmatch(conversation_id):
        raise ValueError(f"Invalid conversation_id: {conversation_id!r}")
    _check_not_reserved_windows_name(conversation_id)
    return conversation_id


def validate_model(model: Any) -> str | None:
    if model is None or model == "":
        return None
    if not isinstance(model, str):
        raise ValueError(f"Invalid model type: {type(model).__name__}")
    _check_no_nul(model, "model")
    if model in ALLOWED_MODELS or MODEL_ID_RE.fullmatch(model):
        return model
    raise ValueError(f"Invalid model value: {model!r}")


def make_turn_marker(msg_id: str) -> str:
    return f"[from-codex id={msg_id}]"


def format_codex_message(content: Any, msg_id: str) -> tuple[str, str]:
    if not isinstance(content, str):
        raise ValueError("Message content must be a string")
    _check_no_nul(content, "content")
    stripped = content.strip()
    if not stripped:
        raise ValueError("Message content must not be empty")
    if len(stripped) > MAX_CONTENT_CHARS:
        raise ValueError(f"Message content exceeds {MAX_CONTENT_CHARS} chars")
    marker = make_turn_marker(msg_id)
    if stripped.startswith(marker):
        return stripped, marker
    return f"{marker} {stripped}", marker


def validate_windows_cmdline_length(cmd: list[str]) -> None:
    cmdline = subprocess.list2cmdline(cmd)
    utf16_units = (len(cmdline.encode("utf-16-le")) // 2) + 1
    if utf16_units > WINDOWS_CMDLINE_UTF16_LIMIT:
        raise ValueError(
            f"Windows command line exceeds {WINDOWS_CMDLINE_UTF16_LIMIT} UTF-16 code units ({utf16_units})"
        )


def resolve_transcript_paths(app_data_dir: Path, conversation_id: str) -> tuple[Path, Path]:
    validate_conversation_id(conversation_id)
    logs_dir = (app_data_dir / "brain" / conversation_id / ".system_generated" / "logs").resolve()
    brain_root = (app_data_dir / "brain").resolve()
    try:
        logs_dir.relative_to(brain_root)
    except ValueError as exc:
        raise ValueError("Resolved transcript path escapes brain directory") from exc
    return logs_dir / "transcript_full.jsonl", logs_dir / "transcript.jsonl"


def _read_jsonl_entries(path: Path) -> tuple[list[dict[str, Any]], bool]:
    """Read valid dict entries from a JSONL file. Returns (entries, readable)."""
    if not path.is_file():
        return [], True
    entries: list[dict[str, Any]] = []
    for attempt in range(3):
        try:
            with path.open("r", encoding="utf-8-sig", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj, dict):
                        entries.append(obj)
            return entries, True
        except OSError:
            time.sleep(0.05 * (attempt + 1))
    return [], False


def read_baseline_step_index(full_path: Path, compact_path: Path) -> int:
    full_entries, full_ok = _read_jsonl_entries(full_path)
    compact_entries, compact_ok = _read_jsonl_entries(compact_path)
    if not full_ok and not compact_ok:
        raise OSError("Unable to read transcript files to establish baseline")
    max_idx = -1
    for entry in (*full_entries, *compact_entries):
        idx = entry.get("step_index")
        if isinstance(idx, int) and idx > max_idx:
            max_idx = idx
    return max_idx


def _index_entries_by_step(entries: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    by_step: dict[int, dict[str, Any]] = {}
    for entry in entries:
        idx = entry.get("step_index")
        if isinstance(idx, int):
            by_step[idx] = entry
    return by_step


def _matches_leading_turn_marker(text: str, turn_marker: str) -> bool:
    trimmed = text.lstrip()
    if trimmed.startswith("<USER_REQUEST>"):
        trimmed = trimmed[len("<USER_REQUEST>"):].lstrip()
    if not trimmed.startswith(turn_marker):
        return False
    after = trimmed[len(turn_marker):]
    return after == "" or after[0].isspace()


def extract_turn_reply(
    full_path: Path,
    compact_path: Path,
    after_step_index: int,
    turn_marker: str,
) -> dict[str, Any] | None:
    """Correlate our turn via exact leading `turn_marker` in the first matching USER_INPUT."""
    full_entries, _ = _read_jsonl_entries(full_path)
    compact_entries, _ = _read_jsonl_entries(compact_path)
    full_by_step = _index_entries_by_step(full_entries)
    compact_by_step = _index_entries_by_step(compact_entries)

    all_steps = sorted(set(full_by_step) | set(compact_by_step))
    if not all_steps:
        return None

    def _merged_entry(step: int) -> dict[str, Any]:
        full_e = full_by_step.get(step)
        compact_e = compact_by_step.get(step)
        if full_e is not None:
            return full_e
        assert compact_e is not None
        return compact_e

    # Select the FIRST USER_INPUT after baseline starting with our exact marker.
    matched_user_step: int | None = None
    for step in all_steps:
        if step <= after_step_index:
            continue
        for candidate in (full_by_step.get(step), compact_by_step.get(step)):
            if not candidate or candidate.get("type") != "USER_INPUT":
                continue
            text = candidate.get("content")
            if isinstance(text, str) and _matches_leading_turn_marker(text, turn_marker):
                matched_user_step = step
                break
        if matched_user_step is not None:
            break

    if matched_user_step is None:
        return None

    # Bound extraction to steps after matched_user_step and before any subsequent USER_INPUT.
    next_user_step: int | None = None
    for step in all_steps:
        if step <= matched_user_step:
            continue
        entry = _merged_entry(step)
        if entry.get("type") == "USER_INPUT":
            next_user_step = step
            break

    latest: dict[str, Any] | None = None
    for step in all_steps:
        if step <= matched_user_step:
            continue
        if next_user_step is not None and step >= next_user_step:
            break

        full_e = full_by_step.get(step)
        compact_e = compact_by_step.get(step)
        chosen: dict[str, Any] | None = None
        truncated = False

        if full_e is not None and full_e.get("type") == "PLANNER_RESPONSE":
            c = full_e.get("content")
            if isinstance(c, str) and c.strip():
                chosen = full_e
                truncated = "content" in (full_e.get("truncated_fields") or [])
        if chosen is None and compact_e is not None and compact_e.get("type") == "PLANNER_RESPONSE":
            c = compact_e.get("content")
            if isinstance(c, str) and c.strip():
                chosen = compact_e
                truncated = "content" in (compact_e.get("truncated_fields") or [])

        if chosen is not None:
            latest = {
                "step_index": step,
                "user_step_index": matched_user_step,
                "created_at": chosen.get("created_at"),
                "model": chosen.get("model"),
                "content": chosen["content"],
                "truncated": truncated,
            }
    return latest


class SingleInstanceLock:
    """Best-effort cross-process lockfile preventing duplicate daemon instances on the same queue."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fh: Any = None

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = self.lock_path.open("a+b")
        try:
            if sys.platform == "win32":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            fh.seek(0)
            fh.truncate()
            fh.write(f"{os.getpid()}\n".encode("ascii"))
            fh.flush()
            self._fh = fh
        except OSError as exc:
            fh.close()
            raise RuntimeError(f"Another AgyInboxDaemon already holds lock {self.lock_path}") from exc

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            if sys.platform == "win32":
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        try:
            self._fh.close()
        except OSError:
            pass
        self._fh = None


class ConversationServiceClient:
    """Minimal Connect HTTP+JSON client for Antigravity ConversationService."""

    def __init__(self, ls_address: str, csrf_token: str, timeout_sec: float = 10.0) -> None:
        self.ls_address = ls_address.strip()
        self.csrf_token = csrf_token.strip()
        self.timeout_sec = timeout_sec

    def is_configured(self) -> bool:
        return bool(self.ls_address and self.csrf_token)

    def _post(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.is_configured():
            raise RuntimeError("ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN is not set")
        url = f"http://{self.ls_address}/product.v1.ConversationService/{method}"
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": self.csrf_token,
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}

    def list_conversations(self, page_size: int = 30) -> list[dict[str, Any]]:
        data = self._post("ListConversations", {"pageSize": page_size, "includeArchived": False})
        items = data.get("conversations") or []
        summary: list[dict[str, Any]] = []
        for conv in items:
            if not isinstance(conv, dict):
                continue
            ann = conv.get("annotations") or {}
            state = conv.get("state") or {}
            meta = conv.get("metadata") or {}
            summary.append(
                {
                    "id": conv.get("id", ""),
                    "title": ann.get("title") or state.get("summary") or "",
                    "run_state": state.get("runState") or "",
                    "update_time": state.get("updateTime") or "",
                    "project_id": meta.get("projectId") or "",
                    "pinned": bool(ann.get("pinned", False)),
                }
            )
        return summary

    def get_conversation(self, conversation_id: str) -> dict[str, Any]:
        validate_conversation_id(conversation_id)
        return self._post("GetConversation", {"conversationId": conversation_id})


class AgyInboxDaemon:
    """Watches `inbox/` with per-conversation FIFO scheduling and dispatches messages via agentapi."""

    def __init__(
        self,
        base_dir: Path,
        app_data_dir: Path,
        agentapi_exe: str,
        conv_client: ConversationServiceClient,
        logger: logging.Logger,
        poll_interval_sec: float = 0.5,
        conversations_refresh_sec: float = 10.0,
        heartbeat_interval_sec: float = 5.0,
        flush_grace_sec: float = FLUSH_GRACE_SEC,
        stabilize_sec: float = 0.6,
        max_workers: int = 4,
    ) -> None:
        self.base_dir = base_dir
        self.inbox_dir = base_dir / "inbox"
        self.processing_dir = base_dir / "processing"
        self.processed_dir = base_dir / "processed"
        self.quarantine_dir = base_dir / "quarantine"
        self.outbox_dir = base_dir / "outbox"
        self.heartbeat_path = base_dir / "heartbeat.json"
        self.conversations_path = base_dir / "conversations.json"

        self.app_data_dir = app_data_dir
        self.agentapi_exe = agentapi_exe
        self.conv_client = conv_client
        self.logger = logger
        self.poll_interval_sec = poll_interval_sec
        self.conversations_refresh_sec = conversations_refresh_sec
        self.heartbeat_interval_sec = heartbeat_interval_sec
        self.flush_grace_sec = flush_grace_sec
        self.stabilize_sec = stabilize_sec

        self._stop_event = threading.Event()
        self._sched_lock = threading.Lock()
        self._pending_by_key: dict[str, collections.deque[Path]] = {}
        self._active_keys: set[str] = set()
        self._last_ls_ok_at: str | None = None
        self._last_ls_error: str | None = None
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="agy-inbox",
        )

        for directory in (
            self.inbox_dir,
            self.processing_dir,
            self.processed_dir,
            self.quarantine_dir,
            self.outbox_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def stop(self) -> None:
        self._stop_event.set()

    def write_heartbeat(self) -> None:
        with self._sched_lock:
            queued = sum(len(q) for q in self._pending_by_key.values())
            active = len(self._active_keys)
        try:
            atomic_write_json(
                self.heartbeat_path,
                {
                    "pid": os.getpid(),
                    "updated_at": utc_now_iso(),
                    "ls_address_set": bool(self.conv_client.ls_address),
                    "csrf_token_set": bool(self.conv_client.csrf_token),
                    "agentapi_exe_set": bool(self.agentapi_exe and Path(self.agentapi_exe).is_file()),
                    "last_ls_ok_at": self._last_ls_ok_at,
                    "last_ls_error": self._last_ls_error,
                    "active_conversations": active,
                    "queued_requests": queued,
                    "base_dir": str(self.base_dir),
                },
            )
        except OSError as exc:
            self.logger.warning("Failed writing heartbeat.json: %s", exc)

    def refresh_conversations(self) -> list[dict[str, Any]]:
        if not self.conv_client.is_configured():
            self._last_ls_error = "ConversationService not configured"
            return []
        try:
            items = self.conv_client.list_conversations(page_size=30)
            self._last_ls_ok_at = utc_now_iso()
            self._last_ls_error = None
            atomic_write_json(
                self.conversations_path,
                {
                    "updated_at": self._last_ls_ok_at,
                    "conversations": items,
                },
            )
            return items
        except Exception as exc:
            self._last_ls_error = str(exc)
            self.logger.warning("Failed to refresh conversations: %s", exc)
            return []

    def recover_processing_on_startup(self) -> None:
        """Reconcile orphaned files in `processing/` after an unclean restart."""
        for path in sorted(self.processing_dir.glob("*.json")):
            msg_id = path.stem
            dispatched_marker = self.processing_dir / f"{msg_id}.dispatched"
            out_path = self.outbox_dir / f"{msg_id}.json"

            # 1. Inspect existing receipt (distinguish terminal vs preliminary waited-send receipt).
            if out_path.is_file():
                try:
                    existing = json.loads(out_path.read_text(encoding="utf-8"))
                    if isinstance(existing, dict) and existing.get("terminal") is True:
                        if self._safe_move(path, self.processed_dir / path.name):
                            self._unlink_quiet(dispatched_marker)
                        continue
                    if isinstance(existing, dict) and existing.get("status") == "sent" and existing.get("terminal") is False:
                        existing["status"] = "reply_interrupted_after_restart"
                        existing["terminal"] = True
                        existing["delivered"] = True
                        existing["error"] = "Sidecar restarted while waiting for reply; original message was already delivered."
                        existing["completed_at"] = utc_now_iso()
                        try:
                            atomic_write_json(out_path, existing)
                            if self._safe_move(path, self.quarantine_dir / path.name):
                                self._unlink_quiet(dispatched_marker)
                        except OSError as exc:
                            self.logger.error("Failed finalizing interrupted receipt for %s: %s", msg_id, exc)
                        continue
                except (OSError, json.JSONDecodeError):
                    pass

            # 2. If dispatch marker exists, delivery state is ambiguous -> quarantine (no blind replay).
            if dispatched_marker.is_file():
                self.logger.warning("Quarantining ambiguous in-flight request %s after restart", msg_id)
                wrote = False
                try:
                    atomic_write_json(
                        out_path,
                        {
                            "msg_id": msg_id,
                            "status": "delivery_unknown_after_restart",
                            "terminal": True,
                            "error": "Sidecar restarted while agentapi dispatch was in flight; not replayed to avoid duplicates.",
                            "completed_at": utc_now_iso(),
                        },
                    )
                    wrote = True
                except OSError as exc:
                    self.logger.error("Failed writing quarantine receipt for %s: %s", msg_id, exc)
                if wrote and self._safe_move(path, self.quarantine_dir / path.name):
                    self._unlink_quiet(dispatched_marker)
                continue

            # 3. Definitely unsent -> move back to inbox/ if not already there.
            target = self.inbox_dir / path.name
            if not target.exists():
                self.logger.info("Re-queuing unsent request %s after restart", msg_id)
                self._safe_move(path, target)
            else:
                self._safe_move(path, self.quarantine_dir / f"dup_{path.name}")

    def _safe_move(self, src: Path, dst: Path) -> bool:
        try:
            if src.exists():
                os.replace(src, dst)
            return True
        except OSError as exc:
            self.logger.warning("Failed moving %s -> %s: %s", src, dst, exc)
            return False

    def _unlink_quiet(self, path: Path) -> None:
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass

    def _invoke_agentapi_send(
        self,
        conversation_id: str,
        content: str,
        title: str | None = None,
        model: str | None = None,
        timeout_sec: int = 30,
    ) -> subprocess.CompletedProcess[str]:
        if not self.agentapi_exe or not Path(self.agentapi_exe).is_file():
            raise RuntimeError(f"ANTIGRAVITY_AGENTAPI_EXE not found: {self.agentapi_exe!r}")
        cmd = [self.agentapi_exe, "agentapi", "send-message", "--as-user"]
        if title:
            cmd.append(f"--title={title}")
        if model:
            cmd.append(f"--model={model}")
        cmd.extend([conversation_id, content])
        validate_windows_cmdline_length(cmd)
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )

    def _wait_for_reply(
        self,
        conversation_id: str,
        baseline_step_index: int,
        turn_marker: str,
        reply_timeout_sec: float,
    ) -> tuple[str, dict[str, Any] | None, str]:
        """Poll ConversationService until confirmed IDLE and return correlated reply."""
        deadline = time.monotonic() + reply_timeout_sec
        full_path, compact_path = resolve_transcript_paths(self.app_data_dir, conversation_id)
        saw_running = False
        idle_since: float | None = None
        last_known_state = "UNKNOWN"

        while time.monotonic() < deadline and not self._stop_event.is_set():
            poll_ok = False
            current_state = ""
            if self.conv_client.is_configured():
                try:
                    conv = self.conv_client.get_conversation(conversation_id)
                    state = (conv.get("conversation") or conv).get("state") or {}
                    current_state = str(state.get("runState") or "")
                    if current_state:
                        poll_ok = True
                        last_known_state = current_state
                        if current_state == "RUN_STATE_RUNNING":
                            saw_running = True
                            idle_since = None
                        elif current_state == "RUN_STATE_IDLE" and idle_since is None:
                            idle_since = time.monotonic()
                except Exception as exc:
                    self.logger.debug("GetConversation poll error for %s: %s", conversation_id, exc)

            reply = extract_turn_reply(full_path, compact_path, baseline_step_index, turn_marker)

            if poll_ok and current_state == "RUN_STATE_IDLE":
                idle_elapsed = (time.monotonic() - idle_since) if idle_since is not None else 0.0
                if reply is not None and not reply["truncated"] and idle_elapsed >= self.stabilize_sec:
                    # Re-read once after stabilization so delayed final planner text overrides intermediate text.
                    stable_reply = extract_turn_reply(full_path, compact_path, baseline_step_index, turn_marker)
                    if stable_reply is not None and not stable_reply["truncated"]:
                        return "replied", stable_reply, "Conversation confirmed IDLE with stabilized correlated reply."
                if idle_elapsed >= self.flush_grace_sec:
                    if reply is not None:
                        return (
                            "replied_truncated",
                            reply,
                            "Conversation IDLE after flush grace period; only truncated compact transcript was available.",
                        )
                    if saw_running:
                        return "idle_no_reply", None, "Conversation returned to IDLE without a new correlated text reply."
            elif not self.conv_client.is_configured() and reply is not None and not reply["truncated"]:
                return "replied", reply, "Extracted correlated reply from transcript without LS state polling."

            time.sleep(0.25)

        reply = extract_turn_reply(full_path, compact_path, baseline_step_index, turn_marker)
        if last_known_state == "RUN_STATE_RUNNING":
            return (
                "reply_timeout_running",
                reply,
                f"Timed out after {reply_timeout_sec}s while conversation was still RUNNING.",
            )
        return "reply_timeout", reply, f"Timed out after {reply_timeout_sec}s waiting for confirmed IDLE reply (last_state={last_known_state})."

    def _parse_and_validate_request(self, claimed_path: Path) -> dict[str, Any]:
        size = claimed_path.stat().st_size
        if size > MAX_REQUEST_FILE_BYTES:
            raise ValueError(f"Request file exceeds {MAX_REQUEST_FILE_BYTES} bytes ({size})")
        raw = claimed_path.read_text(encoding="utf-8-sig")
        req = json.loads(raw)
        if not isinstance(req, dict):
            raise ValueError("Request JSON must be an object")

        stem_id = validate_msg_id(claimed_path.stem)
        payload_id = req.get("msg_id")
        if payload_id is not None:
            if validate_msg_id(payload_id) != stem_id:
                raise ValueError(f"msg_id mismatch: filename={stem_id!r}, payload={payload_id!r}")

        action = req.get("action", "send_message")
        if not isinstance(action, str) or action not in ALLOWED_ACTIONS:
            raise ValueError(f"Unsupported action: {action!r}")

        parsed: dict[str, Any] = {"msg_id": stem_id, "action": action}

        expires_at = req.get("expires_at")
        if expires_at is not None:
            exp_ts = parse_iso_timestamp(expires_at)
            if exp_ts is None:
                raise ValueError(f"Invalid expires_at timestamp: {expires_at!r}")
            parsed["expires_ts"] = exp_ts

        if action == "refresh_conversations":
            return parsed

        parsed["conversation_id"] = validate_conversation_id(req.get("conversation_id"))
        formatted, marker = format_codex_message(req.get("content"), stem_id)
        parsed["formatted_content"] = formatted
        parsed["turn_marker"] = marker

        title = req.get("title")
        if title is not None:
            if not isinstance(title, str):
                raise ValueError("title must be a string")
            _check_no_nul(title, "title")
            parsed["title"] = title.strip()[:120] or None
        else:
            parsed["title"] = None

        parsed["model"] = validate_model(req.get("model"))

        wait_val = req.get("wait_for_reply", False)
        if not isinstance(wait_val, bool):
            raise ValueError("wait_for_reply must be a boolean")
        parsed["wait_for_reply"] = wait_val

        timeout_val = req.get("reply_timeout_sec", 120)
        if isinstance(timeout_val, bool) or not isinstance(timeout_val, (int, float)) or not math.isfinite(timeout_val):
            raise ValueError("reply_timeout_sec must be a finite number")
        parsed["reply_timeout_sec"] = max(5.0, min(float(timeout_val), 300.0))
        return parsed

    def process_file(self, claimed_path: Path) -> None:
        msg_id = claimed_path.stem
        started_at = utc_now_iso()
        dispatched_marker = self.processing_dir / f"{msg_id}.dispatched"
        receipt_persisted = False
        delivery_state = "unsent"  # unsent | in_flight | delivered
        conversation_id: str | None = None

        try:
            parsed = self._parse_and_validate_request(claimed_path)
            msg_id = parsed["msg_id"]
            out_path = self.outbox_dir / f"{msg_id}.json"

            # Check expiration before executing side effects.
            exp_ts = parsed.get("expires_ts")
            if exp_ts is not None and time.time() > exp_ts:
                atomic_write_json(
                    out_path,
                    {
                        "msg_id": msg_id,
                        "status": "expired",
                        "terminal": True,
                        "delivered": False,
                        "error": "Request expired before dispatch.",
                        "started_at": started_at,
                        "completed_at": utc_now_iso(),
                    },
                )
                receipt_persisted = True
                return

            if parsed["action"] == "refresh_conversations":
                items = self.refresh_conversations()
                atomic_write_json(
                    out_path,
                    {
                        "msg_id": msg_id,
                        "action": "refresh_conversations",
                        "status": "ok",
                        "terminal": True,
                        "started_at": started_at,
                        "completed_at": utc_now_iso(),
                        "conversations_count": len(items),
                    },
                )
                receipt_persisted = True
                return

            conversation_id = parsed["conversation_id"]
            full_path, compact_path = resolve_transcript_paths(self.app_data_dir, conversation_id)
            baseline_step = read_baseline_step_index(full_path, compact_path)

            # Final expiration check immediately before dispatch.
            if exp_ts is not None and time.time() > exp_ts:
                atomic_write_json(
                    out_path,
                    {
                        "msg_id": msg_id,
                        "conversation_id": conversation_id,
                        "status": "expired",
                        "terminal": True,
                        "delivered": False,
                        "error": "Request expired during baseline acquisition before dispatch.",
                        "started_at": started_at,
                        "completed_at": utc_now_iso(),
                    },
                )
                receipt_persisted = True
                return

            # Record dispatch intent before invoking agentapi so crashes are detectable.
            dispatched_marker.write_text(utc_now_iso(), encoding="utf-8")
            delivery_state = "in_flight"

            try:
                proc = self._invoke_agentapi_send(
                    conversation_id=conversation_id,
                    content=parsed["formatted_content"],
                    title=parsed["title"],
                    model=parsed["model"],
                )
            except subprocess.TimeoutExpired as exc:
                atomic_write_json(
                    out_path,
                    {
                        "msg_id": msg_id,
                        "conversation_id": conversation_id,
                        "status": "delivery_unknown",
                        "terminal": True,
                        "error": f"agentapi send-message timed out after {exc.timeout}s; delivery state is unknown.",
                        "started_at": started_at,
                        "completed_at": utc_now_iso(),
                    },
                )
                receipt_persisted = True
                return

            if proc.returncode != 0:
                delivery_state = "unsent"
                atomic_write_json(
                    out_path,
                    {
                        "msg_id": msg_id,
                        "conversation_id": conversation_id,
                        "status": "send_failed",
                        "terminal": True,
                        "delivered": False,
                        "exit_code": proc.returncode,
                        "stdout": proc.stdout.strip(),
                        "stderr": proc.stderr.strip(),
                        "started_at": started_at,
                        "completed_at": utc_now_iso(),
                    },
                )
                receipt_persisted = True
                self.logger.error("agentapi send-message failed for %s: %s", msg_id, proc.stderr.strip())
                return

            delivery_state = "delivered"
            sent_at = utc_now_iso()
            self.logger.info(
                "Dispatched %s -> conversation %s (wait=%s)",
                msg_id,
                conversation_id,
                parsed["wait_for_reply"],
            )

            if not parsed["wait_for_reply"]:
                # Single terminal write for fire-and-forget sends.
                atomic_write_json(
                    out_path,
                    {
                        "msg_id": msg_id,
                        "conversation_id": conversation_id,
                        "status": "sent",
                        "terminal": True,
                        "delivered": True,
                        "turn_marker": parsed["turn_marker"],
                        "baseline_step_index": baseline_step,
                        "stdout": proc.stdout.strip(),
                        "started_at": started_at,
                        "sent_at": sent_at,
                        "completed_at": sent_at,
                    },
                )
                receipt_persisted = True
                return

            # For waited sends, write preliminary non-terminal "sent" receipt.
            preliminary: dict[str, Any] = {
                "msg_id": msg_id,
                "conversation_id": conversation_id,
                "status": "sent",
                "terminal": False,
                "delivered": True,
                "turn_marker": parsed["turn_marker"],
                "baseline_step_index": baseline_step,
                "stdout": proc.stdout.strip(),
                "started_at": started_at,
                "sent_at": sent_at,
            }
            try:
                atomic_write_json(out_path, preliminary)
            except OSError as exc:
                self.logger.warning("Preliminary receipt write failed for %s: %s", msg_id, exc)

            reply_status, reply_obj, detail = self._wait_for_reply(
                conversation_id=conversation_id,
                baseline_step_index=baseline_step,
                turn_marker=parsed["turn_marker"],
                reply_timeout_sec=parsed["reply_timeout_sec"],
            )
            preliminary["status"] = reply_status
            preliminary["terminal"] = True
            preliminary["detail"] = detail
            preliminary["reply"] = reply_obj
            preliminary["completed_at"] = utc_now_iso()
            atomic_write_json(out_path, preliminary)
            receipt_persisted = True

        except Exception as exc:
            self.logger.exception("Error processing %s (delivery_state=%s)", claimed_path.name, delivery_state)
            safe_out_id = msg_id if SAFE_ID_RE.fullmatch(msg_id) else f"invalid_{int(time.time())}"
            if not receipt_persisted:
                err_status = (
                    "post_delivery_error"
                    if delivery_state == "delivered"
                    else ("delivery_unknown" if delivery_state == "in_flight" else "error")
                )
                try:
                    atomic_write_json(
                        self.outbox_dir / f"{safe_out_id}.json",
                        {
                            "msg_id": safe_out_id,
                            "conversation_id": conversation_id,
                            "status": err_status,
                            "terminal": True,
                            "delivered": delivery_state == "delivered",
                            "error": str(exc),
                            "started_at": started_at,
                            "completed_at": utc_now_iso(),
                        },
                    )
                    receipt_persisted = True
                except OSError as pub_exc:
                    self.logger.error("Failed writing error receipt for %s: %s", safe_out_id, pub_exc)
        finally:
            if receipt_persisted:
                if self._safe_move(claimed_path, self.processed_dir / claimed_path.name):
                    self._unlink_quiet(dispatched_marker)
                self._prune_processed()

    def _prune_processed(self) -> None:
        files = sorted(self.processed_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)
        excess = len(files) - MAX_PROCESSED_FILES
        for old in files[: max(0, excess)]:
            self._unlink_quiet(old)

    def _peek_scheduling_key(self, path: Path) -> str:
        try:
            if path.stat().st_size > MAX_REQUEST_FILE_BYTES:
                return f"invalid:{path.stem}"
            req = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(req, dict):
                conv_id = req.get("conversation_id")
                if isinstance(conv_id, str) and CONVERSATION_ID_RE.fullmatch(conv_id):
                    return f"conv:{conv_id}"
        except Exception:
            pass
        return f"misc:{path.stem}"

    def _run_key_worker(self, key: str, path: Path) -> None:
        try:
            self.process_file(path)
        except Exception:
            self.logger.exception("Unhandled worker exception for %s", path.name)
        finally:
            with self._sched_lock:
                q = self._pending_by_key.get(key)
                if q and not self._stop_event.is_set():
                    next_path = q.popleft()
                    if not q:
                        self._pending_by_key.pop(key, None)
                    # Re-submit to executor tail so other conversations get fair turns.
                    self._executor.submit(self._run_key_worker, key, next_path)
                else:
                    self._pending_by_key.pop(key, None)
                    self._active_keys.discard(key)

    def _claim_exclusively(self, src: Path) -> Path | None:
        dst = self.processing_dir / src.name
        if dst.exists():
            self.logger.warning("Skipping duplicate claim for %s (already in processing/)", src.name)
            return None
        try:
            os.rename(src, dst)
            return dst
        except FileExistsError:
            return None
        except OSError:
            return None

    def poll_once(self) -> int:
        dispatched = 0
        candidates = sorted(self.inbox_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)
        for path in candidates:
            if path.name.startswith("."):
                continue
            claimed = self._claim_exclusively(path)
            if claimed is None:
                continue
            key = self._peek_scheduling_key(claimed)
            with self._sched_lock:
                if key in self._active_keys:
                    self._pending_by_key.setdefault(key, collections.deque()).append(claimed)
                else:
                    self._active_keys.add(key)
                    self._executor.submit(self._run_key_worker, key, claimed)
            dispatched += 1
        return dispatched

    def run_forever(self) -> None:
        self.logger.info(
            "AgyInboxDaemon starting: base_dir=%s ls_set=%s agentapi_set=%s",
            self.base_dir,
            self.conv_client.is_configured(),
            bool(self.agentapi_exe),
        )
        self.recover_processing_on_startup()
        self.write_heartbeat()
        self.refresh_conversations()
        last_hb = time.monotonic()
        last_conv = time.monotonic()

        try:
            while not self._stop_event.is_set():
                now = time.monotonic()
                if now - last_hb >= self.heartbeat_interval_sec:
                    self.write_heartbeat()
                    last_hb = now
                if now - last_conv >= self.conversations_refresh_sec:
                    self.refresh_conversations()
                    last_conv = now
                self.poll_once()
                self._stop_event.wait(self.poll_interval_sec)
        finally:
            self._executor.shutdown(wait=True, cancel_futures=False)
            self.logger.info("AgyInboxDaemon stopped cleanly.")


def _configure_logger(log_dir: Path) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("agy_inbox_daemon")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(
            log_dir / "daemon.log",
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    return logger


def main() -> int:
    base_dir = Path(os.environ.get("AGY_INBOX_DIR") or DEFAULT_INBOX_DIR)
    log_dir = Path(os.environ.get("AGY_INBOX_LOG_DIR") or DEFAULT_LOG_DIR)
    app_data_dir = Path(
        os.environ.get("ANTIGRAVITY_APP_DATA_DIR")
        or (Path.home() / ".gemini" / "antigravity")
    )
    agentapi_exe = os.environ.get("ANTIGRAVITY_AGENTAPI_EXE") or ""
    ls_address = os.environ.get("ANTIGRAVITY_LS_ADDRESS") or ""
    csrf_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN") or ""

    logger = _configure_logger(log_dir)
    lock = SingleInstanceLock(base_dir / "daemon.lock")
    try:
        lock.acquire()
    except RuntimeError as exc:
        logger.error("%s", exc)
        return 1

    conv_client = ConversationServiceClient(ls_address=ls_address, csrf_token=csrf_token)
    daemon = AgyInboxDaemon(
        base_dir=base_dir,
        app_data_dir=app_data_dir,
        agentapi_exe=agentapi_exe,
        conv_client=conv_client,
        logger=logger,
    )

    def _handle_signal(_signum: int, _frame: Any) -> None:
        daemon.stop()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    try:
        daemon.run_forever()
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())

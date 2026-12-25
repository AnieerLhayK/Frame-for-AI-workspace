"""Persistent session registry preventing cross-mode or cross-task session reuse."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts.mcp.codex_bridge.backend import SandboxMode
from scripts.workspace.runtime_logging import file_lock

DEFAULT_READONLY_TTL_DAYS = 14
DEFAULT_WRITE_TTL_DAYS = 30


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def parse_iso_utc(raw: object) -> datetime | None:
    """Parse an ISO-8601 timestamp safely into UTC, returning None on invalid or overflowing values."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def is_session_entry_expired(
    entry: object,
    *,
    now: datetime,
    readonly_ttl_days: int | None = DEFAULT_READONLY_TTL_DAYS,
    write_ttl_days: int | None = DEFAULT_WRITE_TTL_DAYS,
) -> bool:
    """Return True when a session dict has exceeded its mode TTL; fail-safe False on malformed timestamps."""
    if not isinstance(entry, dict):
        return False
    mode = entry.get("mode")
    ttl_days = readonly_ttl_days if mode == "read-only" else (
        write_ttl_days if mode == "workspace-write" else None
    )
    if ttl_days is None or ttl_days <= 0:
        return False
    if "updated_at" in entry:
        ts = parse_iso_utc(entry["updated_at"])
    else:
        ts = parse_iso_utc(entry.get("created_at"))
    if ts is None:
        return False
    return (now - ts) > timedelta(days=ttl_days)


def _prune_expired_dict(
    data: dict[str, dict],
    *,
    now: datetime,
    readonly_ttl_days: int | None,
    write_ttl_days: int | None,
    keep_session_id: str | None = None,
) -> int:
    expired_keys = [
        sid
        for sid, entry in data.items()
        if sid != keep_session_id
        and is_session_entry_expired(
            entry,
            now=now,
            readonly_ttl_days=readonly_ttl_days,
            write_ttl_days=write_ttl_days,
        )
    ]
    for sid in expired_keys:
        del data[sid]
    return len(expired_keys)


def _normalize_worktree(path: Path | str) -> str:
    return str(Path(path).resolve()).casefold()


@dataclass
class SessionRecord:
    session_id: str
    mode: SandboxMode
    worktree: str
    caller_agent: str
    record_id: str | None
    created_at: str
    updated_at: str


class SessionStoreError(ValueError):
    """Raised when a session resume violates mode, worktree, caller, or TASK bounds."""


class SessionStore:
    """File-backed session index stored under manifest runtime_roots.mcp/state/codex-bridge."""

    def __init__(
        self,
        state_file: Path,
        *,
        readonly_ttl_days: int | None = DEFAULT_READONLY_TTL_DAYS,
        write_ttl_days: int | None = DEFAULT_WRITE_TTL_DAYS,
    ) -> None:
        self._state_file = state_file
        self._readonly_ttl_days = readonly_ttl_days
        self._write_ttl_days = write_ttl_days

    @property
    def state_file(self) -> Path:
        return self._state_file

    @property
    def lock_file(self) -> Path:
        return self._state_file.with_name(self._state_file.name + ".lock")

    def _load(self) -> dict[str, dict]:
        if not self._state_file.exists():
            return {}
        try:
            raw = json.loads(self._state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SessionStoreError(
                f"Session store '{self._state_file}' is unreadable or corrupted: {exc}"
            ) from exc
        if not isinstance(raw, dict):
            raise SessionStoreError(
                f"Session store '{self._state_file}' has invalid root type; refusing to overwrite."
            )
        return raw

    def _save(self, data: dict[str, dict]) -> None:
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix="sessions-", suffix=".tmp", dir=str(self._state_file.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
            os.replace(tmp_name, self._state_file)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _entry_to_record(self, entry: object) -> SessionRecord | None:
        if not isinstance(entry, dict):
            return None
        try:
            return SessionRecord(
                session_id=str(entry["session_id"]),
                mode=entry["mode"],
                worktree=str(entry["worktree"]),
                caller_agent=str(entry["caller_agent"]),
                record_id=entry.get("record_id"),
                created_at=str(entry["created_at"]),
                updated_at=str(entry["updated_at"]),
            )
        except KeyError:
            return None

    def _validate_existing(
        self,
        existing: SessionRecord | None,
        session_id: str,
        *,
        mode: SandboxMode,
        worktree: Path | str,
        caller_agent: str,
        record_id: str | None = None,
    ) -> SessionRecord:
        if existing is None:
            raise SessionStoreError(
                f"Unknown session_id '{session_id}': refusing to resume an untracked session."
            )
        if _normalize_worktree(existing.worktree) != _normalize_worktree(worktree):
            raise SessionStoreError(
                f"Cross-worktree resume denied for session '{session_id}': "
                f"registered worktree is '{existing.worktree}', requested '{worktree}'."
            )
        if existing.caller_agent != caller_agent:
            raise SessionStoreError(
                f"Cross-caller resume denied for session '{session_id}': "
                f"registered caller is '{existing.caller_agent}', requested '{caller_agent}'."
            )
        if existing.mode != mode:
            # Allow one-way upgrade from unbound read-only -> workspace-write for one TASK.
            can_upgrade = (
                existing.mode == "read-only"
                and mode == "workspace-write"
                and existing.record_id is None
                and bool(record_id)
            )
            if not can_upgrade:
                raise SessionStoreError(
                    f"Cross-mode resume denied for session '{session_id}': "
                    f"registered mode is '{existing.mode}', requested '{mode}'."
                )
        elif mode == "workspace-write" and existing.record_id != record_id:
            raise SessionStoreError(
                f"Cross-TASK resume denied for write session '{session_id}': "
                f"registered record_id is '{existing.record_id}', requested '{record_id}'."
            )
        return existing

    def get(self, session_id: str) -> SessionRecord | None:
        with file_lock(self.lock_file):
            data = self._load()
            return self._entry_to_record(data.get(session_id))

    def validate_resume(
        self,
        session_id: str,
        *,
        mode: SandboxMode,
        worktree: Path | str,
        caller_agent: str,
        record_id: str | None = None,
    ) -> SessionRecord:
        """Ensure an existing session can safely be resumed in the requested context."""
        with file_lock(self.lock_file):
            data = self._load()
            existing = self._entry_to_record(data.get(session_id))
            return self._validate_existing(
                existing,
                session_id,
                mode=mode,
                worktree=worktree,
                caller_agent=caller_agent,
                record_id=record_id,
            )

    def prune_expired(self, *, now: datetime | None = None) -> int:
        """Remove expired sessions atomically under a cross-process lock."""
        with file_lock(self.lock_file):
            data = self._load()
            if not data:
                return 0
            removed = _prune_expired_dict(
                data,
                now=now or _utc_now(),
                readonly_ttl_days=self._readonly_ttl_days,
                write_ttl_days=self._write_ttl_days,
            )
            if removed:
                self._save(data)
            return removed

    def record_turn(
        self,
        session_id: str,
        *,
        mode: SandboxMode,
        worktree: Path | str,
        caller_agent: str,
        record_id: str | None = None,
    ) -> SessionRecord:
        """Insert or update a session record atomically under a cross-process lock."""
        with file_lock(self.lock_file):
            data = self._load()
            now_dt = _utc_now()
            now = now_dt.isoformat()
            existing_raw = data.get(session_id)
            if existing_raw is not None:
                existing_rec = self._entry_to_record(existing_raw)
                self._validate_existing(
                    existing_rec,
                    session_id,
                    mode=mode,
                    worktree=worktree,
                    caller_agent=caller_agent,
                    record_id=record_id,
                )
            _prune_expired_dict(
                data,
                now=now_dt,
                readonly_ttl_days=self._readonly_ttl_days,
                write_ttl_days=self._write_ttl_days,
                keep_session_id=session_id,
            )
            created_at = (
                str(existing_raw["created_at"])
                if isinstance(existing_raw, dict) and "created_at" in existing_raw
                else now
            )
            rec = SessionRecord(
                session_id=session_id,
                mode=mode,
                worktree=str(Path(worktree).resolve()),
                caller_agent=caller_agent,
                record_id=record_id,
                created_at=created_at,
                updated_at=now,
            )
            data[session_id] = asdict(rec)
            self._save(data)
            return rec

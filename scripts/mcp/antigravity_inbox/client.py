"""Client library and CLI for sending messages from Codex to Antigravity App GUI via the local file queue."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_INBOX_DIR = Path.home() / ".gemini" / "config" / "sidecars" / "codex-inbox" / "queue"
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,127}$")
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
ALLOWED_MODELS = {"flash_lite", "flash", "pro"}
RESERVED_WINDOWS_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
HEARTBEAT_STALE_SEC = 20.0
HEARTBEAT_MAX_FUTURE_SKEW_SEC = 5.0
MAX_CONTENT_CHARS = 12_000
MAX_REQUEST_FILE_BYTES = 65_536


def resolve_base_dir(override: str | Path | None = None) -> Path:
    if override:
        return Path(override)
    env_dir = os.environ.get("AGY_INBOX_DIR")
    return Path(env_dir) if env_dir else DEFAULT_INBOX_DIR


def _parse_iso(ts: Any) -> float | None:
    if not isinstance(ts, str) or not ts.strip():
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.timestamp()
    except ValueError:
        return None


def _atomic_write_json(target: Path, payload: dict[str, Any], retries: int = 6, raw_bytes: bytes | None = None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    data = raw_bytes if raw_bytes is not None else json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    try:
        tmp.write_bytes(data)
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


def _validate_id(value: Any, pattern: re.Pattern[str], name: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"Invalid {name}: {value!r}")
    if value.upper() in RESERVED_WINDOWS_NAMES:
        raise ValueError(f"Reserved Windows device name not allowed for {name}: {value!r}")
    return value


def check_health(base_dir: Path | None = None) -> dict[str, Any]:
    root = resolve_base_dir(base_dir)
    hb_path = root / "heartbeat.json"
    if not hb_path.is_file():
        return {
            "healthy": False,
            "alive": False,
            "reason": "Sidecar heartbeat not found. Enable 'Codex Inbox Bridge' in Antigravity Automations/Sidecars.",
            "base_dir": str(root),
        }
    try:
        data = json.loads(hb_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "healthy": False,
            "alive": False,
            "reason": f"Failed reading heartbeat.json: {exc}",
            "base_dir": str(root),
        }

    if not isinstance(data, dict):
        return {"healthy": False, "alive": False, "reason": "Malformed heartbeat.json", "base_dir": str(root)}

    ts = _parse_iso(data.get("updated_at"))
    age_sec = (time.time() - ts) if ts is not None else None
    future_skew = age_sec is not None and age_sec < -HEARTBEAT_MAX_FUTURE_SKEW_SEC
    stale = age_sec is None or age_sec > HEARTBEAT_STALE_SEC
    alive = not stale and not future_skew
    ready = (
        alive
        and bool(data.get("agentapi_exe_set"))
        and bool(data.get("ls_address_set"))
        and bool(data.get("csrf_token_set"))
    )

    reason = "ok"
    if future_skew:
        reason = f"Sidecar heartbeat timestamp is in the future ({age_sec:.1f}s skew)."
    elif stale:
        reason = (
            f"Sidecar heartbeat is stale ({age_sec:.1f}s old). Check if 'Codex Inbox Bridge' is enabled and running."
            if age_sec is not None
            else "Invalid heartbeat timestamp."
        )
    elif not data.get("agentapi_exe_set"):
        reason = "Sidecar is running but ANTIGRAVITY_AGENTAPI_EXE is missing."
    elif not (data.get("ls_address_set") and data.get("csrf_token_set")):
        reason = "Sidecar is running but ANTIGRAVITY_LS_ADDRESS/ANTIGRAVITY_CSRF_TOKEN is missing."

    return {
        "healthy": ready,
        "alive": alive,
        "reason": reason,
        "age_sec": round(age_sec, 2) if age_sec is not None else None,
        "last_ls_ok_at": data.get("last_ls_ok_at"),
        "last_ls_error": data.get("last_ls_error"),
        "heartbeat": data,
    }


def list_conversations(base_dir: Path | None = None) -> dict[str, Any]:
    root = resolve_base_dir(base_dir)
    health = check_health(root)
    conv_path = root / "conversations.json"
    conversations: list[dict[str, Any]] = []
    updated_at: str | None = None
    snapshot_age_sec: float | None = None
    if conv_path.is_file():
        try:
            payload = json.loads(conv_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                conversations = list(payload.get("conversations") or [])
                updated_at = payload.get("updated_at")
                snap_ts = _parse_iso(updated_at)
                if snap_ts is not None:
                    snapshot_age_sec = round(time.time() - snap_ts, 2)
        except (OSError, json.JSONDecodeError):
            pass
    return {
        "status": "ok" if health["healthy"] else "sidecar_unavailable",
        "sidecar_healthy": health["healthy"],
        "sidecar_reason": health["reason"],
        "last_ls_error": health.get("last_ls_error"),
        "updated_at": updated_at,
        "snapshot_age_sec": snapshot_age_sec,
        "conversations": conversations,
    }


def get_receipt(msg_id: str, base_dir: Path | None = None) -> dict[str, Any]:
    try:
        _validate_id(msg_id, SAFE_ID_RE, "msg_id")
    except ValueError as exc:
        return {"msg_id": str(msg_id), "status": "validation_error", "found": False, "error": str(exc)}
    root = resolve_base_dir(base_dir)
    out_path = root / "outbox" / f"{msg_id}.json"
    if not out_path.is_file():
        return {"msg_id": msg_id, "status": "pending", "found": False}
    try:
        data = json.loads(out_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data["found"] = True
            return data
        return {"msg_id": msg_id, "status": "read_error", "found": True, "error": "Receipt is not a JSON object"}
    except (OSError, json.JSONDecodeError) as exc:
        return {"msg_id": msg_id, "status": "read_error", "found": True, "error": str(exc)}


def send_message(
    conversation_id: str,
    content: str,
    *,
    title: str | None = None,
    model: str | None = None,
    wait_for_reply: bool = False,
    timeout_sec: float = 120.0,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    try:
        _validate_id(conversation_id, CONVERSATION_ID_RE, "conversation_id")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content must be a non-empty string")
        if "\x00" in content:
            raise ValueError("content must not contain NUL bytes")
        normalized_content = content.strip()
        if len(normalized_content) > MAX_CONTENT_CHARS:
            raise ValueError(f"content exceeds {MAX_CONTENT_CHARS} chars")
        normalized_title: str | None = None
        if title is not None:
            if not isinstance(title, str) or "\x00" in title:
                raise ValueError("title must be a valid string without NUL bytes")
            normalized_title = title.strip()[:120] or None
        if model is not None and model != "":
            if not isinstance(model, str) or (model not in ALLOWED_MODELS and not MODEL_ID_RE.fullmatch(model)):
                raise ValueError(f"Invalid model: {model!r}")
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or not math.isfinite(timeout_sec):
            raise ValueError("timeout_sec must be a finite number")
    except ValueError as exc:
        return {"status": "validation_error", "error": str(exc)}

    root = resolve_base_dir(base_dir)
    health = check_health(root)
    if not health["healthy"]:
        return {
            "status": "sidecar_unavailable",
            "error": health["reason"],
            "health": health,
        }

    now = datetime.now(timezone.utc)
    msg_id = f"msg_{now.strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
    clamped_timeout = max(5.0, min(float(timeout_sec), 300.0))
    wait_budget = (clamped_timeout + 15.0) if wait_for_reply else min(clamped_timeout, 20.0)
    expires_at = (now + timedelta(seconds=wait_budget)).isoformat(timespec="seconds").replace("+00:00", "Z")

    req: dict[str, Any] = {
        "msg_id": msg_id,
        "action": "send_message",
        "conversation_id": conversation_id,
        "content": normalized_content,
        "wait_for_reply": bool(wait_for_reply),
        "reply_timeout_sec": clamped_timeout,
        "created_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "expires_at": expires_at,
    }
    if normalized_title:
        req["title"] = normalized_title
    if model:
        req["model"] = model

    encoded_bytes = json.dumps(req, ensure_ascii=False, indent=2).encode("utf-8")
    if len(encoded_bytes) > MAX_REQUEST_FILE_BYTES:
        return {
            "status": "validation_error",
            "error": f"Serialized request exceeds {MAX_REQUEST_FILE_BYTES} bytes ({len(encoded_bytes)})",
        }

    _atomic_write_json(root / "inbox" / f"{msg_id}.json", req, raw_bytes=encoded_bytes)

    deadline = time.monotonic() + wait_budget
    out_path = root / "outbox" / f"{msg_id}.json"
    last_receipt: dict[str, Any] | None = None

    terminal_waited = {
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
    terminal_async = {"sent", *terminal_waited}

    while time.monotonic() < deadline:
        if out_path.is_file():
            try:
                data = json.loads(out_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    last_receipt = data
                    status = data.get("status")
                    if not wait_for_reply and status in terminal_async:
                        return data
                    if wait_for_reply and status in terminal_waited:
                        return data
            except (OSError, json.JSONDecodeError):
                pass
        time.sleep(0.3)

    if last_receipt is not None:
        if wait_for_reply and last_receipt.get("status") == "sent":
            last_receipt["status"] = "client_timeout_waiting_for_reply"
            last_receipt["delivered"] = True
        last_receipt["client_timeout"] = True
        return last_receipt
    return {
        "msg_id": msg_id,
        "conversation_id": conversation_id,
        "status": "client_timeout",
        "error": f"No receipt written to outbox within {wait_budget:.1f}s.",
    }


def _is_success_result(cmd: str, result: dict[str, Any]) -> bool:
    if result.get("client_timeout"):
        return False
    if cmd == "health":
        return bool(result.get("healthy"))
    if cmd == "list":
        return bool(result.get("sidecar_healthy"))
    if cmd == "send":
        return result.get("status") in {"sent", "replied"}
    if cmd == "receipt":
        return result.get("status") not in {"validation_error", "read_error"}
    return False


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Send messages from Codex to live Antigravity App GUI conversations.")
    parser.add_argument("--base-dir", default=None, help="Override AGY_INBOX_DIR queue directory.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="Check sidecar heartbeat status.")
    sub.add_parser("list", help="List recent Antigravity App conversations.")

    p_send = sub.add_parser("send", help="Send a message to an Antigravity GUI conversation.")
    p_send.add_argument("conversation_id", help="Target Antigravity conversation ID.")
    p_send.add_argument("content", help="Message content to inject.")
    p_send.add_argument("--title", default=None, help="Optional turn title.")
    p_send.add_argument("--model", default=None, help="Optional model override (flash_lite|flash|pro|model_id).")
    p_send.add_argument("--wait", action="store_true", help="Wait for Antigravity reply and return it.")
    p_send.add_argument("--timeout", type=float, default=120.0, help="Wait timeout in seconds (default 120).")

    p_receipt = sub.add_parser("receipt", help="Read an outbox receipt by msg_id.")
    p_receipt.add_argument("msg_id", help="Message ID returned by send.")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = _build_parser()
    args = parser.parse_args(argv)
    base_dir = resolve_base_dir(args.base_dir)

    if args.cmd == "health":
        result = check_health(base_dir)
    elif args.cmd == "list":
        result = list_conversations(base_dir)
    elif args.cmd == "send":
        result = send_message(
            args.conversation_id,
            args.content,
            title=args.title,
            model=args.model,
            wait_for_reply=args.wait,
            timeout_sec=args.timeout,
            base_dir=base_dir,
        )
    elif args.cmd == "receipt":
        result = get_receipt(args.msg_id, base_dir=base_dir)
    else:
        parser.error(f"Unknown command: {args.cmd}")

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if _is_success_result(args.cmd, result) else 1


if __name__ == "__main__":
    sys.exit(main())

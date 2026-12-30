"""Claude's session-to-TASK adapter for basic_developer shell gates."""
from __future__ import annotations

import argparse
import base64
import json
import os
import shlex

from scripts.workspace import task_records
from scripts.workspace.governance import adapters
from scripts.workspace.governance.actors import require_task_actor


def session_record(session_id: str, explicit: str | None = None) -> str:
    if explicit:
        _, record = task_records.read_record(explicit)
        candidates = [record]
    else:
        if not session_id:
            raise ValueError("Claude session_id is required to discover its TASK")
        candidates = [r for r in task_records.records()
                      if r.get("owner", {}).get("agent") == "claude"
                      and r.get("owner", {}).get("session_id") == session_id
                      and r.get("status") == "in_progress"]
        candidates.sort(key=lambda r: (r["started_at"], r["task_id"]), reverse=True)
    if not candidates:
        raise ValueError("start an owned Claude TASK with --owner-session matching this session")
    record = candidates[0]
    owner = record.get("owner", {})
    if owner.get("agent") != "claude" or (session_id and owner.get("session_id") != session_id):
        raise ValueError("TASK owner or session does not match Claude")
    return record["task_id"]


def check_shell(record_id: str, command: str) -> None:
    adapter = adapters.get_platform_adapter("claude")
    adapter.authorize_shell(
        record_id=record_id,
        command=command,
        read_record_fn=task_records.read_record,
        require_task_actor_fn=require_task_actor,
    ).require_allowed()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-id", default="")
    parser.add_argument("--record-id")
    parser.add_argument("--shell-command-base64")
    args = parser.parse_args()
    try:
        record_id = session_record(args.session_id, args.record_id or os.environ.get("WORKSPACE_TASK_RECORD"))
        if args.shell_command_base64 is not None:
            command = base64.b64decode(args.shell_command_base64, validate=True).decode("utf-8")
            check_shell(record_id, command)
        print(record_id)
        return 0
    except (ValueError, OSError) as error:
        print(json.dumps({"error": str(error)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

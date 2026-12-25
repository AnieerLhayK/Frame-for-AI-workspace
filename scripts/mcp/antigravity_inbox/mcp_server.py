"""Minimal stdio FastMCP server for Codex to message live Antigravity App GUI conversations."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

try:
    from scripts.mcp.antigravity_inbox import client as agy_client
except ImportError:
    _THIS_DIR = Path(__file__).resolve().parent
    if str(_THIS_DIR) not in sys.path:
        sys.path.insert(0, str(_THIS_DIR))
    import client as agy_client  # type: ignore[no-redef]

_INSTRUCTIONS = """\
Antigravity Inbox Bridge (Codex -> live Antigravity App GUI conversations).

1. Call `agy_list_conversations` first if you do not already know the target `conversation_id`.
2. Call `agy_send_message` to inject a message into an active Antigravity App GUI window:
   - Set `wait_for_reply=false` (default) for fast push/handoff when the user is watching the GUI.
   - Set `wait_for_reply=true` when you need Antigravity's correlated final reply text back in Codex.
3. Call `agy_get_receipt` to poll a previously sent message by `msg_id`.
4. Loop guard: Messages are automatically tagged with `[from-codex id=...]`. Avoid automated back-and-forth ping-pong loops.
"""

mcp = FastMCP("antigravity-inbox", instructions=_INSTRUCTIONS)


@mcp.tool()
def agy_list_conversations() -> dict[str, Any]:
    """List recent non-archived Antigravity App GUI conversations and sidecar health status."""
    return agy_client.list_conversations()


@mcp.tool()
def agy_send_message(
    conversation_id: str,
    content: str,
    title: str | None = None,
    model: str | None = None,
    wait_for_reply: bool = False,
    timeout_sec: int = 120,
) -> dict[str, Any]:
    """Inject a message into a live Antigravity App GUI conversation via the Codex Inbox Bridge sidecar.

    When `wait_for_reply` is true, waits until the conversation returns to IDLE and returns the correlated
    untruncated assistant reply (or `replied_truncated` if only compact transcript text is available).
    """
    return agy_client.send_message(
        conversation_id=conversation_id,
        content=content,
        title=title,
        model=model,
        wait_for_reply=wait_for_reply,
        timeout_sec=float(timeout_sec),
    )


@mcp.tool()
def agy_get_receipt(msg_id: str) -> dict[str, Any]:
    """Fetch the delivery receipt or completed reply for a message previously sent via `agy_send_message`."""
    return agy_client.get_receipt(msg_id)


if __name__ == "__main__":
    mcp.run(transport="stdio")

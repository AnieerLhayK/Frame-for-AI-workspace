"""Unified local stdio MCP server: `codex-agy-family`.

Bridges Antigravity and Codex across both CLI and Desktop GUI surfaces under a single
normalized naming convention (`<target>_<surface>_<action>`), while preserving 100% of
existing `codex-bridge` governance (`TASK`, `allowed_paths`, `GovernanceGuard`,
`SessionStore`, `WorktreeLock`, and quota diagnostics).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from typing import Any, Literal

from mcp.server.fastmcp import Context, FastMCP
from scripts.mcp.antigravity_inbox import client as agy_gui_client
from scripts.mcp.codex_agy_family import agy_cli, codex_queue
from scripts.mcp.codex_bridge.backend import ProgressCallback
from scripts.mcp.codex_bridge.prompts import ReasoningEffort, ReviewKind
from scripts.mcp.codex_bridge.server import (
    _BRIDGE_INSTRUCTIONS,
    build_default_service,
    detect_caller,
)
from scripts.mcp.codex_bridge.service import CodexBridgeService

FamilyRole = Literal["all", "antigravity", "codex"]
ALLOWED_CALLER_AGENTS = (
    "auto",
    "antigravity-app",
    "antigravity-ide",
    "antigravity-vscode",
    "antigravity-cli",
)

_FAMILY_INSTRUCTIONS = (
    "Unified codex-agy-family MCP (2x2 Antigravity <-> Codex CLI & Desktop GUI bridge).\n"
    "Naming convention: <target>_<surface>_<action>.\n"
    "- Codex CLI (governed): codex_cli_discuss_and_review, codex_cli_implement.\n"
    "- Codex GUI / shared thread: codex_gui_queue_message (tags [from-agy], no ping-pong).\n"
    "- Antigravity CLI: agy_cli_send (tags [from-codex], supports conversation_id resume).\n"
    "- Antigravity Desktop GUI: agy_gui_list_conversations, agy_gui_send_message, agy_gui_get_receipt.\n"
    "\n--- Existing Codex Bridge Governance (Preserved) ---\n"
    + _BRIDGE_INSTRUCTIONS
)


def create_mcp_server(
    service: CodexBridgeService | None = None,
    *,
    role: FamilyRole = "all",
    codex_bin: str | None = None,
    agy_bin: str | None = None,
) -> FastMCP:
    """Create the unified `codex-agy-family` FastMCP server scoped by `role`."""
    if role not in ("all", "antigravity", "codex"):
        raise ValueError(f"Unsupported role: {role!r}")

    mcp = FastMCP("codex-agy-family", instructions=_FAMILY_INSTRUCTIONS)

    if role in ("all", "antigravity"):
        if service is None:
            raise ValueError("service is required when role includes 'antigravity'")

        @mcp.tool()
        async def codex_cli_discuss_and_review(
            prompt: str,
            worktree: str | None = None,
            scope_paths: list[str] | None = None,
            session_id: str | None = None,
            review_kind: ReviewKind = "defensive_review",
            model: str | None = None,
            reasoning_effort: ReasoningEffort | None = None,
            timeout_sec: int = 150,
            ctx: Context | None = None,
        ) -> dict[str, Any]:
            """Run a strictly read-only design debate or defensive code review via Codex CLI."""
            progress_cb: ProgressCallback | None = None
            if ctx is not None:

                async def _notify(msg: str, progress: int, total: int | None) -> None:
                    await ctx.report_progress(progress=float(progress), total=total, message=msg)

                progress_cb = _notify

            return await service.discuss_and_review(
                prompt=prompt,
                worktree=worktree,
                scope_paths=scope_paths,
                session_id=session_id,
                review_kind=review_kind,
                model=model,
                reasoning_effort=reasoning_effort,
                timeout_sec=timeout_sec,
                progress_cb=progress_cb,
            )

        @mcp.tool()
        async def codex_cli_implement(
            record_id: str,
            worktree: str,
            allowed_paths: list[str],
            plan: str,
            acceptance_criteria: list[str],
            checks: list[str] | None = None,
            session_id: str | None = None,
            model: str | None = None,
            reasoning_effort: ReasoningEffort | None = None,
            timeout_sec: int = 600,
            ctx: Context | None = None,
        ) -> dict[str, Any]:
            """Delegate an authorized code change to Codex CLI with TASK & scope governance."""
            progress_cb: ProgressCallback | None = None
            if ctx is not None:

                async def _notify(msg: str, progress: int, total: int | None) -> None:
                    await ctx.report_progress(progress=float(progress), total=total, message=msg)

                progress_cb = _notify

            return await service.implement(
                record_id=record_id,
                worktree=worktree,
                allowed_paths=allowed_paths,
                plan=plan,
                acceptance_criteria=acceptance_criteria,
                checks=checks,
                session_id=session_id,
                model=model,
                reasoning_effort=reasoning_effort,
                timeout_sec=timeout_sec,
                progress_cb=progress_cb,
            )

        @mcp.tool()
        async def codex_gui_queue_message(
            thread: str,
            message: str,
            resume: bool = True,
            remote: str | None = None,
            cd: str | None = None,
            timeout_sec: int = 30,
        ) -> dict[str, Any]:
            """Queue a `[from-agy]` message into an existing Codex thread / Desktop GUI session."""
            return await asyncio.to_thread(
                codex_queue.queue_message,
                thread=thread,
                message=message,
                resume=resume,
                remote=remote,
                cd=cd,
                timeout_sec=float(timeout_sec),
                codex_bin=codex_bin,
            )

    if role in ("all", "codex"):

        @mcp.tool()
        async def agy_cli_send(
            prompt: str,
            conversation_id: str | None = None,
            model: str | None = None,
            effort: str | None = None,
            timeout_sec: int = 120,
        ) -> dict[str, Any]:
            """Send a `[from-codex]` prompt to Antigravity CLI (`agy -p`) with optional conversation resume."""
            return await asyncio.to_thread(
                agy_cli.send_prompt,
                prompt=prompt,
                conversation_id=conversation_id,
                model=model,
                effort=effort,
                timeout_sec=float(timeout_sec),
                agy_bin=agy_bin,
            )

        @mcp.tool()
        async def agy_gui_list_conversations() -> dict[str, Any]:
            """List recent non-archived Antigravity Desktop GUI conversations and sidecar health."""
            return await asyncio.to_thread(agy_gui_client.list_conversations)

        @mcp.tool()
        async def agy_gui_send_message(
            conversation_id: str,
            content: str,
            title: str | None = None,
            model: str | None = None,
            wait_for_reply: bool = False,
            timeout_sec: int = 120,
        ) -> dict[str, Any]:
            """Inject a `[from-codex]` message into a live Antigravity Desktop GUI conversation."""
            return await asyncio.to_thread(
                agy_gui_client.send_message,
                conversation_id=conversation_id,
                content=content,
                title=title,
                model=model,
                wait_for_reply=wait_for_reply,
                timeout_sec=float(timeout_sec),
            )

        @mcp.tool()
        async def agy_gui_get_receipt(msg_id: str) -> dict[str, Any]:
            """Fetch the delivery receipt or correlated reply for an Antigravity GUI message."""
            return await asyncio.to_thread(agy_gui_client.get_receipt, msg_id)

    return mcp


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run unified codex-agy-family stdio MCP server.")
    parser.add_argument(
        "--role",
        choices=("all", "antigravity", "codex"),
        default="all",
        help="Surface role determining which tools are exposed (default: all).",
    )
    parser.add_argument(
        "--caller-agent",
        choices=ALLOWED_CALLER_AGENTS,
        default="auto",
        help="Registered Workspace caller agent identity for governed Codex CLI turns (default: auto).",
    )
    parser.add_argument("--codex-bin", default=None, help="Optional explicit codex binary path.")
    parser.add_argument("--agy-bin", default=None, help="Optional explicit agy binary path.")
    return parser.parse_args(argv)


def resolve_caller_agent(caller_agent: str) -> str:
    if caller_agent not in ALLOWED_CALLER_AGENTS:
        raise ValueError(f"Unsupported caller_agent: {caller_agent!r}")
    return detect_caller() if caller_agent == "auto" else caller_agent


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    os.environ["PYTHONUTF8"] = "1"

    service: CodexBridgeService | None = None
    validated_codex_bin: str | None = args.codex_bin
    if args.role in ("all", "antigravity"):
        try:
            caller = resolve_caller_agent(args.caller_agent)
            validated_codex_bin = codex_queue.resolve_native_codex_binary(args.codex_bin)
            service = build_default_service(caller_agent=caller, codex_bin=validated_codex_bin)
        except Exception as exc:
            sys.stderr.write(f"[codex-agy-family startup error] {exc}\n")
            sys.stderr.flush()
            raise SystemExit(1) from exc

    mcp = create_mcp_server(
        service=service,
        role=args.role,
        codex_bin=validated_codex_bin,
        agy_bin=args.agy_bin,
    )
    mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())

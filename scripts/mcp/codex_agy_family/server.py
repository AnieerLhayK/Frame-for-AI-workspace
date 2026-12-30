"""Unified local stdio MCP server: `codex-agy-family`.

Bridges Antigravity and Codex across both CLI and Desktop GUI surfaces under a single
normalized naming convention (`<target>_<surface>_<action>`) while preserving
existing `codex-bridge` governance (`TASK`, `allowed_paths`, `GovernanceGuard`,
`SessionStore`, `WorktreeLock`, and quota diagnostics).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from typing import Any

from codex_agy_family.sdk import MCPServer
from scripts.mcp.codex_agy_family import codex_queue
from scripts.mcp.codex_agy_family.async_jobs import AsyncCodexJobManager
from codex_agy_family.tools import create_mcp_server as create_tools
from codex_agy_family.access import Access
from scripts.mcp.codex_bridge.server import (
    _BRIDGE_INSTRUCTIONS,
    _resolve_manifest_runtime_dirs,
    build_default_service,
    detect_caller,
)
from scripts.mcp.codex_bridge.service import CodexBridgeService

try:
    from mcp.types import ToolAnnotations
except ImportError:  # pragma: no cover
    ToolAnnotations = None  # type: ignore[assignment]

ALLOWED_CALLER_AGENTS = (
    "auto",
    "antigravity-app",
    "antigravity-ide",
    "antigravity-vscode",
    "antigravity-cli",
)

def create_mcp_server(
    service=None,
    *,
    job_manager: AsyncCodexJobManager | None = None,
    **options,
) -> MCPServer:
    mcp = create_tools(service, instructions=_BRIDGE_INSTRUCTIONS, **options)
    role = options.get("role", "all")
    if job_manager is not None and role in ("all", "antigravity"):
        _read_only_ann = (
            ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
            if ToolAnnotations is not None
            else None
        )
        _mutating_ann = (
            ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
            if ToolAnnotations is not None
            else None
        )

        @mcp.tool(annotations=_mutating_ann)
        async def codex_cli_start_job(
            record_id: str,
            prompt: str,
            worktree: str | None = None,
            sandbox: str = "workspace-write",
            model: str | None = None,
            reasoning_effort: str | None = None,
            timeout_sec: int = 1800,
        ) -> dict[str, Any]:
            """Start a governed async Codex CLI ops job (requires an active `external_write` TASK)."""
            return await asyncio.to_thread(
                job_manager.start_job,
                record_id=record_id,
                prompt=prompt,
                worktree=worktree,
                sandbox=sandbox,
                model=model,
                reasoning_effort=reasoning_effort,
                timeout_sec=timeout_sec,
            )

        @mcp.tool(annotations=_read_only_ann)
        async def codex_cli_job_status(
            job_id: str,
            tail_lines: int = 30,
        ) -> dict[str, Any]:
            """Poll status, session_id, latest assistant reply, and output tail for an async Codex CLI job."""
            return await asyncio.to_thread(job_manager.job_status, job_id, tail_lines=tail_lines)

        @mcp.tool(annotations=_mutating_ann)
        async def codex_cli_cancel_job(job_id: str) -> dict[str, Any]:
            """Cancel a running governed async Codex CLI job."""
            return await asyncio.to_thread(job_manager.cancel_job, job_id)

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
    job_manager: AsyncCodexJobManager | None = None
    validated_codex_bin: str | None = args.codex_bin
    if args.role in ("all", "antigravity"):
        try:
            caller = resolve_caller_agent(args.caller_agent)
            validated_codex_bin = codex_queue.resolve_native_codex_binary(args.codex_bin)
            service = build_default_service(caller_agent=caller, codex_bin=validated_codex_bin)
            state_dir, _ = _resolve_manifest_runtime_dirs()
            job_manager = AsyncCodexJobManager(
                caller_agent=caller,
                jobs_dir=state_dir / "jobs",
                codex_bin=validated_codex_bin,
            )
        except Exception as exc:
            sys.stderr.write(f"[codex-agy-family startup error] {exc}\n")
            sys.stderr.flush()
            raise SystemExit(1) from exc

    mcp = create_mcp_server(
        service=service,
        job_manager=job_manager,
        access=Access.from_env(),
        role=args.role,
        codex_bin=validated_codex_bin,
        agy_bin=args.agy_bin,
    )
    mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())

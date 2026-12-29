"""Unified local stdio MCP server: `codex-agy-family`.

Bridges Antigravity and Codex across both CLI and Desktop GUI surfaces under a single
normalized naming convention (`<target>_<surface>_<action>`) while preserving
existing `codex-bridge` governance (`TASK`, `allowed_paths`, `GovernanceGuard`,
`SessionStore`, `WorktreeLock`, and quota diagnostics).
"""

from __future__ import annotations

import argparse
import os
import sys

from codex_agy_family.sdk import MCPServer
from scripts.mcp.codex_agy_family import codex_queue
from codex_agy_family.tools import create_mcp_server as create_tools
from codex_agy_family.access import Access
from scripts.mcp.codex_bridge.server import (
    _BRIDGE_INSTRUCTIONS,
    build_default_service,
    detect_caller,
)
from scripts.mcp.codex_bridge.service import CodexBridgeService

ALLOWED_CALLER_AGENTS = (
    "auto",
    "antigravity-app",
    "antigravity-ide",
    "antigravity-vscode",
    "antigravity-cli",
)

def create_mcp_server(service=None, **options) -> MCPServer:
    return create_tools(service, instructions=_BRIDGE_INSTRUCTIONS, **options)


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
        access=Access.from_env(),
        role=args.role,
        codex_bin=validated_codex_bin,
        agy_bin=args.agy_bin,
    )
    mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())

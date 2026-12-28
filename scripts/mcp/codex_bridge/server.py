"""Local stdio MCP server bridging Antigravity surfaces to Codex CLI."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

try:
    from mcp.server.mcpserver import Context, MCPServer
except ModuleNotFoundError as exc:
    if exc.name != "mcp.server.mcpserver":
        raise
    from mcp.server.fastmcp import Context, FastMCP as MCPServer

from scripts.mcp.codex_bridge.backend import ProgressCallback
from scripts.mcp.codex_bridge.backend_exec import ExecJsonBackend
from scripts.mcp.codex_bridge.governance_guard import WORKSPACE_ROOT, GovernanceGuard
from scripts.mcp.codex_bridge.prompts import (
    ReasoningEffort,
    ReviewKind,
)
from scripts.mcp.codex_bridge.service import CodexBridgeService as CodexBridgeService
from scripts.mcp.codex_bridge.session_store import SessionStore
from scripts.workspace.runtime_logging import BoundedLog

_BRIDGE_INSTRUCTIONS = """\
Antigravity <-> Codex CLI governed bridge (2 tools: codex_discuss_and_review, codex_implement).
Canonical policy: shared/governance/codex_bridge_protocol.md

1. Advisory invocation guidance (not rigid rules):
   - Use codex_discuss_and_review for architecture debate, defensive review, or follow-up.
   - Use codex_implement for bounded, authorized edits with an active TASK record_id and exact allowed_paths.
2. Single-session continuity:
   - Reuse the returned session_id across turns within the same unit of work to preserve context and quota.
   - One-way upgrade from read-only -> workspace-write is supported for the same worktree, caller, and TASK; downgrade and cross-TASK reuse are denied.
   - After a clean (audit.ok) partial or failed-check codex_implement turn, reuse the same session_id to finish fixes.
   - Start a fresh read-only session only when switching topics or running an independent post-implementation defensive_review.
3. Prompt & quota economy:
   - Pass exact file paths, line ranges, and diff refs instead of pasting whole workspace files.
   - Scale reasoning_effort to task difficulty (low/medium for routine turns, high/xhigh for complex design or security/concurrency review).
   - Antigravity MCP clients enforce a ~180s hard call timeout; codex_discuss_and_review defaults to timeout_sec=150 (prefer reasoning_effort=medium or narrowed scope_paths for large diffs).
4. Quota / rate-limit circuit-breaker & recovery:
   - Bridge never silently retries. Check status / error_kind / retryable.
   - rate_limited (retryable=true): at most 1 explicit downgrade retry (lower reasoning_effort or lighter model), then stop.
   - quota_exhausted (retryable=false): circuit-break immediately. Disclose skipped reviews; for interrupted codex_implement, inspect changed_files and git diff before deciding to take over or hold.
   - Record lightweight checkpoints (codex_session_id, quota_side, skipped_or_pending, diff_scope, recovery_action) in the active TASK record when a TASK exists; for task-less read-only chats, disclose inline.
"""


def _resolve_manifest_runtime_dirs() -> tuple[Path, Path]:
    """Resolve state and log dirs from workspace_manifest.yaml (with env overrides)."""
    state_override = os.environ.get("CODEX_BRIDGE_STATE_DIR")
    log_override = os.environ.get("CODEX_BRIDGE_LOG_DIR")
    if state_override and log_override:
        return Path(state_override), Path(log_override)

    manifest_path = WORKSPACE_ROOT / "workspace_manifest.yaml"
    roots = json.loads(manifest_path.read_text(encoding="utf-8-sig"))["runtime_roots"]
    mcp_root = Path(roots["mcp"]) / "state"
    log_root = Path(roots["workspace_logs"])

    state_dir = Path(state_override) if state_override else (mcp_root / "codex-bridge")
    log_dir = Path(log_override) if log_override else (log_root / "codex-bridge")
    return state_dir, log_dir


def create_mcp_server(service: CodexBridgeService) -> MCPServer:
    """Create the MCP server exposing the two bridge tools."""
    mcp = MCPServer("codex-bridge", instructions=_BRIDGE_INSTRUCTIONS)

    @mcp.tool()
    async def codex_discuss_and_review(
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
        """Run a strictly read-only design debate or defensive code review via Codex CLI.

        Pass `session_id` returned from a previous read-only turn to continue the same thread.
        Caller should pick `reasoning_effort` (`low`|`medium`|`high`|`xhigh`) based on task difficulty.
        """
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
    async def codex_implement(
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
        """Delegate an authorized code change to Codex CLI with TASK & scope governance.

        Requires an active Workspace TASK `record_id`, valid Git `worktree`, and exact relative file names in
        `allowed_paths` (no globs). Post-turn diff auditing flags out-of-scope edits as `scope_violation`
        without auto-reverting the working tree. Caller should pick `reasoning_effort` (`low`|`medium`|`high`|`xhigh`)
        based on task difficulty.
        """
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

    return mcp


def build_default_service(caller_agent: str, codex_bin: str | None = None) -> CodexBridgeService:
    state_dir, log_dir = _resolve_manifest_runtime_dirs()
    backend = ExecJsonBackend(codex_bin=codex_bin, log_dir=log_dir)
    store = SessionStore(state_dir / "sessions.json")
    guard = GovernanceGuard()
    return CodexBridgeService(
        caller_agent=caller_agent,
        backend=backend,
        session_store=store,
        guard=guard,
        audit_log_path=log_dir / "invocations.ndjson",
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the Workspace local stdio MCP bridge for Codex CLI."
    )
    parser.add_argument(
        "--caller-agent",
        required=True,
        choices=(
            "auto",
            "antigravity-app",
            "antigravity-ide",
            "antigravity-vscode",
            "antigravity-cli",
        ),
        help="Registered Workspace caller agent identity (e.g. antigravity-cli, antigravity-app).",
    )
    parser.add_argument(
        "--codex-bin",
        default=os.environ.get("CODEX_BIN"),
        help="Optional explicit path to the codex executable.",
    )
    return parser.parse_args(argv)


_PYTHON_SHIM_NAMES = frozenset(("python.exe", "pythonw.exe", "py.exe", "python", "python3"))


def _norm_path(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _is_within_dir(exe: Path, directory: Path) -> bool:
    exe_norm = _norm_path(exe)
    dir_norm = _norm_path(directory).rstrip("\\/")
    return exe_norm == dir_norm or exe_norm.startswith(dir_norm + os.sep)


def _trusted_python_shim_paths() -> set[str]:
    candidates: list[Path] = []
    exe_path = Path(sys.executable)
    candidates.append(exe_path)
    for prefix in (getattr(sys, "prefix", ""), getattr(sys, "base_prefix", "")):
        if prefix:
            candidates.append(Path(prefix) / exe_path.name)
            candidates.append(Path(prefix) / "Scripts" / exe_path.name)
    return {_norm_path(p) for p in candidates}


def _is_trusted_python_shim(exe: Path) -> bool:
    return exe.name.lower() in _PYTHON_SHIM_NAMES and _norm_path(exe) in _trusted_python_shim_paths()


def _match_antigravity_launcher(exe: Path) -> str | None:
    exe_norm = _norm_path(exe)
    raw_local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if raw_local_app_data and Path(raw_local_app_data).is_absolute():
        programs = Path(raw_local_app_data) / "Programs"
        app_candidates = {
            _norm_path(programs / "antigravity/resources/bin/language_server.exe"),
            _norm_path(programs / "antigravity/Antigravity.exe"),
        }
        if exe_norm in app_candidates:
            return "antigravity-app"
        if _is_within_dir(exe, programs / "Antigravity IDE"):
            return "antigravity-ide"
    agy_bin = shutil.which("agy")
    if exe.name.lower() == "agy.exe" and agy_bin and exe_norm == _norm_path(Path(agy_bin)):
        return "antigravity-cli"
    if (
        _is_within_dir(exe, Path.home() / ".vscode/extensions")
        and len(exe.parts) >= 3
        and "antigravity" in exe.parts[-3].lower()
    ):
        return "antigravity-vscode"
    return None


def detect_caller() -> str:
    """Map the immediate MCP launcher (allowing bounded trusted Python shim hops) to its registered surface."""
    import psutil

    proc = psutil.Process()
    parent = proc.parent()
    if parent is None:
        raise RuntimeError("Cannot identify MCP launcher")

    visited_exes: list[str] = []
    # Allow skipping at most 2 intermediate verified Python interpreter/launcher shims only.
    for hop in range(3):
        if parent is None:
            break
        try:
            exe = Path(parent.exe()).resolve()
        except Exception as exc:
            raise RuntimeError(f"Cannot inspect MCP launcher executable: {exc}") from exc
        visited_exes.append(str(exe))
        matched = _match_antigravity_launcher(exe)
        if matched is not None:
            return matched
        if _is_trusted_python_shim(exe) and hop < 2:
            parent_fn = getattr(parent, "parent", None)
            parent = parent_fn() if callable(parent_fn) else None
            continue
        break

    chain = " -> ".join(visited_exes) or "unknown"
    raise RuntimeError(
        f"Unrecognized Antigravity launcher ({chain}). Use a dedicated client configuration."
    )


def _log_startup_error(message: str) -> None:
    sys.stderr.write(f"[codex-bridge startup error] {message}\n")
    sys.stderr.flush()
    try:
        _, log_dir = _resolve_manifest_runtime_dirs()
        BoundedLog(log_dir / "codex_stderr.log").append(f"[startup-error] {message}")
    except Exception:
        pass


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    os.environ["PYTHONUTF8"] = "1"
    try:
        caller = detect_caller() if args.caller_agent == "auto" else args.caller_agent
        service = build_default_service(
            caller_agent=caller,
            codex_bin=args.codex_bin,
        )
        server = create_mcp_server(service)
    except Exception as exc:
        _log_startup_error(str(exc))
        raise SystemExit(1) from exc
    server.run(transport="stdio")


if __name__ == "__main__":
    main()

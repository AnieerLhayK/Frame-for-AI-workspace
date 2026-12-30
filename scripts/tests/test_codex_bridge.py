"""Offline behavior tests for scripts.mcp.codex_bridge."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from scripts.mcp.codex_bridge.backend_exec import ExecJsonBackend
from scripts.mcp.codex_bridge.governance_guard import GovernanceGuard
from scripts.mcp.codex_bridge.server import CodexBridgeService, create_mcp_server
from scripts.mcp.codex_bridge.session_store import SessionStore


@pytest.fixture(autouse=True)
def _isolate_staging_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CODEX_BRIDGE_STAGING_DIR", str(tmp_path))


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "app.py").write_text("print('v1')\n", encoding="utf-8")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("# Governance\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _create_fake_codex(tmp_path: Path, script_body: str) -> str:
    py_file = tmp_path / "fake_codex.py"
    py_file.write_text(script_body, encoding="utf-8")
    if sys.platform == "win32":
        cmd_file = tmp_path / "fake_codex.cmd"
        cmd_file.write_text(f'@echo off\n"{sys.executable}" "{py_file}" %*\n', encoding="utf-8")
        return str(cmd_file)
    sh_file = tmp_path / "fake_codex.sh"
    sh_file.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{py_file}" "$@"\n', encoding="utf-8")
    sh_file.chmod(0o755)
    return str(sh_file)


def _allow_all_checker(agent: str, op: str, rel_path: str, record_id: str) -> tuple[bool, str]:
    return True, "allowed"


def test_read_only_review_and_multi_turn_resume(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    log_dir = tmp_path / "logs"

    fake_script = r"""
import json, sys
from pathlib import Path

args = sys.argv[1:]
prompt = sys.stdin.read()
sys.stderr.write("WARNING: arg0 temp dir access denied (simulated)\n")
sys.stderr.flush()

is_resume = len(args) >= 2 and args[1] == "resume"
out_file = None
if "-o" in args:
    out_file = Path(args[args.index("-o") + 1])

sid = "sess-review-001"
if is_resume:
    assert "sandbox_mode=\"read-only\"" in " ".join(args), args
    sid = args[-2]

print(json.dumps({"type": "thread.started", "thread_id": sid}), flush=True)
payload = {
    "verdict": "request_changes" if not is_resume else "approve",
    "summary": f"resumed={is_resume}; prompt_len={len(prompt)}",
    "findings": [],
    "open_questions": ["Confirm timeout?"] if not is_resume else [],
}
msg = json.dumps(payload)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": msg}}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
if out_file:
    out_file.write_text(msg, encoding="utf-8")
"""
    fake_bin = _create_fake_codex(tmp_path, fake_script)
    service = CodexBridgeService(
        caller_agent="antigravity-cli",
        backend=ExecJsonBackend(codex_bin=fake_bin, log_dir=log_dir),
        session_store=SessionStore(tmp_path / "state" / "sessions.json"),
        guard=GovernanceGuard(
            root=tmp_path / "repo", task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )

    progress_events: list[str] = []

    async def _progress(msg: str, count: int, total: int | None) -> None:
        progress_events.append(f"{count}:{msg}")

    r1 = asyncio.run(
        service.discuss_and_review(
            prompt="Review src/app.py for defensive issues.",
            worktree=str(repo),
            scope_paths=["src/app.py"],
            review_kind="defensive_review",
            progress_cb=_progress,
        )
    )
    assert r1["ok"] is True
    assert r1["session_id"] == "sess-review-001"
    assert r1["review"]["verdict"] == "request_changes"
    assert r1["schema_fallback"] is False
    assert len(progress_events) == 3
    assert (log_dir / "codex_stderr.log").exists()
    assert "arg0 temp dir" in (log_dir / "codex_stderr.log").read_text(encoding="utf-8")

    # Follow-up on same read-only session
    r2 = asyncio.run(
        service.discuss_and_review(
            prompt="Timeout is 300s, please re-evaluate.",
            worktree=str(repo),
            session_id="sess-review-001",
            review_kind="followup",
        )
    )
    assert r2["ok"] is True
    assert r2["session_id"] == "sess-review-001"
    assert r2["review"]["verdict"] == "approve"
    assert "resumed=True" in r2["review"]["summary"]


def test_one_way_session_upgrade_forbids_downgrade_and_cross_task(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    store = SessionStore(tmp_path / "sessions.json")
    store.record_turn(
        "sess-ro-1",
        mode="read-only",
        worktree=repo,
        caller_agent="antigravity-app",
        record_id=None,
    )

    fake_script = r"""
import json, sys
from pathlib import Path

args = sys.argv[1:]
sid = args[-2]
Path("src/app.py").write_text("print('upgraded')\n", encoding="utf-8")
print(json.dumps({"type": "thread.started", "thread_id": sid}), flush=True)
payload = {
    "status": "completed",
    "summary": "Upgraded from read-only review session",
    "checks_run": [],
    "acceptance_results": [{"criterion": "Upgraded cleanly", "met": True, "evidence": "edited src/app.py"}],
    "remaining_issues": [],
}
msg = json.dumps(payload)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": msg}}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
if "-o" in args:
    Path(args[args.index("-o") + 1]).write_text(msg, encoding="utf-8")
"""
    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin=_create_fake_codex(tmp_path, fake_script)),
        session_store=store,
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )

    upgraded = asyncio.run(
        service.implement(
            record_id="TASK-20261217-001",
            worktree=str(repo),
            allowed_paths=["src/app.py"],
            plan="Upgrade read-only session into bounded write.",
            acceptance_criteria=["Upgraded cleanly"],
            session_id="sess-ro-1",
        )
    )
    assert upgraded["ok"] is True
    assert upgraded["session_id"] == "sess-ro-1"
    rec = store.get("sess-ro-1")
    assert rec is not None
    assert rec.mode == "workspace-write"
    assert rec.record_id == "TASK-20261217-001"

    downgrade = asyncio.run(
        service.discuss_and_review(
            prompt="Try downgrading write session to read-only",
            worktree=str(repo),
            session_id="sess-ro-1",
        )
    )
    assert downgrade["ok"] is False
    assert downgrade["status"] == "session_denied"
    assert "Cross-mode resume denied" in downgrade["error"]

    cross_task = asyncio.run(
        service.implement(
            record_id="TASK-20261217-002",
            worktree=str(repo),
            allowed_paths=["src/app.py"],
            plan="Try reusing upgraded session under another TASK.",
            acceptance_criteria=["Should be blocked"],
            session_id="sess-ro-1",
        )
    )
    assert cross_task["ok"] is False
    assert cross_task["status"] == "session_denied"
    assert "Cross-TASK resume denied" in cross_task["error"]


def test_implement_preflight_blocks_missing_task_and_denied_agent(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    def _deny_checker(agent: str, op: str, rel_path: str, record_id: str) -> tuple[bool, str]:
        return False, "TASK is not active"

    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin="nonexistent-should-not-run"),
        session_store=SessionStore(tmp_path / "sessions.json"),
        guard=GovernanceGuard(
            root=tmp_path / "repo", task_checker=lambda *_: None, agent_checker=_deny_checker
        ),
        default_worktree=repo,
    )

    # Missing record_id
    r_missing = asyncio.run(
        service.implement(
            record_id="",
            worktree=str(repo),
            allowed_paths=["src/app.py"],
            plan="Edit app",
            acceptance_criteria=["Done"],
        )
    )
    assert r_missing["ok"] is False
    assert r_missing["status"] == "authorization_denied"

    # Denied by workspace agent check
    r_denied = asyncio.run(
        service.implement(
            record_id="TASK-INACTIVE",
            worktree=str(repo),
            allowed_paths=["src/app.py"],
            plan="Edit app",
            acceptance_criteria=["Done"],
        )
    )
    assert r_denied["ok"] is False
    assert r_denied["status"] == "authorization_denied"
    assert "TASK is not active" in r_denied["error"]


def test_implement_postflight_detects_out_of_scope_without_reverting(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    fake_script = r"""
import json, sys
from pathlib import Path

cwd = Path.cwd()
# In-scope edit
(cwd / "src" / "app.py").write_text("print('v2')\n", encoding="utf-8")
# Out-of-scope + governance edit
(cwd / "AGENTS.md").write_text("# Tampered\n", encoding="utf-8")

print(json.dumps({"type": "thread.started", "thread_id": "sess-impl-001"}), flush=True)
out = {
    "status": "completed",
    "summary": "Edited files",
    "checks_run": [{"command": "pytest", "exit_code": 0, "summary": "1 passed"}],
    "acceptance_results": [{"criterion": "Update app", "met": True, "evidence": "updated"}],
    "remaining_issues": [],
}
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(out)}}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
"""
    fake_bin = _create_fake_codex(tmp_path, fake_script)
    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin=fake_bin),
        session_store=SessionStore(tmp_path / "sessions.json"),
        guard=GovernanceGuard(
            root=tmp_path / "repo", task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )

    res = asyncio.run(
        service.implement(
            record_id="TASK-20261214-015",
            worktree=str(repo),
            allowed_paths=["src/app.py"],
            plan="Update src/app.py only.",
            acceptance_criteria=["src/app.py prints v2"],
        )
    )
    assert res["ok"] is False
    assert res["status"] == "scope_violation"
    assert "AGENTS.md" in res["out_of_scope_files"]
    assert "AGENTS.md" in res["governance_hits"]
    # Verify working tree was preserved (NOT auto-reverted)
    assert (repo / "AGENTS.md").read_text(encoding="utf-8") == "# Tampered\n"
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "print('v2')\n"


def test_implement_in_scope_succeeds(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    fake_script = r"""
import json
from pathlib import Path

(Path.cwd() / "src" / "app.py").write_text("print('v2')\n", encoding="utf-8")
print(json.dumps({"type": "thread.started", "thread_id": "sess-impl-ok"}), flush=True)
out = {
    "status": "completed",
    "summary": "Updated src/app.py",
    "checks_run": [{"command": "python src/app.py", "exit_code": 0, "summary": "v2"}],
    "acceptance_results": [{"criterion": "prints v2", "met": True, "evidence": "v2"}],
    "remaining_issues": [],
}
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(out)}}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
"""
    fake_bin = _create_fake_codex(tmp_path, fake_script)
    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin=fake_bin),
        session_store=SessionStore(tmp_path / "sessions.json"),
        guard=GovernanceGuard(
            root=tmp_path / "repo", task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )

    res = asyncio.run(
        service.implement(
            record_id="TASK-20261214-015",
            worktree=str(repo),
            allowed_paths=["src/app.py"],
            plan="Update src/app.py to print v2.",
            acceptance_criteria=["prints v2"],
            checks=["python src/app.py"],
        )
    )
    assert res["ok"] is True
    assert res["status"] == "completed"
    assert res["changed_files"] == ["src/app.py"]
    assert res["implementation"]["status"] == "completed"


def test_timeout_kills_subprocess_and_returns_structured_error(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    fake_script = r"""
import time
time.sleep(10)
"""
    fake_bin = _create_fake_codex(tmp_path, fake_script)
    service = CodexBridgeService(
        caller_agent="antigravity-cli",
        backend=ExecJsonBackend(codex_bin=fake_bin),
        session_store=SessionStore(tmp_path / "sessions.json"),
        guard=GovernanceGuard(
            root=tmp_path / "repo", task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )

    res = asyncio.run(
        service.discuss_and_review(
            prompt="Hang forever",
            worktree=str(repo),
            timeout_sec=1,
        )
    )
    assert res["ok"] is False
    assert res["meta"]["timed_out"] is True
    assert "timed out" in res["error"].lower()


def test_mcp_server_registers_both_tools(tmp_path: Path) -> None:
    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin="codex"),
        session_store=SessionStore(tmp_path / "sessions.json"),
        guard=GovernanceGuard(
            root=tmp_path / "repo", task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=tmp_path,
    )
    mcp = create_mcp_server(service)
    tools = asyncio.run(mcp.list_tools())
    tool_names = {t.name for t in tools}
    assert tool_names == {"codex_discuss_and_review", "codex_implement"}
    for tool in tools:
        assert "ctx" not in tool.model_dump(by_alias=True)["inputSchema"]["properties"]
    assert mcp.instructions
    assert "codex_bridge_protocol.md" in mcp.instructions
    assert "quota_exhausted" in mcp.instructions
    assert "session_id" in mcp.instructions


def test_strict_scope_and_non_ascii_git_audit(tmp_path):
    from scripts.mcp.codex_bridge.governance_guard import (
        capture_git_baseline,
        normalize_scope_pattern,
        is_governance_structure_path,
    )

    for path in ("../x", ".", "src/**", "file:stream", ".git/config", "C:/file"):
        with pytest.raises(ValueError):
            normalize_scope_pattern(path)
    assert is_governance_structure_path(".github/x", [".github/**"])
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    guard = GovernanceGuard(
        root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
    )
    before = capture_git_baseline(repo)
    (repo / "文件.txt").write_text("changed")
    (repo / "AGENTS.md").write_text("changed")
    audit = guard.audit_write_postflight(
        caller_agent="antigravity-cli",
        record_id="test",
        baseline=before,
        allowed_paths=["AGENTS.md", "文件.txt"],
    )
    assert not audit.ok and "AGENTS.md" in audit.governance_hits
    assert "文件.txt" in audit.changed_files


def test_session_rebinding_and_untrusted_events(tmp_path):
    from scripts.mcp.codex_bridge.session_store import SessionStoreError
    from scripts.mcp.codex_bridge.backend_exec import extract_session_id

    assert extract_session_id({"type": "item.completed", "data": {"id": "wrong"}}) is None
    store = SessionStore(tmp_path / "sessions.json")
    args = dict(
        mode="workspace-write", worktree=tmp_path, caller_agent="antigravity-cli", record_id="a"
    )
    store.record_turn("thread", **args)
    for change in (
        dict(caller_agent="antigravity-app"),
        dict(record_id="b"),
        dict(mode="read-only"),
    ):
        with pytest.raises(SessionStoreError):
            store.record_turn("thread", **(args | change))


def test_foreign_worktree_denied(tmp_path):
    repo = tmp_path / "foreign"
    _init_git_repo(repo)
    guard = GovernanceGuard(
        root=tmp_path, task_checker=lambda *_: None, agent_checker=_allow_all_checker
    )
    assert not guard.check_write_preflight(
        caller_agent="antigravity-cli",
        record_id="test",
        worktree=repo,
        allowed_paths=["src/app.py"],
    ).ok


def test_launcher_identity(monkeypatch, tmp_path):
    import psutil
    from types import SimpleNamespace
    from scripts.mcp.codex_bridge.server import detect_caller

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    for relative, expected in [
        ("Programs/antigravity/resources/bin/language_server.exe", "antigravity-app"),
        ("Programs/Antigravity IDE/Antigravity IDE.exe", "antigravity-ide"),
        ("unknown/language_server.exe", None),
    ]:
        parent = SimpleNamespace(exe=lambda: str(tmp_path / relative))
        monkeypatch.setattr(psutil, "Process", lambda: SimpleNamespace(parent=lambda: parent))
        if expected:
            assert detect_caller() == expected
        else:
            with pytest.raises(RuntimeError):
                detect_caller()


def test_noop_and_blocked_results_do_not_succeed(tmp_path):
    from unittest.mock import AsyncMock
    from scripts.mcp.codex_bridge.backend import TurnResult

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    for status in ("completed", "blocked", "failed"):
        payload = {
            "status": status,
            "acceptance_results": [{"criterion": "updated", "met": True, "evidence": "claim"}],
            "checks_run": [],
        }
        backend = AsyncMock()
        backend.run_turn.return_value = TurnResult(
            True, "unused", payload, "", session_verified=True
        )
        service = CodexBridgeService(
            caller_agent="antigravity-app",
            backend=backend,
            session_store=SessionStore(tmp_path / "sessions.json"),
            guard=GovernanceGuard(
                root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
            ),
            default_worktree=repo,
        )
        result = asyncio.run(
            service.implement(
                record_id="test",
                worktree=str(repo),
                allowed_paths=["src/app.py"],
                plan="update",
                acceptance_criteria=["updated"],
            )
        )
        assert not result["ok"] and result["status"] != "completed"
        rec = service.session_store.get("unused")
        assert rec is not None and rec.mode == "workspace-write" and rec.record_id == "test"


def test_reasoning_effort_and_audit_log_recorded(monkeypatch, tmp_path: Path) -> None:
    import json

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    monkeypatch.setenv("CODEX_BRIDGE_STAGING_DIR", str(staging_dir))

    audit_path = tmp_path / "logs" / "invocations.ndjson"
    fake_script = r"""
import json, sys
args = sys.argv[1:]
assert "--effort" in args, args
effort_val = args[args.index("--effort") + 1]
assert "model_reasoning_effort" not in " ".join(args), args
is_resume = len(args) >= 2 and args[1] == "resume"
prompt = sys.stdin.read()
if not is_resume:
    assert effort_val == "high", args
    assert prompt.startswith("[codex-bridge | read-only | debate]"), prompt[:80]
    sid = "sess-effort-1"
else:
    assert effort_val == "medium", args
    sid = args[-2]
print(json.dumps({"type": "thread.started", "thread_id": sid}), flush=True)
out = {"verdict": "approve", "summary": f"effort={effort_val}", "findings": [], "open_questions": []}
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(out)}}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
"""
    fake_bin = _create_fake_codex(tmp_path, fake_script)
    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin=fake_bin, log_dir=tmp_path / "logs"),
        session_store=SessionStore(tmp_path / "sessions.json"),
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
        audit_log_path=audit_path,
    )

    ok_res = asyncio.run(
        service.discuss_and_review(
            prompt="Check effort propagation",
            worktree=str(repo),
            review_kind="debate",
            reasoning_effort="high",
        )
    )
    assert ok_res["ok"] is True
    assert ok_res["meta"]["reasoning_effort"] == "high"
    assert ok_res["review"]["summary"] == "effort=high"

    resume_res = asyncio.run(
        service.discuss_and_review(
            prompt="Check effort propagation on resume",
            worktree=str(repo),
            session_id="sess-effort-1",
            review_kind="followup",
            reasoning_effort="medium",
        )
    )
    assert resume_res["ok"] is True
    assert resume_res["meta"]["reasoning_effort"] == "medium"
    assert resume_res["review"]["summary"] == "effort=medium"

    bad_res = asyncio.run(
        service.discuss_and_review(
            prompt="Invalid effort",
            worktree=str(repo),
            reasoning_effort="extreme",  # type: ignore[arg-type]
        )
    )
    assert bad_res["ok"] is False
    assert "Invalid reasoning_effort" in bad_res["error"]

    lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 3
    assert lines[0]["tool"] == "codex_discuss_and_review"
    assert lines[0]["reasoning_effort"] == "high"
    assert lines[0]["ok"] is True
    assert lines[0]["session_id"] == "sess-effort-1"
    assert lines[1]["reasoning_effort"] == "medium"
    assert lines[1]["ok"] is True
    assert lines[1]["resumed"] is True
    assert lines[2]["ok"] is False
    assert lines[2]["reasoning_effort"] == "extreme"


def test_unwritable_staging_fails_fast(monkeypatch, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    missing_staging = tmp_path / "does-not-exist" / "nested"
    monkeypatch.setenv("CODEX_BRIDGE_STAGING_DIR", str(missing_staging))

    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin="nonexistent-should-not-run"),
        session_store=SessionStore(tmp_path / "sessions.json"),
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )
    res = asyncio.run(
        service.discuss_and_review(
            prompt="Should fail fast",
            worktree=str(repo),
        )
    )
    assert res["ok"] is False
    assert "Staging directory is not writable" in res["error"]


def test_corrupted_session_store_refuses_overwrite(tmp_path: Path) -> None:
    from scripts.mcp.codex_bridge.session_store import SessionStoreError

    state_file = tmp_path / "sessions.json"
    state_file.write_text("{not valid json", encoding="utf-8")
    store = SessionStore(state_file)

    with pytest.raises(SessionStoreError, match="unreadable or corrupted"):
        store.record_turn(
            "sess-new",
            mode="read-only",
            worktree=tmp_path,
            caller_agent="antigravity-app",
        )
    # Original corrupted content must remain untouched (no silent wipe).
    assert state_file.read_text(encoding="utf-8") == "{not valid json"


def test_cancelled_invocation_records_terminal_audit(tmp_path: Path) -> None:
    import json

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    audit_path = tmp_path / "logs" / "invocations.ndjson"

    class _SlowBackend:
        async def run_turn(self, request, progress_cb=None):
            await asyncio.sleep(10)

    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=_SlowBackend(),  # type: ignore[arg-type]
        session_store=SessionStore(tmp_path / "sessions.json"),
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
        audit_log_path=audit_path,
    )

    async def _run_and_cancel() -> None:
        task = asyncio.create_task(
            service.discuss_and_review(prompt="Cancel me", worktree=str(repo))
        )
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(_run_and_cancel())
    records = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    assert records[0]["status"] == "cancelled"
    assert records[0]["ok"] is False
    assert records[0]["invocation_id"]


def test_cross_process_worktree_write_lock_blocks_contention(tmp_path: Path) -> None:
    from scripts.workspace.runtime_logging import file_lock

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin="nonexistent-should-not-run"),
        session_store=SessionStore(tmp_path / "sessions.json"),
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )
    lock_path = service._worktree_lock_path(repo)

    with file_lock(lock_path):
        res = asyncio.run(
            service.implement(
                record_id="TASK-20261214-015",
                worktree=str(repo),
                allowed_paths=["src/app.py"],
                plan="Should time out waiting for lock",
                acceptance_criteria=["Done"],
                timeout_sec=1,
            )
        )
    assert res["ok"] is False
    assert res["status"] == "timed_out"
    assert "worktree write lock" in res["error"]


def test_implement_partial_turn_retains_session_for_followup_fix(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    store = SessionStore(tmp_path / "sessions.json")

    fake_script = r"""
import json, sys
from pathlib import Path

args = sys.argv[1:]
is_resume = len(args) >= 2 and args[1] == "resume"
sid = args[-2] if is_resume else "sess-write-partial-1"
print(json.dumps({"type": "thread.started", "thread_id": sid}), flush=True)
if not is_resume:
    Path("src/app.py").write_text("print('v2-partial')\n", encoding="utf-8")
    payload = {
        "status": "partial",
        "summary": "Initial edit done, test still failing",
        "checks_run": [{"command": "pytest", "exit_code": 1, "summary": "1 failed"}],
        "acceptance_results": [{"criterion": "Tests pass", "met": False, "evidence": "failing"}],
        "remaining_issues": ["Fix assertion"],
    }
else:
    Path("src/app.py").write_text("print('v2-fixed')\n", encoding="utf-8")
    payload = {
        "status": "completed",
        "summary": "Fixed in same session",
        "checks_run": [{"command": "pytest", "exit_code": 0, "summary": "passed"}],
        "acceptance_results": [{"criterion": "Tests pass", "met": True, "evidence": "pytest ok"}],
        "remaining_issues": [],
    }
msg = json.dumps(payload)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": msg}}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
if "-o" in args:
    Path(args[args.index("-o") + 1]).write_text(msg, encoding="utf-8")
"""
    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin=_create_fake_codex(tmp_path, fake_script)),
        session_store=store,
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )

    first = asyncio.run(
        service.implement(
            record_id="TASK-20261217-019",
            worktree=str(repo),
            allowed_paths=["src/app.py"],
            plan="First attempt",
            acceptance_criteria=["Tests pass"],
            checks=["pytest"],
        )
    )
    assert first["ok"] is False
    assert first["status"] == "partial"
    assert first["session_id"] == "sess-write-partial-1"
    assert store.get("sess-write-partial-1") is not None

    second = asyncio.run(
        service.implement(
            record_id="TASK-20261217-019",
            worktree=str(repo),
            allowed_paths=["src/app.py"],
            plan="Finish fix in same session",
            acceptance_criteria=["Tests pass"],
            checks=["pytest"],
            session_id="sess-write-partial-1",
        )
    )
    assert second["ok"] is True
    assert second["status"] == "completed"
    assert second["session_id"] == "sess-write-partial-1"


def test_quota_exhausted_and_rate_limited_classification(tmp_path: Path) -> None:
    import json

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    audit_path = tmp_path / "invocations.ndjson"
    store = SessionStore(tmp_path / "sessions.json")

    quota_script = r"""
import json, sys
from pathlib import Path

Path("src/app.py").write_text("print('halfway-before-quota')\n", encoding="utf-8")
print(json.dumps({"type": "thread.started", "thread_id": "sess-quota-1"}), flush=True)
print(json.dumps({"type": "error", "error": {"code": "insufficient_quota", "message": "HTTP 429: 5-hour usage limit reached"}}), flush=True)
sys.exit(1)
"""
    quota_dir = tmp_path / "q"
    quota_dir.mkdir(exist_ok=True)
    quota_service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin=_create_fake_codex(quota_dir, quota_script)),
        session_store=store,
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
        audit_log_path=audit_path,
    )

    q_res = asyncio.run(
        quota_service.implement(
            record_id="TASK-20261217-019",
            worktree=str(repo),
            allowed_paths=["src/app.py"],
            plan="Implement before quota hits",
            acceptance_criteria=["Done"],
        )
    )
    assert q_res["ok"] is False
    assert q_res["status"] == "quota_exhausted"
    assert q_res["error_kind"] == "quota_exhausted"
    assert q_res["retryable"] is False
    assert q_res["changed_files"] == ["src/app.py"]
    assert store.get("sess-quota-1") is not None

    rate_dir = tmp_path / "r"
    rate_dir.mkdir(exist_ok=True)
    rate_script = r"""
import json, sys
print(json.dumps({"type": "thread.started", "thread_id": "sess-rate-1"}), flush=True)
sys.stderr.write("HTTP 429 Too Many Requests: rate limit exceeded, try again in 20s\n")
sys.stderr.flush()
sys.exit(1)
"""
    rate_service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin=_create_fake_codex(rate_dir, rate_script)),
        session_store=store,
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
        audit_log_path=audit_path,
    )
    r_res = asyncio.run(
        rate_service.discuss_and_review(
            prompt="Review design",
            worktree=str(repo),
        )
    )
    assert r_res["ok"] is False
    assert r_res["status"] == "rate_limited"
    assert r_res["error_kind"] == "rate_limited"
    assert r_res["retryable"] is True

    entries = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    assert entries[0]["error_kind"] == "quota_exhausted"
    assert entries[0]["retryable"] is False
    assert entries[1]["error_kind"] == "rate_limited"
    assert entries[1]["retryable"] is True


def test_diagnostics_edge_cases() -> None:
    from scripts.mcp.codex_bridge.diagnostics import (
        classify_turn_failure,
        extract_event_codes,
        extract_event_error,
    )

    rl = classify_turn_failure(
        ok=False,
        timed_out=False,
        schema_fallback=False,
        exit_code=1,
        error_message="Rate limit reached for gpt-5",
    )
    assert rl.error_kind == "rate_limited"
    assert rl.retryable is True

    ql = classify_turn_failure(
        ok=False,
        timed_out=False,
        schema_fallback=False,
        exit_code=1,
        error_message="failed",
        event_errors=("usage_limit_reached",),
    )
    assert ql.error_kind == "quota_exhausted"
    assert ql.retryable is False

    mem = classify_turn_failure(
        ok=False,
        timed_out=False,
        schema_fallback=False,
        exit_code=1,
        error_message="Memory limit reached in test worker",
    )
    assert mem.error_kind == "process_error"
    assert mem.retryable is False

    # Long HTTP 429 message (>500 chars) with nested insufficient_quota code must stay quota_exhausted.
    long_ev = {
        "type": "error",
        "message": "HTTP 429 Too Many Requests: " + ("x" * 600),
        "error": {"code": "insufficient_quota", "message": "quota exceeded"},
    }
    long_cls = classify_turn_failure(
        ok=False,
        timed_out=False,
        schema_fallback=False,
        exit_code=1,
        error_message="failed",
        event_errors=(extract_event_error(long_ev) or "",),
        event_codes=extract_event_codes(long_ev),
    )
    assert long_cls.error_kind == "quota_exhausted"
    assert long_cls.retryable is False

    # Explicit rate_limit_exceeded code wins over generic "usage limit" prose.
    rl_code_ev = {
        "type": "error",
        "error": {
            "code": "rate_limit_exceeded",
            "message": "Per-minute usage limit reached, try again soon",
        },
    }
    rl_code_cls = classify_turn_failure(
        ok=False,
        timed_out=False,
        schema_fallback=False,
        exit_code=1,
        error_message="failed",
        event_errors=(extract_event_error(rl_code_ev) or "",),
        event_codes=extract_event_codes(rl_code_ev),
    )
    assert rl_code_cls.error_kind == "rate_limited"
    assert rl_code_cls.retryable is True


def test_unverified_and_prelaunch_failures_do_not_upgrade_session(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    store = SessionStore(tmp_path / "sessions.json")
    store.record_turn(
        "sess-ro-safe",
        mode="read-only",
        worktree=repo,
        caller_agent="antigravity-app",
        record_id=None,
    )

    # Pre-launch failure (invalid model) must not upgrade read-only session.
    bad_model_svc = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin="codex"),
        session_store=store,
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )
    pre_res = asyncio.run(
        bad_model_svc.implement(
            record_id="TASK-20261217-019",
            worktree=str(repo),
            allowed_paths=["src/app.py"],
            plan="Should fail before launch",
            acceptance_criteria=["Done"],
            session_id="sess-ro-safe",
            model="bad model with spaces",
        )
    )
    assert pre_res["ok"] is False
    assert pre_res["error_kind"] == "process_error"
    assert pre_res["meta"]["exit_code"] == -1
    rec = store.get("sess-ro-safe")
    assert rec is not None and rec.mode == "read-only" and rec.record_id is None

    # Duplicate / mismatched thread.started must not register or upgrade.
    dup_dir = tmp_path / "dup"
    dup_dir.mkdir()
    dup_script = r"""
import json, sys
print(json.dumps({"type": "thread.started", "thread_id": "sess-ro-safe"}), flush=True)
print(json.dumps({"type": "thread.started", "thread_id": "sess-hijack"}), flush=True)
sys.exit(1)
"""
    dup_svc = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin=_create_fake_codex(dup_dir, dup_script)),
        session_store=store,
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )
    dup_res = asyncio.run(
        dup_svc.implement(
            record_id="TASK-20261217-019",
            worktree=str(repo),
            allowed_paths=["src/app.py"],
            plan="Duplicate thread id",
            acceptance_criteria=["Done"],
            session_id="sess-ro-safe",
        )
    )
    assert dup_res["ok"] is False
    assert store.get("sess-hijack") is None
    rec_after = store.get("sess-ro-safe")
    assert rec_after is not None and rec_after.mode == "read-only" and rec_after.record_id is None

    # Valid + malformed and malformed + valid thread.started events must both fail closed.
    for idx, script_lines in enumerate(
        (
            [
                'print(json.dumps({"type": "thread.started", "thread_id": "sess-ro-safe"}), flush=True)',
                'print(json.dumps({"type": "thread.started", "thread_id": "bad id!"}), flush=True)',
            ],
            [
                'print(json.dumps({"type": "thread.started"}), flush=True)',
                'print(json.dumps({"type": "thread.started", "thread_id": "sess-ro-safe"}), flush=True)',
            ],
        )
    ):
        mdir = tmp_path / f"malformed_{idx}"
        mdir.mkdir()
        mscript = "import json, sys\n" + "\n".join(script_lines) + "\nsys.exit(1)\n"
        msvc = CodexBridgeService(
            caller_agent="antigravity-app",
            backend=ExecJsonBackend(codex_bin=_create_fake_codex(mdir, mscript)),
            session_store=store,
            guard=GovernanceGuard(
                root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
            ),
            default_worktree=repo,
        )
        mres = asyncio.run(
            msvc.implement(
                record_id="TASK-20261217-019",
                worktree=str(repo),
                allowed_paths=["src/app.py"],
                plan="Malformed thread start",
                acceptance_criteria=["Done"],
                session_id="sess-ro-safe",
            )
        )
        assert mres["ok"] is False
        assert mres["session_id"] is None
        rec_m = store.get("sess-ro-safe")
        assert rec_m is not None and rec_m.mode == "read-only" and rec_m.record_id is None


def test_concurrent_review_and_write_upgrade_serialized_by_session_lock(tmp_path: Path) -> None:
    from scripts.mcp.codex_bridge.backend import CodexBackend, TurnRequest, TurnResult

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    store = SessionStore(tmp_path / "sessions.json")
    store.record_turn(
        "sess-shared",
        mode="read-only",
        worktree=repo,
        caller_agent="antigravity-app",
        record_id=None,
    )

    events: list[str] = []
    upgrade_started = asyncio.Event()

    class _SlowBackend(CodexBackend):
        async def run_turn(self, request: TurnRequest, progress_cb=None) -> TurnResult:
            events.append(f"start:{request.sandbox_mode}")
            if request.sandbox_mode == "workspace-write":
                upgrade_started.set()
                await asyncio.sleep(0.15)
                (repo / "src" / "app.py").write_text("print('locked')\n", encoding="utf-8")
                events.append("end:workspace-write")
                return TurnResult(
                    ok=True,
                    session_id="sess-shared",
                    structured_output={
                        "status": "completed",
                        "summary": "done",
                        "checks_run": [],
                        "acceptance_results": [
                            {"criterion": "Done", "met": True, "evidence": "edited"}
                        ],
                        "remaining_issues": [],
                    },
                    raw_text="{}",
                    session_verified=True,
                )
            events.append("end:read-only")
            return TurnResult(True, "sess-shared", {"verdict": "approve", "summary": "ok", "findings": [], "open_questions": []}, "{}")

    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=_SlowBackend(),
        session_store=store,
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )

    async def _race():
        write_task = asyncio.create_task(
            service.implement(
                record_id="TASK-20261217-019",
                worktree=str(repo),
                allowed_paths=["src/app.py"],
                plan="Upgrade under session lock",
                acceptance_criteria=["Done"],
                session_id="sess-shared",
            )
        )
        await upgrade_started.wait()
        review_res = await service.discuss_and_review(
            prompt="Concurrent review on same session",
            worktree=str(repo),
            session_id="sess-shared",
        )
        write_res = await write_task
        return write_res, review_res

    write_res, review_res = asyncio.run(_race())
    assert write_res["ok"] is True
    assert review_res["ok"] is False
    assert review_res["status"] == "session_denied"
    assert events == ["start:workspace-write", "end:workspace-write"]


def test_combined_quota_and_scope_violation_and_backend_exception(tmp_path: Path) -> None:
    import json
    from unittest.mock import AsyncMock

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    audit_path = tmp_path / "invocations.ndjson"
    store = SessionStore(tmp_path / "sessions.json")

    combo_dir = tmp_path / "combo"
    combo_dir.mkdir()
    combo_script = r"""
import json, sys
from pathlib import Path
Path("README.md").write_text("# out of scope\n", encoding="utf-8")
print(json.dumps({"type": "thread.started", "thread_id": "sess-combo-1"}), flush=True)
print(json.dumps({"type": "error", "error": {"code": "usage_limit_reached", "message": "5h usage limit"}}), flush=True)
sys.exit(1)
"""
    svc = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin=_create_fake_codex(combo_dir, combo_script)),
        session_store=store,
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
        audit_log_path=audit_path,
    )
    combo_res = asyncio.run(
        svc.implement(
            record_id="TASK-20261217-019",
            worktree=str(repo),
            allowed_paths=["src/app.py"],
            plan="Trigger both scope violation and quota error",
            acceptance_criteria=["Done"],
        )
    )
    assert combo_res["ok"] is False
    assert combo_res["status"] == "scope_violation"
    assert combo_res["error_kind"] == "quota_exhausted"
    assert combo_res["retryable"] is False
    assert store.get("sess-combo-1") is None

    # Backend exception yields process_error and exit_code -1.
    exc_backend = AsyncMock()
    exc_backend.run_turn.side_effect = RuntimeError("boom")
    exc_svc = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=exc_backend,
        session_store=store,
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
        audit_log_path=audit_path,
    )
    exc_res = asyncio.run(exc_svc.discuss_and_review(prompt="boom", worktree=str(repo)))
    assert exc_res["ok"] is False
    assert exc_res["error_kind"] == "process_error"
    assert exc_res["retryable"] is False
    assert exc_res["meta"]["exit_code"] == -1

    entries = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    assert entries[0]["status"] == "scope_violation"
    assert entries[0]["error_kind"] == "quota_exhausted"
    assert entries[0]["retryable"] is False
    assert entries[1]["error_kind"] == "process_error"
    assert entries[1]["exit_code"] == -1

    # Default governance patterns block scripts/mcp/__init__.py and scripts/workspace/runtime_logging.py
    real_guard = GovernanceGuard(
        root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
    )
    for protected in ("scripts/mcp/__init__.py", "scripts/workspace/runtime_logging.py"):
        pf = real_guard.check_write_preflight(
            caller_agent="antigravity-app",
            record_id="TASK-20261217-019",
            worktree=repo,
            allowed_paths=[protected],
        )
        assert pf.ok is False
        assert "Protected" in pf.reason


def test_preflight_runs_after_session_lock_and_local_lock_respects_timeout(tmp_path: Path) -> None:
    from scripts.mcp.codex_bridge.backend import CodexBackend, TurnRequest, TurnResult

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    store = SessionStore(tmp_path / "sessions.json")
    store.record_turn(
        "sess-contend",
        mode="read-only",
        worktree=repo,
        caller_agent="antigravity-app",
        record_id=None,
    )

    task_open = {"active": True}
    review_started = asyncio.Event()
    release_review = asyncio.Event()

    def _dynamic_task_check(caller: str, task_id: str, paths: list[str]) -> None:
        if not task_open["active"]:
            raise ValueError("TASK ended while waiting")

    class _GateBackend(CodexBackend):
        async def run_turn(self, request: TurnRequest, progress_cb=None) -> TurnResult:
            if request.sandbox_mode == "read-only":
                review_started.set()
                await release_review.wait()
                return TurnResult(
                    ok=True,
                    session_id="sess-contend",
                    structured_output={
                        "verdict": "approve",
                        "summary": "ok",
                        "findings": [],
                        "open_questions": [],
                    },
                    raw_text="{}",
                    session_verified=True,
                )
            raise AssertionError("implement backend must not run after TASK closes")

    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=_GateBackend(),
        session_store=store,
        guard=GovernanceGuard(
            root=repo, task_checker=_dynamic_task_check, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )

    async def _run_case():
        review_task = asyncio.create_task(
            service.discuss_and_review(
                prompt="Hold session lock",
                worktree=str(repo),
                session_id="sess-contend",
            )
        )
        await review_started.wait()
        # Local asyncio.Lock contention must honor short timeout_sec.
        short_timeout_res = await service.discuss_and_review(
            prompt="Should time out waiting for local session lock",
            worktree=str(repo),
            session_id="sess-contend",
            timeout_sec=1,
        )
        assert short_timeout_res["ok"] is False
        assert short_timeout_res["status"] == "timed_out"
        assert short_timeout_res["error_kind"] == "timed_out"

        # Start implement waiting for session lock, close TASK while waiting, then release review.
        impl_task = asyncio.create_task(
            service.implement(
                record_id="TASK-20261217-019",
                worktree=str(repo),
                allowed_paths=["src/app.py"],
                plan="Should see closed TASK after acquiring session lock",
                acceptance_criteria=["Done"],
                session_id="sess-contend",
            )
        )
        await asyncio.sleep(0.05)
        task_open["active"] = False
        release_review.set()
        rev_res = await review_task
        impl_res = await impl_task
        return rev_res, impl_res

    rev_res, impl_res = asyncio.run(_run_case())
    assert rev_res["ok"] is True
    assert impl_res["ok"] is False
    assert impl_res["status"] == "authorization_denied"
    assert "TASK ended" in impl_res["error"]


def test_launcher_identity_handles_case_and_python_shim(monkeypatch, tmp_path: Path) -> None:
    import psutil
    from types import SimpleNamespace
    from scripts.mcp.codex_bridge.server import detect_caller

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    # Model the registered interpreter, not a runner's versioned Python symlink.
    monkeypatch.setattr(sys, "executable", str(tmp_path / "runtime/python.exe"))
    launcher = tmp_path / "Programs/Antigravity/resources/bin/LANGUAGE_SERVER.EXE"
    ls_parent = SimpleNamespace(
        exe=lambda: str(launcher),
        parent=lambda: None,
    )
    monkeypatch.setattr(psutil, "Process", lambda: SimpleNamespace(parent=lambda: ls_parent))
    if sys.platform != "win32":
        with pytest.raises(RuntimeError, match="Unrecognized Antigravity launcher"):
            detect_caller()
        launcher = tmp_path / "Programs/antigravity/resources/bin/language_server.exe"
    assert detect_caller() == "antigravity-app"

    # Trusted runtime Python shim wrapping Antigravity (1 and 2 hops allowed, 3rd hop denied).
    hop1 = SimpleNamespace(exe=lambda: sys.executable, parent=lambda: ls_parent)
    monkeypatch.setattr(psutil, "Process", lambda: SimpleNamespace(parent=lambda: hop1))
    assert detect_caller() == "antigravity-app"

    hop2 = SimpleNamespace(exe=lambda: sys.executable, parent=lambda: hop1)
    monkeypatch.setattr(psutil, "Process", lambda: SimpleNamespace(parent=lambda: hop2))
    assert detect_caller() == "antigravity-app"

    hop3 = SimpleNamespace(exe=lambda: sys.executable, parent=lambda: hop2)
    monkeypatch.setattr(psutil, "Process", lambda: SimpleNamespace(parent=lambda: hop3))
    with pytest.raises(RuntimeError):
        detect_caller()

    # Untrusted executable with matching python.exe basename (even if returned by PATH) must be rejected.
    fake_py_path = str(tmp_path / "untrusted/python.exe")
    monkeypatch.setattr("scripts.mcp.codex_bridge.server.shutil.which", lambda cmd: fake_py_path if cmd in ("python", "python3", "py") else None)
    fake_py = SimpleNamespace(
        exe=lambda: fake_py_path,
        parent=lambda: ls_parent,
    )
    monkeypatch.setattr(psutil, "Process", lambda: SimpleNamespace(parent=lambda: fake_py))
    with pytest.raises(RuntimeError):
        detect_caller()

    # Non-Python shell wrapper remains fail-closed.
    shell_wrap = SimpleNamespace(
        exe=lambda: str(tmp_path / "System32/powershell.exe"),
        parent=lambda: ls_parent,
    )
    monkeypatch.setattr(psutil, "Process", lambda: SimpleNamespace(parent=lambda: shell_wrap))
    with pytest.raises(RuntimeError):
        detect_caller()

    # Missing, empty, or relative LOCALAPPDATA must fail closed.
    monkeypatch.setattr(psutil, "Process", lambda: SimpleNamespace(parent=lambda: ls_parent))
    for bad_val in (None, "", "relative/localappdata"):
        if bad_val is None:
            monkeypatch.delenv("LOCALAPPDATA", raising=False)
        else:
            monkeypatch.setenv("LOCALAPPDATA", bad_val)
        with pytest.raises(RuntimeError):
            detect_caller()


@pytest.mark.parametrize("tool,method,arguments", [
    ("codex_discuss_and_review", "discuss_and_review", {"prompt": "review"}),
    ("codex_implement", "implement", {
        "record_id": "test", "worktree": "repo", "allowed_paths": ["file.py"],
        "plan": "update", "acceptance_criteria": ["passes"],
    }),
])
def test_sdk_dispatches_tools_with_injected_context(tool, method, arguments):
    service = AsyncMock(spec=CodexBridgeService)
    handler = getattr(service, method)
    handler.return_value = {"status": "ok"}
    result = asyncio.run(create_mcp_server(service).call_tool(tool, arguments))
    payload = result[1] if isinstance(result, tuple) else result.structured_content
    assert payload == {"status": "ok"}
    handler.assert_awaited_once()
    received = handler.await_args.kwargs
    assert callable(received["progress_cb"])
    assert all(received[key] == value for key, value in arguments.items())


def test_review_default_timeout_aligned_with_mcp_client_window(tmp_path: Path) -> None:
    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin="codex"),
        session_store=SessionStore(tmp_path / "sessions.json"),
        guard=GovernanceGuard(
            root=tmp_path, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=tmp_path,
    )
    mcp = create_mcp_server(service)
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    schema = tools["codex_discuss_and_review"].model_dump(by_alias=True)["inputSchema"]
    review_timeout = schema["properties"]["timeout_sec"]["default"]
    assert review_timeout == 150
    assert "180s" in (mcp.instructions or "")


def test_session_store_ttl_pruning(tmp_path: Path) -> None:
    import json
    from datetime import datetime, timedelta, timezone

    state_file = tmp_path / "sessions.json"
    now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
    seed = {
        "ro-old": {
            "session_id": "ro-old",
            "mode": "read-only",
            "worktree": str(tmp_path),
            "caller_agent": "antigravity-app",
            "record_id": None,
            "created_at": (now - timedelta(days=20)).isoformat(),
            "updated_at": (now - timedelta(days=15)).isoformat(),
        },
        "ro-fresh": {
            "session_id": "ro-fresh",
            "mode": "read-only",
            "worktree": str(tmp_path),
            "caller_agent": "antigravity-app",
            "record_id": None,
            "created_at": (now - timedelta(days=2)).isoformat(),
            "updated_at": (now - timedelta(days=1)).isoformat(),
        },
        "rw-old": {
            "session_id": "rw-old",
            "mode": "workspace-write",
            "worktree": str(tmp_path),
            "caller_agent": "antigravity-app",
            "record_id": "TASK-20261101-001",
            "created_at": (now - timedelta(days=40)).isoformat(),
            "updated_at": (now - timedelta(days=35)).isoformat(),
        },
        "rw-bad-ts": {
            "session_id": "rw-bad-ts",
            "mode": "workspace-write",
            "worktree": str(tmp_path),
            "caller_agent": "antigravity-app",
            "record_id": "TASK-20261101-002",
            "created_at": (now - timedelta(days=60)).isoformat(),
            "updated_at": "not-a-timestamp",
        },
        "ro-overflow-ts": {
            "session_id": "ro-overflow-ts",
            "mode": "read-only",
            "worktree": str(tmp_path),
            "caller_agent": "antigravity-app",
            "record_id": None,
            "created_at": "0001-01-01T00:00:00+01:00",
            "updated_at": "0001-01-01T00:00:00+01:00",
        },
        "ro-null-updated": {
            "session_id": "ro-null-updated",
            "mode": "read-only",
            "worktree": str(tmp_path),
            "caller_agent": "antigravity-app",
            "record_id": None,
            "created_at": (now - timedelta(days=60)).isoformat(),
            "updated_at": None,
        },
    }
    state_file.write_text(json.dumps(seed), encoding="utf-8")

    store = SessionStore(state_file, readonly_ttl_days=14, write_ttl_days=30)
    removed = store.prune_expired(now=now)
    assert removed == 2
    assert store.get("ro-old") is None
    assert store.get("rw-old") is None
    assert store.get("ro-fresh") is not None
    assert store.get("rw-bad-ts") is not None
    assert store.get("ro-overflow-ts") is not None
    assert store.get("ro-null-updated") is not None

    # record_turn also auto-prunes expired entries on write.
    raw = json.loads(state_file.read_text(encoding="utf-8"))
    raw["ro-stale"] = {
        "session_id": "ro-stale",
        "mode": "read-only",
        "worktree": str(tmp_path),
        "caller_agent": "antigravity-app",
        "record_id": None,
        "created_at": "2020-01-01T00:00:00+00:00",
        "updated_at": "2020-01-01T00:00:00+00:00",
    }
    state_file.write_text(json.dumps(raw), encoding="utf-8")
    store.record_turn(
        "ro-new",
        mode="read-only",
        worktree=tmp_path,
        caller_agent="antigravity-app",
    )
    assert store.get("ro-stale") is None
    assert store.get("ro-new") is not None


def test_timed_out_review_persists_verified_session_for_followup(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    store = SessionStore(tmp_path / "sessions.json")

    fake_script = r"""
import json, sys, time
from pathlib import Path

args = sys.argv[1:]
is_resume = len(args) >= 2 and args[1] == "resume"
sid = args[-2] if is_resume else "sess-timeout-ro-1"
print(json.dumps({"type": "thread.started", "thread_id": sid}), flush=True)
if not is_resume:
    time.sleep(10)
out = {
    "verdict": "approve",
    "summary": "Resumed after timeout",
    "findings": [],
    "open_questions": [],
}
msg = json.dumps(out)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": msg}}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
if "-o" in args:
    Path(args[args.index("-o") + 1]).write_text(msg, encoding="utf-8")
"""
    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin=_create_fake_codex(tmp_path, fake_script)),
        session_store=store,
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )

    first = asyncio.run(
        service.discuss_and_review(
            prompt="Large review that times out after thread.started",
            worktree=str(repo),
            timeout_sec=1,
        )
    )
    assert first["ok"] is False
    assert first["status"] == "timed_out"
    assert first["meta"]["timed_out"] is True
    assert first["session_id"] == "sess-timeout-ro-1"
    rec = store.get("sess-timeout-ro-1")
    assert rec is not None
    assert rec.mode == "read-only"

    followup = asyncio.run(
        service.discuss_and_review(
            prompt="Continue from where you left off",
            worktree=str(repo),
            session_id="sess-timeout-ro-1",
            review_kind="followup",
            timeout_sec=15,
        )
    )
    assert followup["ok"] is True
    assert followup["status"] == "completed"
    assert followup["session_id"] == "sess-timeout-ro-1"
    assert followup["review"]["summary"] == "Resumed after timeout"


def test_unverified_or_unpersisted_session_not_returned_as_resumable(tmp_path: Path) -> None:
    from scripts.mcp.codex_bridge.backend import TurnResult
    from scripts.mcp.codex_bridge.session_store import SessionStoreError

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    store = SessionStore(tmp_path / "sessions.json")

    # Unverified session_id on a new turn must not be persisted or returned.
    unverified_backend = AsyncMock()
    unverified_backend.run_turn.return_value = TurnResult(
        ok=False,
        session_id="sess-unverified-1",
        structured_output=None,
        raw_text="",
        exit_code=1,
        error_message="failed before verification",
        error_kind="process_error",
        session_verified=False,
    )
    svc = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=unverified_backend,
        session_store=store,
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )
    res_unverified = asyncio.run(
        svc.discuss_and_review(prompt="Unverified failure", worktree=str(repo))
    )
    assert res_unverified["ok"] is False
    assert res_unverified["session_id"] is None
    assert store.get("sess-unverified-1") is None

    # Failed session store persistence on a new turn must not return an untracked handle.
    corrupt_state = tmp_path / "corrupt_sessions.json"
    corrupt_state.write_text("{corrupt", encoding="utf-8")
    verified_backend = AsyncMock()
    verified_backend.run_turn.return_value = TurnResult(
        ok=False,
        session_id="sess-unpersisted-1",
        structured_output=None,
        raw_text="",
        exit_code=-1,
        timed_out=True,
        error_message="timed out",
        error_kind="timed_out",
        session_verified=True,
    )
    corrupt_svc = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=verified_backend,
        session_store=SessionStore(corrupt_state),
        guard=GovernanceGuard(
            root=repo, task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )
    res_store_err = asyncio.run(
        corrupt_svc.discuss_and_review(prompt="Store failure", worktree=str(repo))
    )
    assert res_store_err["ok"] is False
    assert res_store_err["status"] == "session_store_failed"
    assert res_store_err["session_id"] is None
    with pytest.raises(SessionStoreError):
        SessionStore(corrupt_state).get("sess-unpersisted-1")


def test_build_command_uses_effort_flag_without_deprecated_config(tmp_path: Path) -> None:
    from scripts.mcp.codex_bridge.backend import TurnRequest
    from scripts.mcp.codex_bridge.codex_cli import build_command

    last_msg = tmp_path / "last.txt"
    req_new = TurnRequest(
        prompt="hello",
        worktree=tmp_path,
        sandbox_mode="read-only",
        reasoning_effort="high",
    )
    cmd_new = build_command(req_new, last_msg, codex_bin="codex")
    assert "--effort" in cmd_new
    assert cmd_new[cmd_new.index("--effort") + 1] == "high"
    assert all("model_reasoning_effort" not in arg for arg in cmd_new)

    req_resume = TurnRequest(
        prompt="followup",
        worktree=tmp_path,
        sandbox_mode="workspace-write",
        session_id="sess-123",
        reasoning_effort="xhigh",
    )
    cmd_resume = build_command(req_resume, last_msg, codex_bin="codex")
    assert cmd_resume[1:3] == ["exec", "resume"]
    assert "--effort" in cmd_resume
    assert cmd_resume[cmd_resume.index("--effort") + 1] == "xhigh"
    assert all("model_reasoning_effort" not in arg for arg in cmd_resume)

    req_bad = TurnRequest(
        prompt="bad",
        worktree=tmp_path,
        sandbox_mode="read-only",
        reasoning_effort="invalid-level",
    )
    with pytest.raises(ValueError, match="Invalid reasoning_effort"):
        build_command(req_bad, last_msg, codex_bin="codex")

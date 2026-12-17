"""Offline behavior tests for scripts.mcp.codex_bridge."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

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


def test_cross_mode_session_resume_is_blocked(tmp_path: Path) -> None:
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

    service = CodexBridgeService(
        caller_agent="antigravity-app",
        backend=ExecJsonBackend(codex_bin="nonexistent-should-not-run"),
        session_store=store,
        guard=GovernanceGuard(
            root=tmp_path / "repo", task_checker=lambda *_: None, agent_checker=_allow_all_checker
        ),
        default_worktree=repo,
    )

    res = asyncio.run(
        service.implement(
            record_id="TASK-20261214-999",
            worktree=str(repo),
            allowed_paths=["src/app.py"],
            plan="Try reusing read-only session for write.",
            acceptance_criteria=["Should be blocked"],
            session_id="sess-ro-1",
        )
    )
    assert res["ok"] is False
    assert res["status"] == "session_denied"
    assert "Cross-mode resume denied" in res["error"]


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
        backend.run_turn.return_value = TurnResult(True, "unused", payload, "")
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
        assert service.session_store.get("unused") is None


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
assert 'model_reasoning_effort="high"' in " ".join(args), args
prompt = sys.stdin.read()
assert prompt.startswith("[codex-bridge | read-only | debate]"), prompt[:80]
print(json.dumps({"type": "thread.started", "thread_id": "sess-effort-1"}), flush=True)
out = {"verdict": "approve", "summary": "effort ok", "findings": [], "open_questions": []}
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
    assert len(lines) == 2
    assert lines[0]["tool"] == "codex_discuss_and_review"
    assert lines[0]["reasoning_effort"] == "high"
    assert lines[0]["ok"] is True
    assert lines[0]["session_id"] == "sess-effort-1"
    assert lines[1]["ok"] is False
    assert lines[1]["reasoning_effort"] == "extreme"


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

"""Unit tests for the governance policy kernel and platform adapter seam."""
from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from scripts.workspace.governance import adapters, claude_runtime


def test_registered_platform_adapters_decoupled_and_exclude_hermes() -> None:
    registered = adapters.registered_platform_adapters()
    assert registered == ("antigravity", "claude")
    assert "hermes" not in registered
    with pytest.raises(ValueError, match="Unknown governance platform adapter"):
        adapters.get_platform_adapter("hermes")


def test_policy_decision_is_immutable() -> None:
    decision = adapters.PolicyDecision(
        allowed=True,
        status="ALLOW",
        reason="ok",
        agent="codex",
        operation="write",
        raw_path="scripts/publishing/publish_pipeline.py",
    )
    assert decision.require_allowed() is decision
    with pytest.raises(FrozenInstanceError):
        decision.allowed = False  # type: ignore[misc]


def test_claude_adapter_shell_gate_matches_runtime_behavior() -> None:
    adapter = adapters.get_platform_adapter("claude")
    active_record = (Path("r.json"), {"status": "in_progress"})
    closed_record = (Path("r.json"), {"status": "successful"})

    # git -C blocked
    blocked_git = adapter.authorize_shell(
        record_id="TASK-1",
        command="git -C ../other status",
        read_record_fn=lambda _rid: active_record,
        require_task_actor_fn=lambda *_a: {"task_id": "TASK-1"},
    )
    assert not blocked_git.allowed
    assert "git -C" in blocked_git.reason
    with pytest.raises(ValueError, match="git -C"):
        blocked_git.require_allowed()

    # non-in_progress blocked
    blocked_closed = adapter.authorize_shell(
        record_id="TASK-1",
        command="git status",
        read_record_fn=lambda _rid: closed_record,
        require_task_actor_fn=lambda *_a: {"task_id": "TASK-1"},
    )
    assert not blocked_closed.allowed
    assert "in_progress" in blocked_closed.reason

    # active TASK allowed
    allowed = adapter.authorize_shell(
        record_id="TASK-1",
        command="git status",
        read_record_fn=lambda _rid: active_record,
        require_task_actor_fn=lambda *_a: {"task_id": "TASK-1"},
    )
    assert allowed.allowed
    assert allowed.status == "ALLOW"


def test_claude_runtime_check_shell_delegates_through_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        claude_runtime.task_records,
        "read_record",
        lambda _rid: (Path("r.json"), {"status": "in_progress"}),
    )
    monkeypatch.setattr(claude_runtime, "require_task_actor", lambda *_a: {"task_id": "TASK-1"})
    claude_runtime.check_shell("TASK-1", "git status")
    with pytest.raises(ValueError, match="git -C"):
        claude_runtime.check_shell("TASK-1", "git -C D:/other status")


def test_antigravity_adapter_requires_active_task() -> None:
    adapter = adapters.get_platform_adapter("antigravity")
    decision = adapter.authorize_write(
        agent="antigravity-app",
        client_root="D:/client",
        task_id=None,
        target_path="scripts/publishing/publish_pipeline.py",
    )
    assert not decision.allowed
    assert "active TASK" in decision.reason


def test_access_kernel_has_no_platform_runtime_imports() -> None:
    access_source = (
        Path(__file__).resolve().parents[2] / "workspace" / "governance" / "access.py"
    ).read_text(encoding="utf-8")
    assert "antigravity_writer" not in access_source
    assert "claude_runtime" not in access_source
    assert "hermes_" not in access_source

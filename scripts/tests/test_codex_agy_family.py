"""Focused tests for unified `codex-agy-family` MCP server, `codex_queue`, and `agy_cli`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.mcp.codex_agy_family import agy_cli, codex_queue, server as family_server


class StubCodexService:
    async def discuss_and_review(self, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "delegated": "discuss_and_review", "kwargs": kwargs}

    async def implement(self, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "delegated": "implement", "kwargs": kwargs}


def test_role_scoped_tool_registration() -> None:
    svc = StubCodexService()

    mcp_all = family_server.create_mcp_server(service=svc, role="all")  # type: ignore[arg-type]
    all_names = {t.name for t in mcp_all._tool_manager.list_tools()}
    assert all_names == {
        "codex_cli_discuss_and_review",
        "codex_cli_implement",
        "codex_gui_queue_message",
        "agy_cli_send",
        "agy_gui_list_conversations",
        "agy_gui_send_message",
        "agy_gui_get_receipt",
    }

    mcp_agy = family_server.create_mcp_server(service=svc, role="antigravity")  # type: ignore[arg-type]
    agy_names = {t.name for t in mcp_agy._tool_manager.list_tools()}
    assert agy_names == {
        "codex_cli_discuss_and_review",
        "codex_cli_implement",
        "codex_gui_queue_message",
    }

    mcp_codex = family_server.create_mcp_server(service=None, role="codex")
    codex_names = {t.name for t in mcp_codex._tool_manager.list_tools()}
    assert codex_names == {
        "agy_cli_send",
        "agy_gui_list_conversations",
        "agy_gui_send_message",
        "agy_gui_get_receipt",
    }


def test_codex_queue_validation_and_mocked_dispatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert codex_queue.queue_message("--bad", "hi")["status"] == "validation_error"
    assert codex_queue.queue_message("thread-1", "   ")["status"] == "validation_error"
    assert codex_queue.queue_message("thread-1", "bad\x00msg")["status"] == "validation_error"

    fake_codex = tmp_path / "codex.exe"
    fake_codex.write_text("stub", encoding="utf-8")
    captured: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured.append(cmd)
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout="Queued message 01a2a20e-ed62-7f61-8027-531d67a4460d for thread 01a2a20e-9dbe-7eb3-ac53-c89b21fd9734.\n",
            stderr="",
        )

    monkeypatch.setattr(codex_queue.subprocess, "run", fake_run)
    res = codex_queue.queue_message(
        "01a2a20e-9dbe-7eb3-ac53-c89b21fd9734",
        "hello codex gui",
        resume=True,
        codex_bin=str(fake_codex),
    )
    assert res["status"] == "queued"
    assert res["queued_message_id"] == "01a2a20e-ed62-7f61-8027-531d67a4460d"
    assert res["thread"] == "01a2a20e-9dbe-7eb3-ac53-c89b21fd9734"
    assert captured[0][1] == "queue"
    assert "--message=[from-agy] hello codex gui" in captured[0]
    assert "--resume" in captured[0]


def test_agy_cli_validation_and_mocked_dispatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert agy_cli.send_prompt("   ")["status"] == "validation_error"
    assert agy_cli.send_prompt("hi", conversation_id="--flag")["status"] == "validation_error"
    assert agy_cli.send_prompt("hi", effort="invalid")["status"] == "validation_error"

    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_text("stub", encoding="utf-8")
    captured: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured.append(cmd)
        payload = {
            "conversation_id": "a33d8696-6e32-4fad-ac63-b8e80590592c",
            "status": "SUCCESS",
            "response": "AGY_CLI_OK\n",
            "duration_seconds": 3.2,
            "num_turns": 1,
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload) + "\n", stderr="")

    monkeypatch.setattr(agy_cli.subprocess, "run", fake_run)
    res = agy_cli.send_prompt(
        "ping agy cli",
        conversation_id="a33d8696-6e32-4fad-ac63-b8e80590592c",
        effort="medium",
        timeout_sec=45,
        agy_bin=str(fake_agy),
    )
    assert res["status"] == "ok"
    assert res["conversation_id"] == "a33d8696-6e32-4fad-ac63-b8e80590592c"
    assert res["response"] == "AGY_CLI_OK\n"
    assert "-p=[from-codex] ping agy cli" in captured[0]
    assert "--conversation=a33d8696-6e32-4fad-ac63-b8e80590592c" in captured[0]
    assert "--effort=medium" in captured[0]
    assert "--print-timeout=45s" in captured[0]


def test_windows_rejects_batch_wrappers_and_env_allowlist(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    if agy_cli.sys.platform == "win32":
        batch = tmp_path / "wrapper.cmd"
        batch.write_text("@echo off\n", encoding="utf-8")
        assert agy_cli.send_prompt("hello", agy_bin=str(batch))["status"] == "validation_error"
        assert codex_queue.queue_message("thread-1", "hello", codex_bin=str(batch))["status"] == "validation_error"

    monkeypatch.setenv("SECRET_UNRELATED_TOKEN", "top-secret")
    env = agy_cli.build_agy_env()
    assert "SECRET_UNRELATED_TOKEN" not in env
    assert env["PYTHONUTF8"] == "1"


def test_agy_cli_parses_multiline_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_text("stub", encoding="utf-8")
    multiline_json = json.dumps(
        {"conversation_id": "conv-12345678", "status": "SUCCESS", "response": "line1\nline2"},
        indent=2,
    )

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout=multiline_json, stderr="")

    monkeypatch.setattr(agy_cli.subprocess, "run", fake_run)
    res = agy_cli.send_prompt("hello", agy_bin=str(fake_agy))
    assert res["status"] == "ok"
    assert res["response"] == "line1\nline2"

    # Trailing status-only diagnostic line must not shadow a valid response record.
    trailing_diag = (
        json.dumps({"conversation_id": "conv-12345678", "status": "SUCCESS", "response": "real answer"})
        + "\n"
        + json.dumps({"status": "cleanup_done"})
    )

    def fake_run_diag(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout=trailing_diag, stderr="")

    monkeypatch.setattr(agy_cli.subprocess, "run", fake_run_diag)
    res2 = agy_cli.send_prompt("hello", agy_bin=str(fake_agy))
    assert res2["status"] == "ok"
    assert res2["response"] == "real answer"


def test_startup_rejects_batch_codex_bin_on_windows(tmp_path: Path) -> None:
    if agy_cli.sys.platform == "win32":
        batch = tmp_path / "codex.cmd"
        batch.write_text("@echo off\n", encoding="utf-8")
        with pytest.raises(SystemExit):
            family_server.main(["--role", "antigravity", "--caller-agent", "antigravity-cli", "--codex-bin", str(batch)])


def test_caller_agent_resolution_and_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(family_server, "detect_caller", lambda: "antigravity-app")
    assert family_server.resolve_caller_agent("auto") == "antigravity-app"
    assert family_server.resolve_caller_agent("antigravity-cli") == "antigravity-cli"

    with pytest.raises(SystemExit):
        family_server.parse_args(["--caller-agent", "arbitrary-unregistered"])

    def fail_detect() -> str:
        raise RuntimeError("unrecognized launcher")

    monkeypatch.setattr(family_server, "detect_caller", fail_detect)
    with pytest.raises(SystemExit):
        family_server.main(["--role", "antigravity", "--caller-agent", "auto"])


def test_async_handlers_do_not_block_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import time

    def slow_queue(**_kwargs: Any) -> dict[str, Any]:
        time.sleep(0.25)
        return {"status": "queued"}

    monkeypatch.setattr(codex_queue, "queue_message", slow_queue)
    svc = StubCodexService()
    mcp = family_server.create_mcp_server(service=svc, role="all")  # type: ignore[arg-type]

    async def _run() -> tuple[Any, float]:
        t0 = time.monotonic()
        slow_task = asyncio.create_task(
            mcp._tool_manager.call_tool("codex_gui_queue_message", {"thread": "t12345678", "message": "hi"})
        )
        await asyncio.sleep(0.02)
        fast_res = await mcp._tool_manager.call_tool("codex_cli_discuss_and_review", {"prompt": "quick"})
        fast_elapsed = time.monotonic() - t0
        await slow_task
        return fast_res, fast_elapsed

    _, elapsed = asyncio.run(_run())
    assert elapsed < 0.20


def test_agy_discovery_respects_user_install_and_explicit_override(tmp_path, monkeypatch):
    local = tmp_path / "agy" / "bin" / "agy.exe"
    local.parent.mkdir(parents=True)
    local.touch()
    monkeypatch.delenv("AGY_BIN", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(agy_cli.shutil, "which", lambda _: None)
    assert Path(agy_cli.resolve_agy_binary()) == local
    monkeypatch.setenv("AGY_BIN", str(tmp_path / "missing.exe"))
    with pytest.raises(FileNotFoundError):
        agy_cli.resolve_agy_binary()

"""Prefer the tracked product source. Frame uses the installed distribution."""
import importlib.util
import sys
from pathlib import Path

_source = Path(__file__).resolve().parents[3] / "packages/codex-agy-family/src/codex_agy_family/__init__.py"
if _source.is_file():
    _spec = importlib.util.spec_from_file_location("codex_agy_family", _source)
    core = importlib.util.module_from_spec(_spec)
    sys.modules[_spec.name] = core
    _spec.loader.exec_module(core)
else:
    import codex_agy_family as core
from codex_agy_family import agy_cli, codex_queue, client, daemon

from codex_agy_family.agy_cli import resolve_agy_binary, send_prompt
from codex_agy_family.codex_queue import (
    ensure_daemon_running,
    get_latest_reply,
    list_threads,
    queue_message,
)

__all__ = [
    "ensure_daemon_running",
    "get_latest_reply",
    "list_threads",
    "queue_message",
    "resolve_agy_binary",
    "send_prompt",
]

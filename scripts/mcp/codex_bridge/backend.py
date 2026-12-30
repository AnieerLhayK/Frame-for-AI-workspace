"""Backend abstraction for invoking Codex CLI (exec --json v1, app-server v2)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

SandboxMode = Literal["read-only", "workspace-write"]
ProgressCallback = Callable[[str, int, int | None], Awaitable[None]]


@dataclass(frozen=True)
class TurnRequest:
    """Normalized request for a single Codex turn."""

    prompt: str
    worktree: Path
    sandbox_mode: SandboxMode
    output_schema_path: Path | None = None
    session_id: str | None = None
    model: str | None = None
    timeout_sec: int = 300
    extra_config: dict[str, str] = field(default_factory=dict)
    reasoning_effort: str | None = None


@dataclass
class TurnResult:
    """Normalized result returned by any CodexBackend implementation."""

    ok: bool
    session_id: str | None
    structured_output: dict[str, Any] | None
    raw_text: str
    schema_fallback: bool = False
    exit_code: int = 0
    timed_out: bool = False
    error_message: str | None = None
    error_kind: str = "none"
    retryable: bool = False
    event_errors: tuple[str, ...] = ()
    event_codes: tuple[str, ...] = ()
    session_verified: bool = False
    stderr_excerpt: str = ""
    event_count: int = 0
    duration_ms: int = 0


class CodexBackend(ABC):
    """Pluggable Codex execution backend (ExecJsonBackend v1, AppServerBackend v2)."""

    @abstractmethod
    async def run_turn(
        self,
        request: TurnRequest,
        progress_cb: ProgressCallback | None = None,
    ) -> TurnResult:
        """Execute a single Codex turn and return a structured TurnResult."""

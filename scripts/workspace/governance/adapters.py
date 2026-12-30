"""Explicit seam separating pure governance policy evaluation from platform runtime adapters.

Pure policy evaluation lives in `GovernancePolicyKernel` (backed by `access.py`,
`surfaces.py`, `actors.py`, and `configuration.py`). Platform-specific runtimes
(`antigravity_writer.py`, `claude_runtime.py`) plug in through `PlatformGovernanceAdapter`
implementations without embedding policy evaluation directly in transport/runtime code.

Hermes governance/deployment files are intentionally untouched by this seam (deferred to
their dedicated holistic overhaul).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import shlex
from typing import Any, Callable, Literal, Protocol, Sequence

from scripts.workspace import task_records
from scripts.workspace.governance import access, actors, configuration, surfaces


@dataclass(frozen=True)
class PolicyDecision:
    """Immutable outcome produced by the pure governance policy kernel."""

    allowed: bool
    status: Literal["ALLOW", "DENY"]
    reason: str
    agent: str
    operation: str
    raw_path: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def require_allowed(self) -> PolicyDecision:
        if not self.allowed:
            raise ValueError(self.reason)
        return self


class GovernancePolicyKernel:
    """Pure policy evaluation kernel decoupled from platform transports and shells."""

    def evaluate_access(
        self,
        policy: dict[str, Any],
        manifest: dict[str, Any],
        *,
        agent_name: str,
        operation: str,
        raw_path: str,
        acting_skill: str | None = None,
        lease: dict[str, Any] | None = None,
        registry: dict[str, Any] | None = None,
        integration: bool = False,
        branch: str | None = None,
        access_mod: Any = access,
    ) -> PolicyDecision:
        payload = access_mod.check_access(
            policy,
            manifest,
            agent_name=agent_name,
            operation=operation,
            raw_path=raw_path,
            acting_skill=acting_skill,
            lease=lease,
            registry=registry,
            integration=integration,
            branch=branch,
        )
        allowed = payload.get("status") == "ALLOW"
        return PolicyDecision(
            allowed=allowed,
            status="ALLOW" if allowed else "DENY",
            reason=str(payload.get("reason", "")),
            agent=str(payload.get("agent", agent_name)),
            operation=operation,
            raw_path=raw_path,
            details=dict(payload),
        )

    def evaluate_bound_workspace_write(
        self,
        *,
        agent: str,
        client_root: Path | str,
        task_id: str | None,
        target_path: Path | str,
        lease_path: Path | None = None,
        access_mod: Any = access,
        actors_mod: Any = actors,
        configuration_mod: Any = configuration,
        surfaces_mod: Any = surfaces,
        resolve_task_fn: Callable[[str, Any], dict[str, Any]] | None = None,
        scope_matches_fn: Callable[[str, str], bool] | None = None,
    ) -> PolicyDecision:
        """Evaluate whether a bound external actor may write to one workspace target."""
        if not task_id:
            return PolicyDecision(
                allowed=False,
                status="DENY",
                reason="An active TASK is required",
                agent=agent,
                operation="write",
                raw_path=str(target_path),
            )
        if resolve_task_fn is None:
            from scripts.workspace.plan_change_surface import resolve_task as resolve_task_fn
        if scope_matches_fn is None:
            from scripts.workspace.verify_change_scope import scope_matches as scope_matches_fn

        registration = actors_mod.active_external_registration(
            task_id, agent=agent, client_root=str(client_root)
        )
        policy = configuration_mod.load_yaml(configuration_mod.POLICY_PATH)
        manifest = configuration_mod.load_manifest()
        surface = surfaces_mod.classify_path(policy, manifest, str(target_path))
        relative = surface["workspace_relative"]
        if not relative or surface.get("requires_external_write"):
            return PolicyDecision(
                allowed=False,
                status="DENY",
                reason="The writer is limited to workspace_write targets",
                agent=agent,
                operation="write",
                raw_path=str(target_path),
                details={"surface": surface},
            )
        task = resolve_task_fn(registration["task_type"], registration["origin"].get("bindings", []))
        if not any(scope_matches_fn(relative, pattern) for pattern in task["context"]["write_scope"]):
            return PolicyDecision(
                allowed=False,
                status="DENY",
                reason="Target is outside the active TASK write scope",
                agent=agent,
                operation="write",
                raw_path=str(target_path),
                details={"relative": relative},
            )
        lease = configuration_mod.load_yaml(lease_path) if lease_path else None
        if lease is not None and lease.get("task_id") != task_id:
            return PolicyDecision(
                allowed=False,
                status="DENY",
                reason="The lease is for a different TASK",
                agent=agent,
                operation="write",
                raw_path=str(target_path),
            )
        decision = self.evaluate_access(
            policy,
            manifest,
            agent_name=agent,
            operation="write",
            raw_path=str(target_path),
            lease=lease,
            access_mod=access_mod,
        )
        if not decision.allowed:
            return PolicyDecision(
                allowed=False,
                status="DENY",
                reason="Workspace capability or path check denied the write",
                agent=agent,
                operation="write",
                raw_path=str(target_path),
                details=decision.details,
            )
        return decision

    def evaluate_session_shell_gate(
        self,
        *,
        agent: str,
        record_id: str,
        command: str,
        forbidden_prefixes: Sequence[tuple[str, ...]] = (("git", "-C"),),
        read_record_fn: Callable[[str], tuple[Any, dict[str, Any]]] = task_records.read_record,
        require_task_actor_fn: Callable[[str, str, str], dict[str, Any]] = actors.require_task_actor,
    ) -> PolicyDecision:
        """Evaluate whether a basic_developer shell command is permitted under an active TASK."""
        _, record = read_record_fn(record_id)
        words = [part.strip("\"'") for part in shlex.split(command, posix=False)]
        for prefix in forbidden_prefixes:
            if tuple(words[: len(prefix)]) == prefix:
                return PolicyDecision(
                    allowed=False,
                    status="DENY",
                    reason="Claude (basic_developer) cannot run git -C cross-worktree delivery commands",
                    agent=agent,
                    operation="shell",
                    details={"command_prefix": list(prefix)},
                )
        if record.get("status") != "in_progress":
            return PolicyDecision(
                allowed=False,
                status="DENY",
                reason=(
                    "Claude (basic_developer) requires an active in_progress TASK; "
                    "delivery and audit-close belong to structural maintainers"
                ),
                agent=agent,
                operation="shell",
                details={"status": record.get("status")},
            )
        registration = require_task_actor_fn(record_id, agent, "workspace_write")
        return PolicyDecision(
            allowed=True,
            status="ALLOW",
            reason="Active TASK and actor attribution verified",
            agent=agent,
            operation="shell",
            details={"registration": registration},
        )


class PlatformGovernanceAdapter(Protocol):
    """Runtime adapter seam binding a specific platform to GovernancePolicyKernel."""

    platform_id: str
    kernel: GovernancePolicyKernel

    def authorize_write(self, **kwargs: Any) -> PolicyDecision: ...

    def authorize_shell(self, **kwargs: Any) -> PolicyDecision: ...


class AntigravityGovernanceAdapter:
    """Platform adapter for Antigravity loopback writer launches."""

    platform_id = "antigravity"

    def __init__(self, kernel: GovernancePolicyKernel | None = None) -> None:
        self.kernel = kernel or GovernancePolicyKernel()

    def authorize_write(self, **kwargs: Any) -> PolicyDecision:
        return self.kernel.evaluate_bound_workspace_write(**kwargs)

    def authorize_shell(self, **kwargs: Any) -> PolicyDecision:
        return PolicyDecision(
            allowed=False,
            status="DENY",
            reason="Antigravity loopback adapter does not authorize shell commands",
            agent=str(kwargs.get("agent", "antigravity")),
            operation="shell",
        )


class ClaudeGovernanceAdapter:
    """Platform adapter for Claude Code basic_developer session shell gates."""

    platform_id = "claude"

    def __init__(self, kernel: GovernancePolicyKernel | None = None) -> None:
        self.kernel = kernel or GovernancePolicyKernel()

    def authorize_write(self, **kwargs: Any) -> PolicyDecision:
        return self.kernel.evaluate_access(operation="write", **kwargs)

    def authorize_shell(self, **kwargs: Any) -> PolicyDecision:
        kwargs.setdefault("agent", "claude")
        return self.kernel.evaluate_session_shell_gate(**kwargs)


_PLATFORM_ADAPTERS: dict[str, type[AntigravityGovernanceAdapter] | type[ClaudeGovernanceAdapter]] = {
    "antigravity": AntigravityGovernanceAdapter,
    "claude": ClaudeGovernanceAdapter,
}


def registered_platform_adapters() -> tuple[str, ...]:
    """Return platform adapter ids wired to GovernancePolicyKernel."""
    return tuple(sorted(_PLATFORM_ADAPTERS))


def get_platform_adapter(
    platform_id: str, *, kernel: GovernancePolicyKernel | None = None
) -> AntigravityGovernanceAdapter | ClaudeGovernanceAdapter:
    """Instantiate one registered platform governance adapter."""
    adapter_cls = _PLATFORM_ADAPTERS.get(platform_id)
    if adapter_cls is None:
        raise ValueError(f"Unknown governance platform adapter: {platform_id!r}")
    return adapter_cls(kernel=kernel)

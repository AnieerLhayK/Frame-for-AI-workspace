"""Bind active task records to their registered actors."""
from __future__ import annotations

from typing import Any

from scripts.workspace import task_record_store
from scripts.workspace.governance.configuration import (
    POLICY_PATH,
    load_manifest,
    load_registry,
    load_yaml,
)
from scripts.workspace.governance.registration import (
    effective_registration,
    find_registration,
)


def external_agent_id(agent: str) -> str:
    """Resolve a registered external actor through the sole authority module."""
    resolved = effective_registration(load_yaml(POLICY_PATH), load_registry(), load_manifest(), agent)
    if not resolved['registered'] or resolved['registration_status'] != 'active' or resolved['degraded']:
        raise ValueError('external task callers must be active registered agents')
    return str(resolved['agent'])


def active_external_registration(task_id: str, *, agent: str, client_root: str) -> dict[str, Any]:
    return task_record_store.active_external_registration(
        task_id, agent=external_agent_id(agent), client_root=client_root
    )


def require_task_actor(record_id: str, agent_name: str, operation: str) -> dict[str, Any]:
    """Check attribution as well as liveness; a TASK is not a bearer grant."""
    registration = task_record_store.active_registration(record_id, operation)
    _, record = task_record_store.read_record(record_id)
    actor = find_registration(load_registry(), agent_name)
    owner = record.get("owner", {})
    if not actor[0] or owner.get("agent") != actor[0]:
        raise ValueError("task owner does not match the acting agent")
    return registration

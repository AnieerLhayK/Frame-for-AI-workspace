"""Authorize task writes, integration and managed publication."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from scripts.workspace import task_record_store
from scripts.workspace.governance.access import check_access
from scripts.workspace.governance.actors import require_task_actor
from scripts.workspace.governance.lease_validation import validate_lease
from scripts.workspace.governance.paths import (
    absolute_paths_equal,
    is_absolute_path,
    normalize_relative,
)
from scripts.workspace.governance.surfaces import (
    classify_path,
    managed_platform_publisher,
    private_record_mapping,
)
from scripts.workspace.runtime import WORKSPACE_ROOT


def check_task_write(policy: dict, manifest: dict, *, agent_name: str,
                     record_id: str, raw_path: str, **kwargs: Any) -> dict:
    """The runtime write seam: actor, task scope, then shared path authority."""
    from scripts.workspace.plan_change_surface import resolve_task
    from scripts.workspace.tasks.risk import scope_matches

    target = classify_path(policy, manifest, raw_path)
    operation = "external_write" if target["surface"] == "external_environment" or target.get("requires_external_write") else "workspace_write"
    registration = require_task_actor(record_id, agent_name, operation)
    _, record = task_record_store.read_record(record_id)
    lease = kwargs.get('lease')
    if lease and ('task_id' in lease or 'session_id' in lease):
        if (lease.get('task_id') != record_id or
                lease.get('session_id') != (record.get('owner') or {}).get('session_id')):
            raise ValueError('lease task or session does not match the active task')
    task = resolve_task(registration["task_type"], record["owner"].get("bindings", []))
    path = target["workspace_relative"] or target["path"]
    scopes = [*task["context"]["write_scope"], registration["path"]]
    if private_record_mapping(manifest, registration["path"]):
        from scripts.workspace.task_records import private_review_receipt_path
        scopes.append(private_review_receipt_path(record_id).relative_to(WORKSPACE_ROOT).as_posix())
    if (target["surface"] == "external_environment"
            and registration["task_type"] == "cleanup_migration"
            and kwargs.get("acting_skill") == "disk-scan-reporter"):
        lease = kwargs.get("lease") or {}
        bindings = record.get("owner", {}).get("bindings", [])
        digest = next((item.partition("=")[2] for item in bindings
                       if item.startswith("cleanup-plan=")), None)
        if (digest and lease.get("cleanup_plan") == digest
                and lease.get("task_id") == record_id
                and lease.get("session_id") == record.get("owner", {}).get("session_id")
                and lease.get("capabilities") == ["environment_write"]
                and validate_lease(policy, lease)["active"]
                and (datetime.fromisoformat(lease["expires_at"]) -
                     datetime.fromisoformat(lease["starts_at"])).total_seconds() <= 3600
                and any(item.get("id") == "disk-scan-reporter" and
                        "environment_cleanup_apply" in item.get("authority", {}).get("allowed", [])
                        for item in manifest.get("skills", []))):
            for binding in bindings:
                key, _, value = binding.partition("=")
                if (key.startswith("cleanup-target-") and key[15:].isdigit()
                        and is_absolute_path(value) and not any(c in value for c in "*?[]")):
                    if normalize_relative(value).casefold() == normalize_relative(path).casefold():
                        scopes.append(path)
    private_mapping = private_record_mapping(manifest, path)
    if not any(scope_matches(path, scope) or (private_mapping and scope_matches(private_mapping[0], scope)) for scope in scopes):
        raise ValueError("target is outside the task write scope")
    result = check_access(policy, manifest, agent_name=agent_name, operation="write", raw_path=raw_path, **kwargs)
    result["task_registration"] = registration
    return result


def check_managed_platform_publish(
    policy: dict[str, Any],
    manifest: dict[str, Any],
    *,
    publisher_id: str,
    publisher_script: str,
    agent_name: str,
    record_id: str,
    staging_path: str,
    remote_url: str,
    registry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Authorize an exact managed public-repository publication target."""
    publisher = managed_platform_publisher(policy, publisher_id)
    if publisher is None:
        return {
            "status": "DENY",
            "publisher": publisher_id,
            "reason": "publisher is not registered in agent_governance.yaml",
        }

    expected_staging = str(publisher.get("staging_path", ""))
    expected_script = normalize_relative(str(publisher.get("publisher_script", "")))
    allowed_remotes = {
        str(value) for value in publisher.get("remote_urls", []) if str(value)
    }
    if not expected_script or normalize_relative(publisher_script) != expected_script:
        return {
            "status": "DENY",
            "publisher": publisher_id,
            "reason": "publisher script does not match the registered publisher",
        }
    if not expected_staging or not absolute_paths_equal(staging_path, expected_staging):
        return {
            "status": "DENY",
            "publisher": publisher_id,
            "reason": "push staging path must exactly match the registered publisher",
        }
    if remote_url not in allowed_remotes:
        return {
            "status": "DENY",
            "publisher": publisher_id,
            "reason": "push remote URL is not registered for this publisher",
        }

    try:
        registration = task_record_store.active_registration(record_id, "external_write")
    except ValueError as error:
        return {
            "status": "DENY",
            "publisher": publisher_id,
            "reason": f"task registration denied: {error}",
        }

    authorization = check_access(
        policy,
        manifest,
        registry=registry,
        agent_name=agent_name,
        operation="write",
        raw_path=staging_path,
    )
    authorization["publisher"] = publisher_id
    authorization["task_registration"] = registration
    if authorization["status"] != "ALLOW":
        # Delivery is narrower than platform_write: exact registered publisher,
        # owned TASK, integrated clean revision and the same review/approval.
        from scripts.workspace.merge_safety import publication_access
        try:
            require_task_actor(record_id, agent_name, "external_write")
            delivery = publication_access(policy, manifest, agent_name, record_id)
        except (ValueError, RuntimeError, OSError) as error:
            delivery = {"status": "DENY", "reason": str(error)}
        if delivery["status"] == "ALLOW":
            return {**authorization, **delivery, "publisher": publisher_id}
        authorization["reason"] = (
            "managed publisher authorization denied: " + delivery["reason"]
        )
    return authorization

"""Issue and revoke scoped workspace capabilities."""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from uuid import uuid4

from scripts.workspace import task_record_store
from scripts.workspace.governance.actors import active_external_registration, require_task_actor
from scripts.workspace.governance.configuration import (
    POLICY_PATH,
    load_manifest,
    load_registry,
    load_yaml,
)
from scripts.workspace.governance.lease_validation import validate_lease
from scripts.workspace.governance.paths import (
    absolute_path_relative_to,
    absolute_paths_equal,
    is_absolute_path,
    normalize_relative,
)
from scripts.workspace.governance.registration import (
    effective_registration,
    parse_datetime,
)
from scripts.workspace.governance.surfaces import classify_path
from scripts.workspace.runtime import WORKSPACE_ROOT


def issue_lease(*, task_id: str, session_id: str, agent: str, capabilities: list[str],
                paths: list[str], hours: float, approval: str, purpose: str,
                isolation: dict[str, Any], policy: dict[str, Any] | None = None,
                lease_id: str | None = None, now: datetime | None = None,
                extra: dict[str, Any] | None = None,
                include_children: bool = False,
                external_client_root: str | None = None,
                issuer_task_id: str | None = None,
                issuer_session_id: str | None = None) -> tuple[Path, dict[str, Any]]:
    """Issue an attributed lease; approval text is an operator attestation."""
    from scripts.workspace.plan_change_surface import resolve_task
    from scripts.workspace.tasks.risk import scope_matches

    policy = policy or load_yaml(POLICY_PATH)
    if not all(value.strip() for value in (task_id, session_id, agent, approval, purpose)):
        raise ValueError("task, session, agent, approval and purpose are required")
    issuer_task_id = issuer_task_id or (task_id if agent == 'codex' else '')
    issuer_session_id = issuer_session_id or (session_id if agent == 'codex' else '')
    if not issuer_task_id or not issuer_session_id:
        raise ValueError('a Codex issuer task and session are required')
    if agent == 'codex' and issuer_task_id == task_id and issuer_session_id != session_id:
        raise ValueError('issuer session must match the task session')
    if issuer_task_id != task_id or agent != 'codex':
        require_task_actor(issuer_task_id, 'codex', 'workspace_write')
        _, issuer_record = task_record_store.read_record(issuer_task_id)
        if (issuer_record.get('owner') or {}).get('session_id') != issuer_session_id:
            raise ValueError('issuer session does not match Codex task owner')
    if not paths or any(not is_absolute_path(p) or any(c in p for c in '*?[]')
                        or '..' in PureWindowsPath(p).parts or '..' in PurePosixPath(p).parts
                        for p in paths):
        raise ValueError("paths must be exact absolute paths without traversal or wildcards")
    if len(capabilities) != 1:
        raise ValueError('issue one capability per lease')
    _, record = task_record_store.read_record(task_id)
    origin = record.get('origin') or {}
    external = origin.get('kind') == 'external_workspace'
    owner = record.get('owner') or {}
    if external:
        if not external_client_root:
            raise ValueError('external task requires external client root')
        active_external_registration(task_id, agent=agent, client_root=external_client_root)
    elif owner.get('session_id') != session_id:
        raise ValueError('session does not match task owner')
    actor = effective_registration(policy, load_registry(), load_manifest(), agent)
    if not actor['registered'] or actor['registration_status'] != 'active' or actor['degraded']:
        raise ValueError('lease recipient must be an active registered agent')
    bindings = origin.get('bindings', []) if external else owner.get('bindings', [])
    manifest = load_manifest()
    task = resolve_task(record['task_type'], bindings)
    scopes = task['context']['write_scope']
    if capabilities == ['structural_write']:
        branch_policy = policy.get('git_branch_governance', {})
        if isolation.get('branch') in {branch_policy.get('development_branch', 'dev'),
                                        branch_policy.get('integration_branch', 'main')}:
            raise ValueError('structural isolation cannot use the development or integration branch')
    lease_scopes = []
    for path in paths:
        classify_target = path
        if capabilities == ['structural_write']:
            relative = absolute_path_relative_to(path, str(isolation.get('worktree_path', '')))
            if relative is None or not relative:
                raise ValueError('structural lease targets must be inside the isolated worktree')
            classify_target = str(WORKSPACE_ROOT / Path(relative))
        target = classify_path(policy, manifest, classify_target)
        operation = 'external_write' if target['surface'] == 'external_environment' or target.get('requires_external_write') else 'workspace_write'
        if external:
            task_record_store.active_registration(task_id, operation, allow_external_origin=True)
        else:
            require_task_actor(task_id, agent, operation)
        candidate = target['workspace_relative'] or target['path']
        if target['required_capability'] not in capabilities:
            raise ValueError('capability does not cover target surface')
        cleanup = (record['task_type'] == 'cleanup_migration' and
                   capabilities == ['environment_write'] and hours <= 1 and extra and
                   extra.get('cleanup_plan') and
                   f"cleanup-plan={extra['cleanup_plan']}" in bindings and
                   any(key.startswith('cleanup-target-') and absolute_paths_equal(value, path)
                       for key, _, value in (binding.partition('=') for binding in bindings)))
        if not cleanup and not any(scope_matches(candidate, scope) for scope in scopes):
            raise ValueError(f'target is outside task scope: {path}')
        lease_scopes.append(candidate)
    issued = now or datetime.now(timezone.utc)
    if issued.tzinfo is None or not 0 < hours <= float(policy['lease_policy']['maximum_duration_hours']):
        raise ValueError('invalid issue time or duration')
    name = lease_id or f"lease-{uuid4().hex}"
    if not name or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in name):
        raise ValueError('invalid lease id')
    if include_children and record.get('task_type') == 'disk_scan_report_retention':
        report_roots = [value for key, _, value in (binding.partition('=') for binding in bindings)
                        if key == 'report-retention-root']
        lease_paths = [value for key, _, value in (binding.partition('=') for binding in bindings)
                       if key == 'report-retention-lease']
        expected_path = Path(policy['lease_policy']['external_store']) / f'{name}.json'
        if (len(paths) != 1 or len(report_roots) != 1 or len(lease_paths) != 1 or
                not absolute_paths_equal(paths[0], report_roots[0]) or
                not absolute_paths_equal(str(expected_path), lease_paths[0]) or hours > 1 or
                capabilities != ['environment_write']):
            raise ValueError('report retention lease must match the exact task bindings')
    elif include_children and record.get('task_type') == 'workspace_private_data_migration':
        private_value = manifest.get('runtime_roots', {}).get('workspace_private')
        if not isinstance(private_value, str) or not Path(private_value).is_absolute():
            raise ValueError('private Git lease requires an absolute declared private root')
        private_root = Path(private_value).resolve()
        git_root = private_root / '.git'
        if (private_root.is_relative_to(WORKSPACE_ROOT.resolve()) or git_root.resolve() != git_root
                or len(paths) != 1 or not absolute_paths_equal(paths[0], str(git_root))
                or Path(paths[0]).resolve() != git_root or capabilities != ['environment_write']
                or hours > 1 or agent != 'codex' or external or isolation.get('mode') != 'exact_paths'):
            raise ValueError('private Git lease requires the exact approved metadata tree for at most one hour')
    elif include_children:
        raise ValueError('recursive scope is reserved for designated bounded workflows')
    if 'structural_write' in capabilities:
        worktree = isolation.get('worktree_path', '')
        branch = isolation.get('branch', '')
        if not is_absolute_path(str(worktree)) or not branch:
            raise ValueError('structural_write requires an absolute worktree path and branch')
        branch_policy = policy.get('git_branch_governance', {})
        if branch in {branch_policy.get('development_branch', 'dev'),
                      branch_policy.get('integration_branch', 'main')}:
            raise ValueError('structural isolation cannot use the development or integration branch')
        result = subprocess.run(['git', 'worktree', 'list', '--porcelain'], cwd=WORKSPACE_ROOT,
                                capture_output=True, text=True, check=True)
        entries = [block.splitlines() for block in result.stdout.strip().split('\n\n')]
        if not any(lines and lines[0].startswith('worktree ') and
                   absolute_paths_equal(lines[0][9:], str(worktree)) and
                   f'branch refs/heads/{branch}' in lines for lines in entries):
            raise ValueError('structural isolation must name a registered worktree and its branch')
        if absolute_paths_equal(str(worktree), str(WORKSPACE_ROOT)):
            raise ValueError('structural isolation cannot use the shared worktree')
    if include_children:
        lease_scopes = [scope for path in lease_scopes
                        for scope in (path, normalize_relative(path).rstrip('/') + '/**')]
    lease = {'schema_version': 1, 'lease_id': name, 'agent': agent, 'issued_by': 'codex',
             'approval': {'approver': 'user', 'approved_at': issued.isoformat(), 'evidence': approval},
             'purpose': purpose, 'capabilities': capabilities, 'path_scopes': lease_scopes,
             'starts_at': issued.isoformat(), 'expires_at': (issued + timedelta(hours=hours)).isoformat(),
             'status': 'active', 'isolation': isolation, 'task_id': task_id, 'session_id': session_id}
    if include_children and record.get('task_type') == 'workspace_private_data_migration':
        lease['private_git_tree'] = True
    if extra:
        if set(extra) & set(lease):
            raise ValueError('extra fields may not override lease fields')
        lease.update(extra)
    lease['issuer_task_id'] = issuer_task_id
    lease['issuer_session_id'] = issuer_session_id
    validation = validate_lease(policy, lease, now=issued)
    if not validation['active']:
        raise ValueError(f"lease rejected: {validation['errors']}")
    path = Path(policy['lease_policy']['external_store']) / f'{name}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8', newline='\n') as handle:
        json.dump(lease, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
    return path, lease


def revoke_issued_lease(path: Path, *, task_id: str, session_id: str, agent: str,
                        policy: dict[str, Any] | None = None) -> bool:
    policy = policy or load_yaml(POLICY_PATH)
    store = Path(policy['lease_policy']['external_store']).resolve()
    if path.resolve().parent != store:
        raise ValueError('lease must be in configured external store')
    lease = json.loads(path.read_text(encoding='utf-8'))
    if (lease.get('task_id'), lease.get('session_id'), lease.get('agent'), lease.get('lease_id')) != (task_id, session_id, agent, path.stem):
        raise PermissionError('lease identity does not match')
    if lease.get('status') == 'revoked':
        return True
    if lease.get('status') != 'active':
        raise ValueError('lease is not active')
    lease['status'] = 'revoked'
    path.write_text(json.dumps(lease, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    return True


def issue_delivery_audit_lease(policy: dict, *, record_id: str, session_id: str,
                               agent: str, approval: str, hours: float,
                               now: datetime | None = None) -> tuple[Path, dict]:
    """Issue a lease usable only by the bounded private task snapshot command."""
    from scripts.workspace.project_context import private_storage_root

    private = private_storage_root()
    path, record = task_record_store.read_record(record_id)
    owner = record.get("owner") or {}
    actor = effective_registration(policy, load_registry(), load_manifest(), agent)
    if (private is None or agent != "codex" or not approval.strip() or not 0 < hours <= 1
            or task_record_store.validate_record(record) or record.get("task_id") != record_id
            or record.get("status") != "in_progress" or owner.get("agent") != agent
            or owner.get("session_id") != session_id
            or not {"workspace_write", "external_write"}.issubset(set((record.get("registration") or {}).get("operations", [])))
            or not actor.get("registered") or actor.get("registration_status") != "active" or actor.get("degraded")):
        raise ValueError("delivery audit lease requires the active owner and explicit approval")
    require_task_actor(record_id, agent, "workspace_write")
    require_task_actor(record_id, agent, "external_write")
    from scripts.workspace.plan_change_surface import resolve_task
    task = resolve_task(record["task_type"], owner.get("bindings", []))
    if task.get("status") not in {"PASS", "WARN", "WARNING"} or task.get("errors"):
        raise ValueError("delivery audit requires a fully resolved registered task")
    private = private.resolve()
    git_root = private / ".git"
    if (private.is_relative_to(WORKSPACE_ROOT.resolve()) or git_root.resolve() != git_root
            or not git_root.is_dir() or path.resolve() != path.absolute()
            or not path.resolve().is_relative_to(private / "records" / "tasks")):
        raise ValueError("delivery audit requires the declared private repository and task record")
    clock = now or datetime.now().astimezone()
    name = f"lease-{uuid4().hex}"
    lease = {"schema_version": 1, "lease_id": name, "agent": agent, "issued_by": "codex",
             "approval": {"approver": "user", "approved_at": clock.isoformat(), "evidence": approval},
             "purpose": "Commit this task's private delivery audit", "task_id": record_id, "session_id": session_id,
             "capabilities": ["environment_write"], "private_git_tree": True, "terminal_audit_only": True,
             "delivery_audit_only": True,
             "path_scopes": [str(git_root), normalize_relative(str(git_root)).rstrip("/") + "/**"],
             "starts_at": clock.isoformat(), "expires_at": (clock + timedelta(hours=hours)).isoformat(),
             "status": "active", "isolation": {"mode": "exact_paths"}}
    if not validate_lease(policy, lease, now=clock)["active"]:
        raise ValueError("invalid delivery audit lease")
    store = Path(policy["lease_policy"]["external_store"]).resolve()
    destination = store / f"{name}.json"
    with destination.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(lease, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return destination, lease


def reissue_terminal_private_audit_lease(policy: dict, *, lease_path: Path, record_id: str,
                                         session_id: str, agent: str, approval: str,
                                         hours: float, now: datetime | None = None) -> tuple[Path, dict]:
    """Renew an expired private Git lease only for its finalized task's terminal audit."""
    from scripts.workspace.project_context import private_storage_root

    store = Path(policy["lease_policy"]["external_store"]).resolve()
    if lease_path.resolve().parent != store or not approval.strip() or not 0 < hours <= 1:
        raise ValueError("terminal renewal requires the registered lease store, approval and at most one hour")
    old = load_yaml(lease_path)
    clock = now or datetime.now().astimezone()
    expiry = parse_datetime(old.get("expires_at"), "expires_at", [], required=True)
    private = private_storage_root()
    path, record = task_record_store.read_record(record_id)
    owner = record.get("owner") or {}
    delivery = old.get("delivery_audit_only") is True
    if (private is None or task_record_store.validate_record(record)
            or record.get("task_id") != record_id
            or (not delivery and record.get("task_type") != "workspace_private_data_migration")
            or (delivery and (old.get("terminal_audit_only") is not True or
                not {"workspace_write", "external_write"}.issubset(set((record.get("registration") or {}).get("operations", [])))))
            or record.get("status") != "successful" or record.get("validation", {}).get("status") != "passed"
            or owner.get("agent") != agent or owner.get("session_id") != session_id or agent != "codex"
            or old.get("lease_id") != lease_path.stem or old.get("task_id") != record_id
            or old.get("session_id") != session_id or old.get("agent") != agent or old.get("issued_by") != "codex"
            or old.get("status") != "active" or old.get("private_git_tree") is not True
            or old.get("capabilities") != ["environment_write"] or old.get("isolation", {}).get("mode") != "exact_paths"
            or validate_lease(policy, old)["status"] != "PASS" or expiry is None or expiry >= clock):
        raise ValueError("expired lease and finalized task do not match terminal renewal requirements")
    private = private.resolve()
    git_root = private / ".git"
    expected = [str(git_root), normalize_relative(str(git_root)).rstrip("/") + "/**"]
    if (private.is_relative_to(WORKSPACE_ROOT.resolve()) or git_root.resolve() != git_root
            or old.get("path_scopes") != expected or not path.resolve().is_relative_to(private)):
        raise ValueError("terminal renewal is restricted to the declared private Git metadata tree")
    name = f"lease-{uuid4().hex}"
    renewed = {**old, "lease_id": name, "approval": {"approver": "user", "approved_at": clock.isoformat(), "evidence": approval},
               "purpose": "Complete the finalized private task audit", "starts_at": clock.isoformat(),
               "expires_at": (clock + timedelta(hours=hours)).isoformat(), "terminal_audit_only": True}
    if validate_lease(policy, renewed, now=clock)["status"] != "PASS":
        raise ValueError("renewed terminal audit lease is invalid")
    destination = store / f"{name}.json"
    with destination.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(renewed, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return destination, renewed

"""Recover and commit only the permitted private task audit paths."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from uuid import uuid4

from scripts.workspace import task_record_store
from scripts.workspace.governance.access import check_access
from scripts.workspace.governance.configuration import load_yaml
from scripts.workspace.governance.lease_validation import lease_allows
from scripts.workspace.governance.registration import (
    effective_registration,
)
from scripts.workspace.governance.surfaces import classify_path


def _private_audit_record_valid(record: dict, record_id: str, agent: str, lease: dict) -> bool:
    owner = record.get("owner") or {}
    common = (record.get("task_id") == record_id and not task_record_store.validate_record(record)
              and record.get("validation", {}).get("status") == "passed"
              and owner.get("agent") == agent and lease.get("task_id") == record_id
              and lease.get("session_id") == owner.get("session_id") and lease.get("private_git_tree") is True)
    if not common:
        return False
    if lease.get("delivery_audit_only") is True:
        return (agent == "codex" and record.get("status") in {"in_progress", "successful"}
                and {"workspace_write", "external_write"}.issubset(set((record.get("registration") or {}).get("operations", []))))
    return record.get("task_type") == "workspace_private_data_migration" and record.get("status") == "successful"


def _delivery_plan_path(record: dict, record_id: str, private: Path) -> Path:
    from scripts.workspace import task_plans
    path, plan = task_plans.read_plan(record["plan_id"])
    if (task_plans.validate_plan(plan) or plan.get("plan_id") != record["plan_id"] or plan.get("status") != "completed"
            or record_id not in plan.get("execution_task_ids", []) or not path.is_file()
            or path.resolve() != path.absolute() or not path.resolve().is_relative_to(private)):
        raise ValueError("delivery audit PLAN must be completed, linked and inside private storage")
    return path


def terminal_private_audit_allowed(record_id: str, agent: str, target: Path, lease: dict[str, Any]) -> bool:
    """Permit the final private Git snapshot only for the closed task's audit paths."""
    from scripts.workspace import task_plans
    from scripts.workspace.project_context import private_storage_root
    from scripts.workspace.task_ledger import record_day

    try:
        private = private_storage_root()
        path, record = task_record_store.read_record(record_id)
        owner = record.get("owner") or {}
        if private is None or not _private_audit_record_valid(record, record_id, agent, lease):
            return False
        private = private.resolve()
        if (not path.is_file() or path.resolve() != path.absolute()
                or not path.resolve().is_relative_to(private / "records" / "tasks")):
            return False
        git_root = private / ".git"
        if git_root.resolve() != git_root or not target.resolve().is_relative_to(git_root):
            return False
        allowed = {path.resolve().relative_to(private).as_posix()}
        if lease.get("delivery_audit_only") is not True or record.get("status") == "successful":
            ledger_name = f"ledgers/tasks/{record_day(record):%Y/%m/%d}.md"
            ledger = private / ledger_name
            if lease.get("delivery_audit_only") is True and (not ledger.is_file() or ledger.resolve() != ledger.absolute()):
                return False
            allowed.add(ledger_name)
        if record.get("plan_id") and (lease.get("delivery_audit_only") is not True or record.get("status") == "successful"):
            plan_path = (_delivery_plan_path(record, record_id, private) if lease.get("delivery_audit_only") is True
                         else task_plans.read_plan(record["plan_id"])[0])
            allowed.add(plan_path.resolve().relative_to(private).as_posix())
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=private,
                             capture_output=True, text=True, check=True).stdout.strip()
        if Path(top).resolve() != private:
            return False
        status = subprocess.run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
                                cwd=private, capture_output=True, check=True).stdout
        entries = [item for item in status.split(b"\0") if item]
        changed = set()
        for entry in entries:
            if len(entry) < 4 or (entry[:2] != b"??" and entry[:1] != b" ") or b"D" in entry[:2]:
                return False
            name = entry[3:].decode("utf-8")
            if lease.get("delivery_audit_only") is not True or name in allowed:
                changed.add(name)
        if not changed or not changed <= allowed:
            return False
        record_name = path.resolve().relative_to(private).as_posix()
        if record_name in changed:
            return True
        if lease.get("delivery_audit_only") is not True or record.get("status") != "successful":
            return False
        recorded = subprocess.run(["git", "show", f"HEAD:{record_name}"], cwd=private,
                                  capture_output=True, check=False)
        return recorded.returncode == 0 and recorded.stdout == path.read_bytes()
    except (ValueError, OSError, UnicodeError, subprocess.CalledProcessError):
        return False


def _private_audit_journal_write(path: Path, data: dict[str, Any]) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(data, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _private_audit_process_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() != 87
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def _private_audit_cleanup(transaction: Path, lock: Path, marker: bytes) -> None:
    allowed = {"journal.json", "journal.tmp", "old-index", "next-index", "lock-marker"}
    if any(child.name not in allowed or child.is_dir() for child in transaction.iterdir()):
        raise ValueError("private audit recovery contains unexpected files")
    for name in ("journal.tmp", "next-index", "lock-marker"):
        (transaction / name).unlink(missing_ok=True)
    if lock.exists():
        if lock.read_bytes() != marker:
            raise ValueError("private Git index lock belongs to another operation")
        lock.unlink()
    for name in ("old-index", "journal.json"):
        (transaction / name).unlink(missing_ok=True)
    transaction.rmdir()


def recover_terminal_private_audit(private: Path, staging: Path, record_id: str,
                                   agent: str, lease: dict[str, Any], *, current: bool = False) -> str | None:
    """Recover only a verifiable interrupted terminal audit, or leave it untouched."""
    from scripts.workspace.task_ledger import record_day
    transaction = staging / f"private-audit-{record_id}"
    if not transaction.exists():
        return None
    if transaction.is_symlink() or transaction.resolve().parent != staging.resolve():
        raise ValueError("private audit recovery directory is unsafe")
    journal_path = transaction / "journal.json"
    if not journal_path.is_file():
        if not any(transaction.iterdir()):
            transaction.rmdir()
            return None
        raise ValueError("private audit recovery journal is missing")
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    path, record = task_record_store.read_record(record_id)
    owner = record.get("owner") or {}
    if (not _private_audit_record_valid(record, record_id, agent, lease)
            or not path.is_file() or path.resolve() != path.absolute()
            or not path.resolve().is_relative_to(private / "records" / "tasks")
            or journal.get("record_id") != record_id or journal.get("private") != str(private)):
        raise ValueError("private audit recovery identity is invalid")
    pid = journal.get("pid")
    if not isinstance(pid, int) or pid <= 0 or (not current and _private_audit_process_alive(pid)):
        raise ValueError("private audit operation may still be running")
    marker = json.dumps({"token": journal.get("token"), "pid": pid, "record_id": record_id}, sort_keys=True).encode("utf-8")
    lock = private / ".git" / "index.lock"
    if lock.exists() and lock.read_bytes() != marker:
        raise ValueError("private Git index lock belongs to another operation")
    index = private / ".git" / "index"
    digest = lambda data: hashlib.sha256(data).hexdigest()
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=private, capture_output=True, text=True, check=True).stdout.strip()
    branch = subprocess.run(["git", "symbolic-ref", "--quiet", "HEAD"], cwd=private, capture_output=True, text=True, check=True).stdout.strip()
    if branch != journal.get("branch"):
        raise ValueError("private audit recovery branch changed")
    current_hash = digest(index.read_bytes())
    baseline, commit = journal.get("baseline"), journal.get("commit")
    if journal.get("state") == "prepared":
        if head != baseline or current_hash != journal.get("old_index_sha256"):
            raise ValueError("private audit recovery state is ambiguous")
    elif journal.get("state") == "armed":
        allowed = {path.resolve().relative_to(private).as_posix()}
        if lease.get("delivery_audit_only") is not True or record.get("status") == "successful":
            allowed.add(f"ledgers/tasks/{record_day(record):%Y/%m/%d}.md")
        if record.get("plan_id") and (lease.get("delivery_audit_only") is not True or record.get("status") == "successful"):
            from scripts.workspace import task_plans
            plan_path = (_delivery_plan_path(record, record_id, private) if lease.get("delivery_audit_only") is True
                         else task_plans.read_plan(record["plan_id"])[0])
            allowed.add(plan_path.resolve().relative_to(private).as_posix())
        changed = subprocess.run(["git", "diff-tree", "-r", "--name-only", "-z", baseline, commit], cwd=private, capture_output=True, check=True).stdout
        parents = subprocess.run(["git", "rev-list", "--parents", "-n", "1", commit], cwd=private, capture_output=True, text=True, check=True).stdout.split()
        changed_paths = set(changed.decode("utf-8").split("\0")) - {""}
        record_name = path.resolve().relative_to(private).as_posix()
        record_in_change = record_name in changed_paths
        if not record_in_change and lease.get("delivery_audit_only") is True and record.get("status") == "successful":
            prior = subprocess.run(["git", "show", f"{baseline}:{record_name}"], cwd=private,
                                   capture_output=True, check=False)
            record_in_change = prior.returncode == 0 and prior.stdout == path.read_bytes()
        if parents != [commit, baseline] or not changed_paths or not changed_paths <= allowed or not record_in_change:
            raise ValueError("private audit recovery commit is invalid")
        if head == baseline and current_hash == journal.get("new_index_sha256"):
            if digest((transaction / "old-index").read_bytes()) != journal.get("old_index_sha256"):
                raise ValueError("private audit recovery index is invalid")
            os.replace(transaction / "old-index", index)
        elif not ((head == baseline and current_hash == journal.get("old_index_sha256")) or
                  (head == commit and current_hash == journal.get("new_index_sha256"))):
            raise ValueError("private audit recovery state is ambiguous")
    else:
        raise ValueError("private audit recovery state is invalid")
    _private_audit_cleanup(transaction, lock, marker)
    return commit if head == commit else None


def commit_terminal_private_audit(policy: dict, manifest: dict, registry: dict, *,
                                  record_id: str, agent: str, lease_path: Path) -> str:
    """Create exactly one reviewed task's terminal audit commit, without general Git access."""
    from scripts.workspace.project_context import private_storage_root

    store = Path(policy["lease_policy"]["external_store"]).resolve()
    if lease_path.resolve().parent != store:
        raise ValueError("lease must be in the registered lease store")
    lease = load_yaml(lease_path)
    if lease.get("lease_id") != lease_path.stem:
        raise ValueError("lease identity does not match its file")
    private = private_storage_root()
    if private is None:
        raise ValueError("private storage is inactive")
    private = private.resolve()
    index = private / ".git" / "index"
    if lease.get("terminal_audit_only") is True:
        actor = effective_registration(policy, registry, manifest, agent)
        allowed, _ = lease_allows(policy, registry, lease, agent=agent, capability="environment_write",
                                  target=classify_path(policy, manifest, str(index)), terminal_audit=True)
        authorized = allowed and actor.get("registered") and actor.get("registration_status") == "active" and not actor.get("degraded")
    else:
        access = check_access(policy, manifest, agent_name=agent, operation="write",
                              raw_path=str(index), lease=lease, registry=registry)
        authorized = access.get("status") == "ALLOW"
    if not authorized:
        raise ValueError("terminal private audit lease is not authorized")
    staging = Path(manifest["runtime_roots"]["staging"]).resolve()
    recovered = recover_terminal_private_audit(private, staging, record_id, agent, lease)
    if recovered:
        if lease.get("delivery_audit_only") is not True:
            return recovered
        from scripts.workspace.task_ledger import record_day
        current_path, current_record = task_record_store.read_record(record_id)
        current_paths = [current_path]
        if current_record.get("status") == "successful":
            current_paths.append(private / f"ledgers/tasks/{record_day(current_record):%Y/%m/%d}.md")
            if current_record.get("plan_id"):
                current_paths.append(_delivery_plan_path(current_record, record_id, private))
        def recorded_bytes(path: Path) -> bool:
            if not path.is_file() or path.resolve() != path.absolute() or not path.resolve().is_relative_to(private):
                return False
            result = subprocess.run(["git", "show", f"{recovered}:{path.relative_to(private).as_posix()}"],
                                    cwd=private, capture_output=True, check=False)
            return result.returncode == 0 and result.stdout == path.read_bytes()
        if all(recorded_bytes(path) for path in current_paths):
            return recovered
    if not terminal_private_audit_allowed(record_id, agent, index, lease):
        raise ValueError("terminal private audit is not authorized or contains unrelated changes")
    status = subprocess.run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
                            cwd=private, capture_output=True, check=True).stdout
    paths = [entry[3:].decode("utf-8") for entry in status.split(b"\0") if entry]
    if lease.get("delivery_audit_only") is True:
        from scripts.workspace.task_ledger import record_day
        record_path, current_record = task_record_store.read_record(record_id)
        allowed = {record_path.resolve().relative_to(private).as_posix()}
        if current_record.get("status") == "successful":
            allowed.add(f"ledgers/tasks/{record_day(current_record):%Y/%m/%d}.md")
            if current_record.get("plan_id"):
                plan_path = _delivery_plan_path(current_record, record_id, private)
                allowed.add(plan_path.resolve().relative_to(private).as_posix())
        paths = [name for name in paths if name in allowed]
        if any((private / name).resolve() != (private / name).absolute() or
               not (private / name).resolve().is_relative_to(private) for name in paths):
            raise ValueError("private audit paths must be regular files inside private storage")
    snapshots = {(private / path).as_posix(): (private / path).read_bytes() for path in paths}
    record_path, _ = task_record_store.read_record(record_id)
    captured_bytes = snapshots.get(record_path.as_posix(), record_path.read_bytes())
    captured = json.loads(captured_bytes)
    if not isinstance(captured, dict):
        raise ValueError("captured private audit record is invalid")
    owner = captured.get("owner") or {}
    if not _private_audit_record_valid(captured, record_id, agent, lease):
        raise ValueError("captured private audit record is invalid")
    if not terminal_private_audit_allowed(record_id, agent, index, lease):
        raise ValueError("private audit changed during validation")
    baseline = subprocess.run(["git", "rev-parse", "HEAD"], cwd=private, capture_output=True,
                              text=True, check=True).stdout.strip()
    branch = subprocess.run(["git", "symbolic-ref", "--quiet", "HEAD"], cwd=private,
                            capture_output=True, text=True, check=True).stdout.strip()
    lock = index.with_name("index.lock")
    transaction = staging / f"private-audit-{record_id}"
    original_index = index.read_bytes()
    token = uuid4().hex
    journal = {"record_id": record_id, "private": str(private), "pid": os.getpid(), "token": token,
               "baseline": baseline, "branch": branch, "state": "prepared",
               "old_index_sha256": hashlib.sha256(original_index).hexdigest()}
    marker = json.dumps({"token": token, "pid": os.getpid(), "record_id": record_id}, sort_keys=True).encode("utf-8")
    preparation = Path(tempfile.mkdtemp(prefix="private-audit-prepare-", dir=staging))
    try:
        (preparation / "old-index").write_bytes(original_index)
        _private_audit_journal_write(preparation / "journal.json", journal)
        (preparation / "lock-marker").write_bytes(marker)
        preparation.rename(transaction)
    except BaseException:
        for name in ("old-index", "journal.json", "journal.tmp", "lock-marker"):
            (preparation / name).unlink(missing_ok=True)
        preparation.rmdir()
        raise
    try:
        os.link(transaction / "lock-marker", lock)
        current_status = subprocess.run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
                                        cwd=private, capture_output=True, check=True).stdout
        if current_status != status or subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=private).returncode:
            raise ValueError("private audit index changed before locking")
        if index.read_bytes() != original_index:
            raise ValueError("private audit index changed before locking")
        temporary_index = transaction / "next-index"
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = str(temporary_index)
        def git(*arguments: str) -> subprocess.CompletedProcess:
            return subprocess.run(["git", *arguments], cwd=private, env=env, capture_output=True, check=True)
        if lease.get("delivery_audit_only") is True:
            temporary_index.write_bytes(original_index)
        else:
            git("read-tree", baseline)
        git("add", "--", *paths)
        staged = git("diff", "--cached", "--name-only", "-z").stdout
        if set(staged.decode("utf-8").split("\0")) - {""} != set(paths):
            raise ValueError("private audit index contains unexpected paths")
        for path in paths:
            saved = snapshots[(private / path).as_posix()]
            if (private / path).read_bytes() != saved or git("show", f":{path}").stdout != saved:
                raise ValueError("private audit changed during validation or staging")
        tree = git("write-tree").stdout.decode().strip()
        changed = git("diff-tree", "-r", "--name-only", "-z", baseline, tree).stdout
        if set(changed.decode("utf-8").split("\0")) - {""} != set(paths):
            raise ValueError("private audit tree contains unexpected paths")
        commit = git("commit-tree", tree, "-p", baseline, "-m", "Close private task audit").stdout.decode().strip()
        if (git("rev-parse", "HEAD").stdout.decode().strip() != baseline or
                git("symbolic-ref", "--quiet", "HEAD").stdout.decode().strip() != branch or
                index.read_bytes() != original_index or
                any((private / path).read_bytes() != snapshots[(private / path).as_posix()] for path in paths) or
                record_path.read_bytes() != captured_bytes):
            raise ValueError("private audit changed before commit")
        journal.update(state="armed", commit=commit,
                       new_index_sha256=hashlib.sha256(temporary_index.read_bytes()).hexdigest())
        _private_audit_journal_write(transaction / "journal.json", journal)
        os.replace(temporary_index, index)
        git("update-ref", "-m", "close private task audit", branch, commit, baseline)
        result = recover_terminal_private_audit(private, staging, record_id, agent, lease, current=True)
        if result != commit:
            raise ValueError("private audit commit could not be verified")
        return result
    except BaseException:
        recovered = recover_terminal_private_audit(private, staging, record_id, agent, lease, current=True)
        if recovered:
            return recovered
        raise

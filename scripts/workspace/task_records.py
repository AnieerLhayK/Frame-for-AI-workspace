#!/usr/bin/env python3
"""Record, update, validate, and gate durable workspace task outcomes.

The public interface is deliberately small: ``start``, ``external-start``,
``report-usage``, ``init``, ``require``, ``update``, ``finalize``, ``show``, ``summary``,
and ``validate``.  ``require`` is the single seam used by write gates; callers
do not need to know record storage or registration compatibility details.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

from scripts.workspace import task_record_store as record_store
from scripts.workspace.tasks import knowledge_trigger
from scripts.workspace.project_context import PRIVATE_STORAGE_ACTIVE
from scripts.workspace.runtime import WORKSPACE_ROOT as ROOT
from scripts.workspace.task_record_store import (
    MERGE_REVIEW_STATUSES,
    OPERATIONS,
    STATUSES,
    TASK_ID,
    USABILITY,
    VALIDATIONS,
    active_registration,
    create_record,
    external_client_root,
    read_record,
    record_path,
    records,
    validate_record as validate_base_record,
    write_record,
)
from scripts.workspace.tasks.usage import host_usage as host_usage
from scripts.workspace.tasks.usage import (
    usage_from_json,
)


def __getattr__(name: str):
    if name == "RECORD_ROOT":
        return record_store.RECORD_ROOT
    raise AttributeError(name)


def git_text(arguments: list[str]) -> str:
    result = subprocess.run(
        ["git", *arguments],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        check=False,
    )
    if result.returncode != 0:
        raise ValueError(
            result.stderr.strip() or f"git {' '.join(arguments)} failed"
        )
    return result.stdout


def worktree_sha256(path: str) -> str | None:
    """Hash one current worktree entry without retaining its contents."""
    relative = PurePosixPath(path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"Git reported a path outside the workspace: {path}")
    candidate = ROOT.joinpath(*relative.parts)
    if candidate.is_symlink():
        payload = os.readlink(candidate).encode("utf-8", errors="surrogatepass")
        return hashlib.sha256(payload).hexdigest()
    if not candidate.is_file():
        return None
    digest = hashlib.sha256()
    with candidate.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def capture_git_baseline(*, captured_at: str | None = None) -> dict[str, Any]:
    """Capture bounded Git state for later task-attribution checks."""
    branch = git_text(["branch", "--show-current"]).strip() or "(detached)"
    head_commit = git_text(["rev-parse", "HEAD"]).strip()
    status = git_text(
        ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"]
    )
    paths: list[dict[str, Any]] = []
    for token in status.split("\0"):
        if not token:
            continue
        if len(token) < 4 or token[2] != " ":
            raise ValueError("Git returned malformed porcelain status")
        index_status, worktree_status = token[0], token[1]
        path = token[3:].replace("\\", "/")
        index_line = git_text(["ls-files", "--stage", "--", path]).splitlines()
        index_blob = None
        if index_line:
            fields = index_line[0].split(maxsplit=2)
            if len(fields) >= 2:
                index_blob = fields[1]
        paths.append(
            {
                "path": path,
                "index_status": index_status,
                "worktree_status": worktree_status,
                "index_blob": index_blob,
                "worktree_sha256": worktree_sha256(path),
            }
        )
    return {
        "branch": branch,
        "head_commit": head_commit,
        "captured_at": timestamp(captured_at),
        "paths": sorted(paths, key=lambda item: item["path"].casefold()),
    }


def timestamp(value: str | None = None) -> str:
    if value:
        dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return value
    return (
        dt.datetime.now(dt.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def initial_record(
    task_id: str,
    *,
    task_type: str,
    started_at: str,
    tokens_estimated: int | None,
    operations: list[str],
    owner: dict[str, Any] | None = None,
    git_baseline: dict[str, Any] | None = None,
    plan_id: str | None = None,
) -> dict[str, Any]:
    if not TASK_ID.match(task_id):
        raise ValueError("task_id must start with TASK-YYYYMMDD-")
    if not operations:
        raise ValueError("at least one --operation is required")
    unknown = sorted(set(operations) - OPERATIONS)
    if unknown:
        raise ValueError(f"invalid registration operation: {', '.join(unknown)}")
    record = {
        "schema_version": "1.4" if git_baseline is not None else "1.3",
        "task_id": task_id,
        "task_type": task_type,
        "started_at": started_at,
        "ended_at": None,
        "status": "in_progress",
        "registration": {"operations": sorted(set(operations))},
        "validation": {"status": "not_run", "commands": [], "evidence": []},
        "human_edit_rounds": 0,
        "tokens": {
            "estimated": tokens_estimated,
            "actual": None,
            "currency_cost": None,
        },
        "usage": {
            "status": "unavailable",
            "source": None,
            "transport": None,
            "observed_at": None,
            "reason": "no_host_usage_source",
        },
        "usability": {"status": "unknown", "evidence": []},
        "notes": [],
    }
    if plan_id is not None:
        record["plan_id"] = plan_id
    if owner is not None:
        record["owner"] = owner
    if git_baseline is not None:
        record["git_baseline"] = git_baseline
    return record


def workspace_session_owner(args: argparse.Namespace) -> dict[str, Any] | None:
    """Return optional durable ownership stamped by an in-workspace adapter."""
    agent = str(getattr(args, "owner_agent", None) or "").strip()
    session_id = str(getattr(args, "owner_session", None) or "").strip()
    if not agent and not session_id:
        return None
    if not agent or not session_id:
        raise ValueError("--owner-agent and --owner-session must be supplied together")
    return {
        "kind": "workspace_session",
        "agent": agent,
        "session_id": session_id,
        "bindings": sorted(set(getattr(args, "bind", []))),
    }


def resolve_tokens_estimated(task_type: str, bindings: list[str]) -> int:
    """Measure the initial routed context when a caller did not supply it."""
    from scripts.workspace.resolve_task_context import parse_bindings, resolve_task

    resolved = resolve_task(
        workspace_root=ROOT,
        task_id=task_type,
        bindings=parse_bindings(bindings),
        include_optional=False,
        count_tokens=True,
    )
    errors = resolved.get("errors", [])
    if errors:
        raise ValueError(
            f"could not measure tokens for {task_type}: {'; '.join(errors)}; "
            "pass --tokens-estimated after resolving the task context"
        )
    estimate = resolved.get("token_budget", {}).get("initial_tokens")
    if not isinstance(estimate, int) or estimate < 0:
        raise ValueError(f"resolver returned an invalid token estimate for {task_type}")
    return estimate


def tokens_estimated(args: argparse.Namespace) -> int:
    if args.tokens_estimated is not None:
        return args.tokens_estimated
    return resolve_tokens_estimated(args.task_type, args.bind)


def external_agent_id(name: str) -> str:
    from scripts.workspace.governance.actors import external_agent_id as resolve_actor
    return resolve_actor(name)


def init(args: argparse.Namespace) -> dict[str, Any]:
    if not record_store.RECORD_ROOT.is_dir():
        raise ValueError(f"Task record store is missing: {record_store.RECORD_ROOT}")
    started_at = timestamp(args.started_at)
    git_baseline = capture_git_baseline(captured_at=started_at)
    path = record_path(args.task_id, started_at)
    record = initial_record(
        args.task_id,
        task_type=args.task_type,
        started_at=started_at,
        tokens_estimated=tokens_estimated(args),
        operations=args.operation,
        git_baseline=git_baseline,
        plan_id=getattr(args, "plan_id", None),
    )
    try:
        create_record(path, record)
    except FileExistsError as error:
        try:
            display_path = path.relative_to(ROOT)
        except ValueError:
            display_path = path
        raise ValueError(f"Record already exists: {display_path}") from error
    return record


def start(args: argparse.Namespace) -> dict[str, Any]:
    if not record_store.RECORD_ROOT.is_dir():
        raise ValueError(f"Task record store is missing: {record_store.RECORD_ROOT}")
    started_at = timestamp(args.started_at)
    git_baseline = capture_git_baseline(captured_at=started_at)
    parsed = dt.datetime.fromisoformat(started_at.replace("Z", "+00:00"))
    folder = record_store.RECORD_ROOT / f"{parsed:%Y}" / f"{parsed:%m}" / f"{parsed:%d}"
    existing = {
        path.stem
        for path in folder.glob(f"TASK-{parsed:%Y%m%d}-*.json")
        if path.is_file()
    }
    estimate = tokens_estimated(args)
    plan_id = getattr(args, "plan_id", None)
    if plan_id:
        from scripts.workspace import task_plans
        task_plans.execution_ready(plan_id)
    for sequence in range(1, 10_000):
        task_id = f"TASK-{parsed:%Y%m%d}-{sequence:03d}"
        if task_id in existing:
            continue
        path = folder / f"{task_id}.json"
        record = initial_record(
            task_id,
            task_type=args.task_type,
            started_at=started_at,
            tokens_estimated=estimate,
            operations=args.operation,
            owner=workspace_session_owner(args),
            git_baseline=git_baseline,
            plan_id=plan_id,
        )
        try:
            create_record(path, record)
            if plan_id:
                from scripts.workspace import task_plans
                task_plans.link_execution(plan_id, task_id)
            return record
        except FileExistsError:
            continue
    raise ValueError("could not allocate a task record id for this day")


def external_start(args: argparse.Namespace) -> dict[str, Any]:
    if "workspace_write" not in args.operation:
        raise ValueError("external workspace tasks must declare workspace_write")
    if "external_write" in args.operation:
        raise ValueError(
            "external-start records provenance only; register external_write "
            "separately after target authorization"
        )
    agent = external_agent_id(args.agent)
    client_root = external_client_root(args.client_root)
    record = start(args)
    path = record_path(record["task_id"], record["started_at"])
    record["origin"] = {
        "kind": "external_workspace",
        "agent": agent,
        "client_root": client_root,
        "bindings": sorted(set(getattr(args, "bind", []))),
    }
    errors = validate_record(record)
    if errors:
        raise ValueError("; ".join(errors))
    write_record(path, record)
    return record


def active_external_registration(task_id: str, *, agent: str, client_root: str) -> dict[str, Any]:
    """Compatibility entry: resolve actor authority before neutral origin checks."""
    return record_store.active_external_registration(
        task_id, agent=external_agent_id(agent), client_root=client_root
    )


def report_usage(args: argparse.Namespace) -> dict[str, Any]:
    path, record = read_record(args.task_id)
    if record.get("status") != "in_progress":
        raise ValueError("usage reports require an active task record")
    origin = record.get("origin")
    if not isinstance(origin, dict) or origin.get("kind") != "external_workspace":
        raise ValueError("usage reports require an external workspace task record")
    if external_agent_id(args.agent) != origin.get("agent"):
        raise ValueError("usage-reporting agent does not match the task origin")
    if args.usage_json is not None:
        usage = usage_from_json(
            args.usage_json, task_id=record["task_id"], transport="external_cli"
        )
    else:
        usage_path = Path(args.usage_file).resolve()
        client_root = Path(str(origin["client_root"])).resolve()
        try:
            usage_path.relative_to(client_root)
        except ValueError as error:
            raise ValueError("usage file must be inside the external client root") from error
        if not usage_path.is_file():
            raise ValueError("usage file is unreadable")
        try:
            raw = usage_path.read_text(encoding="utf-8")
        except OSError as error:
            raise ValueError("usage file is unreadable") from error
        usage = usage_from_json(raw, task_id=record["task_id"], transport="external_file")
    if usage["status"] != "recorded":
        raise ValueError(f"usage report rejected: {usage['reason']}")
    record["tokens"]["actual"] = usage["total_tokens"]
    if usage["currency_cost"] is not None:
        record["tokens"]["currency_cost"] = usage["currency_cost"]
    record["usage"] = usage
    errors = validate_record(record)
    if errors:
        raise ValueError("; ".join(errors))
    write_record(path, record)
    return record


def update(args: argparse.Namespace) -> dict[str, Any]:
    """Append progress or validation evidence to one active TASK."""
    path, record = read_record(args.task_id)
    if record.get("status") != "in_progress":
        raise ValueError("updates require an active task")
    notes = list(getattr(args, "note", []) or [])
    commands = list(getattr(args, "command", []) or [])
    evidence = list(getattr(args, "evidence", []) or [])
    validation = getattr(args, "validation", None)
    if not (notes or commands or evidence or validation):
        raise ValueError("at least one update is required")
    for label, values in (("note", notes), ("command", commands), ("evidence", evidence)):
        if len(values) > 20 or any(
            not isinstance(value, str) or not value.strip() or len(value) > 4000
            or any(ord(char) < 32 and char not in "\t" for char in value)
            for value in values
        ):
            raise ValueError(f"{label} updates must be non-empty text of at most 4000 characters (20 entries max)")
    record.setdefault("notes", []).extend(notes)
    validation_record = record.setdefault(
        "validation", {"status": "not_run", "commands": [], "evidence": []}
    )
    if validation:
        validation_record["status"] = validation
    validation_record.setdefault("commands", []).extend(commands)
    validation_record.setdefault("evidence", []).extend(evidence)
    errors = validate_record(record)
    if errors:
        raise ValueError("; ".join(errors))
    write_record(path, record)
    return record


WRITEBACK_DECISIONS = ("written", "candidate", "none")


def validate_record(record: dict[str, Any]) -> list[str]:
    errors = validate_base_record(record)
    if "knowledge_writeback" in record:
        item = record["knowledge_writeback"]
        if not isinstance(item, dict) or item.get("decision") not in WRITEBACK_DECISIONS:
            errors.append("invalid knowledge_writeback decision")
        else:
            detail = item.get("detail")
            if (not isinstance(detail, str) or not detail.strip() or len(detail) > 1000
                    or not detail.isprintable()):
                errors.append("writeback detail must be 1-1000 printable characters")
        if record.get("status") == "in_progress":
            errors.append("knowledge writeback requires a terminal status")
    return errors


def knowledge_candidates(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates = []
    for item in items:
        if "knowledge_writeback" not in item:
            continue
        errors = validate_record(item)
        if errors:
            raise ValueError(f"invalid task record {item['task_id']}: {'; '.join(errors)}")
        decision = item["knowledge_writeback"]
        if decision["decision"] == "candidate":
            candidates.append({
                "task_id": item["task_id"], "task_type": item.get("task_type"),
                "ended_at": item.get("ended_at"), "status": item["status"], "detail": decision["detail"],
            })
    return candidates


def finalize(args: argparse.Namespace) -> dict[str, Any]:
    path, record = read_record(args.task_id)
    if record["status"] != "in_progress":
        raise ValueError("cannot replace a finalized task outcome")
    if getattr(args, "critical_event", False):
        record["critical_event"] = True
    # Older embedded callers (disk scan receipts) don't pass CLI options.
    if hasattr(args, "writeback"):
        record["knowledge_writeback"] = {
            "decision": args.writeback, "detail": args.writeback_detail.strip(),
        }
    else:
        for note in reversed(record.get("notes", [])):
            legacy = note.get("writeback") if isinstance(note, dict) else None
            if isinstance(legacy, str) and legacy.startswith("N/A:"):
                record["knowledge_writeback"] = {"decision": "none", "detail": legacy[4:].strip()}
                break
    record.update(
        {
            "ended_at": timestamp(args.ended_at),
            "status": args.status,
            "human_edit_rounds": args.human_edit_rounds,
        }
    )
    record["validation"]["status"] = args.validation
    record["validation"].setdefault("commands", []).extend(args.command)
    record["usability"]["status"] = args.usability
    record.setdefault("schema_version", "1.3")
    usage = host_usage(record["task_id"])
    existing_usage = record.get("usage")
    if (
        usage["status"] == "unavailable"
        and isinstance(existing_usage, dict)
        and existing_usage.get("status") == "recorded"
    ):
        usage = existing_usage
    if args.tokens_actual is not None:
        record["tokens"]["actual"] = args.tokens_actual
        usage = {
            "status": "manual",
            "source": "finalize_cli",
            "transport": "command_argument",
            "observed_at": None,
            "reason": None,
        }
    elif usage["status"] == "recorded":
        record["tokens"]["actual"] = usage["total_tokens"]
    if args.currency_cost is not None:
        record["tokens"]["currency_cost"] = args.currency_cost
    elif usage["status"] == "recorded" and usage["currency_cost"] is not None:
        record["tokens"]["currency_cost"] = usage["currency_cost"]
    record["usage"] = usage
    errors = validate_record(record)
    if errors:
        raise ValueError("; ".join(errors))
    write_record(path, record)
    if record.get("plan_id"):
        from scripts.workspace import task_plans
        task_plans.record_execution_outcome(record["plan_id"], record["task_id"], args.status)
    from scripts.workspace.task_ledger import upsert_task_record

    upsert_task_record(path, record)
    knowledge_trigger.on_task(record_store.RECORD_ROOT, record)
    return record


def ensure_audit_not_delivered(task_id: str, target: str) -> None:
    path, _ = read_record(task_id)
    if PRIVATE_STORAGE_ACTIVE and path.is_absolute() and not path.is_relative_to(ROOT):
        candidates = (
            private_review_receipt_path(task_id).relative_to(ROOT).as_posix(),
            private_review_receipt_archive_path(task_id).relative_to(ROOT).as_posix(),
        )
        delivered = None
        last_error: Exception | None = None
        for relative in candidates:
            try:
                delivered = json.loads(git_text(["show", f"{target}:{relative}"]))
                break
            except (RuntimeError, ValueError, json.JSONDecodeError) as error:
                last_error = error
        if delivered is None:
            raise last_error or ValueError("delivered private review receipt is missing")
        if delivered.get("task_id") != task_id:
            raise ValueError("delivered private review receipt has the wrong task id")
        if delivered.get("audit_close") is True:
            raise ValueError("audit closure already delivered for this TASK")
        return
    relative = path.relative_to(ROOT).as_posix()
    delivered = json.loads(git_text(["show", f"{target}:{relative}"]))
    if any(isinstance(note, dict) and note.get("kind") == "merge_review"
           and note.get("audit_close") and note.get("status") == "completed"
           for note in delivered.get("notes", [])):
        raise ValueError("audit closure already delivered for this TASK")


def private_record_snapshot(path: Path, commit: str | None = None) -> tuple[str, dict[str, Any]]:
    """Read the committed private baseline without exposing its contents in source Git."""
    def git(*arguments: str) -> str:
        result = subprocess.run(["git", "-C", str(path.parent), *arguments], capture_output=True,
                                text=True, encoding="utf-8", errors="replace", check=False)
        if result.returncode:
            raise ValueError("a committed private task baseline is required")
        return result.stdout.strip()

    repository = Path(git("rev-parse", "--show-toplevel")).resolve()
    from scripts.workspace.project_context import private_storage_root
    declared = private_storage_root(ROOT)
    if declared is None or repository != declared.resolve():
        raise ValueError("task baseline must belong to the declared private repository")
    try:
        relative = path.resolve().relative_to(repository).as_posix()
        baseline = commit or git("rev-parse", "HEAD")
        if not re.fullmatch(r"[0-9a-f]{40,64}", baseline):
            raise ValueError("invalid private baseline commit")
        git("merge-base", "--is-ancestor", baseline, "HEAD")
        value = json.loads(git("show", f"{baseline}:{relative}"))
        if not isinstance(value, dict):
            raise ValueError("invalid private baseline record")
        return baseline, value
    except (OSError, ValueError, json.JSONDecodeError) as error:
        raise ValueError("a committed private task baseline is required") from error


def private_audit_artifact_hashes(path: Path, record: dict[str, Any], baseline: str) -> dict[str, str]:
    """Require private audit artifacts to match the reviewed private commit."""
    from scripts.workspace import task_ledger, task_plans
    repository_result = subprocess.run(["git", "-C", str(path.parent), "rev-parse", "--show-toplevel"],
                                       capture_output=True, text=True, encoding="utf-8", check=False)
    if repository_result.returncode:
        raise ValueError("a committed private audit baseline is required")
    repository = Path(repository_result.stdout.strip()).resolve()
    from scripts.workspace.project_context import private_storage_root
    declared = private_storage_root(ROOT)
    if declared is None or repository != declared.resolve():
        raise ValueError("audit baseline must belong to the declared private repository")
    day = task_ledger.record_day(record)
    artifacts = {"ledger": task_ledger.DESTINATION / f"{day:%Y/%m/%d}.md"}
    if record.get("plan_id"):
        artifacts["plan"], _ = task_plans.read_plan(record["plan_id"])
    result = {}
    for label, artifact in artifacts.items():
        try:
            relative = artifact.resolve().relative_to(repository).as_posix()
            current = artifact.read_bytes()
        except (OSError, ValueError) as error:
            raise ValueError(f"private audit {label} is missing or outside the repository") from error
        committed = subprocess.run(["git", "-C", str(repository), "rev-parse", f"{baseline}:{relative}"],
                                   capture_output=True, check=False)
        current_blob = subprocess.run(["git", "-C", str(repository), "hash-object", f"--path={relative}", "--stdin"],
                                      input=current, capture_output=True, check=False)
        if committed.returncode or current_blob.returncode or committed.stdout.strip() != current_blob.stdout.strip():
            raise ValueError(f"private audit {label} does not match the committed baseline")
        result[label] = hashlib.sha256(current).hexdigest()
    return result


def private_review_receipt(task_id: str, note: dict[str, Any], record: dict[str, Any], baseline: str,
                           artifacts: dict[str, str] | None = None) -> dict[str, Any]:
    """Bind public Git evidence to a private review without publishing its contents."""
    encoded = json.dumps(note, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    record_encoded = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {"schema_version": "1.0", "task_id": task_id,
            "review_sha256": hashlib.sha256(encoded).hexdigest(),
            "record_sha256": hashlib.sha256(record_encoded).hexdigest(),
            "private_baseline_commit": baseline,
            "audit_artifact_sha256": artifacts or {},
            "audit_close": bool(note.get("audit_close"))}


def review_receipt_period(task_id: str) -> str:
    """Return the canonical YYYY-MM archive period derived from a TASK id."""
    if not TASK_ID.fullmatch(task_id):
        raise ValueError("invalid task id for review receipt")
    return f"{task_id[5:9]}-{task_id[9:11]}"


def private_review_receipt_path(task_id: str) -> Path:
    if not TASK_ID.fullmatch(task_id):
        raise ValueError("invalid task id for review receipt")
    return ROOT / "PROJECT_CONTEXT" / "tasks" / "review_receipts" / f"{task_id}.json"


def private_review_receipt_archive_path(task_id: str) -> Path:
    """Canonical period-archive path for a closed private review receipt."""
    period = review_receipt_period(task_id)
    return ROOT / "PROJECT_CONTEXT" / "tasks" / "review_receipts" / "archive" / period / f"{task_id}.json"


def find_private_review_receipt(task_id: str) -> Path | None:
    """Locate a review receipt in active storage first, then period archives."""
    active = private_review_receipt_path(task_id)
    if active.is_file():
        return active
    archived = private_review_receipt_archive_path(task_id)
    if archived.is_file():
        return archived
    archive_root = ROOT / "PROJECT_CONTEXT" / "tasks" / "review_receipts" / "archive"
    if archive_root.is_dir():
        matches = sorted(archive_root.glob(f"*/{task_id}.json"))
        if matches:
            return matches[0]
    return None


def list_active_review_receipts() -> list[Path]:
    """List only active (top-level, non-archived) private review receipts."""
    receipt_root = ROOT / "PROJECT_CONTEXT" / "tasks" / "review_receipts"
    if not receipt_root.is_dir():
        return []
    return sorted(p for p in receipt_root.glob("TASK-*.json") if p.is_file())


def write_receipt_atomically(path: Path, content: str) -> None:
    """Preserve an existing receipt if writing its replacement fails."""
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".receipt-", suffix=".tmp", delete=False) as stream:
            name = stream.name
            stream.write(content)
        os.replace(name, path)
    finally:
        if name is not None:
            Path(name).unlink(missing_ok=True)


def add_merge_review_note(args: argparse.Namespace) -> dict[str, Any]:
    path, record = read_record(args.task_id)
    original_record = json.loads(json.dumps(record, ensure_ascii=False))
    private_baseline = None
    private_artifacts = {}
    audit_close = getattr(args, "audit_close", False)
    if audit_close:
        if record.get("status") != "successful" or record.get("validation", {}).get("status") != "passed":
            raise ValueError("audit closure requires a successfully finalized, validated task")
        ensure_audit_not_delivered(args.task_id, args.target_branch)
    elif record.get("status") != "in_progress":
        raise ValueError("merge review notes require an active task record")
    if PRIVATE_STORAGE_ACTIVE and path.is_absolute() and not path.is_relative_to(ROOT):
        private_baseline, committed = private_record_snapshot(path)
        if committed != record:
            raise ValueError("a committed private task baseline matching the current record is required")
        if audit_close:
            private_artifacts = private_audit_artifact_hashes(path, record, private_baseline)
    if args.status == "skipped_user_approved" and not args.reason:
        raise ValueError("--reason is required when review is skipped")
    note = {
        "kind": "merge_review",
        "status": args.status,
        "source_branch": args.source_branch,
        "target_branch": args.target_branch,
        "strategy": args.strategy,
        "review_base": args.review_base,
        "reason": args.reason,
    }
    if args.status == "completed":
        commands = getattr(args, "validation_command", [])
        if not commands:
            raise ValueError("completed review requires --validation-command evidence")
        note.update({
            "source_commit": git_text(["rev-parse", args.source_branch]).strip(),
            "target_commit": git_text(["rev-parse", args.target_branch]).strip(),
            "validation": {"status": "passed", "commands": commands},
            "ready_tasks": sorted(set(getattr(args, "ready_task", []))),
            "audit_close": audit_close,
        })
    approver = getattr(args, "governance_approver", None)
    if approver:
        if args.status != "completed" or not getattr(args, "approval_evidence", None):
            raise ValueError("governance approval requires completed review and --approval-evidence")
        approving_task = getattr(args, "approver_record_id", None)
        if approver == "codex":
            from scripts.workspace.governance.actors import require_task_actor
            if not approving_task:
                raise ValueError("Codex approval requires --approver-record-id")
            require_task_actor(approving_task, "codex", "workspace_write")
        note["governance_approval"] = {
            "approver": approver, "record_id": approving_task,
            "evidence": args.approval_evidence,
            "scope": "integrate_and_publish",
            "source_commit": note["source_commit"], "target_commit": note["target_commit"],
        }
    record.setdefault("notes", []).append(note)
    errors = validate_record(record)
    if errors:
        raise ValueError("; ".join(errors))
    write_record(path, record)
    if PRIVATE_STORAGE_ACTIVE and path.is_absolute() and not path.is_relative_to(ROOT):
        try:
            receipt_path = private_review_receipt_path(args.task_id)
            receipt_path.parent.mkdir(parents=True, exist_ok=True)
            write_receipt_atomically(receipt_path, json.dumps(private_review_receipt(args.task_id, note, record, private_baseline, private_artifacts), indent=2) + "\n")
        except OSError:
            current = json.loads(path.read_text(encoding="utf-8"))
            if current == record:
                write_record(path, original_record)
            raise
    return record


def sync_ledger(args: argparse.Namespace) -> dict[str, Any]:
    """Backfill finalized records into the human-readable task ledger."""
    from scripts.workspace.task_ledger import sync_records

    synced = sync_records(task_id=args.task_id, day=args.date)
    return {"synced": synced, "count": len(synced)}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Manage structured workspace task outcome records."
    )
    sub = parser.add_subparsers(dest="action", required=True)
    def add_registration_arguments(command: argparse.ArgumentParser) -> None:
        command.add_argument("--task-type", required=True)
        command.add_argument("--operation", action="append", choices=sorted(OPERATIONS), required=True)
        command.add_argument("--started-at")
        command.add_argument("--tokens-estimated", type=int)
        command.add_argument("--bind", action="append", default=[], metavar="NAME=VALUE")
        command.add_argument("--plan-id")

    p = sub.add_parser("start", help="Allocate and register an active task record.")
    add_registration_arguments(p)
    p.add_argument("--owner-agent")
    p.add_argument("--owner-session")
    p = sub.add_parser("external-start", help="Register a workspace task initiated from an external workspace.")
    p.add_argument("--agent", required=True)
    p.add_argument("--client-root", required=True)
    add_registration_arguments(p)
    p = sub.add_parser("init", help="Register a caller-supplied task record id.")
    p.add_argument("task_id")
    p.add_argument("--task-type", required=True)
    p.add_argument("--operation", action="append", choices=sorted(OPERATIONS), required=True)
    p.add_argument("--started-at")
    p.add_argument("--tokens-estimated", type=int)
    p.add_argument("--bind", action="append", default=[], metavar="NAME=VALUE")
    p = sub.add_parser("require", help="Verify an active task registration for a write.")
    p.add_argument("task_id")
    p.add_argument("--operation", choices=sorted(OPERATIONS), required=True)
    p.add_argument("--task-type")
    p.add_argument("--bind", action="append", default=[], metavar="NAME=VALUE")
    p.add_argument("--external-client-root")
    p.add_argument("--agent")
    p = sub.add_parser("finalize")
    p.add_argument("task_id")
    p.add_argument("--status", choices=sorted(STATUSES - {"in_progress"}), required=True)
    p.add_argument("--validation", choices=sorted(VALIDATIONS), required=True)
    p.add_argument("--usability", choices=sorted(USABILITY), required=True)
    p.add_argument("--critical-event", action="store_true", help="Flag a major incident or architecture change.")
    p.add_argument("--writeback", choices=WRITEBACK_DECISIONS, required=True)
    p.add_argument("--writeback-detail", required=True,
                   help="Written destination, candidate lesson and evidence gap, or reason for none.")
    p.add_argument("--human-edit-rounds", type=int, required=True)
    p.add_argument("--command", action="append", default=[])
    p.add_argument("--ended-at")
    p.add_argument("--tokens-actual", type=int)
    p.add_argument("--currency-cost", type=float)
    p = sub.add_parser("update", help="Record progress or validation evidence for an active task.")
    p.add_argument("task_id")
    p.add_argument("--note", action="append", default=[])
    p.add_argument("--validation", choices=sorted(VALIDATIONS))
    p.add_argument("--command", action="append", default=[])
    p.add_argument("--evidence", action="append", default=[])
    p = sub.add_parser("report-usage", help="Write verified external-host usage into an active external task.")
    p.add_argument("task_id")
    p.add_argument("--agent", required=True)
    usage_input = p.add_mutually_exclusive_group(required=True)
    usage_input.add_argument("--usage-json")
    usage_input.add_argument("--usage-file")
    p = sub.add_parser("note-merge-review", help="Record merge review or a user-approved skip.")
    p.add_argument("task_id")
    p.add_argument("--status", choices=sorted(MERGE_REVIEW_STATUSES), required=True)
    p.add_argument("--source-branch", required=True)
    p.add_argument("--target-branch", default="main")
    p.add_argument("--strategy", choices=("ff-only", "merge-commit"), default="ff-only")
    p.add_argument("--review-base", default="main")
    p.add_argument("--reason")
    p.add_argument("--validation-command", action="append", default=[])
    p.add_argument("--ready-task", action="append", default=[], help="Other active TASK whose owner confirmed this complete batch is ready.")
    p.add_argument("--audit-close", action="store_true", help="Review only final audit files of a successfully finalized TASK.")
    p.add_argument("--governance-approver", choices=("codex", "user"))
    p.add_argument("--approval-evidence", help="Reference to the explicit approval of this exact batch.")
    p.add_argument("--approver-record-id", help="Active Codex-owned TASK for Codex approval.")
    p = sub.add_parser("show")
    p.add_argument("task_id")
    p = sub.add_parser("sync-ledger", help="Backfill finalized records into the task ledger.")
    p.add_argument("--task-id")
    p.add_argument("--date", help="ISO date (YYYY-MM-DD) for backfill")
    sub.add_parser("trigger").add_argument("mode", choices=("on", "off", "status"))
    p = sub.add_parser("knowledge-resolve", help="Record one review result for a claimed TASK.")
    p.add_argument("task_id")
    p.add_argument("--owner", required=True, help="Active maintenance TASK id")
    p.add_argument("--outcome", choices=knowledge_trigger.OUTCOMES, required=True)
    p.add_argument("--detail", required=True)
    sub.add_parser("knowledge-candidates", help="List lessons flagged at task completion.")
    sub.add_parser("summary")
    sub.add_parser("validate")
    args = parser.parse_args()
    try:
        if args.action == "start":
            output = start(args)
            review = knowledge_trigger.on_task(record_store.RECORD_ROOT, output, starting=True)
            if review:
                output["knowledge_review"] = review
        elif args.action == "external-start":
            output = external_start(args)
        elif args.action == "init":
            output = init(args)
        elif args.action == "require":
            if args.external_client_root:
                if not args.agent:
                    raise ValueError("--external-client-root requires --agent")
                active_external_registration(args.task_id, agent=args.agent, client_root=args.external_client_root)
            output = active_registration(args.task_id, args.operation, expected_task_type=args.task_type, expected_bindings=args.bind, allow_external_origin=bool(args.external_client_root))
            if args.agent and not args.external_client_root:
                from scripts.workspace.governance.actors import require_task_actor
                require_task_actor(args.task_id, args.agent, args.operation)
        elif args.action == "finalize":
            output = finalize(args)
        elif args.action == "update":
            output = update(args)
        elif args.action == "report-usage":
            output = report_usage(args)
        elif args.action == "note-merge-review":
            output = add_merge_review_note(args)
        elif args.action == "show":
            _, output = read_record(args.task_id)
        elif args.action == "sync-ledger":
            output = sync_ledger(args)
        elif args.action == "trigger":
            output = knowledge_trigger.control(record_store.RECORD_ROOT, args.mode)
        elif args.action == "knowledge-candidates":
            output = knowledge_trigger.annotate(record_store.RECORD_ROOT, knowledge_candidates(records()))
        elif args.action == "knowledge-resolve":
            active_registration(args.owner, "workspace_write")
            output = knowledge_trigger.resolve(record_store.RECORD_ROOT, args.task_id, args.owner,
                                               args.outcome, args.detail)
        elif args.action == "validate":
            failures = {
                item["task_id"]: validate_record(item)
                for item in records()
                if validate_record(item)
            }
            output = {"valid": not failures, "failures": failures, "records": len(records())}
            if failures:
                print(json.dumps(output, ensure_ascii=False, indent=2))
                return 1
        else:
            items = records()
            output = {
                "records": len(items),
                "in_progress": sum(item["status"] == "in_progress" for item in items),
                "successful": sum(item["status"] == "successful" for item in items),
                "validation_passed": sum(
                    item["validation"]["status"] == "passed" for item in items
                ),
                "token_estimated": sum(item["tokens"]["estimated"] or 0 for item in items),
                "token_actual": sum(item["tokens"]["actual"] or 0 for item in items),
                "usage_recorded": sum(item.get("usage", {}).get("status") == "recorded" for item in items),
                "usage_unavailable": sum(item.get("usage", {}).get("status") == "unavailable" for item in items),
            }
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, sqlite3.Error) as error:
        print(f"task records: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

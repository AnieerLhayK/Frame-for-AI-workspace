"""Workspace-local event queue. Keep derived state separate from signed TASKs."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import sys

from scripts.workspace import task_record_store


def on_task(root, record, *, starting=False):
    """A durable TASK must not appear to fail if its secondary queue is unavailable."""
    try:
        return claim(root, record) if starting else observe(root, record)
    except (sqlite3.Error, OSError, ValueError) as exc:
        print(f"knowledge trigger skipped {record['task_id']}: {exc}", file=sys.stderr)
        return None


@contextmanager
def transaction(root: Path, *, readonly=False):
    path = root / "knowledge-trigger.sqlite3"
    if readonly and not path.exists():
        yield None
        return
    target = path.resolve().as_uri() + "?mode=ro" if readonly else path
    with closing(sqlite3.connect(target, uri=readonly, timeout=2)) as db, db:
        db.row_factory = sqlite3.Row
        if readonly:
            db.execute("BEGIN")
            yield db
            return
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, enabled INTEGER)")
        db.execute("INSERT OR IGNORE INTO settings VALUES (1, 1)")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            task TEXT PRIMARY KEY, candidate INTEGER, engineering INTEGER, critical INTEGER,
            batch TEXT, outcome TEXT, detail TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS batches (
            id TEXT PRIMARY KEY, reason TEXT, owner TEXT, done INTEGER DEFAULT 0)""")
        db.execute("CREATE INDEX IF NOT EXISTS by_batch ON events(batch)")
        db.execute("CREATE INDEX IF NOT EXISTS pending ON batches(owner) WHERE done=0")
        yield db


def enabled(db):
    return bool(db.execute("SELECT enabled FROM settings WHERE id=1").fetchone()[0])


def counts(db):
    return db.execute("SELECT total(candidate), total(engineering) FROM events WHERE batch IS NULL").fetchone()


# Explicit routes prevent ordinary project work and knowledge review itself from claiming batches.
ENGINEERING = frozenset("""
    agent_registry_update agent_governance_update scripts_architecture_refactor
    change_scope_verification change_surface_planning context_resolution_tooling
    developer_interface_tooling failure_diagnostics_tooling governance_summary_tooling
    governance_workflow_simplification ignore_policy_update knowledge_interface_tooling
    platform_exposure platform_exposure_audit runtime_authorization_enforcement
    runtime_guard_update runtime_drift_fix shared_policy_update skill_architecture_update
    skill_bundle_release skill_lifecycle_tooling skill_metadata_update skill_release_packaging
    source_of_truth_dedup startup_context_optimization task_record_storage_refactor
    task_outcome_records task_registry_update workspace_developer_experience
    workspace_health_tooling workspace_launcher_tooling workspace_portability_repair
    agent_income_maintenance github_ci_governance ci_agent_qualification
""".split())


def observe(root, record):
    with transaction(root) as db:
        db.execute("UPDATE batches SET owner=NULL WHERE owner=? AND done=0", (record["task_id"],))
        if not enabled(db):
            return
        task = record["task_id"]
        candidate = record.get("knowledge_writeback", {}).get("decision") == "candidate"
        engineering = record.get("task_type") in ENGINEERING and record["status"] == "successful"
        critical = record.get("critical_event", False)
        if not (candidate or engineering or critical):
            return
        inserted = db.execute("INSERT OR IGNORE INTO events(task,candidate,engineering,critical) VALUES (?,?,?,?)",
                              (task, candidate, engineering, critical))
        if not inserted.rowcount:
            return
        candidates, tasks = counts(db)
        reason = "candidates" if candidates >= 5 else "engineering_tasks" if tasks >= 20 else None
        if critical:
            reason = "critical_event"
        if reason:
            db.execute("INSERT INTO batches(id,reason) VALUES (?,?)", (task, reason))
            db.execute("UPDATE events SET batch=? WHERE batch IS NULL", (task,))


def claim(root, record):
    if record.get("task_type") not in ENGINEERING or "workspace_write" not in record["registration"]["operations"]:
        return None
    with transaction(root) as db:
        if not enabled(db):
            return None
        # A queue outage during finalize can leave an owner whose TASK has already ended.
        owners = db.execute("SELECT owner FROM batches WHERE done=0 AND owner IS NOT NULL").fetchall()
        for row in owners:
            owner = row["owner"]
            if not task_record_store.TASK_ID.fullmatch(owner):
                continue
            try:
                _, saved = task_record_store.read_record(owner)
            except (ValueError, OSError):
                continue
            if saved.get("status") in {"successful", "failed", "cancelled"}:
                db.execute("UPDATE batches SET owner=NULL WHERE owner=? AND done=0", (owner,))
        batch = db.execute("SELECT id,reason FROM batches WHERE done=0 AND owner IS NULL ORDER BY rowid LIMIT 1").fetchone()
        if batch is None:
            return None
        db.execute("UPDATE batches SET owner=? WHERE id=?", (record["task_id"], batch["id"]))
        tasks = db.execute("SELECT task FROM events WHERE batch=? AND outcome IS NULL ORDER BY rowid", (batch["id"],))
        return {**dict(batch), "tasks": [row[0] for row in tasks],
                "instruction": "Review these TASKs now. Use workspace_engineering_knowledge for knowledge writes. "
                               "Record each decision with workspace records knowledge-resolve before closing."}


OUTCOMES = ("written", "covered", "waiting", "dismissed")


def resolve(root, task, owner, outcome, detail):
    if not detail.strip() or len(detail) > 1000 or not detail.isprintable():
        raise ValueError("provide a short destination or review reason")
    with transaction(root) as db:
        row = db.execute("""SELECT batch FROM events JOIN batches ON batch=id
                            WHERE task=? AND owner=? AND done=0 AND outcome IS NULL""", (task, owner)).fetchone()
        if not enabled(db) or row is None:
            raise ValueError("review paused, already processed, or not assigned to this owner")
        db.execute("UPDATE events SET outcome=?,detail=? WHERE task=?", (outcome, detail.strip(), task))
        remaining = db.execute("SELECT count(*) FROM events WHERE batch=? AND outcome IS NULL", (row[0],)).fetchone()[0]
        if not remaining:
            db.execute("UPDATE batches SET done=1 WHERE id=?", (row[0],))
        return {"task_id": task, "outcome": outcome, "remaining": remaining}


def annotate(root, items):
    if not items:
        return items
    with transaction(root, readonly=True) as db:
        if db is None:
            return items
        results = {row["task"]: dict(row) for row in db.execute(
            "SELECT task,batch,outcome,detail FROM events WHERE candidate=1 AND outcome IS NOT NULL")}
    for item in items:
        if item["task_id"] in results:
            item["review"] = results[item["task_id"]]
    return items


def control(root, mode):
    with transaction(root, readonly=mode == "status") as db:
        if db is None:
            return {"enabled": True, "candidates": 0, "engineering_tasks": 0, "pending": []}
        if mode != "status":
            db.execute("UPDATE settings SET enabled=?", (mode == "on",))
            if mode == "off":
                db.execute("UPDATE batches SET owner=NULL WHERE done=0")
                db.execute("DELETE FROM events WHERE batch IS NULL")
        candidates, tasks = counts(db)
        pending = db.execute("SELECT id,reason,owner FROM batches WHERE done=0 ORDER BY rowid")
        return {"enabled": enabled(db), "candidates": int(candidates), "engineering_tasks": int(tasks),
                "pending": [dict(row) for row in pending]}

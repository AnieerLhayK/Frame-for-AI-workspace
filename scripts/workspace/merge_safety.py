#!/usr/bin/env python3
"""Conservative, read-only Git merge preflight.

It proves only path-disjoint changes safe to continue.  Any overlapping path,
rename, deletion, or structured record/config change is a STOP for a human
owner; this module never performs a merge or fabricates semantic intent.
"""
from __future__ import annotations
import argparse, json, subprocess
from pathlib import Path

from scripts.workspace.runtime import WORKSPACE_ROOT as ROOT
from scripts.workspace.governance.actors import require_task_actor
from scripts.workspace.governance.configuration import load_manifest, load_yaml
from scripts.workspace.governance.integration import check_delivery_access
from scripts.workspace.task_records import active_registration, read_record, records, validate_record
STRUCTURED = (".json", ".yaml", ".yml")
POLICY_PATH = ROOT / "shared" / "governance" / "agent_governance.yaml"

def git(*args: str) -> str:
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)
    if result.returncode: raise RuntimeError(result.stderr.strip() or "git command failed")
    return result.stdout.strip()


def git_returncode(*args: str) -> int:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False).returncode

def changes(base: str, tip: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in git("diff", "--name-status", "--find-renames", base, tip).splitlines():
        parts = line.split("\t"); status = parts[0]
        if status.startswith(("R", "C")) and len(parts) == 3:
            result[parts[1]] = status; result[parts[2]] = status
        elif len(parts) >= 2: result[parts[1]] = status
    return result

def assess(base_ref: str, head_ref: str, target_ref: str) -> dict:
    ancestor = git("merge-base", head_ref, target_ref)
    left, right = changes(ancestor, head_ref), changes(ancestor, target_ref)
    overlaps = sorted(set(left) & set(right))
    findings = []
    for path in overlaps:
        category = "structured_object" if path.endswith(STRUCTURED) else "path_overlap"
        if "/task_records/" in f"/{path}" or "/task_ledger/" in f"/{path}": category = "task_record_overlap"
        if left[path].startswith(("R", "D")) or right[path].startswith(("R", "D")): category = "move_delete_overlap"
        findings.append({"path": path, "category": category, "left_status": left[path], "right_status": right[path], "action": "STOP_HUMAN_ARBITRATION"})
    status = "SAFE_TO_CONTINUE" if not findings else "STOP"
    return {"status": status, "base": ancestor, "head": head_ref, "target": target_ref, "left_changes": sorted(left), "right_changes": sorted(right), "findings": findings, "rollback": "No mutation performed; discard the isolated worktree or branch to abandon the proposed merge.", "validation": ["git diff --check after an actual merge", "workspace workflow check <task-id>", "run affected routed validators"]}


def merge_review_note(record_id: str, source: str, target: str, strategy: str) -> dict | None:
    _, record = read_record(record_id)
    for note in reversed(record.get("notes", [])):
        if not isinstance(note, dict) or note.get("kind") != "merge_review":
            continue
        if (
            note.get("source_branch") == source
            and note.get("target_branch") == target
            and note.get("strategy") == strategy
        ):
            return note
    return None


def review_coverage(record_id: str, note: dict, source: str, target: str) -> dict:
    """Accept exact commits or one mechanically checked receipt-only commit.

    A record cannot embed its own commit hash. The single receipt commit may
    only append this note to the active record; it cannot change reviewed code.
    """
    source_tip, target_tip = git("rev-parse", source), git("rev-parse", target)
    if note.get("status") != "completed":
        raise ValueError("automatic integration requires completed code-review")
    validation = note.get("validation", {})
    if validation.get("status") != "passed" or not validation.get("commands"):
        raise ValueError("review is missing passed validation evidence")
    if note.get("target_commit") != target_tip:
        raise ValueError("review target changed; review and validate again")
    reviewed = note.get("source_commit")
    if not reviewed:
        raise ValueError("review is missing source commit")
    record_path, private_record = read_record(record_id)
    from scripts.workspace import task_records
    if task_records.PRIVATE_STORAGE_ACTIVE and record_path.is_absolute() and not record_path.is_relative_to(ROOT):
        from scripts.workspace.task_records import (
            private_audit_artifact_hashes,
            private_record_snapshot,
            private_review_receipt,
            private_review_receipt_archive_path,
            private_review_receipt_path,
        )
        relative = private_review_receipt_path(record_id).relative_to(ROOT).as_posix()
        if source_tip != reviewed:
            if git("rev-list", "--parents", "-n", "1", source_tip).split() != [source_tip, reviewed]:
                raise ValueError("review source changed; review and validate again")
            if git("diff", "--name-only", reviewed, source_tip).splitlines() != [relative]:
                raise ValueError("changes after review are not a single receipt-only commit")
        receipt = None
        candidates = [relative]
        if source_tip == reviewed:
            candidates.append(private_review_receipt_archive_path(record_id).relative_to(ROOT).as_posix())
        last_error = None
        for candidate in candidates:
            try:
                receipt = json.loads(git("show", f"{source_tip}:{candidate}"))
                break
            except (RuntimeError, json.JSONDecodeError) as error:
                last_error = error
        if receipt is None:
            raise ValueError("private review receipt is missing or invalid") from last_error
        baseline = receipt.get("private_baseline_commit") if isinstance(receipt, dict) else None
        if not isinstance(baseline, str):
            raise ValueError("private review receipt is missing its committed baseline")
        _, previous = private_record_snapshot(record_path, baseline)
        expected_previous = dict(private_record)
        expected_previous["notes"] = list(private_record.get("notes", []))
        if not expected_previous["notes"] or expected_previous["notes"].pop() != note or previous != expected_previous:
            raise ValueError("private review changed more than its review note")
        artifacts = private_audit_artifact_hashes(record_path, private_record, baseline) if note.get("audit_close") else {}
        if receipt != private_review_receipt(record_id, note, private_record, baseline, artifacts):
            raise ValueError("private review receipt does not match the review")
        return {"source_commit": source_tip, "target_commit": target_tip, "reviewed_commit": reviewed}
    if source_tip != reviewed:
        if git("rev-list", "--parents", "-n", "1", source_tip).split() != [source_tip, reviewed]:
            raise ValueError("review source changed; review and validate again")
        path, _ = read_record(record_id)
        relative = path.relative_to(ROOT).as_posix()
        if git("diff", "--name-only", reviewed, source_tip).splitlines() != [relative]:
            raise ValueError("changes after review are not a single receipt-only commit")
        before = json.loads(git("show", f"{reviewed}:{relative}"))
        after = json.loads(git("show", f"{source_tip}:{relative}"))
        before.setdefault("notes", []).append(note)
        if before != after:
            raise ValueError("receipt commit changed more than the review note")
    return {"source_commit": source_tip, "target_commit": target_tip, "reviewed_commit": reviewed}


def audit_paths(record_id: str) -> set[str]:
    """The only paths a successful TASK may change during final closure."""
    from scripts.workspace import task_ledger, task_plans
    path, record = read_record(record_id)
    if validate_record(record) or record.get("status") != "successful" or record.get("validation", {}).get("status") != "passed":
        raise ValueError("audit closure requires a successfully finalized, validated task")
    day = task_ledger.record_day(record)
    from scripts.workspace import task_records
    if not task_records.PRIVATE_STORAGE_ACTIVE or path.is_relative_to(ROOT):
        allowed = {path.relative_to(ROOT).as_posix(),
                   (task_ledger.DESTINATION / f"{day:%Y/%m/%d}.md").relative_to(ROOT).as_posix()}
    else:
        from scripts.workspace.task_records import private_review_receipt_path
        allowed = {private_review_receipt_path(record_id).relative_to(ROOT).as_posix()}
    if record.get("plan_id"):
        plan_path, plan = task_plans.read_plan(record["plan_id"])
        if plan.get("status") != "completed" or record_id not in plan.get("execution_task_ids", []):
            raise ValueError("audit closure plan is not completed and linked")
        if plan_path.is_relative_to(ROOT):
            allowed.add(plan_path.relative_to(ROOT).as_posix())
    return allowed


def audit_closure_scope(record_id: str, source: str, target: str) -> None:
    """Permit a finite final audit batch, never a new source development batch."""
    from scripts.workspace.task_records import ensure_audit_not_delivered
    ensure_audit_not_delivered(record_id, target)
    allowed = audit_paths(record_id)
    changed = set(git("diff", "--name-only", f"{target}...{source}").splitlines())
    if not changed or changed - allowed:
        raise ValueError("audit closure may change only this TASK, its linked PLAN and day ledger")


def audit_worktree_scope(record_id: str, *, allow_integrated: bool = False) -> None:
    """Shared runtime gate for staging the finite audit or pushing its receipt."""
    from scripts.workspace.task_records import ensure_audit_not_delivered
    allowed = audit_paths(record_id)
    if allow_integrated and git("rev-parse", "dev") == git("rev-parse", "main"):
        note = merge_review_note(record_id, "dev", "main", "ff-only")
        if not note or not note.get("audit_close"):
            raise ValueError("integrated audit push requires an audit-close receipt")
        review_coverage(record_id, note, "HEAD", note["target_commit"])
        changed = set(git("diff", "--name-only", "--no-renames", note["target_commit"], "HEAD").splitlines())
        if git("status", "--porcelain"):
            raise ValueError("integrated audit push requires a clean tree")
    else:
        ensure_audit_not_delivered(record_id, "main")
        changed = set(git("diff", "--name-only", "--no-renames", "main").splitlines())
        changed.update(git("diff", "--cached", "--name-only", "--no-renames", "main").splitlines())
        changed.update(git("ls-files", "--others", "--exclude-standard").splitlines())
    if not changed or changed - allowed:
        raise ValueError("audit closure may change only this TASK, its linked PLAN and day ledger")


def delivery_access(policy: dict, manifest: dict, agent: str, note: dict) -> dict:
    # No rename folding: both the removed and added names affect authority.
    paths = git("diff", "--name-only", "--no-renames", note["target_commit"], note["source_commit"]).splitlines()
    return check_delivery_access(policy, manifest, agent_name=agent, paths=paths, note=note)


def publication_access(policy: dict, manifest: dict, agent: str, record_id: str, *, require_remote: bool = True) -> dict:
    """Validate the integrated source using the original pre-integration target."""
    if git("status", "--porcelain"):
        raise ValueError("publication requires a clean reviewed source tree")
    head = git("rev-parse", "HEAD")
    if head != git("rev-parse", "main") or (require_remote and head != git("rev-parse", "origin/main")):
        raise ValueError("publication requires HEAD = main = origin/main")
    note = merge_review_note(record_id, "dev", "main", "ff-only")
    if not note or (require_remote and note.get("audit_close")):
        raise ValueError("publication requires the source batch review")
    review_coverage(record_id, note, "HEAD", note["target_commit"])
    return delivery_access(policy, manifest, agent, note)


def governed_assess(source: str, target: str, *, agent: str | None, record_id: str | None, strategy: str) -> dict:
    policy = load_yaml(POLICY_PATH)
    governance = policy.get("git_branch_governance", {})
    allowed_strategies = set(governance.get("allowed_one_shot_strategies", []))
    payload = assess("", source, target)
    findings = list(payload["findings"])
    errors: list[str] = []
    review = {
        "required": True,
        "command": f"code-review {target}",
        "comparison": f"git diff {target}...{source}",
        "status": "REVIEW_REQUIRED",
    }
    if strategy not in allowed_strategies:
        errors.append(f"strategy {strategy} is not permitted")
    if target != governance.get("integration_branch", "main"):
        errors.append(f"managed integration target must be {governance.get('integration_branch', 'main')}")
    if source != governance.get("development_branch", "dev"):
        errors.append("managed integration source must be the development branch")
    if not agent or not record_id:
        errors.append("--agent and --record-id are required for managed integration")
    if git("status", "--porcelain"):
        errors.append("working tree must be clean before merge preflight")
    if strategy == "ff-only" and git_returncode("merge-base", "--is-ancestor", target, source) != 0:
        errors.append(f"{target} is not an ancestor of {source}; ff-only is impossible")
    if record_id:
        try:
            note = merge_review_note(record_id, source, target, strategy)
            if note is None:
                raise ValueError("merge review note is missing")
            if note.get("audit_close"):
                audit_closure_scope(record_id, source, target)
            else:
                active_registration(record_id, "workspace_write")
                if agent:
                    require_task_actor(record_id, agent, "workspace_write")
            if agent and note.get("audit_close"):
                _, closing_record = read_record(record_id)
                if closing_record.get("owner", {}).get("agent") != agent:
                    raise ValueError("audit closure requires the TASK owner")
            unfinished = [r["task_id"] for r in records()
                          if r["task_id"] != record_id and r.get("status") == "in_progress"
                          and "workspace_write" in r.get("registration", {}).get("operations", [])
                          and r["task_id"] not in note.get("ready_tasks", [])]
            if unfinished:
                raise ValueError("other development tasks are unfinished: " + ", ".join(unfinished))
            review.update(review_coverage(record_id, note, source, target))
            if agent:
                access = delivery_access(policy, load_manifest(), agent, note)
                if access["status"] != "ALLOW":
                    raise ValueError(access["reason"])
            review.update({"status": note["status"], "note": note})
        except (ValueError, RuntimeError) as error:
            errors.append(str(error))
    if errors:
        payload["status"] = "STOP"
    payload.update({"strategy": strategy, "agent": agent, "task_record": record_id, "review": review, "errors": errors})
    return payload

def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only conservative merge preflight.")
    parser.add_argument("target", help="Branch, tag, or commit proposed for merge.")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--agent")
    parser.add_argument("--record-id")
    parser.add_argument("--strategy", choices=("ff-only", "merge-commit"), default="ff-only")
    parser.add_argument("--for-push", action="store_true", help="Also accept the exact already-integrated reviewed batch.")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args()
    try:
        if args.for_push and git("rev-parse", args.head) == git("rev-parse", args.target):
            _, record = read_record(args.record_id)
            if record.get("owner", {}).get("agent") != args.agent:
                raise ValueError("push requires the TASK owner")
            access = publication_access(load_yaml(POLICY_PATH), load_manifest(), args.agent, args.record_id, require_remote=False)
            payload = {"status": "SAFE_TO_CONTINUE" if access["status"] == "ALLOW" else "STOP", "errors": [] if access["status"] == "ALLOW" else [access["reason"]]}
        else:
            payload = governed_assess(args.head, args.target, agent=args.agent, record_id=args.record_id, strategy=args.strategy)
    except (RuntimeError, ValueError) as error: payload = {"status": "ERROR", "error": str(error)}
    if args.format == "json": print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Merge preflight: {payload['status']}")
        for item in payload.get("findings", []): print(f"STOP {item['category']}: {item['path']}")
        for error in payload.get("errors", []): print(f"STOP {error}")
        review = payload.get("review", {})
        print(f"Code review: {review.get('status')} ({review.get('comparison', '')})")
    return 0 if payload["status"] == "SAFE_TO_CONTINUE" else 1
if __name__ == "__main__": raise SystemExit(main())

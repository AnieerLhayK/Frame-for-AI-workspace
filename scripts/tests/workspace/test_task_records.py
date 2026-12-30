from __future__ import annotations
from scripts.workspace import task_record_store

import tempfile
import unittest
import subprocess
import shutil
import json
import hashlib
import io
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts.workspace import task_ledger, task_records


class TriggerTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # Trigger events must not depend on the publisher's partially populated
        # Git index. Exercise actual baseline capture in a clean, isolated repo.
        source = root / "source"
        source.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "dev"], cwd=source, check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-q", "--allow-empty", "-m", "baseline"], cwd=source, check=True)
        self.enterContext(patch.object(task_records, "ROOT", source))
        self.enterContext(patch.object(task_record_store, "RECORD_ROOT", root))
        self.enterContext(patch.object(task_ledger, "DESTINATION", root / "ledger"))

    def cli(self, *args):
        from scripts.workspace import workspace_cli
        if not hasattr(self, "parser"):
            self.parser = workspace_cli.build_parser()
        command = self.parser.parse_args(args)
        argv = workspace_cli.COMMANDS[command.command](command)
        with patch.object(sys, "argv", argv[2:]), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(task_records.main(), 0)
            return json.loads(out.getvalue())

    def trigger(self, *args):
        return self.cli("knowledge", "trigger", *args)

    def test_switch_persists(self):
        self.assertTrue(self.trigger("status")["enabled"])
        self.trigger("off")
        self.assertFalse(self.trigger("status")["enabled"])
        self.trigger("on")
        self.assertTrue(self.trigger("status")["enabled"])


    def start(self, route="task_outcome_records"):
        return self.cli("records", "start", "--task-type", route, "--operation", "workspace_write",
                        "--tokens-estimated", "1", "--owner-agent", "codex", "--owner-session", "test")

    def finish(self, record, decision="candidate", *extra):
        return self.cli("records", "finalize", record["task_id"], "--status", "successful",
                        "--validation", "passed", "--usability", "usable", "--human-edit-rounds", "0",
                        "--writeback", decision, "--writeback-detail", "Migration needs replication", *extra)

    def test_five_candidates_freeze_a_batch_and_pause_skips_new_events(self):
        for _ in range(4):
            self.finish(self.seed())
        self.assertEqual(self.trigger("on")["candidates"], 4)
        self.assertFalse(self.trigger("status")["pending"])
        self.finish(self.start())
        batch = self.trigger("status")["pending"]
        self.assertEqual(len(batch), 1)
        self.trigger("off")
        self.finish(self.start(), "candidate", "--critical-event")
        self.assertEqual(self.trigger("on")["pending"], batch)
        self.assertEqual(self.trigger("status")["candidates"], 0)
        self.assertEqual(len(self.cli("records", "knowledge-candidates")), 6)

    def seed(self, route="task_outcome_records"):
        self.seq = getattr(self, "seq", 0) + 1
        item = task_records.initial_record(
            f"TASK-20260101-{self.seq:03}", task_type=route, started_at="2026-01-01T00:00:00Z",
            tokens_estimated=1, operations=["workspace_write"])
        task_records.create_record(task_records.record_path(item["task_id"], item["started_at"]), item)
        return item

    def test_twenty_engineering_tasks(self):
        self.finish(self.seed("ai_workbench_development"), "none")
        for _ in range(19):
            self.finish(self.seed(), "none")
        self.assertEqual(self.trigger("status")["engineering_tasks"], 19)
        self.finish(self.seed("skill_metadata_update"), "none")
        self.assertEqual(self.trigger("status")["pending"][0]["reason"], "engineering_tasks")

    def test_critical(self):
        task = self.finish(self.seed(), "none", "--critical-event")
        self.assertTrue(task["critical_event"])
        self.assertEqual(self.trigger("status")["pending"][0]["reason"], "critical_event")

    def test_claim(self):
        source = self.finish(self.seed(), "candidate", "--critical-event")
        self.trigger("off")
        self.assertNotIn("knowledge_review", self.start())
        self.trigger("on")
        self.assertNotIn("knowledge_review", self.start("ai_workbench_development"))
        owner = self.start()
        self.assertEqual(owner["knowledge_review"]["tasks"], [source["task_id"]])
        self.assertNotIn("knowledge_review", self.start())
        self.finish(owner, "none")
        self.assertEqual(self.start()["knowledge_review"]["id"], source["task_id"])

    def test_resolve(self):
        outcomes = ["written", "covered", "waiting", "dismissed", "covered"]
        ids = [self.finish(self.seed())["task_id"] for _ in outcomes]
        owner = self.start()["task_id"]
        for task, outcome in zip(ids, outcomes):
            self.cli("records", "knowledge-resolve", task, "--owner", owner,
                     "--outcome", outcome, "--detail", "Reviewed migration evidence")
        with patch("sys.stderr", io.StringIO()) as err:
            with patch.object(sys, "argv", ["records", "knowledge-resolve", ids[0], "--owner", owner,
                                          "--outcome", "dismissed", "--detail", "Duplicate"]):
                self.assertEqual(task_records.main(), 2)
            self.assertIn("already processed", err.getvalue())
        self.assertEqual(self.trigger("status")["pending"], [])
        items = self.cli("records", "knowledge-candidates")
        self.assertEqual({x["task_id"]: x["review"]["outcome"] for x in items}, dict(zip(ids, outcomes)))
        self.assertEqual(self.trigger("status")["candidates"], 0)
        self.assertNotIn("knowledge_review", self.start())

    def test_storage_failure(self):
        (task_record_store.RECORD_ROOT / "knowledge-trigger.sqlite3").mkdir()
        with patch("sys.stderr", io.StringIO()) as err:
            task = self.start()
            self.finish(task)
            self.assertEqual(self.cli("records", "show", task["task_id"])["status"], "successful")
            self.assertIn("knowledge trigger", err.getvalue())

    def test_pause_during_review(self):
        tasks = [self.finish(self.seed())["task_id"] for _ in range(5)]
        first = self.start()["task_id"]
        self.cli("records", "knowledge-resolve", tasks[0], "--owner", first,
                 "--outcome", "waiting", "--detail", "Await another migration")
        self.trigger("off")
        self.trigger("on")
        self.assertEqual(self.start()["knowledge_review"]["tasks"], tasks[1:])

    def test_recover_after_failed_release(self):
        source = self.finish(self.seed(), "candidate", "--critical-event")
        owner = self.start()
        database = task_record_store.RECORD_ROOT / "knowledge-trigger.sqlite3"
        backup = database.with_suffix(".bak")
        database.rename(backup)
        database.mkdir()
        with patch("sys.stderr", io.StringIO()):
            self.finish(owner, "none")
        database.rmdir()
        backup.rename(database)
        self.assertEqual(self.start()["knowledge_review"]["tasks"], [source["task_id"]])

    def test_read_during_write(self):
        import sqlite3
        from contextlib import closing

        self.trigger("off")
        self.finish(self.seed())
        with closing(sqlite3.connect(task_record_store.RECORD_ROOT / "knowledge-trigger.sqlite3")) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.assertFalse(self.trigger("status")["enabled"])
            self.assertEqual(len(self.cli("records", "knowledge-candidates")), 1)

class TaskRecordsTests(unittest.TestCase):
    def test_failed_receipt_replace_preserves_existing_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / "receipt.json"
            receipt.write_text("previous receipt", encoding="utf-8")
            with patch("scripts.workspace.task_records.os.replace", side_effect=OSError("disk failure")):
                with self.assertRaisesRegex(OSError, "disk failure"):
                    task_records.write_receipt_atomically(receipt, "replacement")
            self.assertEqual(receipt.read_text(encoding="utf-8"), "previous receipt")
            self.assertEqual(list(Path(directory).iterdir()), [receipt])

    def test_private_review_rejects_nested_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory) / "private"
            nested = private / "records" / "tasks"
            nested.mkdir(parents=True)
            subprocess.run(["git", "init"], cwd=nested, capture_output=True, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=nested, capture_output=True, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=nested, capture_output=True, check=True)
            record = nested / "TASK-20261129-777.json"
            record.write_text('{"task_id":"TASK-20261129-777"}', encoding="utf-8")
            subprocess.run(["git", "add", record.name], cwd=nested, capture_output=True, check=True)
            subprocess.run(["git", "commit", "-m", "nested"], cwd=nested, capture_output=True, check=True)
            with patch("scripts.workspace.project_context.private_storage_root", return_value=private):
                with self.assertRaisesRegex(ValueError, "declared private"):
                    task_records.private_record_snapshot(record)

    def test_cli_reads_tasks_and_plans_from_manifest_private_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "workspace"
            private = Path(directory) / "private"
            package = root / "scripts" / "workspace"
            package.mkdir(parents=True)
            (root / "scripts" / "__init__.py").write_text("", encoding="utf-8")
            (package / "__init__.py").write_text("", encoding="utf-8")
            source = Path(task_records.__file__).parent
            (package / "tasks").mkdir()
            for module in ("usage.py", "knowledge_trigger.py"):
                shutil.copyfile(source / "tasks" / module, package / "tasks" / module)
            for name in ("runtime.py", "project_context.py", "task_record_store.py", "task_records.py", "task_plans.py", "task_ledger.py"):
                shutil.copyfile(source / name, package / name)
            (root / "workspace_manifest.yaml").write_text(json.dumps({
                "runtime_roots": {"workspace_private": str(private)},
                "private_storage": {"active": True},
            }), encoding="utf-8")
            task_dir = private / "records" / "tasks" / "2026" / "11" / "29"
            plan_dir = private / "records" / "plans" / "2026" / "11" / "29"
            task_dir.mkdir(parents=True)
            plan_dir.mkdir(parents=True)
            record = task_records.initial_record("TASK-20261129-777", task_type="demo",
                       started_at="2026-11-29T00:00:00Z", tokens_estimated=1,
                       operations=["workspace_write"])
            (task_dir / "TASK-20261129-777.json").write_text(json.dumps(record), encoding="utf-8")
            (plan_dir / "PLAN-20261129-777.json").write_text(json.dumps({"plan_id": "PLAN-20261129-777"}), encoding="utf-8")
            for module, record_id in (("task_records", "TASK-20261129-777"), ("task_plans", "PLAN-20261129-777")):
                result = subprocess.run([sys.executable, "-m", f"scripts.workspace.{module}", "show", record_id],
                                        cwd=root, capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(record_id, result.stdout)
            source_ledger = root / "PROJECT_CONTEXT" / "tasks" / "ledger"
            source_ledger.mkdir(parents=True)
            (source_ledger / "migration_receipt.yaml").write_text(yaml.safe_dump({
                "schema_version": "1.0", "source_commit": "old", "source_blob": "old",
                "source_sha256": "old", "source_path": "old", "task_ids": ["TASK-20261129-777"],
            }), encoding="utf-8")
            ledger = private / "ledgers" / "tasks" / "2026" / "11"
            ledger.mkdir(parents=True)
            (ledger / "29.md").write_text("# Ledger\n\n### TASK-20261129-777 - example\n", encoding="utf-8")
            result = subprocess.run([sys.executable, "-m", "scripts.workspace.task_ledger", "validate"],
                                    cwd=root, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            # Exercise rollback in an isolated workspace using the current private copies.
            legacy_records = root / "PROJECT_CONTEXT/tasks/records/2026/11/29"
            legacy_records.mkdir(parents=True)
            for source_file in (task_dir / "TASK-20261129-777.json", plan_dir / "PLAN-20261129-777.json"):
                shutil.copyfile(source_file, legacy_records / source_file.name)
                self.assertEqual(source_file.read_bytes(), (legacy_records / source_file.name).read_bytes())
            legacy_ledger = source_ledger / "2026/11/29.md"
            legacy_ledger.parent.mkdir(parents=True)
            shutil.copyfile(ledger / "29.md", legacy_ledger)
            self.assertEqual((ledger / "29.md").read_bytes(), legacy_ledger.read_bytes())
            (root / "workspace_manifest.yaml").write_text(json.dumps({"private_storage": {"active": False}}), encoding="utf-8")
            for module, arguments in (("task_records", ["show", "TASK-20261129-777"]),
                                      ("task_plans", ["show", "PLAN-20261129-777"]),
                                      ("task_ledger", ["validate"])):
                result = subprocess.run([sys.executable, "-m", f"scripts.workspace.{module}", *arguments],
                                        cwd=root, capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            (root / "workspace_manifest.yaml").write_text(json.dumps({
                "runtime_roots": {"workspace_private": str(private)}, "private_storage": {"active": True},
            }), encoding="utf-8")
            subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
            evidence = private / "evidence" / "ledger"
            evidence.mkdir(parents=True)
            original = b"independent historical ledger evidence\n"
            (evidence / "pre-migration.md").write_bytes(original)
            (source_ledger / "migration_receipt.yaml").write_text(yaml.safe_dump({
                "schema_version": "1.0", "source_commit": "old", "source_blob": "0" * 40,
                "source_sha256": hashlib.sha256(original).hexdigest(), "source_path": "old",
                "task_ids": ["TASK-20261129-777"],
            }), encoding="utf-8")
            result = subprocess.run([sys.executable, "-m", "scripts.workspace.task_ledger", "validate"],
                                    cwd=root, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            (evidence / "pre-migration.md").write_bytes(b"altered")
            result = subprocess.run([sys.executable, "-m", "scripts.workspace.task_ledger", "validate"],
                                    cwd=root, capture_output=True, text=True, encoding="utf-8")
            self.assertNotEqual(result.returncode, 0)
            (root / "workspace_manifest.yaml").write_text(json.dumps({
                "runtime_roots": {"workspace_private": str(private)},
                "private_storage": {"active": "yes"},
            }), encoding="utf-8")
            result = subprocess.run([sys.executable, "-m", "scripts.workspace.task_records", "validate"],
                                    cwd=root, capture_output=True, text=True, encoding="utf-8")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("active must be a boolean", result.stderr)
            (root / "workspace_manifest.yaml").write_text(json.dumps({
                "runtime_roots": {"workspace_private": str(root / "private")},
                "private_storage": {"active": True},
            }), encoding="utf-8")
            result = subprocess.run([sys.executable, "-m", "scripts.workspace.task_records", "validate"],
                                    cwd=root, capture_output=True, text=True, encoding="utf-8")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("outside", result.stderr)

    def test_cli_reports_missing_record_store(self):
        from contextlib import redirect_stderr

        with tempfile.TemporaryDirectory() as directory, \
             patch.object(task_record_store, "RECORD_ROOT", Path(directory) / "missing"), \
             patch.object(sys, "argv", ["task_records", "validate"]):
            error = io.StringIO()
            with redirect_stderr(error):
                self.assertEqual(task_records.main(), 2)
            self.assertIn("task record store", error.getvalue().lower())
            self.assertIn("missing", error.getvalue().lower())

    def test_cli_reports_missing_store_when_authorizing(self):
        from contextlib import redirect_stderr

        arguments = ["task_records", "require", "TASK-20261129-777", "--operation", "workspace_write"]
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(task_record_store, "RECORD_ROOT", Path(directory) / "missing"), \
             patch.object(sys, "argv", arguments):
            error = io.StringIO()
            with redirect_stderr(error):
                self.assertEqual(task_records.main(), 2)
            self.assertIn("task record store is missing", error.getvalue().lower())

    def test_cli_does_not_create_missing_record_store(self):
        from contextlib import redirect_stderr

        arguments = ["task_records", "init", "TASK-20261129-777", "--task-type", "demo",
                     "--operation", "workspace_write", "--tokens-estimated", "1",
                     "--started-at", "2026-11-29T00:00:00Z"]
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing"
            error = io.StringIO()
            with patch.object(task_record_store, "RECORD_ROOT", missing), \
                 patch.object(task_records, "capture_git_baseline", return_value=None), \
                 patch.object(sys, "argv", arguments), redirect_stderr(error):
                self.assertEqual(task_records.main(), 2)
            self.assertIn("task record store", error.getvalue().lower())
            self.assertFalse(missing.exists())

    def test_cli_reports_duplicate_task_in_external_storage(self):
        from contextlib import redirect_stderr

        arguments = ["task_records", "init", "TASK-20261129-777", "--task-type", "demo",
                     "--operation", "workspace_write", "--tokens-estimated", "1",
                     "--started-at", "2026-11-29T00:00:00Z"]
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(task_record_store, "RECORD_ROOT", Path(directory)), \
             patch.object(task_records, "capture_git_baseline", return_value=None), \
             patch.object(sys, "argv", arguments), redirect_stdout(io.StringIO()):
            self.assertEqual(task_records.main(), 0)
            error = io.StringIO()
            with redirect_stderr(error):
                self.assertEqual(task_records.main(), 2)
            self.assertIn("Record already exists:", error.getvalue())
            self.assertIn("TASK-20261129-777.json", error.getvalue())

    def test_governance_approval_requires_evidence_and_codex_owned_task(self):
        from argparse import Namespace
        record = task_records.initial_record("TASK-20261002-001", task_type="demo",
                    started_at="2026-10-02T00:00:00Z", tokens_estimated=1,
                    operations=["workspace_write"])
        args = Namespace(task_id=record["task_id"], status="completed", source_branch="dev",
            target_branch="main", strategy="ff-only", review_base="main", reason=None,
            validation_command=["tests passed"], ready_task=[], audit_close=False,
            governance_approver="user", approval_evidence="", approver_record_id=None)
        with patch.object(task_records, "read_record", return_value=(Path("unused"), record)), \
             patch.object(task_records, "git_text", return_value="a"*40), \
             patch.object(task_records, "write_record") as write:
            with self.assertRaisesRegex(ValueError, "evidence"):
                task_records.add_merge_review_note(args)
            write.assert_not_called()
            args.approval_evidence = "chat:explicit-batch-approval"
            args.governance_approver = "codex"
            args.approver_record_id = "TASK-20261002-002"
            with patch("scripts.workspace.governance.actors.require_task_actor", side_effect=ValueError("task owner mismatch")):
                with self.assertRaisesRegex(ValueError, "owner"):
                    task_records.add_merge_review_note(args)
            write.assert_not_called()
            args.governance_approver = "user"; args.approver_record_id = None
            saved = task_records.add_merge_review_note(args)
            self.assertEqual(saved["notes"][-1]["governance_approval"]["evidence"], args.approval_evidence)

    def test_concurrent_sessions_can_hold_write_registrations(self) -> None:
        from argparse import Namespace
        args = Namespace(task_type="demo", tokens_estimated=1, bind=[],
                         operation=["workspace_write"], started_at="2026-09-08T00:00:00Z",
                         owner_agent="codex", owner_session="one")
        with tempfile.TemporaryDirectory() as directory, patch.object(
            task_record_store, "RECORD_ROOT", Path(directory)
        ), patch.object(task_records, "capture_git_baseline", return_value=None):
            first = task_records.start(args)
            args.owner_session = "two"
            second = task_records.start(args)
            for record in (first, second):
                self.assertEqual(task_records.active_registration(
                    record["task_id"], "workspace_write")["status"], "active")
            self.assertNotEqual(first["task_id"], second["task_id"])

    def test_git_baseline_records_status_and_fingerprints_without_content(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def git(*args: str) -> None:
                subprocess.run(
                    ["git", *args], cwd=root, check=True, capture_output=True, text=True
                )

            git("init")
            git("config", "user.email", "test@example.com")
            git("config", "user.name", "Test")
            (root / "tracked.txt").write_text("original\n", encoding="utf-8")
            git("add", "tracked.txt")
            git("commit", "-m", "baseline")
            (root / "tracked.txt").write_text("worktree secret\n", encoding="utf-8")
            (root / "staged.txt").write_text("staged secret\n", encoding="utf-8")
            git("add", "staged.txt")
            (root / "untracked.txt").write_text("untracked secret\n", encoding="utf-8")

            with patch.object(task_records, "ROOT", root):
                baseline = task_records.capture_git_baseline(
                    captured_at="2026-08-28T00:00:00Z"
                )

        by_path = {entry["path"]: entry for entry in baseline["paths"]}
        self.assertEqual(set(by_path), {"staged.txt", "tracked.txt", "untracked.txt"})
        self.assertEqual(by_path["tracked.txt"]["worktree_status"], "M")
        self.assertEqual(by_path["staged.txt"]["index_status"], "A")
        self.assertIsNotNone(by_path["staged.txt"]["index_blob"])
        self.assertEqual(by_path["untracked.txt"]["index_status"], "?")
        self.assertIsNone(by_path["untracked.txt"]["index_blob"])
        self.assertNotIn("secret", str(baseline))

    def test_new_records_use_schema_14_and_finalize_preserves_it(self) -> None:
        baseline = {
            "branch": "codex/demo",
            "head_commit": "a" * 40,
            "captured_at": "2026-08-28T00:00:00Z",
            "paths": [],
        }
        args = type(
            "Args",
            (),
            {
                "task_type": "demo",
                "tokens_estimated": 1,
                "bind": [],
                "operation": ["workspace_write"],
                "started_at": "2026-08-28T00:00:00Z",
                "owner_agent": None,
                "owner_session": None,
            },
        )()
        with tempfile.TemporaryDirectory() as directory, patch.object(
            task_record_store, "RECORD_ROOT", Path(directory) / "records"
        ), patch.object(
            task_ledger, "DESTINATION", Path(directory) / "ledger"
        ), patch.object(task_records, "capture_git_baseline", return_value=baseline):
            (Path(directory) / "records").mkdir()
            record = task_records.start(args)
            final = task_records.finalize(
                type(
                    "FinalizeArgs",
                    (),
                    {
                        "task_id": record["task_id"],
                        "ended_at": "2026-08-28T00:01:00Z",
                        "status": "successful",
                        "validation": "passed",
                        "usability": "usable",
                        "human_edit_rounds": 0,
                        "command": [],
                        "tokens_actual": None,
                        "currency_cost": None,
                    },
                )()
            )
        self.assertEqual(final["schema_version"], "1.4")
        self.assertEqual(final["git_baseline"], baseline)

    def test_active_task_update_records_progress_and_validation_without_ending_task(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(
            task_record_store, "RECORD_ROOT", Path(directory) / "records"
        ), patch.object(task_ledger, "DESTINATION", Path(directory) / "ledger"):
            record = task_records.initial_record(
                "TASK-20261112-901", task_type="demo", started_at="2026-11-12T00:00:00Z",
                tokens_estimated=1, operations=["workspace_write"],
            )
            path = task_records.record_path(record["task_id"], record["started_at"])
            task_records.create_record(path, record)
            updated = task_records.update(type("Args", (), {
                "task_id": record["task_id"], "note": ["CLI acceptance started"],
                "validation": "passed", "command": ["git status --short --branch"],
                "evidence": ["headless CLI returned exit code 0"],
            })())

            self.assertEqual(updated["status"], "in_progress")
            self.assertIsNone(updated["ended_at"])
            self.assertEqual(updated["notes"], ["CLI acceptance started"])
            self.assertEqual(updated["validation"], {
                "status": "passed", "commands": ["git status --short --branch"],
                "evidence": ["headless CLI returned exit code 0"],
            })
            self.assertFalse(task_records.validate_record(updated))
            legacy_path, legacy_record = task_records.read_record(record["task_id"])
            legacy_record["notes"].append({"writeback": "N/A: routine receipt"})
            task_records.write_record(legacy_path, legacy_record)
            finalized = task_records.finalize(type("FinalizeArgs", (), {
                "task_id": record["task_id"], "ended_at": "2026-11-12T00:01:00Z",
                "status": "successful", "validation": "passed", "usability": "usable",
                "human_edit_rounds": 0, "command": ["workspace workflow check demo"],
                "tokens_actual": None, "currency_cost": None,
            })())
            self.assertEqual(finalized["knowledge_writeback"], {"decision": "none", "detail": "routine receipt"})
            self.assertEqual(finalized["validation"]["commands"], [
                "git status --short --branch", "workspace workflow check demo",
            ])
            self.assertEqual(finalized["validation"]["evidence"], ["headless CLI returned exit code 0"])

    def test_active_task_update_requires_a_change_and_rejects_finalized_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(
            task_record_store, "RECORD_ROOT", Path(directory) / "records"
        ):
            record = task_records.initial_record(
                "TASK-20261112-902", task_type="demo", started_at="2026-11-12T00:00:00Z",
                tokens_estimated=1, operations=["workspace_write"],
            )
            path = task_records.record_path(record["task_id"], record["started_at"])
            task_records.create_record(path, record)
            with self.assertRaisesRegex(ValueError, "at least one update"):
                task_records.update(type("Args", (), {
                    "task_id": record["task_id"], "note": [], "validation": None,
                    "command": [], "evidence": [],
                })())
            record["status"] = "successful"
            task_record_store.write_record(path, record)
            with self.assertRaisesRegex(ValueError, "active task"):
                task_records.update(type("Args", (), {
                    "task_id": record["task_id"], "note": ["late"], "validation": None,
                    "command": [], "evidence": [],
                })())

    def test_task_update_cli_records_progress_for_active_task(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(
            task_record_store, "RECORD_ROOT", Path(directory) / "records"
        ):
            record = task_records.initial_record(
                "TASK-20261112-903", task_type="demo", started_at="2026-11-12T00:00:00Z",
                tokens_estimated=1, operations=["workspace_write"],
            )
            path = task_records.record_path(record["task_id"], record["started_at"])
            task_records.create_record(path, record)
            args = ["task_records", "update", record["task_id"], "--note", "plugin loaded",
                "--validation", "passed", "--command", "node --test", "--evidence", "exit code 0"]
            with patch.object(sys, "argv", args), redirect_stdout(io.StringIO()):
                self.assertEqual(task_records.main(), 0)
            _, updated = task_record_store.read_record(record["task_id"])

        self.assertEqual(updated["status"], "in_progress")
        self.assertEqual(updated["notes"], ["plugin loaded"])
        self.assertEqual(updated["validation"]["commands"], ["node --test"])
        self.assertEqual(updated["validation"]["evidence"], ["exit code 0"])


    def test_legacy_saved_tokens_validate_but_finalize_does_not_write_them(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(task_record_store, "RECORD_ROOT", root / "records"), patch.object(
                task_ledger, "DESTINATION", root / "ledger"
            ):
                record = task_records.initial_record(
                    "TASK-20260716-001", task_type="demo",
                    started_at="2026-07-16T00:00:00Z", tokens_estimated=10,
                    operations=["workspace_write"],
                )
                record["tokens"]["saved"] = 4929
                path = task_records.record_path(record["task_id"], record["started_at"])
                task_records.create_record(path, record)
                self.assertFalse(task_records.validate_record(record))
                final = task_records.finalize(type("Args", (), {
                    "task_id": record["task_id"], "ended_at": "2026-07-16T00:01:00Z",
                    "status": "successful", "validation": "passed", "usability": "usable",
                    "human_edit_rounds": 0, "command": [], "tokens_actual": None,
                    "currency_cost": None,
                })())
        self.assertEqual(final["tokens"]["saved"], 4929)

    def test_ledger_receipt_requires_all_migrated_task_ids(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory)
            (ledger / "2026" / "07").mkdir(parents=True)
            (ledger / "2026" / "07" / "18.md").write_text(
                "# Task Ledger\n\n### TASK-20260718-001 - demo\n", encoding="utf-8"
            )
            (ledger / "migration_receipt.yaml").write_text(
                yaml.safe_dump(
                    {
                        "schema_version": "1.0",
                        "source_commit": "demo",
                        "source_path": "old.md",
                        "source_blob": "blob",
                        "source_sha256": "hash",
                        "task_ids": ["TASK-20260718-001"],
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(task_ledger, "DESTINATION", ledger), patch.object(
                task_ledger, "MIGRATION_RECEIPT", ledger / "migration_receipt.yaml"
            ), patch.object(task_ledger, "LEGACY_DIRECTORY", ledger / "legacy"), patch.object(
                task_ledger, "git_blob_matches", return_value=True
            ):
                self.assertTrue(task_ledger.validate())
                receipt = yaml.safe_load((ledger / "migration_receipt.yaml").read_text(encoding="utf-8"))
                receipt["task_ids"].append("TASK-20260718-999")
                (ledger / "migration_receipt.yaml").write_text(yaml.safe_dump(receipt), encoding="utf-8")
                self.assertFalse(task_ledger.validate())
                receipt["task_ids"].pop()
                (ledger / "migration_receipt.yaml").write_text(yaml.safe_dump(receipt), encoding="utf-8")
                (ledger / "legacy").mkdir()
                (ledger / "legacy" / "old.md").write_text("legacy", encoding="utf-8")
                self.assertFalse(task_ledger.validate())

    def test_validate_rejects_success_without_validation(self) -> None:
        record = {"schema_version": "1.0", "task_id": "TASK-20260715-001", "started_at": "2026-07-15T00:00:00Z", "status": "successful", "validation": {"status": "not_run"}, "human_edit_rounds": 0, "tokens": {"estimated": 1, "actual": None, "saved": None}, "usability": {"status": "usable"}}
        self.assertIn("successful records require validation", task_records.validate_record(record))

    def test_record_path_is_year_month_day_partitioned(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(task_record_store, "RECORD_ROOT", Path(directory)):
            path = task_records.record_path("TASK-20260715-001", "2026-07-15T00:00:00Z")
        self.assertEqual(path.parts[-4:], ("2026", "07", "15", "TASK-20260715-001.json"))

    def test_active_registration_requires_declared_operation(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(
            task_record_store, "RECORD_ROOT", Path(directory)
        ):
            record = task_records.initial_record(
                "TASK-20260715-001",
                task_type="demo",
                started_at="2026-07-15T00:00:00Z",
                tokens_estimated=0,
                operations=["workspace_write"],
            )
            path = task_records.record_path(record["task_id"], record["started_at"])
            task_records.create_record(path, record)
            active = task_records.active_registration(
                "TASK-20260715-001", "workspace_write"
            )
            self.assertEqual(active["status"], "active")
            with self.assertRaisesRegex(ValueError, "external_write"):
                task_records.active_registration(
                    "TASK-20260715-001", "external_write"
                )

    def test_active_registration_can_require_task_type_and_exact_binding(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(task_record_store, "RECORD_ROOT", Path(directory)):
            binding = "retirement-target=D:\\repos\\demo"
            record = task_records.initial_record(
                "TASK-20260715-001", task_type="cleanup_migration", started_at="2026-07-15T00:00:00Z",
                tokens_estimated=0, operations=["workspace_write"],
                owner={"kind": "workspace_session", "agent": "codex", "session_id": "test", "bindings": [binding]},
            )
            task_records.create_record(task_records.record_path(record["task_id"], record["started_at"]), record)
            task_records.active_registration(
                record["task_id"], "workspace_write", expected_task_type="cleanup_migration", expected_bindings=[binding]
            )
            with self.assertRaisesRegex(ValueError, "expected 'skill_architecture_update'"):
                task_records.active_registration(
                    record["task_id"], "workspace_write", expected_task_type="skill_architecture_update"
                )
            with self.assertRaisesRegex(ValueError, "missing exact binding"):
                task_records.active_registration(
                    record["task_id"], "workspace_write", expected_bindings=["retirement-target=D:\\repos\\other"]
                )

    def test_active_registration_rejects_historical_unregistered_record(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(
            task_record_store, "RECORD_ROOT", Path(directory)
        ):
            record = {
                "schema_version": "1.0",
                "task_id": "TASK-20260715-001",
                "started_at": "2026-07-15T00:00:00Z",
                "status": "in_progress",
                "validation": {"status": "not_run"},
                "human_edit_rounds": 0,
                "tokens": {"estimated": 0, "actual": None, "saved": None},
                "usability": {"status": "unknown"},
            }
            path = task_records.record_path(record["task_id"], record["started_at"])
            task_records.create_record(path, record)
            with self.assertRaisesRegex(ValueError, "not registered"):
                task_records.active_registration(
                    "TASK-20260715-001", "workspace_write"
                )

    def test_start_measures_routed_context_when_no_estimate_is_supplied(self) -> None:
        args = type(
            "Args",
            (),
            {
                "task_type": "demo",
                "tokens_estimated": None,
                "bind": [],
                "operation": ["workspace_write"],
                "started_at": "2026-07-15T00:00:00Z",
            },
        )()
        with tempfile.TemporaryDirectory() as directory, patch.object(
            task_record_store, "RECORD_ROOT", Path(directory)
        ), patch.object(task_records, "resolve_tokens_estimated", return_value=321) as resolve:
            record = task_records.start(args)
        self.assertEqual(record["tokens"]["estimated"], 321)
        resolve.assert_called_once_with("demo", [])

    def test_start_persists_workspace_session_owner_and_bindings(self) -> None:
        baseline = {
            "branch": "codex/test",
            "head_commit": "a" * 40,
            "captured_at": "2026-07-15T00:00:00Z",
            "paths": [],
        }
        args = type(
            "Args",
            (),
            {
                "task_type": "runtime_drift_fix",
                "tokens_estimated": 123,
                "bind": ["target-character=packages/character-system/runtime/characters/zyc"],
                "operation": ["workspace_write"],
                "started_at": "2026-07-15T00:00:00Z",
                "owner_agent": "opencode",
                "owner_session": "session-1",
            },
        )()
        with tempfile.TemporaryDirectory() as directory, patch.object(
            task_record_store, "RECORD_ROOT", Path(directory)
        ), patch.object(
            task_records, "capture_git_baseline", return_value=baseline
        ):
            record = task_records.start(args)
        self.assertEqual(
            record["owner"],
            {
                "kind": "workspace_session",
                "agent": "opencode",
                "session_id": "session-1",
                "bindings": [
                    "target-character=packages/character-system/runtime/characters/zyc"
                ],
            },
        )
        self.assertFalse(task_records.validate_record(record))

    def test_workspace_session_owner_requires_both_identity_fields(self) -> None:
        args = type(
            "Args",
            (),
            {"owner_agent": "opencode", "owner_session": None, "bind": []},
        )()
        with self.assertRaisesRegex(ValueError, "supplied together"):
            task_records.workspace_session_owner(args)

    def test_explicit_token_estimate_skips_resolution(self) -> None:
        args = type(
            "Args",
            (),
            {"task_type": "demo", "tokens_estimated": 123, "bind": []},
        )()
        with patch.object(task_records, "resolve_tokens_estimated") as resolve:
            self.assertEqual(task_records.tokens_estimated(args), 123)
        resolve.assert_not_called()

    def test_external_start_records_registered_actor_and_client_root(self) -> None:
        baseline = {
            "branch": "codex/test",
            "head_commit": "a" * 40,
            "captured_at": "2026-07-16T00:00:00Z",
            "paths": [],
        }
        args = type(
            "Args",
            (),
            {
                "agent": "external-host",
                "client_root": "/external-host",
                "task_type": "demo",
                "tokens_estimated": 123,
                "bind": ["name=demo"],
                "operation": ["workspace_write"],
                "started_at": "2026-07-16T00:00:00Z",
            },
        )()
        with tempfile.TemporaryDirectory() as directory, patch.object(
            task_record_store, "RECORD_ROOT", Path(directory)
        ), patch.object(task_records, "external_agent_id", return_value="opencode"), patch.object(
            task_records, "external_client_root", return_value="/external-host"
        ), patch.object(
            task_records, "capture_git_baseline", return_value=baseline
        ):
            record = task_records.external_start(args)
        self.assertEqual(record["origin"], {
            "kind": "external_workspace",
            "agent": "opencode",
            "client_root": "/external-host",
            "bindings": ["name=demo"],
        })
        self.assertEqual(record["registration"]["operations"], ["workspace_write"])
        self.assertFalse(task_records.validate_record(record))

    def test_external_start_cannot_grant_external_write(self) -> None:
        args = type(
            "Args",
            (),
            {
                "agent": "external-host",
                "client_root": "/external-host",
                "task_type": "demo",
                "tokens_estimated": 123,
                "bind": [],
                "operation": ["workspace_write", "external_write"],
                "started_at": "2026-07-16T00:00:00Z",
            },
        )()
        with self.assertRaisesRegex(ValueError, "register external_write separately"):
            task_records.external_start(args)

    def test_external_client_root_requires_existing_directory_outside_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace_root = root / "workspace"
            client_root = root / "client"
            workspace_root.mkdir()
            client_root.mkdir()
            with patch.object(task_record_store, "ROOT", workspace_root):
                self.assertEqual(task_records.external_client_root(str(client_root)), str(client_root))
                with self.assertRaisesRegex(ValueError, "outside"):
                    task_records.external_client_root(str(workspace_root / "nested"))
                with self.assertRaisesRegex(ValueError, "existing directory"):
                    task_records.external_client_root(str(root / "missing"))

    def test_report_usage_updates_active_external_task_and_rejects_other_actor(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(
            task_record_store, "RECORD_ROOT", Path(directory)
        ), patch.object(task_records, "external_agent_id", side_effect=lambda value: value):
            record = task_records.initial_record(
                "TASK-20260716-001",
                task_type="demo",
                started_at="2026-07-16T00:00:00Z",
                tokens_estimated=0,
                operations=["workspace_write"],
            )
            record["origin"] = {
                "kind": "external_workspace",
                "agent": "opencode",
                "client_root": "/external-host",
            }
            path = task_records.record_path(record["task_id"], record["started_at"])
            task_records.create_record(path, record)
            args = type("Args", (), {
                "task_id": record["task_id"],
                "agent": "opencode",
                "usage_json": '{"source":"external_host","input_tokens":120,"output_tokens":30,"currency_cost":0.02}',
                "usage_file": None,
            })()
            updated = task_records.report_usage(args)
            args.agent = "other"
            with self.assertRaisesRegex(ValueError, "does not match"):
                task_records.report_usage(args)
        self.assertEqual(updated["tokens"]["actual"], 150)
        self.assertEqual(updated["tokens"]["currency_cost"], 0.02)
        self.assertEqual(updated["usage"]["transport"], "external_cli")

    def test_active_external_registration_binds_agent_and_client_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace_root = root / "workspace"
            client_root = root / "client"
            other_root = root / "other"
            workspace_root.mkdir()
            client_root.mkdir()
            other_root.mkdir()
            with patch.object(task_record_store, "RECORD_ROOT", root / "task_records"), patch.object(
                task_records, "ROOT", workspace_root
            ), patch.object(task_records, "external_agent_id", side_effect=lambda value: value):
                record = task_records.initial_record(
                    "TASK-20260716-001", task_type="demo", started_at="2026-07-16T00:00:00Z",
                    tokens_estimated=0, operations=["workspace_write"],
                )
                record["origin"] = {
                    "kind": "external_workspace", "agent": "opencode", "client_root": str(client_root),
                }
                task_records.create_record(
                    task_records.record_path(record["task_id"], record["started_at"]), record
                )
                self.assertEqual(
                    task_records.active_external_registration(
                        record["task_id"], agent="opencode", client_root=str(client_root)
                    )["status"],
                    "active",
                )
                with self.assertRaisesRegex(ValueError, "require --external-client-root"):
                    task_records.active_registration(record["task_id"], "workspace_write")
                with self.assertRaisesRegex(ValueError, "client root does not match"):
                    task_records.active_external_registration(
                        record["task_id"], agent="opencode", client_root=str(other_root)
                    )
                args = ["task_records", "require", record["task_id"], "--operation", "workspace_write", "--agent", "opencode", "--external-client-root", str(client_root)]
                with patch("sys.argv", args):
                    self.assertEqual(task_records.main(), 0)
                with patch("sys.argv", args[:-1] + [str(other_root)]):
                    self.assertEqual(task_records.main(), 2)
                args[4] = "external_write"
                with patch("sys.argv", args):
                    self.assertEqual(task_records.main(), 2)

    def test_finalize_preserves_usage_reported_during_external_task(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(task_record_store, "RECORD_ROOT", root / "task_records"), patch.object(
                task_ledger, "DESTINATION", root / "task_ledger"
            ), patch.object(task_records, "external_agent_id", side_effect=lambda value: value):
                record = task_records.initial_record(
                    "TASK-20260716-001",
                    task_type="demo",
                    started_at="2026-07-16T00:00:00Z",
                    tokens_estimated=0,
                    operations=["workspace_write"],
                )
                record["origin"] = {
                    "kind": "external_workspace",
                    "agent": "opencode",
                    "client_root": "/external-host",
                }
                path = task_records.record_path(record["task_id"], record["started_at"])
                task_records.create_record(path, record)
                task_records.report_usage(type("Args", (), {
                    "task_id": record["task_id"], "agent": "opencode",
                    "usage_json": '{"source":"external_host","total_tokens":150}',
                    "usage_file": None,
                })())
                final = task_records.finalize(type("Args", (), {
                    "task_id": record["task_id"], "ended_at": "2026-07-16T00:10:00Z",
                    "status": "successful", "validation": "passed", "usability": "usable",
                    "human_edit_rounds": 0, "command": [], "tokens_actual": None,
                    "currency_cost": None,
                })())
        self.assertEqual(final["tokens"]["actual"], 150)
        self.assertEqual(final["usage"]["status"], "recorded")

    def test_report_usage_file_is_limited_to_the_external_client_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client_root = root / "client"
            client_root.mkdir()
            allowed = client_root / "usage.json"
            allowed.write_text('{"source":"external_host","total_tokens":5}', encoding="utf-8")
            outside = root / "outside.json"
            outside.write_text('{"source":"external_host","total_tokens":5}', encoding="utf-8")
            with patch.object(task_record_store, "RECORD_ROOT", root / "task_records"), patch.object(
                task_records, "external_agent_id", side_effect=lambda value: value
            ):
                record = task_records.initial_record(
                    "TASK-20260716-001", task_type="demo", started_at="2026-07-16T00:00:00Z",
                    tokens_estimated=0, operations=["workspace_write"],
                )
                record["origin"] = {
                    "kind": "external_workspace", "agent": "opencode", "client_root": str(client_root),
                }
                task_records.create_record(
                    task_records.record_path(record["task_id"], record["started_at"]), record
                )
                args = type("Args", (), {
                    "task_id": record["task_id"], "agent": "opencode",
                    "usage_json": None, "usage_file": str(allowed),
                })()
                self.assertEqual(task_records.report_usage(args)["tokens"]["actual"], 5)
                args.usage_file = str(outside)
                with self.assertRaisesRegex(ValueError, "inside the external client root"):
                    task_records.report_usage(args)

    def test_merge_review_skip_requires_reason_and_is_structured(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(
            task_record_store, "RECORD_ROOT", Path(directory)
        ), patch.object(task_records, "PRIVATE_STORAGE_ACTIVE", False):
            record = task_records.initial_record(
                "TASK-20260716-001", task_type="demo", started_at="2026-07-16T00:00:00Z",
                tokens_estimated=0, operations=["workspace_write"],
            )
            path = task_records.record_path(record["task_id"], record["started_at"])
            task_records.create_record(path, record)
            args = type("Args", (), {
                "task_id": record["task_id"], "status": "skipped_user_approved",
                "source_branch": "codex", "target_branch": "main", "strategy": "ff-only",
                "review_base": "main", "reason": "User approved a narrow documentation merge.",
            })()
            updated = task_records.add_merge_review_note(args)
        self.assertEqual(updated["notes"][0]["kind"], "merge_review")
        self.assertFalse(task_records.validate_record(updated))

    def test_finalize_collects_explicit_host_usage_without_provider_call(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(task_record_store, "RECORD_ROOT", root / "task_records"), patch.object(
                task_ledger, "DESTINATION", root / "task_ledger"
            ), patch(
                "os.environ",
                {
                    **os.environ,
                    "WORKSPACE_TASK_USAGE_JSON": (
                        '{"task_id":"TASK-20260716-001","source":"codex_host",'
                        '"input_tokens":120,"output_tokens":30,"currency_cost":0.02}'
                    )
                },
            ):
                record = task_records.initial_record(
                    "TASK-20260716-001",
                    task_type="task_outcome_records",
                    started_at="2026-07-16T00:00:00Z",
                    tokens_estimated=0,
                    operations=["workspace_write"],
                )
                path = task_records.record_path(record["task_id"], record["started_at"])
                task_records.create_record(path, record)
                result = task_records.finalize(
                    type("Args", (), {
                        "task_id": record["task_id"], "ended_at": "2026-07-16T00:10:00Z",
                        "status": "successful", "validation": "passed", "usability": "usable",
                        "human_edit_rounds": 0, "command": [], "tokens_actual": None,
                        "currency_cost": None,
                    })()
                )
        self.assertEqual(result["tokens"]["actual"], 150)
        self.assertEqual(result["tokens"]["currency_cost"], 0.02)
        self.assertEqual(result["usage"]["status"], "recorded")

    def test_host_usage_rejects_a_mismatched_task_id(self) -> None:
        with patch(
            "os.environ",
            {**os.environ, "WORKSPACE_TASK_USAGE_JSON": '{"task_id":"TASK-20260716-999","source":"host","total_tokens":1}'},
        ):
            usage = task_records.host_usage("TASK-20260716-001")
        self.assertEqual(usage["status"], "unavailable")
        self.assertEqual(usage["reason"], "usage_task_id_mismatch")

    def test_cli_requires_writeback_and_detail(self):
        base = ["records", "finalize", "TASK-20260716-001", "--status", "failed",
                "--validation", "failed", "--usability", "limited", "--human-edit-rounds", "0"]
        for extra in ([], ["--writeback", "candidate"]):
            with patch.object(sys, "argv", base + extra), patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                task_records.main()

    def test_writeback_validation_and_candidate_filter(self):
        item = task_records.initial_record(
            "TASK-20260716-001", task_type="task_outcome_records",
            started_at="2026-07-16T00:00:00Z", tokens_estimated=0, operations=["workspace_write"])
        item.update(status="failed", ended_at="2026-07-16T00:10:00Z")
        self.assertFalse(task_records.validate_record(item))
        self.assertEqual(task_records.knowledge_candidates([item]), [])
        for decision in ("written", "candidate", "none"):
            item["knowledge_writeback"] = {"decision": decision, "detail": "test observation"}
            self.assertFalse(task_records.validate_record(item))
            self.assertEqual(len(task_records.knowledge_candidates([item])), int(decision == "candidate"))
        for detail in (" ", "two\nlines", "x" * 1001, None):
            item["knowledge_writeback"]["detail"] = detail
            self.assertTrue(task_records.validate_record(item))
            with self.assertRaisesRegex(ValueError, item["task_id"]):
                task_records.knowledge_candidates([item])

    def test_finalize_syncs_one_idempotent_ledger_entry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            record_root = root / "task_records"
            ledger_root = root / "task_ledger"
            with patch.object(task_record_store, "RECORD_ROOT", record_root), patch.object(
                task_ledger, "DESTINATION", ledger_root
            ):
                record = task_records.initial_record(
                    "TASK-20260716-001",
                    task_type="task_outcome_records",
                    started_at="2026-07-16T00:00:00Z",
                    tokens_estimated=0,
                    operations=["workspace_write"],
                )
                path = task_records.record_path(record["task_id"], record["started_at"])
                task_records.create_record(path, record)
                args = type(
                    "Args",
                    (),
                    {
                        "task_id": record["task_id"],
                        "ended_at": "2026-07-16T00:10:00Z",
                        "status": "successful",
                        "validation": "passed",
                        "usability": "usable",
                        "human_edit_rounds": 0,
                        "command": ["python -m unittest"],
                        "tokens_actual": None,
                        "currency_cost": None,
                    },
                )()

                args.writeback = "candidate"
                args.writeback_detail = "   "
                with self.assertRaises(ValueError):
                    task_records.finalize(args)
                args.writeback_detail = "Check retry behavior across environments"
                task_records.finalize(args)
                self.assertEqual(task_records.knowledge_candidates(task_records.records())[0]["detail"],
                                 args.writeback_detail)
                with self.assertRaises(ValueError):
                    task_records.finalize(args)
                task_records.sync_ledger(type("Args", (), {"task_id": None, "date": "2026-07-16"})())

            ledger = ledger_root / "2026" / "07" / "16.md"
            content = ledger.read_text(encoding="utf-8")
            self.assertEqual(content.count("### TASK-20260716-001"), 1)
            self.assertIn("Knowledge writeback: candidate", content)
            self.assertIn("automatic task-outcome record synchronization", content)


class ReviewReceiptArchiveTests(unittest.TestCase):
    def test_private_receipts_not_published(self) -> None:
        self.assertFalse((task_records.ROOT / "PROJECT_CONTEXT/tasks/review_receipts").exists())

    def test_find_and_list_review_receipts_are_archive_aware(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            active_dir = root / "PROJECT_CONTEXT" / "tasks" / "review_receipts"
            archive_dir = active_dir / "archive" / "2026-11"
            archive_dir.mkdir(parents=True)
            active_receipt = active_dir / "TASK-20261230-001.json"
            archived_receipt = archive_dir / "TASK-20261129-003.json"
            active_receipt.write_text('{"task_id": "TASK-20261230-001"}\n', encoding="utf-8")
            archived_receipt.write_text('{"task_id": "TASK-20261129-003"}\n', encoding="utf-8")
            with patch.object(task_records, "ROOT", root):
                self.assertEqual(task_records.find_private_review_receipt("TASK-20261230-001"), active_receipt)
                self.assertEqual(task_records.find_private_review_receipt("TASK-20261129-003"), archived_receipt)
                self.assertIsNone(task_records.find_private_review_receipt("TASK-20261201-999"))
                self.assertEqual(task_records.list_active_review_receipts(), [active_receipt])

    def test_ensure_audit_not_delivered_checks_archived_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "workspace"
            private_record = Path(temp) / "private" / "TASK-20261129-003.json"
            private_record.parent.mkdir(parents=True)
            private_record.write_text('{"task_id": "TASK-20261129-003"}\n', encoding="utf-8")

            def fake_git_text(args: list[str]) -> str:
                if args == ["show", "main:PROJECT_CONTEXT/tasks/review_receipts/TASK-20261129-003.json"]:
                    raise RuntimeError("not at active path")
                if args == ["show", "main:PROJECT_CONTEXT/tasks/review_receipts/archive/2026-11/TASK-20261129-003.json"]:
                    return json.dumps({"task_id": "TASK-20261129-003", "audit_close": True})
                raise AssertionError(f"unexpected git args: {args}")

            with patch.object(task_records, "ROOT", root), \
                 patch.object(task_records, "PRIVATE_STORAGE_ACTIVE", True), \
                 patch.object(task_records, "read_record", return_value=(private_record, {"task_id": "TASK-20261129-003"})), \
                 patch.object(task_records, "git_text", side_effect=fake_git_text):
                with self.assertRaisesRegex(ValueError, "already delivered"):
                    task_records.ensure_audit_not_delivered("TASK-20261129-003", "main")

    def test_default_context_loading_excludes_archived_receipts(self) -> None:
        from scripts.workspace.context.entries import collect_files_for_entry

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            active = root / "PROJECT_CONTEXT" / "tasks" / "review_receipts" / "TASK-20261230-001.json"
            archived = root / "PROJECT_CONTEXT" / "tasks" / "review_receipts" / "archive" / "2026-11" / "TASK-20261129-003.json"
            active.parent.mkdir(parents=True)
            archived.parent.mkdir(parents=True)
            active.write_text("{}\n", encoding="utf-8")
            archived.write_text("{}\n", encoding="utf-8")
            visible = [active, archived]

            files_default, _ = collect_files_for_entry(
                root, "PROJECT_CONTEXT/tasks/review_receipts", visible, [], "optional"
            )
            self.assertEqual(files_default, [active])

            files_parent, _ = collect_files_for_entry(
                root, "PROJECT_CONTEXT/tasks", visible, [], "optional"
            )
            self.assertEqual(files_parent, [active])

            files_explicit, _ = collect_files_for_entry(
                root, "PROJECT_CONTEXT/tasks/review_receipts/archive/2026-11", visible, [], "optional"
            )
            self.assertEqual(files_explicit, [archived])

    def test_archived_receipts_excluded_from_public_projection(self) -> None:
        from scripts.publishing.publish_policy import should_exclude

        self.assertTrue(
            should_exclude("PROJECT_CONTEXT/tasks/review_receipts/archive/2026-12/TASK-20261201-003.json")
        )


if __name__ == "__main__":
    unittest.main()

"""Host adapter for the registered ai-workbench projection."""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from scripts.publishing import registered_repo_sync as sync
from scripts.workspace.runtime import WORKSPACE_ROOT

PUBLISHER_ID = "ai_workbench"
PUBLISHER_SCRIPT = "scripts/publishing/sync_ai_workbench_repo.py"


def projection_module(source):
    spec = importlib.util.spec_from_file_location("ai_workbench_projection", source / "scripts/projection.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def config(policy):
    entry = policy["managed_platform_publishers"][PUBLISHER_ID]
    contract = (WORKSPACE_ROOT / entry["contract_file"]).resolve()
    if not contract.is_relative_to(WORKSPACE_ROOT) or not contract.is_file() or contract.name != "projection-contract.json":
        raise ValueError("Invalid registered package contract")
    remotes = entry["remote_urls"]
    if not isinstance(remotes, list) or len(remotes) != 1 or not isinstance(remotes[0], str):
        raise ValueError("Publisher requires one registered remote")
    return contract.parent, Path(entry["staging_path"]), remotes[0]


def verify_baseline(path, ref, projection):
    result = sync.run_git(["git", "show", f"{ref}:PROJECTION_SOURCE.json"], path)
    if result.returncode:
        raise RuntimeError("Nonempty remote is not a recognized projection; audit required")
    try:
        marker = projection.validate_provenance(json.loads(result.stdout), require_revision=True)
        revision = marker["workspace_commit"]
        ancestry = sync.run_git(["git", "merge-base", "--is-ancestor", revision, "HEAD"], WORKSPACE_ROOT)
        if ancestry.returncode:
            raise ValueError("Unknown or unaccepted Workspace revision")
        prefix = marker["source_path"] + "/"
        contract_result = sync.run_git(["git", "show", f"{revision}:{prefix}projection-contract.json"], WORKSPACE_ROOT)
        if contract_result.returncode:
            raise ValueError("Missing authoritative contract")
        files = projection.contract_files(json.loads(contract_result.stdout))

        def tree(root, tree_ref, *paths):
            listing = sync.run_git(["git", "ls-tree", "-r", "-z", tree_ref, "--", *paths], root)
            if listing.returncode:
                raise ValueError("Cannot inspect projection tree")
            entries = {}
            for entry in listing.stdout.split("\0"):
                if not entry:
                    continue
                metadata, name = entry.split("\t", 1)
                mode, kind, digest = metadata.split()
                if kind != "blob" or mode not in {"100644", "100755"}:
                    raise ValueError("Nonregular projection entry")
                entries[name] = digest
            return entries

        authoritative = tree(WORKSPACE_ROOT, revision, marker["source_path"])
        expected = {name: authoritative[prefix + name] for name in files}
        payload = (json.dumps(marker, indent=2) + "\n").encode("utf-8")
        expected["PROJECTION_SOURCE.json"] = hashlib.sha1(b"blob " + str(len(payload)).encode("ascii") + b"\0" + payload).hexdigest()
        if tree(path, ref) != expected:
            raise ValueError("Remote payload differs from its authoritative export")
    except (ValueError, TypeError, KeyError) as error:
        raise RuntimeError("Nonempty remote failed authoritative baseline verification; audit required") from error


def verify_export(staging, source, revision, *, run_tests=True, temporary_root=None):
    projection = projection_module(source)
    projection.check(staging, revision, require_revision=True, expected_files=projection.allowed_files(source) + projection.GENERATED)
    if not run_tests:
        return
    # Leave source/public inventory untouched, including bytecode and pytest caches.
    environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryDirectory(prefix="ai-workbench-tests-", dir=temporary_root or staging.parent) as temporary:
        commands = (
            [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--basetemp", str(Path(temporary) / "pytest"), "tests"],
            [sys.executable, "-B", "-c", "import sys; sys.path.insert(0, 'src'); from ai_workbench.app import create_application, Workbench; from PySide6.QtCore import QTimer; a=create_application(); w=Workbench(demo=True); w.show(); QTimer.singleShot(300, a.quit); raise SystemExit(a.exec())"],
        )
        for command in commands:
            result = subprocess.run(command, cwd=staging, env=environment, text=True, capture_output=True, timeout=180)
            print((result.stdout + result.stderr).strip())
            if result.returncode:
                raise RuntimeError("Independent simulated verification failed")
    projection.check(staging, revision, require_revision=True, expected_files=projection.allowed_files(source) + projection.GENERATED)


def configure(policy):
    source, _, _ = config(policy)
    projection = projection_module(source)

    def export(checkout, revision, args):
        projection.validate_provenance(projection.provenance(revision), require_revision=True)
        projection.export(source, checkout, source_revision=revision, git_staging=True)
        verify_export(checkout, source, revision, run_tests=not args.skip_tests)

    return export, lambda path, ref: verify_baseline(path, ref, projection)


def main(argv=None):
    return sync.publish(PUBLISHER_ID, PUBLISHER_SCRIPT, configure, argv)


if __name__ == "__main__":
    raise SystemExit(main())

"""Registered projection adapter. Use sync_public_projections for delivery."""
import json
import subprocess
import sys
from pathlib import Path

from scripts.publishing import registered_repo_sync as sync
from scripts.publishing.publish_check import PROJECTION_TEST_TIMEOUT
from scripts.workspace.runtime import WORKSPACE_ROOT

PUBLISHER_ID = "frame_for_ai_workspace"
PUBLISHER_SCRIPT = "scripts/publishing/sync_public_repo.py"


def regenerate(staging: str, repo_name: str = "Frame-for-AI-workspace") -> bool:
    """Run publish_public.py. Return True on success."""
    print(f"[INFO] Regenerating public workspace to {staging}")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.publishing.publish_public",
            "--out-dir",
            staging,
            "--repo-name",
            repo_name,
        ],
        cwd=WORKSPACE_ROOT, capture_output=True, text=True, timeout=120,
    )
    if result.returncode != 0:
        print(f"[FAIL] publish_public.py exited {result.returncode}", file=sys.stderr)
        print(result.stderr.strip()[-500:], file=sys.stderr)
        return False

    # Print last line of output (the summary)
    summary = [l for l in result.stdout.strip().split("\n") if l.strip()][-3:]
    for l in summary:
        print(f"  {l}")
    return True


def verify(staging: str, skip_tests: bool = False) -> bool:
    """Run publish_check.py. Return True on success."""
    cmd = [sys.executable, "-m", "scripts.publishing.publish_check", "--dir", staging]
    if skip_tests:
        cmd.append("--skip-tests")
        cmd.append("--skip-functional")

    print("[INFO] Verifying staging directory ...")
    # The four functional checks run before pytest, each with its own deadline.
    budget = 180 if skip_tests else 180 + PROJECTION_TEST_TIMEOUT
    result = subprocess.run(cmd, cwd=WORKSPACE_ROOT, capture_output=True, text=True, timeout=budget)
    output = (result.stdout + result.stderr).strip()
    print(output if result.returncode else output[-600:])

    return result.returncode == 0


def configure(policy):
    entry = policy["managed_platform_publishers"][PUBLISHER_ID]
    contract = json.loads((WORKSPACE_ROOT / entry["contract_file"]).read_text(encoding="utf-8"))

    def export(checkout, revision, args):
        if not regenerate(str(checkout)) or not verify(str(checkout), args.skip_tests):
            raise RuntimeError("Projection generation or verification failed")
        for name in contract["required_paths"]:
            if not (checkout / name).is_file():
                raise RuntimeError(f"Missing Frame asset: {name}")
        for name in contract["forbidden_path_prefixes"]:
            if (checkout / name).exists():
                raise RuntimeError(f"Private publishing asset in Frame: {name}")

    return export, None


def main(argv=None):
    return sync.publish(PUBLISHER_ID, PUBLISHER_SCRIPT, configure, argv)


if __name__ == "__main__":
    raise SystemExit(main())

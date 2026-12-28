import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from scripts.reporting import ci_actions as ci


def test_workflow_contract():
    root = Path(__file__).resolve().parents[3]
    workflow = yaml.load((root / ".github/workflows/ci.yml").read_text(encoding="utf-8"),
                         Loader=yaml.BaseLoader)
    assert set(workflow["on"]) == {"push", "pull_request", "workflow_dispatch", "schedule"}
    jobs = workflow["jobs"]
    assert jobs["mcp-upgrade"]["if"] == (
        "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
    )
    summary = jobs["ci-summary"]["steps"][-1]["run"]
    assert '"$GITHUB_EVENT_NAME" == schedule || "$GITHUB_EVENT_NAME" == workflow_dispatch' in summary
    assert 'test "$PROBE" = success' in summary
    steps = {s["id"]: s for s in jobs["ci-plan"]["steps"] if "id" in s}
    assert steps["checkout"]["if"] == "github.event_name == 'push' && github.ref == 'refs/heads/main'"
    assert steps["lookup"]["if"] == "steps.checkout.outcome == 'success'"
    assert all(s["continue-on-error"] == "true" for s in steps.values())
    checks = jobs["checks"]
    install = {s["name"]: s.get("if") for s in checks["steps"] if "name" in s}
    assert install["Resolve compatible upgrades"] == jobs["mcp-upgrade"]["if"]
    assert install["Install locked dependencies"] == (
        "github.event_name != 'schedule' && github.event_name != 'workflow_dispatch'"
    )
    assert checks["strategy"]["fail-fast"] == "false"
    matrix = checks["strategy"]["matrix"]["include"]
    assert {row["check"] for row in matrix} == {
        "static-checks", "governance", "ubuntu-tests", "windows-tests"
    }
    assert set(jobs["ci-summary"]["needs"]) == set(jobs) - {"ci-summary"}
    for platform in {row["platform"] for row in matrix}:
        lock = root / f"scripts/requirements-ci-{platform}.txt"
        lines = lock.read_text(encoding="utf-8").splitlines()
        assert lines and all("==" in line for line in lines)


def run(**changes):
    return dict({"head_branch": "dev", "event": "push", "head_sha": "abc",
                 "path": ".github/workflows/ci.yml", "status": "completed",
                 "conclusion": "success", "id": 123}, **changes)


@pytest.mark.parametrize("change", [
    {"head_branch": "main"}, {"event": "pull_request"}, {"head_sha": "def"},
    {"path": ".github/workflows/other.yml"}, {"conclusion": "failure"},
    {"conclusion": "cancelled"}, {"status": "queued", "conclusion": None},
])
def test_never_reuse_other_runs(change):
    assert ci.lookup("abc", lambda _: [run(**change)], wait=0) is None


def test_wait_for_dev_and_handle_missing_or_failed_queries():
    fetch = Mock(side_effect=[[], [run(status="in_progress")], [run()]])
    sleep = Mock()
    assert ci.lookup("abc", fetch, sleep=sleep) == 123
    assert sleep.call_count == 2
    assert ci.lookup("abc", Mock(side_effect=OSError("offline"))) is None
    assert ci.lookup("abc", lambda _: [], wait=0) is None
    assert ci.lookup("abc", lambda _: [run(conclusion="failure")]) is None


def test_isolated_roots(tmp_path):
    source = tmp_path / "checkout"
    source.mkdir()
    manifest = source / "workspace_manifest.yaml"
    manifest.write_text('{"runtime_roots": {}, "skills": []}')
    with pytest.raises(ValueError):
        ci.prepare(manifest, source / "temp")
    root = ci.prepare(manifest, tmp_path / "runner")
    env = tmp_path / "github_env"
    ci.windows_temp(root, env)
    values = dict(line.split("=", 1) for line in env.read_text().splitlines())
    assert set(values) == {"TEMP", "TMP", "TMPDIR"}
    assert (root / "tmp").is_dir()
    assert set(values.values()) == {str((root / "tmp").resolve())}
    data = json.loads(manifest.read_text())
    assert data["skills"] == []
    roots = data["runtime_roots"]
    assert (Path(roots["workspace_private"]) / "records/tasks").is_dir()
    assert all(Path(path).is_dir() for path in roots.values())


def test_junit_summary(tmp_path):
    (tmp_path / "suite.xml").write_text(
        '<testsuites><testsuite time="2.5"><testcase name="probe">'
        '<error message="ImportError: missing module"/></testcase></testsuite></testsuites>'
    )
    report = ci.report(tmp_path)
    assert all(word in report for word in ("suite", "probe", "ImportError", "2.5"))

"""GitHub Actions helpers. Only prepare a disposable runner checkout."""
import html
from http.client import HTTPException
import json
import os
from pathlib import Path
import sys
import time
from urllib.request import Request, urlopen
from xml.etree import ElementTree


def dev_runs(timeout):
    repo = os.environ["GITHUB_REPOSITORY"]
    sha = os.environ["GITHUB_SHA"]
    request = Request(
        f"https://api.github.com/repos/{repo}/actions/workflows/ci.yml/runs"
        f"?branch=dev&event=push&head_sha={sha}&per_page=1",
        headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"]},
    )
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)["workflow_runs"]


def lookup(sha, fetch, wait=300, sleep=time.sleep):
    deadline = time.monotonic() + wait
    try:
        while True:
            runs = fetch(max(1, min(10, deadline - time.monotonic())))
            if runs:
                run = runs[0]
                expected = {"head_branch": "dev", "event": "push", "head_sha": sha,
                            "path": ".github/workflows/ci.yml"}
                if any(run.get(k) != v for k, v in expected.items()):
                    return None
                if run["status"] == "completed":
                    return int(run["id"]) if run["conclusion"] == "success" else None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            sleep(min(15, remaining))
            if time.monotonic() >= deadline:
                return None
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"::warning::Dev CI lookup failed ({type(exc).__name__}), running all checks")
        return None


def prepare(manifest, temp):
    root = temp.resolve() / "workspace-ci-runtime"
    if root.is_relative_to(manifest.resolve().parent):
        raise ValueError("Runner temp must be outside checkout")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    for key, folder in (("workspace_private", "private"), ("workspace_logs", "logs"),
                        ("staging", "staging"), ("mcp", "mcp")):
        path = root / folder
        path.mkdir(parents=True, exist_ok=True)
        data["runtime_roots"][key] = str(path)
    for folder in ("records/tasks", "records/plans", "ledgers/tasks"):
        (root / "private" / folder).mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return root


def windows_temp(root, env_file):
    # Hosted Windows runners expose 8.3 aliases such as RUNNER~1 in TEMP.
    # Keep tempfile and Path.resolve() on the same spelling in all test processes.
    directory = root / "tmp"
    directory.mkdir(exist_ok=True)
    with env_file.open("a", encoding="utf-8") as output:
        for key in ("TMPDIR", "TEMP", "TMP"):
            print(f"{key}={directory.resolve()}", file=output)


def report(directory):
    lines = []
    for path in sorted(directory.glob("*.xml")):
        for suite in ElementTree.parse(path).iter("testsuite"):
            lines.append(f"### {path.stem} · {suite.get('time')}s · {suite.get('tests')} tests")
            for case in suite.iter("testcase"):
                for failure in case:
                    if failure.tag not in ("failure", "error"):
                        continue
                    message = failure.get("message") or failure.text or failure.tag
                    detail = f"{case.get('classname', '')}.{case.get('name')}: {message}"
                    detail = " ".join(detail.split())[:350]
                    lines.append(f"- <code>{html.escape(detail)}</code>")
                    print("::error::" + detail.replace("%", "%25"))
    return "\n".join(lines[:150]) or "No JUnit report produced. Inspect the job log."


if __name__ == "__main__":
    command = sys.argv[1]
    if command == "lookup":
        result = lookup(os.environ["GITHUB_SHA"], dev_runs)
        if result:
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                print(f"reuse={result}", file=output)
    elif command == "prepare" and os.environ.get("GITHUB_ACTIONS") == "true":
        root = prepare(Path("workspace_manifest.yaml"), Path(os.environ["RUNNER_TEMP"]))
        if os.name == "nt":
            windows_temp(root, Path(os.environ["GITHUB_ENV"]))
    elif command == "report":
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
            print(report(Path(sys.argv[2])), file=output)
    else:
        raise SystemExit("Expected lookup, prepare (GitHub Actions only), or report <directory>")

"""Classify and render completed pytest suites."""
from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TestSuite:
    """A pytest suite with the import root required by its tests."""

    name: str
    cwd: Path
    test_path: Path


@dataclass(frozen=True)
class SuiteResult:
    """Pytest output plus bounded execution evidence, including timeout output."""

    returncode: int
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool
    timeout_seconds: int


FAILED_LINE_RE = re.compile(
    r"^FAILED\s+(?P<module>.+?\.py)",
)


INFRA_DEPENDENT_MODULES: set[str] = {
    "scripts/tests/workspace/test_agent_governance.py",
    "scripts/tests/workspace/test_governance_audit.py",
    "scripts/tests/workspace/test_hermes_workspace_guard.py",
    "scripts/tests/platform/test_platform_agent_guards.py",
    "scripts/tests/workspace/test_verify_change_scope.py",
    "scripts/tests/workspace/test_workspace_health.py",
}


def classify_failures(stdout: str) -> tuple[set[str], set[str]]:
    """Classify failing modules into core vs infra.

    Returns:
        (core_failing_modules, infra_failing_modules)
    """
    # Collect all distinct failing module paths
    failing_modules: set[str] = set()
    for line in stdout.split("\n"):
        line = line.strip()
        m = FAILED_LINE_RE.match(line)
        if m:
            mod = m.group("module").replace("\\", "/")
            failing_modules.add(mod)

    # Separate into core vs infra
    core = set()
    infra = set()
    for mod in failing_modules:
        # Normalise: strip leading path segments like "FAILED "
        # and normalise separator
        norm = mod.replace("\\", "/")
        if norm in INFRA_DEPENDENT_MODULES:
            infra.add(norm)
        else:
            core.add(norm)

    return core, infra


def has_collection_error(stdout: str) -> bool:
    """Return whether pytest failed before producing a normal test summary."""

    return any(
        line.lstrip().startswith(("ERROR collecting", "INTERNALERROR"))
        for line in stdout.splitlines()
    )


def summarize_results(
    suite_results: list[tuple[TestSuite, SuiteResult | subprocess.CompletedProcess[str]]],
) -> dict[str, object]:
    """Return the stable, machine-readable CI classification."""
    core_failures: set[str] = set()
    infra_failures: set[str] = set()
    suites: list[dict[str, object]] = []

    for suite, result in suite_results:
        suite_core, suite_infra = classify_failures(result.stdout)
        core_failures.update(
            f"{suite.name}: {module}" for module in suite_core
        )
        infra_failures.update(
            f"{suite.name}: {module}" for module in suite_infra
        )
        if getattr(result, "timed_out", False):
            core_failures.add(f"{suite.name}: <suite timeout after {result.timeout_seconds}s>")
        elif has_collection_error(result.stdout):
            core_failures.add(f"{suite.name}: <pytest collection>")
        elif result.returncode != 0 and not suite_core and not suite_infra:
            core_failures.add(f"{suite.name}: <pytest exit {result.returncode}>")
        suite_payload = {
            "name": suite.name,
            "returncode": result.returncode,
            "duration_seconds": getattr(result, "duration_seconds", 0.0),
            "timed_out": getattr(result, "timed_out", False),
        }
        if result.returncode != 0:
            suite_payload["stdout"] = result.stdout
            suite_payload["stderr"] = result.stderr
        suites.append(suite_payload)

    return {
        "status": "FAIL" if core_failures else "PASS",
        "core_failures": sorted(core_failures),
        "infra_failures": sorted(infra_failures),
        "suites": suites,
    }


def render_text(
    payload: dict[str, object],
    suite_results: list[tuple[TestSuite, SuiteResult | subprocess.CompletedProcess[str]]],
) -> None:
    """Render the legacy human-oriented output without changing exit semantics."""
    for suite, result in suite_results:
        print(result.stdout)
        if result.stderr.strip():
            print(
                f"stderr ({suite.name}): {result.stderr.strip()[-500:]}",
                file=sys.stderr,
            )

    print()
    print("─" * 48)
    core_failures = list(payload["core_failures"])
    infra_failures = list(payload["infra_failures"])
    print(f"  CORE failures: {len(core_failures)} module(s)")
    for m in core_failures:
        print(f"    {m}")
    print(f"  INFRA failures: {len(infra_failures)} module(s)")
    for m in infra_failures:
        print(f"    {m}")
    print("─" * 48)
    print()

    if payload["status"] == "FAIL":
        print("[ci_run] FAIL — core tests failed (blocking)")
    elif infra_failures:
        print("[ci_run] PASS — only infra-dependent tests failed (non-blocking)")
    else:
        print("[ci_run] PASS — all tests passed")

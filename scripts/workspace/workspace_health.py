from __future__ import annotations

import configparser
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from importlib.metadata import distributions
from pathlib import Path
from typing import Any, Callable, Sequence

import yaml

from scripts.workspace.cli.health_output import build_parser
from scripts.workspace.cli.health_output import render_text as render_text
from scripts.workspace.governance.configuration import load_manifest
from scripts.workspace.governance.paths import absolute_path_is_within
from scripts.workspace.runtime import SCRIPTS_ROOT as SCRIPTS_DIR
from scripts.workspace.runtime import WORKSPACE_ROOT

WORKSPACE_SOURCE_ROOT = str(
    load_manifest().get("workspace", {}).get("source_of_truth") or WORKSPACE_ROOT
)
FORBIDDEN_ROOT_RUNTIME_PATHS = (
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
)
FORBIDDEN_ROOT_PROJECT_PATHS = ("claude",)
REQUIRED_CLAUDE_BOUNDARY_PATHS = (
    "AGENTS.md",
    ".claude/project-boundary.json",
    ".claude/rules/workspace-boundary.md",
    ".claude/settings.json",
    ".claude/hooks/workspace_boundary_guard.ps1",
)
HERMES_HOME = Path(os.environ.get("HERMES_HOME", r"${DATA_ROOT}/hermes"))
HERMES_GUARD_SCRIPT = SCRIPTS_DIR / "workspace" / "hermes_workspace_guard.py"


def _workspace_source_path(*parts: str) -> str:
    root = WORKSPACE_SOURCE_ROOT.replace("/", "\\").rstrip("\\")
    return "\\".join((root, *parts))


REQUIRED_AGENT_READ_ROOTS = {
    _workspace_source_path("packages", "character-system", "shared").casefold(),
    _workspace_source_path(
        "packages", "character-system", "reports", "runtime-loop"
    ).casefold(),
}
AGENT_REGISTRY = WORKSPACE_ROOT / "shared" / "governance" / "agent_registry.yaml"


@dataclass
class CheckResult:
    check_id: str
    status: str
    summary: str
    details: dict[str, Any] | None = None


def run_process(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return subprocess.run(
        list(command),
        cwd=WORKSPACE_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )


def parse_json_output(result: subprocess.CompletedProcess[str]) -> dict[str, Any] | None:
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def check_bootstrap(
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] = run_process,
) -> CheckResult:
    if runner is run_process:
        from scripts.workspace.bootstrap_workspace import (
            DEFAULT_MANIFEST_FILENAME,
            DEFAULT_MAX_PARENT_DEPTH,
            build_result,
            find_manifest,
        )

        try:
            manifest_path, _attempts = find_manifest(
                WORKSPACE_ROOT,
                DEFAULT_MANIFEST_FILENAME,
                DEFAULT_MAX_PARENT_DEPTH,
            )
            if manifest_path is None:
                return CheckResult("bootstrap", "ERROR", "Workspace discovery failed.")
            payload = build_result(manifest_path)
        except Exception:
            return CheckResult("bootstrap", "ERROR", "Workspace discovery failed.")
    else:
        result = runner(
            [
                sys.executable,
                "-m",
                "scripts.workspace.bootstrap_workspace",
                "--start",
                str(WORKSPACE_ROOT),
                "--print-json",
            ]
        )
        payload = parse_json_output(result)
        if result.returncode != 0 or payload is None:
            return CheckResult("bootstrap", "ERROR", "Workspace discovery failed.")
    source_root = Path(str(payload.get("source_of_truth", "")))
    if source_root.resolve() != WORKSPACE_ROOT.resolve():
        return CheckResult(
            "bootstrap",
            "FAIL",
            "Discovered source root does not match this workspace.",
            payload,
        )
    return CheckResult("bootstrap", "PASS", "Workspace manifest and source root resolved.", payload)


def check_knowledge(
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] = run_process,
) -> CheckResult:
    if runner is run_process:
        from scripts.workspace.knowledge_registry import load_registry, validate_registry

        try:
            registry = load_registry()
            payload = validate_registry(registry, include_we_hygiene=True)
        except (OSError, RuntimeError, ValueError, yaml.YAMLError):
            return CheckResult("knowledge", "ERROR", "Knowledge validation returned invalid output.")
        returncode = 0 if payload.get("status") == "PASS" else 2
    else:
        result = runner(
            [
                sys.executable,
                "-m", "scripts.workspace.knowledge_registry",
                "--validate",
                "--format",
                "json",
            ]
        )
        payload = parse_json_output(result)
        if payload is None:
            return CheckResult("knowledge", "ERROR", "Knowledge validation returned invalid output.")
        returncode = result.returncode
    if returncode != 0 or payload.get("status") != "PASS":
        return CheckResult("knowledge", "FAIL", "Knowledge registry has missing entries.", payload)
    return CheckResult(
        "knowledge",
        "PASS",
        f"{payload.get('topic_count', 0)} topics and {payload.get('entry_count', 0)} entries are valid.",
        payload,
    )


def check_reports(
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] = run_process,
) -> CheckResult:
    if runner is run_process:
        from scripts.reporting.report_status import REPORT_SPECS, assess_report, current_commit

        try:
            commit = current_commit(WORKSPACE_ROOT)
            with ThreadPoolExecutor(max_workers=len(REPORT_SPECS)) as executor:
                results = list(
                    executor.map(
                        lambda spec: assess_report(spec, WORKSPACE_ROOT, commit),
                        REPORT_SPECS,
                    )
                )
            payload: dict[str, Any] | None = {
                "workspace_root": str(WORKSPACE_ROOT),
                "current_commit": commit,
                "reports": [asdict(item) for item in results],
            }
            returncode = 2 if any(item.status != "FRESH" for item in results) else 0
        except Exception:
            return CheckResult("reports", "ERROR", "Report status returned invalid output.")
    else:
        result = runner(
            [
                sys.executable,
                "-m", "scripts.reporting.report_status",
                "--strict",
                "--format",
                "json",
            ]
        )
        payload = parse_json_output(result)
        if payload is None:
            return CheckResult("reports", "ERROR", "Report status returned invalid output.")
        returncode = result.returncode
    reports = payload.get("reports", [])
    stale = [report.get("report_id") for report in reports if report.get("status") != "FRESH"]
    if returncode not in (0, 2) and not stale:
        return CheckResult("reports", "ERROR", "Report status execution failed.", payload)
    if returncode != 0 or stale:
        names = ", ".join(str(name) for name in stale) or "unknown"
        return CheckResult(
            "reports",
            "WARN",
            f"Stale or missing report snapshots (advisory): {names}.",
            payload,
        )
    return CheckResult("reports", "PASS", f"{len(reports)} current report groups are fresh.", payload)


def _normalize_windows_target(path_value: str) -> str:
    cleaned = path_value[4:] if path_value.startswith("\\\\?\\") else path_value
    return os.path.normcase(os.path.normpath(os.path.abspath(cleaned)))


def _check_links_native() -> CheckResult:
    try:
        manifest = load_manifest()
        workspace_root = Path(str(manifest.get("workspace", {}).get("source_of_truth") or WORKSPACE_ROOT))

        def _resolve_manifest_path(raw: str) -> Path:
            candidate = Path(raw)
            if candidate.is_absolute():
                return candidate
            return workspace_root / Path(raw.replace("/", "\\"))

        bad: list[dict[str, str]] = []
        for projection in manifest.get("projections", []):
            name = str(projection.get("name", ""))
            link_path = _resolve_manifest_path(str(projection.get("link_path", "")))
            expected_target = _resolve_manifest_path(str(projection.get("target_path", "")))
            if not os.path.lexists(link_path):
                bad.append({"name": name, "status": "MISSING_LINK"})
                continue
            is_link = os.path.islink(link_path) or (
                hasattr(os.path, "isjunction") and os.path.isjunction(link_path)
            )
            if not is_link:
                bad.append({"name": name, "status": "REAL_ITEM"})
                continue
            if not expected_target.is_dir():
                bad.append({"name": name, "status": "MISSING_TARGET"})
                continue
            actual_target = os.readlink(link_path)
            if _normalize_windows_target(actual_target) != _normalize_windows_target(str(expected_target)):
                bad.append({"name": name, "status": "WRONG_TARGET"})

        if bad:
            return CheckResult(
                "links",
                "FAIL",
                "One or more platform projections are invalid.",
                {"bad_projections": bad},
            )
        return CheckResult("links", "PASS", "Manifest projections and shared uniqueness passed.")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return CheckResult("links", "FAIL", f"One or more platform projections are invalid: {exc}")


def check_links(
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] = run_process,
) -> CheckResult:
    if runner is run_process and os.name == "nt":
        return _check_links_native()
    result = runner(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(WORKSPACE_ROOT / "scripts" / "validation" / "check_links.ps1"),
        ]
    )
    if result.returncode != 0:
        return CheckResult("links", "FAIL", "One or more platform projections are invalid.")
    return CheckResult("links", "PASS", "Manifest projections and shared uniqueness passed.")


def check_hygiene(root: Path = WORKSPACE_ROOT) -> CheckResult:
    caches = [name for name in FORBIDDEN_ROOT_RUNTIME_PATHS if (root / name).exists()]
    projects = [name for name in FORBIDDEN_ROOT_PROJECT_PATHS if (root / name).exists()]
    missing_boundaries = [name for name in REQUIRED_CLAUDE_BOUNDARY_PATHS if not (root / name).exists()]
    if caches or projects or missing_boundaries:
        findings = caches + projects + missing_boundaries
        return CheckResult(
            "hygiene",
            "FAIL",
            f"Workspace boundary or hygiene issue: {', '.join(findings)}.",
            {
                "runtime_caches": caches,
                "external_project_directories": projects,
                "missing_claude_boundaries": missing_boundaries,
                "action": "Remove runtime caches or external projects and restore tracked Claude boundary files.",
            },
        )
    return CheckResult("hygiene", "PASS", "Workspace root and Claude project boundary are clean.")


def check_hermes_guard(
    config_path: Path | None = None,
    allowlist_path: Path | None = None,
) -> CheckResult:
    return CheckResult("hermes-guard", "SKIPPED", "Host deployment is outside the public template.")


def _normalized_windows_roots(values: Sequence[Any]) -> set[str]:
    return {
        str(value).replace("/", "\\").rstrip("\\").casefold()
        for value in values
        if isinstance(value, str)
    }


def check_platform_agent_guards(
    registry_path: Path | None = None,
) -> CheckResult:
    registry_path = registry_path or AGENT_REGISTRY
    findings: list[str] = []
    try:
        registry = yaml.safe_load(registry_path.read_text(encoding="utf-8-sig")) or {}
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return CheckResult(
            "platform-agent-guards",
            "FAIL",
            "Workspace agent registry could not be read.",
            {"error": str(exc)},
        )

    agents = registry.get("agents", {})
    for agent_id, role in (
        ("deepseek-harness", "structural_maintainer"),
        ("deepseek-harness-cli", "structural_maintainer"),
        ("codex", "structural_maintainer"),
        ("claude", "basic_developer"),
    ):
        entry = agents.get(agent_id, {})
        if entry.get("status") != "active" or entry.get("role") != role:
            findings.append(f"{agent_id} is not an active {role}")
    if findings:
        return CheckResult(
            "platform-agent-guards",
            "FAIL",
            "Workspace platform agent governance has drifted.",
            {"findings": findings},
        )
    return CheckResult(
        "platform-agent-guards",
        "PASS",
        "Codex and DeepSeek Harness/CLI are structural maintainers; Claude is a basic developer.",
    )


def check_deepseek_desktop_contract(workspace_root: Path | None = None) -> CheckResult:
    """Check portable source declarations, not Desktop runtime enforcement."""
    root = workspace_root or WORKSPACE_ROOT
    findings: list[str] = []
    try:
        registry_path = root / "shared/governance/agent_registry.yaml"
        registry = yaml.safe_load(registry_path.read_text(encoding="utf-8-sig")) or {}
        agent = registry["agents"]["deepseek-harness"]
        launcher_path = root / "scripts/platform/Start-DeepSeekHarnessDesktop.ps1"
        launcher = launcher_path.read_text(encoding="utf-8-sig")
        if not isinstance(agent, dict):
            raise TypeError("DeepSeek registration must be a mapping")
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        return CheckResult(
            "deepseek-harness-desktop", "FAIL",
            "DeepSeek Desktop source declarations could not be read.", {"error": str(exc)},
        )
    if agent.get("host", {}).get("kind") != "desktop_app":
        findings.append("DeepSeek host is not registered as Desktop")
    if agent.get("role") != "structural_maintainer" or agent.get("capabilities", {}).get("allow") != []:
        findings.append("Desktop role or additional capabilities drifted")
    if agent.get("active_lease_refs") != []:
        findings.append("Desktop retains a legacy pilot lease reference")
    if "desktop-home" not in launcher or "desktop\\DeepSeek Harness.exe" not in launcher:
        findings.append("Native launcher does not use the fresh managed Desktop paths")
    retired_paths = (
        "scripts/platform/dsh-pilot.cmd",
        "scripts/platform/Start-DeepSeekHarnessWorkspacePilot.ps1",
        "scripts/platform/deepseek-harness-governance/package.json",
    )
    for obsolete in retired_paths:
        if (root / obsolete).exists():
            findings.append(f"Retired source entry still exists: {obsolete}")
    return CheckResult(
        "deepseek-harness-desktop", "FAIL" if findings else "PASS",
        "DeepSeek Desktop source declarations drifted." if findings else
        "Native Desktop entry is declared; no Workspace runtime-enforcement adapter is registered.",
        {"findings": findings, "runtime_enforcement": False},
    )


def _path_is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root.resolve())
        return True
    except ValueError:
        return False


def check_tests(
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] = run_process,
) -> CheckResult:
    result = runner(
        [
            sys.executable,
            "-m", "scripts.reporting.ci_run",
            "--format",
            "json",
        ]
    )
    payload = parse_json_output(result)
    if payload is None:
        return CheckResult(
            "tests",
            "ERROR",
            "CI test aggregator returned invalid JSON.",
            {
                "stdout_tail": result.stdout[-2000:],
                "stderr_tail": result.stderr[-2000:],
            },
        )
    core_failures = payload.get("core_failures", [])
    infra_failures = payload.get("infra_failures", [])
    if not isinstance(core_failures, list) or not isinstance(infra_failures, list):
        return CheckResult("tests", "ERROR", "CI test aggregator returned invalid failure details.", payload)
    if result.returncode != 0 or payload.get("status") != "PASS" or core_failures:
        return CheckResult(
            "tests",
            "FAIL",
            "Workspace core script tests failed.",
            payload,
        )
    if infra_failures:
        return CheckResult(
            "tests",
            "PASS",
            f"Workspace core tests passed; {len(infra_failures)} infrastructure failure(s) are non-blocking.",
            payload,
        )
    return CheckResult("tests", "PASS", "Workspace script tests passed.", payload)


def python_base_inventory(prefix: Path) -> dict[str, list[str]]:
    """Capture metadata only, without importing packages or executing .pth files."""
    packages = distributions(path=[str(prefix / "Lib" / "site-packages")])
    return {
        "python": sorted(f"{d.metadata['Name']}=={d.version}" for d in packages),
        "conda": sorted(p.stem for p in (prefix / "conda-meta").glob("*.json")),
    }


def _in_process_python_base_check(prefix: Path) -> tuple[dict[str, list[str]], int, str] | None:
    """Collect inventory and verify package requirements in-process when checking sys.prefix."""
    try:
        from packaging.requirements import InvalidRequirement, Requirement
        from packaging.utils import canonicalize_name
        from packaging.version import InvalidVersion, Version
    except ImportError:
        return None

    dists = list(distributions(path=[str(prefix / "Lib" / "site-packages")]))
    python_entries: list[str] = []
    installed: dict[str, Version] = {}
    parsed_requires: list[tuple[str, list[str]]] = []
    try:
        for dist in dists:
            meta = dist.metadata
            name = meta["Name"]
            version = dist.version
            python_entries.append(f"{name}=={version}")
            if name:
                installed[canonicalize_name(name)] = Version(version)
            reqs = meta.get_all("Requires-Dist") or []
            if reqs:
                parsed_requires.append((f"{name} {version}", reqs))
        problems: list[str] = []
        for pkg, reqs in parsed_requires:
            for req_str in reqs:
                req = Requirement(req_str)
                if req.marker and not req.marker.evaluate({"extra": ""}):
                    continue
                cname = canonicalize_name(req.name)
                ver = installed.get(cname)
                if ver is None:
                    problems.append(f"{pkg} requires {req.name}, which is not installed.")
                elif req.specifier and not req.specifier.contains(ver, prereleases=True):
                    problems.append(f"{pkg} has requirement {req}, but you have {req.name} {ver}.")
    except (InvalidRequirement, InvalidVersion):
        return None

    actual = {
        "python": sorted(python_entries),
        "conda": sorted(p.stem for p in (prefix / "conda-meta").glob("*.json")),
    }
    if problems:
        return actual, 1, "\n".join(problems)[:1200]
    return actual, 0, "No broken requirements found."


def check_python_base(prefix: Path | None = None, runner=run_process) -> CheckResult:
    check = "python_base"
    try:
        if prefix is None:
            if os.name != "nt":
                return CheckResult(check, "SKIPPED", "Windows Anaconda host only.")
            registry = WORKSPACE_ROOT / "PROJECT_CONTEXT/tasks/registry/domains/continuity.yaml"
            tasks = yaml.safe_load(registry.read_text(encoding="utf-8"))["tasks"]
            scopes = tasks["python_environment_maintenance"]["write_scope"]
            prefix = next(Path(s).parent for s in scopes if s.endswith("/workspace-python-baseline.json"))
        baseline = json.loads((prefix / "workspace-python-baseline.json").read_text(encoding="utf-8"))
        in_process = (
            _in_process_python_base_check(prefix)
            if runner is run_process and prefix.resolve() == Path(sys.prefix).resolve()
            else None
        )
        if in_process is not None:
            actual, pip_returncode, pip_output = in_process
        else:
            actual = python_base_inventory(prefix)
            result = runner([str(prefix / "python.exe"), "-IB", "-m", "pip",
                             "--disable-pip-version-check", "check"])
            pip_returncode = result.returncode
            pip_output = (result.stdout + result.stderr).strip()[:1200]
        config = configparser.ConfigParser(interpolation=None)
        config.read(prefix / "pip.ini", encoding="utf-8")
        guards = {name: config.getboolean(name, "require-virtualenv", fallback=False)
                  for name in ("install", "uninstall")}
        guards["conda"] = (prefix / "conda-meta/frozen").is_file()
        drift = {}
        for kind, entries in actual.items():
            expected = baseline[kind]
            if not isinstance(expected, list) or not all(isinstance(x, str) for x in expected):
                raise ValueError(f"Invalid {kind} inventory")
            if entries != sorted(expected):
                drift[kind] = {"added": sorted(set(entries) - set(expected)),
                               "removed": sorted(set(expected) - set(entries))}
        details = {"guards": guards, "counts": {k: len(v) for k, v in actual.items()},
                   "drift": drift, "pip_check": pip_output}
        if drift or not all(guards.values()) or pip_returncode:
            return CheckResult(check, "FAIL", "Review base guards, dependencies and drift.", details)
        return CheckResult(check, "PASS", f"Base protected, {len(actual['python'])} Python packages.", details)
    except (OSError, ValueError, KeyError, TypeError, StopIteration, configparser.Error, yaml.YAMLError) as exc:
        return CheckResult(check, "ERROR", f"Cannot verify Anaconda base: {exc}")


def _resolve_codex_bridge_dirs() -> tuple[Path, Path]:
    """Resolve codex-bridge state/log dirs without importing the MCP server stack."""
    state_override = os.environ.get("CODEX_BRIDGE_STATE_DIR")
    log_override = os.environ.get("CODEX_BRIDGE_LOG_DIR")
    if state_override and log_override:
        return Path(state_override), Path(log_override)

    roots = load_manifest()["runtime_roots"]
    mcp_root = Path(roots["mcp"]) / "state"
    log_root = Path(roots["workspace_logs"])

    state_dir = Path(state_override) if state_override else (mcp_root / "codex-bridge")
    log_dir = Path(log_override) if log_override else (log_root / "codex-bridge")
    return state_dir, log_dir


def check_codex_bridge(
    *,
    state_dir: Path | None = None,
    log_dir: Path | None = None,
    codex_bin: str | None = None,
    lookback_days: int = 7,
    now: datetime | None = None,
) -> CheckResult:
    """Read-only health check for the local Antigravity-Codex stdio MCP bridge."""
    import shutil
    from scripts.mcp.codex_bridge.backend_exec import resolve_codex_binary
    from scripts.mcp.codex_bridge.session_store import is_session_entry_expired, parse_iso_utc

    check = "codex-bridge"
    now_dt = now or datetime.now(timezone.utc)
    issues: list[str] = []

    try:
        resolved_bin = resolve_codex_binary(codex_bin)
        if not (Path(resolved_bin).is_file() or shutil.which(resolved_bin)):
            issues.append(f"Codex CLI binary does not exist: {resolved_bin}")
            resolved_bin = None
    except FileNotFoundError as exc:
        resolved_bin = None
        issues.append(str(exc))

    try:
        default_state, default_log = _resolve_codex_bridge_dirs()
    except (OSError, KeyError, ValueError) as exc:
        return CheckResult(check, "ERROR", f"Cannot resolve codex-bridge runtime dirs: {exc}")

    target_state = state_dir if state_dir is not None else default_state
    target_log = log_dir if log_dir is not None else default_log
    sessions_file = target_state / "sessions.json"
    audit_file = target_log / "invocations.ndjson"

    session_stats = {
        "path": str(sessions_file),
        "exists": sessions_file.is_file(),
        "total": 0,
        "read_only": 0,
        "workspace_write": 0,
        "expired": 0,
    }
    if sessions_file.is_file():
        try:
            raw_sessions = json.loads(sessions_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            issues.append(f"Corrupted sessions.json: {exc}")
        else:
            if not isinstance(raw_sessions, dict):
                issues.append("sessions.json root must be a JSON object")
            else:
                session_stats["total"] = len(raw_sessions)
                for entry in raw_sessions.values():
                    if isinstance(entry, dict):
                        mode = entry.get("mode")
                        if mode == "read-only":
                            session_stats["read_only"] += 1
                        elif mode == "workspace-write":
                            session_stats["workspace_write"] += 1
                        if is_session_entry_expired(entry, now=now_dt):
                            session_stats["expired"] += 1

    cutoff = now_dt - timedelta(days=max(1, lookback_days))
    audit_stats = {
        "path": str(audit_file),
        "exists": audit_file.is_file(),
        "lookback_days": lookback_days,
        "total": 0,
        "ok": 0,
        "quota_exhausted": 0,
        "rate_limited": 0,
        "scope_violation": 0,
        "failed": 0,
        "malformed_lines": 0,
    }
    if audit_file.is_file():
        try:
            for line in audit_file.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    entry = json.loads(stripped)
                except json.JSONDecodeError:
                    audit_stats["malformed_lines"] += 1
                    continue
                if not isinstance(entry, dict):
                    audit_stats["malformed_lines"] += 1
                    continue
                ts = parse_iso_utc(entry.get("timestamp"))
                if ts is None:
                    audit_stats["malformed_lines"] += 1
                    continue
                if not (cutoff <= ts <= now_dt):
                    continue
                audit_stats["total"] += 1
                if entry.get("ok"):
                    audit_stats["ok"] += 1
                else:
                    audit_stats["failed"] += 1
                status = entry.get("status")
                error_kind = entry.get("error_kind")
                if status == "quota_exhausted" or error_kind == "quota_exhausted":
                    audit_stats["quota_exhausted"] += 1
                if status == "rate_limited" or error_kind == "rate_limited":
                    audit_stats["rate_limited"] += 1
                if status == "scope_violation":
                    audit_stats["scope_violation"] += 1
        except OSError as exc:
            issues.append(f"Cannot read invocations.ndjson: {exc}")

    details = {
        "codex_bin": resolved_bin,
        "sessions": session_stats,
        "recent_audit": audit_stats,
        "issues": issues,
    }
    if issues:
        return CheckResult(check, "FAIL", "; ".join(issues), details)
    summary = (
        f"Codex CLI ready; {session_stats['total']} session(s)"
        f" ({session_stats['expired']} expired); last {lookback_days}d: "
        f"{audit_stats['total']} call(s), {audit_stats['quota_exhausted']} quota_exhausted, "
        f"{audit_stats['scope_violation']} scope_violation."
    )
    return CheckResult(check, "PASS", summary, details)


def run_health(
    *,
    with_tests: bool = False,
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] = run_process,
    hygiene_checker: Callable[[], CheckResult] = check_hygiene,
    hermes_guard_checker: Callable[[], CheckResult] = check_hermes_guard,
    platform_guard_checker: Callable[[], CheckResult] = check_platform_agent_guards,
    python_base_checker: Callable[[], CheckResult] = check_python_base,
    codex_bridge_checker: Callable[[], CheckResult] = check_codex_bridge,
) -> dict[str, Any]:
    check_tasks: list[Callable[[], CheckResult]] = [
        lambda: check_bootstrap(runner),
        lambda: check_knowledge(runner),
        lambda: check_reports(runner),
        lambda: check_links(runner),
        hygiene_checker,
        hermes_guard_checker,
        platform_guard_checker,
        check_deepseek_desktop_contract,
        python_base_checker,
        codex_bridge_checker,
    ]
    if with_tests:
        check_tasks.append(lambda: check_tests(runner))

    with ThreadPoolExecutor(max_workers=min(8, len(check_tasks))) as executor:
        futures = [executor.submit(task) for task in check_tasks]
        checks = [future.result() for future in futures]

    statuses = {check.status for check in checks}
    if "ERROR" in statuses:
        status = "ERROR"
    elif "FAIL" in statuses:
        status = "NEEDS_ATTENTION"
    else:
        status = "PASS"

    reports_check = next((check for check in checks if check.check_id == "reports"), None)
    if reports_check is None:
        snapshot_status = "UNKNOWN"
    elif reports_check.status == "PASS":
        snapshot_status = "FRESH"
    elif reports_check.status == "WARN":
        snapshot_status = "STALE"
    else:
        snapshot_status = "ERROR"

    advisories = [check.check_id for check in checks if check.status == "WARN"]

    return {
        "status": status,
        "operational_status": status,
        "snapshot_status": snapshot_status,
        "advisories": advisories,
        "workspace_root": str(WORKSPACE_ROOT),
        "with_tests": with_tests,
        "checks": [asdict(check) for check in checks],
        "note": "This command is read-only and does not refresh reports or modify source files.",
    }


def main() -> int:
    args = build_parser().parse_args()
    payload = run_health(with_tests=args.with_tests)
    if args.format == "json":
        print(json.dumps(payload, indent=2))
    else:
        render_text(payload)
    if payload["status"] == "PASS":
        return 0
    if payload["status"] == "NEEDS_ATTENTION":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

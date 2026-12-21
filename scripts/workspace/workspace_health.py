from __future__ import annotations

import configparser
import json
import os
import subprocess
import sys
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
    if result.returncode != 0 or payload.get("status") != "PASS":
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
    reports = payload.get("reports", [])
    stale = [report.get("report_id") for report in reports if report.get("status") != "FRESH"]
    if result.returncode != 0 or stale:
        names = ", ".join(str(name) for name in stale) or "unknown"
        return CheckResult("reports", "FAIL", f"Stale or missing report groups: {names}.", payload)
    return CheckResult("reports", "PASS", f"{len(reports)} current report groups are fresh.", payload)


def check_links(
    runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] = run_process,
) -> CheckResult:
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
    config_path = config_path or HERMES_HOME / "config.yaml"
    allowlist_path = allowlist_path or HERMES_HOME / "shell-hooks-allowlist.json"
    findings: list[str] = []
    try:
        config = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
        allowlist = json.loads(allowlist_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return CheckResult(
            "hermes-guard",
            "FAIL",
            "Hermes runtime governance configuration could not be read.",
            {"error": str(exc)},
        )

    hooks = config.get("hooks", {})
    required_events = ("pre_tool_call", "post_tool_call", "pre_llm_call")
    configured_commands: dict[str, str] = {}
    configured_entries: dict[str, dict[str, Any]] = {}
    for event in required_events:
        entries = hooks.get(event, [])
        entry = next(
            (
                entry
                for entry in entries
                if isinstance(entry, dict)
                and ("-m scripts.workspace.hermes_workspace_guard" in str(entry.get("command", ""))
                     or HERMES_GUARD_SCRIPT.as_posix().casefold() in str(entry.get("command", "")).replace("\\", "/").casefold())
            ),
            None,
        )
        if entry is None:
            findings.append(f"missing {event} workspace guard hook")
        else:
            command = str(entry.get("command", ""))
            configured_commands[event] = command
            configured_entries[event] = entry

    approvals = {
        (str(entry.get("event", "")), str(entry.get("command", ""))): entry
        for entry in allowlist.get("approvals", [])
        if isinstance(entry, dict)
    }
    expected_mtime = (
        datetime.fromtimestamp(
            HERMES_GUARD_SCRIPT.stat().st_mtime,
            tz=timezone.utc,
        )
        .isoformat()
        .replace("+00:00", "Z")
        if HERMES_GUARD_SCRIPT.exists()
        else None
    )
    for event, command in configured_commands.items():
        approval = approvals.get((event, command))
        if approval is None:
            findings.append(f"{event} workspace guard hook is not allowlisted")
        elif approval.get("script_mtime_at_approval") != expected_mtime:
            findings.append(
                f"{event} workspace guard hook changed after approval"
            )

    pre_tool_matcher = str(
        configured_entries.get("pre_tool_call", {}).get("matcher", "")
    )
    required_pre_tool_matches = {
        "patch",
        "write_file",
        "terminal",
        "skill_manage",
        "execute_code",
        "process",
        "browser_.*",
        "mcp_.*",
    }
    configured_matches = {
        value.strip() for value in pre_tool_matcher.split("|") if value.strip()
    }
    if not required_pre_tool_matches.issubset(configured_matches):
        findings.append("Hermes pre_tool_call matcher does not cover all guarded tools")

    terminal_cwd = str(config.get("terminal", {}).get("cwd", WORKSPACE_ROOT))
    if absolute_path_is_within(terminal_cwd, WORKSPACE_SOURCE_ROOT):
        findings.append("Hermes terminal cwd still points inside the workspace")

    filesystem = config.get("mcp_servers", {}).get("filesystem", {})
    roots = {
        str(value).replace("/", "\\").rstrip("\\").casefold()
        for value in filesystem.get("args", [])
    }
    if {r"d:\ai", r"d:\dev"} & roots:
        findings.append("Hermes filesystem MCP still exposes a broad drive root")
    if not REQUIRED_AGENT_READ_ROOTS.issubset(roots):
        findings.append(
            "Hermes filesystem MCP is missing character runtime-loop read roots"
        )
    excluded = {
        str(value)
        for value in filesystem.get("tools", {}).get("exclude", [])
    }
    required_exclusions = {
        "write_file",
        "edit_file",
        "create_directory",
        "move_file",
    }
    if not required_exclusions.issubset(excluded):
        findings.append("Hermes filesystem MCP mutation tools are not excluded")

    if not config.get("skills", {}).get("guard_agent_created", False):
        findings.append("Hermes agent-created skill guard is disabled")
    if not HERMES_GUARD_SCRIPT.exists():
        findings.append("tracked Hermes workspace guard script is missing")

    if config.get("skills", {}).get("creation_nudge_interval") != 0:
        findings.append("Hermes automatic skill creation trigger is not disabled")
    if config.get("skills", {}).get("write_approval") is not True:
        findings.append("Hermes native per-change skill approval is disabled")
    if config.get("curator", {}).get("enabled") is not False:
        findings.append("Hermes automatic curator is not disabled")
    if configured_entries.get("pre_tool_call", {}).get("fail_closed") is not True:
        findings.append("Hermes pre-tool guard must fail closed")
    if any("-m scripts.workspace.hermes_workspace_guard" in c for c in configured_commands.values()):
        findings.append("Hermes guard launch still depends on its current directory")
    # Behavioral probes intentionally perform no tool dispatch or writes.
    from scripts.workspace import hermes_workspace_guard as guard
    from scripts.workspace.hermes_skill_deployment import status as approval_status
    runtime_status = approval_status(config_path.parent)
    if runtime_status["status"] != "PASS":
        findings.append(runtime_status.get("reason") or "Hermes approval adapter/fallback state is not healthy")
    for name, args in (("skill_manage", {"action": "create", "name": "health-probe"}),
                       ("terminal", {"command": "python arbitrary_mutation.py"}),
                       ("execute_code", {"code": "pass"})):
        decision = guard.evaluate({"hook_event_name": "pre_tool_call", "tool_name": name,
                                   "tool_input": args, "session_id": "readonly-health-probe",
                                   "cwd": str(config_path.parent / "cache/staging")})
        if decision.get("action") != "block":
            findings.append(f"Hermes default-deny behavior probe failed: {name}")

    if findings:
        return CheckResult(
            "hermes-guard",
            "FAIL",
            "Hermes runtime governance is not fully enforced.",
            {"findings": findings},
        )
    return CheckResult(
        "hermes-guard",
        "PASS",
        ("Hermes hooks, offline approval guard and isolated chat gateway verified."
         if runtime_status.get("gateway_profile") == "isolated_chat"
         else "Hermes hooks and behavioral approval probes passed."),
        {"skill_approval": runtime_status},
    )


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
        actual = python_base_inventory(prefix)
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
        result = runner([str(prefix / "python.exe"), "-IB", "-m", "pip",
                         "--disable-pip-version-check", "check"])
        details = {"guards": guards, "counts": {k: len(v) for k, v in actual.items()},
                   "drift": drift, "pip_check": (result.stdout + result.stderr).strip()[:1200]}
        if drift or not all(guards.values()) or result.returncode:
            return CheckResult(check, "FAIL", "Review base guards, dependencies and drift.", details)
        return CheckResult(check, "PASS", f"Base protected, {len(actual['python'])} Python packages.", details)
    except (OSError, ValueError, KeyError, TypeError, StopIteration, configparser.Error, yaml.YAMLError) as exc:
        return CheckResult(check, "ERROR", f"Cannot verify Anaconda base: {exc}")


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
    from scripts.mcp.codex_bridge.server import _resolve_manifest_runtime_dirs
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
        default_state, default_log = _resolve_manifest_runtime_dirs()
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
    checks = [
        check_bootstrap(runner),
        check_knowledge(runner),
        check_reports(runner),
        check_links(runner),
        hygiene_checker(),
        hermes_guard_checker(),
        platform_guard_checker(),
        check_deepseek_desktop_contract(),
        python_base_checker(),
        codex_bridge_checker(),
    ]
    if with_tests:
        checks.append(check_tests(runner))

    statuses = {check.status for check in checks}
    if "ERROR" in statuses:
        status = "ERROR"
    elif "FAIL" in statuses:
        status = "NEEDS_ATTENTION"
    else:
        status = "PASS"
    return {
        "status": status,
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

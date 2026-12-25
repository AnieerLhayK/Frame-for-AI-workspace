"""Workspace governance guard: pre-flight write authorization & post-flight diff audit."""

from __future__ import annotations

import fnmatch
import hashlib
import re
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable

import yaml

WORKSPACE_ROOT = Path(__file__).resolve().parents[3]
GOVERNANCE_POLICY_PATH = WORKSPACE_ROOT / "shared" / "governance" / "agent_governance.yaml"

AgentCheckFn = Callable[[str, str, str, str], tuple[bool, str]]


@dataclass
class GitBaseline:
    """Snapshot of a worktree's status and dirty-file digests prior to a Codex write turn."""

    worktree: Path
    status_by_path: dict[str, str]
    digest_by_path: dict[str, str | None]


@dataclass
class PreflightResult:
    ok: bool
    reason: str = ""
    worktree: Path | None = None
    normalized_allowed_paths: list[str] = field(default_factory=list)
    baseline: GitBaseline | None = None


@dataclass
class PostflightAudit:
    ok: bool
    changed_files: list[str] = field(default_factory=list)
    out_of_scope_files: list[str] = field(default_factory=list)
    governance_hits: list[str] = field(default_factory=list)
    unauthorized_files: list[str] = field(default_factory=list)
    diff_stat: str = ""


def normalize_scope_pattern(raw: str) -> str:
    """Normalize a relative file path and reject traversal/absolute paths."""
    cleaned = raw.strip().replace("\\", "/")
    if not cleaned:
        raise ValueError("allowed_paths entries must not be empty.")
    if cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":"):
        raise ValueError(f"allowed_paths entry must be relative to worktree: '{raw}'")
    parts = PurePosixPath(cleaned).parts
    if (
        not parts
        or any(c in cleaned for c in "*?[]:")
        or any(part.lower() == ".git" or part.endswith((".", " ")) for part in parts)
        or PurePosixPath(cleaned).as_posix() != cleaned
    ):
        raise ValueError("Use canonical, exact relative file paths only")
    if ".." in parts:
        raise ValueError(f"allowed_paths entry must not contain '..': '{raw}'")
    return cleaned.rstrip("/")


def check_task_scope(caller: str, task_id: str, paths: list[str]) -> None:
    from scripts.workspace.task_record_store import active_registration, read_record
    from scripts.workspace.verify_change_scope import scope_matches

    if not re.fullmatch(r"TASK-[0-9]{8}-[0-9]{3,}", task_id):
        raise ValueError("Invalid TASK id")
    active_registration(task_id, "workspace_write")
    _, task = read_record(task_id)
    owner = task["owner"]
    if owner["agent"] != caller or task.get("ended_at"):
        raise ValueError("TASK owner mismatch or ended TASK")
    cmd = [
        sys.executable,
        "-m",
        "scripts.workspace.resolve_task_context",
        task["task_type"],
        "--format",
        "json",
        "--no-token-count",
    ]
    for binding in owner.get("bindings", []):
        cmd.extend(["--bind", binding])
    result = subprocess.run(
        cmd, cwd=WORKSPACE_ROOT, stdin=subprocess.DEVNULL, capture_output=True, timeout=45
    )
    if result.returncode:
        raise ValueError("TASK resolution failed")
    resolved = json.loads(result.stdout)
    if resolved.get("errors"):
        raise ValueError("Invalid TASK scope")
    scopes = resolved["context"]["write_scope"]
    for path in paths:
        if not any(scope_matches(path, scope) for scope in scopes):
            raise ValueError(f"Outside TASK write scope: {path}")


def load_governance_structure_patterns(policy_path: Path = GOVERNANCE_POLICY_PATH) -> list[str]:
    """Load `governance_structure` path patterns from agent_governance.yaml."""
    if not policy_path.exists():
        return []
    try:
        data = yaml.safe_load(policy_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    for item in data.get("surface_classes", []):
        if isinstance(item, dict) and item.get("id") == "governance_structure":
            patterns = item.get("path_patterns", [])
            return [str(p) for p in patterns if isinstance(p, str)]
    return []


def is_governance_structure_path(rel_path: str, patterns: list[str]) -> bool:
    norm = rel_path.replace("\\", "/").removeprefix("./")
    for pat in patterns:
        if pat.startswith("**/"):
            suffix = pat[3:]
            if norm == suffix or norm.endswith("/" + suffix):
                return True
        if fnmatch.fnmatch(norm, pat):
            return True
        if pat.endswith("/**"):
            prefix = pat[:-3]
            if norm == prefix or norm.startswith(prefix + "/"):
                return True
    return False


def default_workspace_agent_check(
    caller_agent: str,
    operation: str,
    rel_path: str,
    record_id: str,
) -> tuple[bool, str]:
    """Invoke the canonical Workspace CLI `agent check` for write authorization."""
    cmd = [
        sys.executable,
        "-m",
        "scripts.workspace.workspace_cli",
        "agent",
        "check",
        "--agent",
        caller_agent,
        "--operation",
        operation,
        "--path",
        rel_path,
        "--record-id",
        record_id,
        "--format",
        "json",
    ]
    res = subprocess.run(
        cmd,
        cwd=str(WORKSPACE_ROOT),
        stdin=subprocess.DEVNULL,
        timeout=45,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    output = (res.stdout or res.stderr or "").strip()
    if res.returncode == 0:
        try:
            payload = json.loads(res.stdout)
            allowed = (
                isinstance(payload, dict)
                and payload.get("status") == "ALLOW"
                and payload.get("agent") == caller_agent
                and payload.get("operation") == operation
            )
            reason = (
                str(payload.get("reason", "authorization result"))
                if isinstance(payload, dict)
                else "invalid response"
            )
            return allowed, reason
        except json.JSONDecodeError:
            return False, "Malformed authorization response"
    try:
        payload = json.loads(res.stdout)
        reason = str(payload.get("reason") or payload.get("error") or output)
    except json.JSONDecodeError:
        reason = output or f"workspace agent check failed (exit {res.returncode})"
    return False, reason


def _file_sha256(path: Path) -> str | None:
    if path.is_symlink():
        return str(path.readlink())
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(65536)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()
    except OSError as exc:
        raise ValueError("Cannot audit file") from exc


def verify_git_worktree(worktree: Path) -> tuple[bool, str]:
    """Verify that `worktree` is an existing directory inside a valid Git worktree."""
    if not worktree.exists() or not worktree.is_dir():
        return False, f"Target worktree does not exist or is not a directory: '{worktree}'"
    res = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=str(worktree),
        stdin=subprocess.DEVNULL,
        timeout=45,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if res.returncode != 0:
        return False, f"Target directory is not a valid Git worktree: '{worktree}'"
    return True, res.stdout.strip()


def capture_git_baseline(worktree: Path) -> GitBaseline:
    """Capture `git status --porcelain=v1 -uall` and content hashes for dirty files."""
    res = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "--no-renames", "-uall"],
        cwd=str(worktree),
        stdin=subprocess.DEVNULL,
        timeout=45,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    status_by_path: dict[str, str] = {}
    digest_by_path: dict[str, str | None] = {}
    if res.returncode:
        raise ValueError("Git status failed, audit unavailable")
    for line in res.stdout.split("\0"):
        if line:
            path_part = line[3:]
            status_by_path[path_part] = line[:2]
            digest_by_path[path_part] = _file_sha256(worktree / path_part)
    return GitBaseline(
        worktree=worktree,
        status_by_path=status_by_path,
        digest_by_path=digest_by_path,
    )


def get_diff_stat(worktree: Path) -> str:
    res = subprocess.run(
        ["git", "diff", "--stat"],
        cwd=str(worktree),
        stdin=subprocess.DEVNULL,
        timeout=45,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return res.stdout.strip() if res.returncode == 0 else ""


class GovernanceGuard:
    """Enforces pre-flight TASK/agent authorization and post-flight scope auditing."""

    def __init__(
        self,
        agent_checker: AgentCheckFn = default_workspace_agent_check,
        governance_patterns: list[str] | None = None,
        root: Path = WORKSPACE_ROOT,
        task_checker: Callable = check_task_scope,
    ) -> None:
        self.root = root.resolve()
        self.task_checker = task_checker
        self._agent_checker = agent_checker
        self._governance_patterns = (
            governance_patterns
            if governance_patterns is not None
            else load_governance_structure_patterns()
        )

    def check_write_preflight(
        self,
        *,
        caller_agent: str,
        record_id: str,
        worktree: Path | str,
        allowed_paths: list[str],
    ) -> PreflightResult:
        if not caller_agent or not caller_agent.strip():
            return PreflightResult(ok=False, reason="caller_agent is required.")
        if not record_id or not record_id.strip():
            return PreflightResult(
                ok=False,
                reason="record_id (active TASK ID) is required for codex_implement.",
            )
        if not allowed_paths:
            return PreflightResult(
                ok=False,
                reason="allowed_paths must specify at least one exact relative file path.",
            )

        resolved_wt = Path(worktree).resolve()
        wt_ok, wt_msg = verify_git_worktree(resolved_wt)
        if not wt_ok:
            return PreflightResult(ok=False, reason=wt_msg)

        if resolved_wt != self.root or Path(wt_msg).resolve() != resolved_wt:
            return PreflightResult(False, "Expected the registered worktree root")
        if not self._governance_patterns:
            return PreflightResult(False, "Governance policy unavailable")
        normalized: list[str] = []
        for raw_path in allowed_paths:
            try:
                normalized.append(normalize_scope_pattern(raw_path))
            except ValueError as exc:
                return PreflightResult(ok=False, reason=str(exc))

        try:
            self.task_checker(caller_agent, record_id, normalized)
        except (KeyError, ValueError, OSError, RuntimeError) as exc:
            return PreflightResult(False, str(exc))
        for pat in normalized:
            target = resolved_wt / pat
            if (
                target.resolve() != target
                or target.is_dir()
                or is_governance_structure_path(pat, self._governance_patterns)
            ):
                return PreflightResult(False, f"Protected or indirect target: {pat}")
            check_target = pat
            allowed, reason = self._agent_checker(caller_agent, "write", check_target, record_id)
            if not allowed:
                return PreflightResult(
                    ok=False,
                    reason=(
                        f"Write authorization denied for agent '{caller_agent}' "
                        f"on '{pat}' (TASK '{record_id}'): {reason}"
                    ),
                )

        baseline = capture_git_baseline(resolved_wt)
        return PreflightResult(
            ok=True,
            worktree=resolved_wt,
            normalized_allowed_paths=normalized,
            baseline=baseline,
        )

    def audit_write_postflight(
        self,
        *,
        caller_agent: str,
        record_id: str,
        baseline: GitBaseline,
        allowed_paths: list[str],
    ) -> PostflightAudit:
        """Compare post-turn worktree state against pre-flight baseline without reverting."""
        after = capture_git_baseline(baseline.worktree)
        all_paths = sorted(set(baseline.status_by_path) | set(after.status_by_path))

        changed: list[str] = []
        for rel in all_paths:
            before_status = baseline.status_by_path.get(rel)
            after_status = after.status_by_path.get(rel)
            before_digest = baseline.digest_by_path.get(rel)
            after_digest = after.digest_by_path.get(rel)
            if before_status != after_status or before_digest != after_digest:
                changed.append(rel)

        out_of_scope: list[str] = []
        governance_hits: list[str] = []
        unauthorized: list[str] = []

        for rel in changed:
            if rel not in allowed_paths:
                out_of_scope.append(rel)
            if is_governance_structure_path(rel, self._governance_patterns):
                governance_hits.append(rel)
            allowed, _ = self._agent_checker(caller_agent, "write", rel, record_id)
            if not allowed:
                unauthorized.append(rel)

        ok = not (out_of_scope or governance_hits or unauthorized)
        return PostflightAudit(
            ok=ok,
            changed_files=changed,
            out_of_scope_files=out_of_scope,
            governance_hits=governance_hits,
            unauthorized_files=unauthorized,
            diff_stat=get_diff_stat(baseline.worktree),
        )

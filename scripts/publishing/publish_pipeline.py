"""Unified, versioned publishing pipeline for registered public projections.

Models every projection run through explicit immutable plans and five ordered stages:
    plan -> validate -> render -> apply -> verify

All registered CLI publishers (`sync_public_projections.py`, `registered_repo_sync.py`,
and the `sync_*_repo.py` adapters) as well as the thin dashboard adapter consume this
single pipeline so selection, guardrails, rendering, and verification are never duplicated.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import difflib
import hashlib
import importlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from typing import Any, Callable, Literal, Sequence

from scripts.publishing import registered_repo_sync as sync
from scripts.publishing import workspace_state
from scripts.publishing.projection_storage import reject_linked_payload
from scripts.workspace.governance import configuration as gov_config
from scripts.workspace.runtime import WORKSPACE_ROOT

PLAN_SCHEMA_VERSION = "1.0"

PublishMode = Literal["dry-run", "preview", "push"]
StageName = Literal["plan", "validate", "render", "apply", "verify"]
StageStatus = Literal["pending", "running", "passed", "blocked", "failed", "skipped"]

PIPELINE_STAGES: tuple[StageName, ...] = (
    "plan",
    "validate",
    "render",
    "apply",
    "verify",
)

# Local-only machine configuration files that must NEVER appear in any public projection.
FORBIDDEN_PUBLIC_FILENAMES: frozenset[str] = frozenset(
    {
        "workspace.local.yaml",
        ".env",
    }
)

# Canonical single-place definition of editable source and asset locations per publisher id.
# Disposable staging paths from agent_governance.yaml are NEVER exposed as editable locations.
TARGET_LAYOUTS: dict[str, dict[str, Any]] = {
    "frame_for_ai_workspace": {
        "name": "Frame",
        "description": "Workspace 公开框架模板投影（多处框架文件聚合）",
        "sources": (
            ("工作区脚本（scripts）", "scripts"),
            ("共享治理策略（shared）", "shared"),
            ("工程方法论（WORKSPACE_ENGINEERING）", "WORKSPACE_ENGINEERING"),
            ("使用指南（USAGE_GUIDES）", "USAGE_GUIDES"),
        ),
        "assets": (
            ("Frame 首页模板与专属资产", "scripts/publishing/readme_templates/frame"),
        ),
        "source_prefixes": (
            "scripts/",
            "shared/",
            "WORKSPACE_ENGINEERING/",
            "USAGE_GUIDES/",
            "README",
            "AGENTS.md",
        ),
    },
    "chatty_ch_system": {
        "name": "Chatty",
        "description": "角色写作与风格诊断工程公开投影",
        "sources": (
            ("角色系统源码（packages/character-system）", "packages/character-system"),
        ),
        "assets": (
            ("Chatty 首页与专属模板", "packages/character-system/distribution/public-projection/templates"),
        ),
        "source_prefixes": ("packages/character-system/",),
    },
    "anieer_skills": {
        "name": "Anieer_skills",
        "description": "契约选中的 Workspace 原生技能聚合公开库",
        "sources": (
            ("内容类技能（skills/internal/content）", "skills/internal/content"),
            ("工程类技能（skills/internal/engineering）", "skills/internal/engineering"),
            ("治理类技能（skills/internal/governance）", "skills/internal/governance"),
            ("效率类技能（skills/internal/productivity）", "skills/internal/productivity"),
        ),
        "assets": (
            ("Anieer_skills 首页、契约与专属资产", "scripts/publishing/readme_templates/anieer-skills"),
        ),
        "source_prefixes": (
            "skills/internal/",
            "scripts/publishing/readme_templates/anieer-skills/",
        ),
    },
    "ai_workbench": {
        "name": "ai-workbench",
        "description": "AI Workbench 个人桌面控制台与独立便携包",
        "sources": (
            ("ai-workbench 源码（packages/ai-workbench）", "packages/ai-workbench"),
        ),
        "assets": (
            ("首页、协议与 CI（packages/ai-workbench）", "packages/ai-workbench"),
        ),
        "source_prefixes": ("packages/ai-workbench/",),
    },
    "codex_antigravity_mcp": {
        "name": "codex-antigravity-mcp",
        "description": "独立 CLI 与桌面桥接公开投影",
        "sources": (
            ("桥接包源码（packages/codex-agy-family）", "packages/codex-agy-family"),
        ),
        "assets": (
            ("契约与 CI 模板（packages/codex-agy-family）", "packages/codex-agy-family"),
        ),
        "source_prefixes": ("packages/codex-agy-family/",),
    },
}

_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_HTML_IMG_RE = re.compile(r'<img\b[^>]*\bsrc=["\']([^"\']+)["\']', re.IGNORECASE)


# ---------------------------------------------------------------------------
# Versioned, immutable pipeline contracts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StageResult:
    """Immutable outcome record for one pipeline stage."""

    stage: StageName
    status: StageStatus
    detail: str = ""
    next_action: str = ""


@dataclass(frozen=True)
class ProjectionTargetSpec:
    """Immutable static specification of one registered projection target."""

    publisher_id: str
    publisher_script: str
    staging_path: Path
    remote_url: str
    web_url: str
    name: str
    description: str = ""
    contract_file: str = ""
    license_file: str = ""
    sources: tuple[tuple[str, str], ...] = ()
    assets: tuple[tuple[str, str], ...] = ()
    source_prefixes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProjectionPlan:
    """Versioned, immutable execution plan for one projection target."""

    publisher_id: str
    publisher_script: str
    staging_path: Path
    remote_url: str
    mode: PublishMode
    record_id: str
    agent: str
    skip_tests: bool = False
    force_dirty: bool = False
    source_revision: str = ""
    contract_file: str = ""
    license_file: str = ""
    schema_version: str = PLAN_SCHEMA_VERSION
    stages: tuple[StageName, ...] = PIPELINE_STAGES

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "publisher_id": self.publisher_id,
            "publisher_script": self.publisher_script,
            "staging_path": str(self.staging_path),
            "remote_url": self.remote_url,
            "mode": self.mode,
            "record_id": self.record_id,
            "agent": self.agent,
            "skip_tests": self.skip_tests,
            "force_dirty": self.force_dirty,
            "source_revision": self.source_revision,
            "contract_file": self.contract_file,
            "license_file": self.license_file,
            "stages": list(self.stages),
        }


@dataclass(frozen=True)
class PublishPlan:
    """Versioned, immutable batch or single-target publish plan."""

    mode: PublishMode
    record_id: str
    agent: str
    targets: tuple[ProjectionPlan, ...]
    skip_tests: bool = False
    force_dirty: bool = False
    schema_version: str = PLAN_SCHEMA_VERSION
    stages: tuple[StageName, ...] = PIPELINE_STAGES

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "mode": self.mode,
            "record_id": self.record_id,
            "agent": self.agent,
            "skip_tests": self.skip_tests,
            "force_dirty": self.force_dirty,
            "stages": list(self.stages),
            "targets": [target.to_dict() for target in self.targets],
        }


@dataclass(frozen=True)
class PublishExecutionResult:
    """Immutable outcome of executing one ProjectionPlan through all stages."""

    plan: ProjectionPlan
    status: Literal["succeeded", "blocked", "failed", "skipped"]
    stages: tuple[StageResult, ...]
    source_revision: str = ""
    published_head: str = ""
    preview_branch: str = ""
    preview_commit: str = ""
    preview_remote_url: str = ""
    error: str = ""
    blocked_stage: str = ""
    next_action: str = ""
    rendered_files: tuple[str, ...] = ()


@dataclass(frozen=True)
class InspectionChange:
    """One categorized file difference between rendered projection and remote."""

    path: str
    kind: Literal["added", "modified", "deleted", "unscoped_local"]
    summary: str = ""
    source_path: str = ""


@dataclass(frozen=True)
class MarkdownImageCheck:
    """Verification result for one image referenced by a rendered Markdown file."""

    source_markdown: str
    image_ref: str
    resolved_path: str
    exists: bool


@dataclass(frozen=True)
class TargetStatusSnapshot:
    """Read-only inspection snapshot for one registered projection target."""

    target_id: str
    state: Literal["unverified", "checking", "synced", "pending", "remote_drift", "error"]
    checked_at: str
    last_success_at: str = ""
    remote_head: str = ""
    remote_short_head: str = ""
    provenance_revision: str = ""
    local_head: str = ""
    local_uncommitted: bool = False
    committed_pending: bool = False
    remote_extra_changes: bool = False
    changes: tuple[InspectionChange, ...] = ()
    summary_text: str = ""
    error_message: str = ""
    recovery_hint: str = ""
    source_fingerprint: str = ""
    generated_dir: Path | None = None


@dataclass(frozen=True)
class FileDiffSnapshot:
    """Read-only before/after diff for one file in a projection target."""

    target_id: str
    path: str
    kind: Literal["added", "modified", "deleted", "unscoped_local"]
    before_label: str
    after_label: str
    before_text: str
    after_text: str
    unified_diff: str
    is_binary: bool = False
    note: str = ""


@dataclass(frozen=True)
class LocalPreviewSnapshot:
    """Isolated local render result for previewing README, images, and inventory."""

    target_id: str
    output_dir: str
    files: tuple[str, ...]
    readme_files: dict[str, str]
    image_checks: tuple[MarkdownImageCheck, ...] = ()
    checks_passed: bool = True
    check_summary: str = ""
    warnings: tuple[str, ...] = ()
    source_fingerprint: str = ""
    remote_head: str = ""
    created_at: str = ""


@dataclass(frozen=True)
class RemotePreviewHandle:
    """Active temporary remote preview branch created via the unified pipeline."""

    target_id: str
    branch_name: str
    commit_sha: str
    remote_url: str
    preview_url: str
    staging_path: str
    created_at: str


@dataclass(frozen=True)
class PreviewCleanupOutcome:
    """Outcome of guarded remote preview branch deletion."""

    cleaned: bool
    branch_name: str
    message: str
    branch_url: str = ""
    manual_action: str = ""


@dataclass(frozen=True)
class StepProgressEvent:
    """Progress notification emitted during governed batch execution."""

    target_id: str
    step_id: str
    step_title: str
    status: StageStatus
    detail: str = ""
    next_action: str = ""


@dataclass(frozen=True)
class TargetBatchOutcome:
    """Outcome for one target in a governed batch publish run."""

    target_id: str
    status: Literal["succeeded", "blocked", "failed", "skipped"]
    message: str
    blocked_step: str = ""
    next_action: str = ""
    published_head: str = ""
    web_url: str = ""
    steps: tuple[StepProgressEvent, ...] = ()


# ---------------------------------------------------------------------------
# Pure helpers & guardrails
# ---------------------------------------------------------------------------


def now_label() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def remote_url_to_web_url(remote_url: str) -> str:
    """Convert git@github.com:owner/repo.git or https URL to a clickable HTTPS URL."""
    url = remote_url.strip()
    if url.startswith("git@github.com:"):
        slug = url.removeprefix("git@github.com:").removesuffix(".git")
        return f"https://github.com/{slug}"
    if url.startswith("https://") or url.startswith("http://"):
        return url.removesuffix(".git")
    return url


def validate_destination_path(base_dir: Path, rel_path: str) -> Path:
    """Reject empty, absolute, drive-qualified, or escaping destination paths."""
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ValueError("Destination path must be a non-empty relative path")
    norm = rel_path.replace("\\", "/")
    if norm.startswith("/") or ":" in norm:
        raise ValueError(f"Destination path escapes target root: {rel_path!r}")
    parts = [part for part in norm.split("/") if part]
    if not parts or any(part in {".", ".."} for part in parts):
        raise ValueError(f"Destination path contains unsafe segments: {rel_path!r}")
    resolved_base = base_dir.resolve()
    resolved_target = (resolved_base / Path(*parts)).resolve()
    if resolved_target != resolved_base and resolved_base not in resolved_target.parents:
        raise ValueError(f"Destination path escapes target root: {rel_path!r}")
    return resolved_target


def verify_rendered_projection(output_dir: Path) -> tuple[str, ...]:
    """Enforce post-render guardrails on a generated projection directory.

    Rejects:
    - missing or non-directory outputs
    - linked payloads (symlinks / Windows reparse points)
    - destination escapes
    - unexpected empty projections (zero non-.git files)
    - case-insensitive path collisions
    - forbidden local-only files (such as `workspace.local.yaml` or `.env`)
    """
    resolved_root = output_dir.resolve()
    if not resolved_root.is_dir():
        raise ValueError(f"Rendered projection directory does not exist: {output_dir}")
    reject_linked_payload(resolved_root)

    files: list[str] = []
    seen_casefold: dict[str, str] = {}
    for item in sorted(resolved_root.rglob("*")):
        rel = item.relative_to(resolved_root).as_posix()
        if rel == ".git" or rel.startswith(".git/"):
            continue
        if not item.is_file():
            continue
        # Ensure resolved file stays strictly inside output_dir
        resolved_item = item.resolve()
        if resolved_root not in resolved_item.parents:
            raise ValueError(f"Rendered file escapes projection root: {rel}")
        # Reject forbidden local-only overlays
        name = item.name
        if name in FORBIDDEN_PUBLIC_FILENAMES or rel in FORBIDDEN_PUBLIC_FILENAMES:
            raise ValueError(f"Forbidden local-only file in public projection: {rel}")
        # Reject case-insensitive collisions
        folded = rel.casefold()
        if folded in seen_casefold and seen_casefold[folded] != rel:
            raise ValueError(
                f"Case-insensitive path collision in projection: {seen_casefold[folded]!r} vs {rel!r}"
            )
        seen_casefold[folded] = rel
        files.append(rel)

    if not files:
        raise ValueError("Unexpected empty projection: render produced no files")
    return tuple(files)


def available_publish_agents(policy: dict[str, Any]) -> tuple[str, ...]:
    """Return governance approver agent names from policy."""
    git_gov = policy.get("git_branch_governance", {})
    approvers = git_gov.get("governance_approvers", []) if isinstance(git_gov, dict) else []
    agents = [str(a) for a in approvers if str(a) and str(a) != "user"]
    if "codex" not in agents:
        agents.insert(0, "codex")
    return tuple(dict.fromkeys(agents))


def discover_target_specs(
    policy: dict[str, Any],
    *,
    workspace_root: Path = WORKSPACE_ROOT,
    validate_scripts: bool = True,
) -> dict[str, ProjectionTargetSpec]:
    """Parse and validate all registered managed_platform_publishers from policy."""
    publishers = policy.get("managed_platform_publishers", {})
    if not isinstance(publishers, dict):
        raise ValueError("managed_platform_publishers must be a mapping")

    specs: dict[str, ProjectionTargetSpec] = {}
    seen_staging: dict[str, str] = {}
    seen_remotes: dict[str, str] = {}
    ws_root = Path(workspace_root).resolve()

    for raw_id, entry in publishers.items():
        publisher_id = str(raw_id).strip()
        if not publisher_id:
            raise ValueError("publisher id must be non-empty")
        if not isinstance(entry, dict):
            raise ValueError(f"publisher {publisher_id!r} must be a mapping")

        script = str(entry.get("publisher_script", "")).replace("\\", "/").strip()
        if not script.startswith("scripts/") or not script.endswith(".py"):
            raise ValueError(f"publisher {publisher_id!r} has an invalid publisher_script")
        if validate_scripts:
            script_path = (ws_root / script).resolve()
            if not script_path.is_file() or ws_root not in script_path.parents:
                raise ValueError(f"publisher {publisher_id!r} script is unavailable: {script}")

        raw_staging = str(entry.get("staging_path", "")).strip()
        if not raw_staging:
            raise ValueError(f"publisher {publisher_id!r} is missing staging_path")
        staging_path = Path(raw_staging)
        staging_key = str(staging_path.resolve()).casefold()
        if staging_key == str(ws_root).casefold():
            raise ValueError(f"publisher {publisher_id!r} staging_path must not equal workspace root")
        if staging_key in seen_staging:
            raise ValueError(
                f"staging_path collision between {seen_staging[staging_key]!r} and {publisher_id!r}"
            )
        seen_staging[staging_key] = publisher_id

        remotes = entry.get("remote_urls", [])
        if (
            not isinstance(remotes, list)
            or len(remotes) != 1
            or not isinstance(remotes[0], str)
            or not remotes[0].strip()
        ):
            raise ValueError(f"publisher {publisher_id!r} must declare exactly one remote URL")
        remote_url = remotes[0].strip()
        remote_key = remote_url.casefold()
        if remote_key in seen_remotes:
            raise ValueError(
                f"remote_url collision between {seen_remotes[remote_key]!r} and {publisher_id!r}"
            )
        seen_remotes[remote_key] = publisher_id

        layout = TARGET_LAYOUTS.get(publisher_id, {})
        contract_rel = str(entry.get("contract_file", "")).replace("\\", "/")
        license_rel = str(entry.get("license_file", "")).replace("\\", "/")
        if layout:
            sources = tuple(layout["sources"])
            assets = tuple(layout["assets"])
            prefixes = tuple(layout.get("source_prefixes", ()))
        else:
            contract_dir = str(Path(contract_rel).parent).replace("\\", "/") if contract_rel else ""
            sources = (("契约所在目录", contract_dir),) if contract_dir else ()
            assets = sources
            prefixes = ()

        specs[publisher_id] = ProjectionTargetSpec(
            publisher_id=publisher_id,
            publisher_script=script,
            staging_path=staging_path,
            remote_url=remote_url,
            web_url=remote_url_to_web_url(remote_url),
            name=str(layout.get("name", publisher_id)),
            description=str(layout.get("description", "")),
            contract_file=contract_rel,
            license_file=license_rel,
            sources=sources,
            assets=assets,
            source_prefixes=prefixes,
        )
    return specs


# ---------------------------------------------------------------------------
# Stage 1 (plan) & Stage 2 (validate)
# ---------------------------------------------------------------------------


def build_projection_plan(
    policy: dict[str, Any],
    publisher_id: str,
    *,
    mode: PublishMode,
    record_id: str,
    agent: str,
    skip_tests: bool = False,
    force_dirty: bool = False,
    publisher_script: str | None = None,
    workspace_root: Path = WORKSPACE_ROOT,
    validate_scripts: bool = True,
) -> ProjectionPlan:
    """Stage 1 (plan): build an immutable, versioned ProjectionPlan for one target."""
    if mode not in ("dry-run", "preview", "push"):
        raise ValueError(f"Unsupported publish mode: {mode!r}")
    if not isinstance(record_id, str) or not record_id.strip():
        raise ValueError("record_id is required")
    if not isinstance(agent, str) or not agent.strip():
        raise ValueError("agent is required")
    if force_dirty and mode != "preview":
        raise ValueError("--force-dirty is available only for a preview")

    publishers = policy.get("managed_platform_publishers", {})
    if not isinstance(publishers, dict) or publisher_id not in publishers:
        raise KeyError(publisher_id)
    entry = publishers[publisher_id]
    if not isinstance(entry, dict):
        raise ValueError(f"publisher {publisher_id!r} must be a mapping")

    script = (publisher_script or str(entry.get("publisher_script", ""))).replace("\\", "/").strip()
    if not script.startswith("scripts/") or not script.endswith(".py"):
        raise ValueError(f"publisher {publisher_id!r} has an invalid publisher_script")
    if validate_scripts:
        ws_root = Path(workspace_root).resolve()
        script_path = (ws_root / script).resolve()
        if not script_path.is_file() or ws_root not in script_path.parents:
            raise ValueError(f"publisher {publisher_id!r} script is unavailable: {script}")

    raw_staging = str(entry.get("staging_path", "")).strip()
    if not raw_staging:
        raise ValueError(f"publisher {publisher_id!r} is missing staging_path")
    staging = Path(raw_staging)
    if staging.resolve() == Path(workspace_root).resolve():
        raise ValueError(f"publisher {publisher_id!r} staging_path must not equal workspace root")

    remotes = entry.get("remote_urls", [])
    if (
        not isinstance(remotes, list)
        or len(remotes) != 1
        or not isinstance(remotes[0], str)
        or not remotes[0].strip()
    ):
        raise ValueError(f"publisher {publisher_id!r} must declare exactly one remote URL")

    return ProjectionPlan(
        publisher_id=publisher_id,
        publisher_script=script,
        staging_path=staging,
        remote_url=remotes[0].strip(),
        mode=mode,
        record_id=record_id.strip(),
        agent=agent.strip(),
        skip_tests=skip_tests,
        force_dirty=force_dirty,
        contract_file=str(entry.get("contract_file", "")).replace("\\", "/"),
        license_file=str(entry.get("license_file", "")).replace("\\", "/"),
    )


def build_publish_plan(
    policy: dict[str, Any],
    selected: Sequence[str] | None,
    *,
    mode: PublishMode,
    record_id: str,
    agent: str,
    skip_tests: bool = False,
    force_dirty: bool = False,
    workspace_root: Path = WORKSPACE_ROOT,
    validate_scripts: bool = True,
) -> PublishPlan:
    """Stage 1 (plan): build an immutable, versioned PublishPlan for 1..N targets."""
    if mode not in ("dry-run", "preview", "push"):
        raise ValueError(f"Unsupported publish mode: {mode!r}")
    if not isinstance(record_id, str) or not record_id.strip():
        raise ValueError("record_id is required")
    if not isinstance(agent, str) or not agent.strip():
        raise ValueError("agent is required")
    if force_dirty and mode != "preview":
        raise ValueError("--force-dirty is available only for a preview")

    specs = discover_target_specs(policy, workspace_root=workspace_root, validate_scripts=validate_scripts)
    if not specs:
        raise ValueError("public projection registry is empty")

    if mode == "preview" and not selected:
        raise ValueError("temporary preview requires one or more explicit --publisher selections")

    target_ids = list(selected) if selected else sorted(specs)
    seen_ids: set[str] = set()
    plans: list[ProjectionPlan] = []
    for tid in target_ids:
        if tid in seen_ids:
            raise ValueError(f"duplicate publisher target in plan: {tid!r}")
        if tid not in specs:
            raise ValueError(f"unknown publisher target: {tid!r}")
        seen_ids.add(tid)
        spec = specs[tid]
        plans.append(
            ProjectionPlan(
                publisher_id=spec.publisher_id,
                publisher_script=spec.publisher_script,
                staging_path=spec.staging_path,
                remote_url=spec.remote_url,
                mode=mode,
                record_id=record_id.strip(),
                agent=agent.strip(),
                skip_tests=skip_tests,
                force_dirty=force_dirty,
                contract_file=spec.contract_file,
                license_file=spec.license_file,
            )
        )

    return PublishPlan(
        mode=mode,
        record_id=record_id.strip(),
        agent=agent.strip(),
        targets=tuple(plans),
        skip_tests=skip_tests,
        force_dirty=force_dirty,
    )


def validate_projection_plan(
    plan: ProjectionPlan,
    *,
    workspace_root: Path = WORKSPACE_ROOT,
    workspace_clean_fn: Callable[[Path, str], bool] | None = None,
) -> str:
    """Stage 2 (validate): verify authorization, cleanliness, source revision, and main integration.

    Returns the resolved Workspace HEAD revision.
    """
    if plan.force_dirty and plan.mode != "preview":
        raise ValueError("--force-dirty is available only for a preview")

    sync.require_managed_publish_authorization(
        publisher_id=plan.publisher_id,
        publisher_script=plan.publisher_script,
        record_id=plan.record_id,
        agent=plan.agent,
        staging_path=str(plan.staging_path),
        remote_url=plan.remote_url,
    )
    clean_check = workspace_clean_fn or workspace_state.workspace_clean_for_record
    if not plan.force_dirty and not clean_check(workspace_root, plan.record_id):
        raise RuntimeError("Workspace must be clean before synchronization")

    result = sync.run_git(["git", "rev-parse", "HEAD"], workspace_root)
    if result.returncode or not result.stdout.strip():
        raise RuntimeError("Cannot resolve Workspace revision")
    revision = result.stdout.strip()

    if plan.mode == "push":
        from scripts.publishing import sync_public_projections

        error = sync_public_projections.integrated_main_error(
            revision,
            sync_public_projections.git_ref("refs/heads/main"),
            sync_public_projections.git_ref("refs/remotes/origin/main"),
        )
        if error:
            raise RuntimeError(error)
    return revision


# ---------------------------------------------------------------------------
# Stages 3-5 (render -> apply -> verify) for registered publishers
# ---------------------------------------------------------------------------


def execute_projection_plan(
    plan: ProjectionPlan,
    policy: dict[str, Any],
    configure: Callable[[dict[str, Any]], tuple[Callable[..., Any], Callable[..., Any] | None]],
    *,
    workspace_root: Path = WORKSPACE_ROOT,
    interactive_preview: bool = True,
    workspace_clean_fn: Callable[[Path, str], bool] | None = None,
    workspace_head_fn: Callable[[], str] | None = None,
    on_stage: Callable[[StageResult], None] | None = None,
) -> PublishExecutionResult:
    """Execute one ProjectionPlan through plan -> validate -> render -> apply -> verify."""
    stages: list[StageResult] = []
    clean_check = workspace_clean_fn or workspace_state.workspace_clean_for_record

    def record(stage: StageName, status: StageStatus, detail: str = "", next_action: str = "") -> StageResult:
        res = StageResult(stage=stage, status=status, detail=detail, next_action=next_action)
        stages.append(res)
        if on_stage is not None:
            on_stage(res)
        return res

    # Stage 1: plan (already constructed & immutable)
    record("plan", "passed", f"Planned {plan.publisher_id} ({plan.mode})")

    # Stage 2: validate
    revision = validate_projection_plan(plan, workspace_root=workspace_root, workspace_clean_fn=clean_check)
    if workspace_head_fn is not None:
        override_head = workspace_head_fn()
        if override_head:
            revision = override_head
    record("validate", "passed", f"Authorized {plan.agent} at {revision[:7]}")

    export_fn, verifier = configure(policy)

    def verify_baseline(path: Path, ref: str) -> None:
        if verifier:
            verifier(path, ref)
        else:
            sync.verify_source(path, ref, plan.publisher_script)
            sync.verify_cached_revision(path, ref)

    args = SimpleNamespace(
        record_id=plan.record_id,
        agent=plan.agent,
        push=(plan.mode == "push"),
        preview=(plan.mode == "preview"),
        force_dirty=plan.force_dirty,
        skip_tests=plan.skip_tests,
    )

    published_head = ""
    preview_branch = ""
    preview_commit = ""
    preview_remote = ""
    rendered_files: tuple[str, ...] = ()

    with sync.projection_cache_lock(plan.staging_path):
        if any(item.name not in {"checkout", "publish.lock"} for item in plan.staging_path.iterdir()):
            raise RuntimeError("Registered staging has unexpected contents; audit required")
        checkout = plan.staging_path / "checkout"
        baseline = sync.prepare_initializable_staging(checkout, plan.remote_url, verify_baseline)
        if baseline and not verifier:
            sync.remember_revision(checkout, baseline)

        # Stage 3: render
        export_fn(checkout, revision, args)
        sync.reject_linked_payload(checkout)
        current = sync.run_git(["git", "rev-parse", "HEAD"], workspace_root)
        if current.returncode or current.stdout.strip() != revision or (
            not plan.force_dirty and not clean_check(workspace_root, plan.record_id)
        ):
            raise RuntimeError("Workspace changed during generation; inspect the retained checkout")
        rendered_files = verify_rendered_projection(checkout)
        record("render", "passed", f"Rendered {len(rendered_files)} verified files")

        # Stage 4: apply + Stage 5: verify
        if plan.mode == "preview":
            if interactive_preview:
                preview_branch = sync.preview_staging_remotely(checkout, f"preview: {plan.publisher_id}")
                if baseline is None:
                    sync.clear_verified_export(checkout)
                    result = sync.run_git(["git", "update-ref", "-d", "refs/heads/main"], checkout)
                    if result.returncode:
                        raise RuntimeError("Cannot restore empty cache after preview")
                record("apply", "passed", f"Previewed temporary branch {preview_branch}")
                record("verify", "passed", f"Cleaned up temporary branch {preview_branch}")
            else:
                preview_branch, preview_commit, preview_remote = sync.push_preview_branch(
                    checkout, f"preview: {plan.publisher_id}"
                )
                record("apply", "passed", f"Pushed preview branch {preview_branch}")
                record("verify", "passed", f"Preview commit {preview_commit[:7]} verified")
        elif plan.mode == "push":
            sync.commit_and_push(checkout, f"sync: {plan.publisher_id}")
            record("apply", "passed", f"Committed and pushed {plan.publisher_id}")
            result = sync.run_git(["git", "rev-parse", "HEAD"], checkout)
            remote_head = sync.run_git(["git", "ls-remote", plan.remote_url, "refs/heads/main"])
            if (
                result.returncode
                or remote_head.returncode
                or remote_head.stdout.split()[:1] != [result.stdout.strip()]
            ):
                raise RuntimeError("Cannot confirm published projection revision")
            published_head = result.stdout.strip()
            if not verifier:
                sync.remember_revision(checkout, published_head)
            record("verify", "passed", f"Confirmed remote HEAD {published_head[:7]}")
            print(f"[OK] Workspace {revision}; projection {published_head}")
        else:
            sync.clear_verified_export(checkout)
            record("apply", "skipped", "Dry run: no remote changes applied")
            record("verify", "passed", f"Dry run verified Workspace {revision[:7]}")
            print(f"[OK] Dry run verified Workspace {revision}; no remote changes")

    if interactive_preview:
        print("[INFO] Retained verified Git checkout for incremental publication")

    return PublishExecutionResult(
        plan=plan,
        status="succeeded",
        stages=tuple(stages),
        source_revision=revision,
        published_head=published_head,
        preview_branch=preview_branch,
        preview_commit=preview_commit,
        preview_remote_url=preview_remote,
        rendered_files=rendered_files,
    )


def run_registered_publisher(
    publisher_id: str,
    script: str,
    configure: Callable[[dict[str, Any]], tuple[Callable[..., Any], Callable[..., Any] | None]],
    argv: Sequence[str] | None = None,
) -> int:
    """Unified CLI entry point backing `registered_repo_sync.publish` and all 5 sync_* adapters."""
    args = sync.build_parser().parse_args(argv)
    if args.force_dirty and not args.preview:
        raise SystemExit("--force-dirty is available only for a preview")
    mode: PublishMode = "preview" if args.preview else ("push" if args.push else "dry-run")
    try:
        policy = gov_config.load_yaml(gov_config.POLICY_PATH)
        plan = build_projection_plan(
            policy,
            publisher_id,
            mode=mode,
            record_id=args.record_id,
            agent=args.agent,
            skip_tests=args.skip_tests,
            force_dirty=args.force_dirty,
            publisher_script=script,
            validate_scripts=False,
        )
        execute_projection_plan(plan, policy, configure, workspace_root=WORKSPACE_ROOT)
    except (RuntimeError, ValueError, KeyError, OSError, subprocess.TimeoutExpired) as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        return 1
    return 0


def execute_publish_plan(
    plan: PublishPlan,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    workspace_root: Path = WORKSPACE_ROOT,
) -> int:
    """Execute a batch PublishPlan by invoking each target's registered publisher module."""
    from scripts.publishing import sync_public_projections

    succeeded: list[str] = []
    failures: dict[str, str] = {}
    for target in plan.targets:
        command = sync_public_projections.publisher_command(
            target.publisher_script,
            record_id=target.record_id,
            agent=target.agent,
            push=(target.mode == "push"),
            skip_tests=target.skip_tests,
            preview=(target.mode == "preview"),
            force_dirty=target.force_dirty,
        )
        print(f"[INFO] {target.publisher_id}: {' '.join(command)}")
        try:
            result = runner(command, cwd=workspace_root, text=True)
            if result.returncode:
                failures[target.publisher_id] = f"exit {result.returncode}"
            else:
                succeeded.append(target.publisher_id)
        except (OSError, subprocess.TimeoutExpired) as error:
            failures[target.publisher_id] = str(error)
    print(f"[SUMMARY] Succeeded: {', '.join(succeeded) or 'none'}")
    for publisher_id, failure in failures.items():
        print(f"[FAIL] {publisher_id}: {failure}", file=sys.stderr)
    return 1 if failures else 0


# ---------------------------------------------------------------------------
# Read-only inspection, isolated rendering & dashboard backend operations
# ---------------------------------------------------------------------------


def _git_blob_sha1(data: bytes) -> str:
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data).hexdigest()


def hash_directory_blobs(root: Path) -> dict[str, str]:
    blobs: dict[str, str] = {}
    for item in sorted(root.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(root).as_posix()
        if rel == ".git" or rel.startswith(".git/"):
            continue
        blobs[rel] = _git_blob_sha1(item.read_bytes())
    return blobs


def _extract_image_refs(markdown_text: str) -> list[str]:
    refs: list[str] = []
    for match in _MD_IMAGE_RE.findall(markdown_text):
        refs.append(match.strip("<>"))
    for match in _HTML_IMG_RE.findall(markdown_text):
        refs.append(match.strip())
    return refs


def check_markdown_images(output_dir: Path, readme_files: dict[str, str]) -> list[MarkdownImageCheck]:
    checks: list[MarkdownImageCheck] = []
    resolved_root = output_dir.resolve()
    for md_rel, content in readme_files.items():
        md_dir = (resolved_root / md_rel).parent
        for ref in _extract_image_refs(content):
            if "://" in ref or ref.startswith("data:") or ref.startswith("#"):
                continue
            clean = ref.split("#", 1)[0].split("?", 1)[0]
            if not clean:
                continue
            resolved = (md_dir / clean).resolve()
            exists = resolved.is_file() and resolved_root in resolved.parents
            checks.append(
                MarkdownImageCheck(
                    source_markdown=md_rel,
                    image_ref=ref,
                    resolved_path=str(resolved),
                    exists=exists,
                )
            )
    return checks


def _read_remote_tree(inspect_repo: Path, ref: str) -> dict[str, str]:
    listing = sync.run_git(["git", "ls-tree", "-r", "-z", ref], inspect_repo)
    if listing.returncode:
        return {}
    entries: dict[str, str] = {}
    for entry in listing.stdout.split("\0"):
        if not entry or "\t" not in entry:
            continue
        metadata, name = entry.split("\t", 1)
        parts = metadata.split()
        if len(parts) == 3 and parts[1] == "blob":
            entries[name] = parts[2]
    return entries


def _read_remote_provenance(inspect_repo: Path, ref: str) -> dict[str, Any] | None:
    res = sync.run_git(["git", "show", f"{ref}:PROJECTION_SOURCE.json"], inspect_repo)
    if res.returncode or not res.stdout.strip():
        return None
    try:
        data = json.loads(res.stdout)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def workspace_head(workspace_root: Path = WORKSPACE_ROOT) -> str:
    res = sync.run_git(["git", "rev-parse", "HEAD"], workspace_root, timeout=15)
    return res.stdout.strip() if res.returncode == 0 else ""


def workspace_dirty_files(workspace_root: Path = WORKSPACE_ROOT) -> list[str]:
    res = sync.run_git(["git", "status", "--porcelain", "--untracked-files=all"], workspace_root, timeout=15)
    if res.returncode != 0:
        return []
    files: list[str] = []
    for line in res.stdout.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip('"')
        files.append(path.replace("\\", "/"))
    return files


def workspace_committed_since(base_rev: str, workspace_root: Path = WORKSPACE_ROOT) -> list[str]:
    if not base_rev:
        return []
    anc = sync.run_git(["git", "merge-base", "--is-ancestor", base_rev, "HEAD"], workspace_root, timeout=15)
    if anc.returncode != 0:
        return []
    diff = sync.run_git(["git", "diff", "--name-only", f"{base_rev}..HEAD"], workspace_root, timeout=15)
    if diff.returncode != 0:
        return []
    return [line.strip().replace("\\", "/") for line in diff.stdout.splitlines() if line.strip()]


def render_isolated_target(
    target_id: str,
    out_dir: Path,
    policy: dict[str, Any],
    *,
    workspace_root: Path = WORKSPACE_ROOT,
) -> tuple[bool, str]:
    """Run the registered generator into an isolated directory without touching staging_path."""
    revision = workspace_head(workspace_root) or ("0" * 40)

    if target_id == "ai_workbench":
        from scripts.publishing import sync_ai_workbench_repo

        source, _, _ = sync_ai_workbench_repo.config(policy)
        projection = sync_ai_workbench_repo.projection_module(source)
        projection.export(source, out_dir, source_revision=revision, git_staging=False)
        projection.check(out_dir, revision, require_revision=True)
        verify_rendered_projection(out_dir)
        return True, "ai-workbench 契约与便携检查通过"

    if target_id == "frame_for_ai_workspace":
        from scripts.publishing import sync_public_repo

        if not sync_public_repo.regenerate(str(out_dir)):
            return False, "Frame 公开骨架生成失败"
        ok_chk = sync_public_repo.verify(str(out_dir), skip_tests=True)
        if ok_chk:
            verify_rendered_projection(out_dir)
        return ok_chk, "Frame 公开校验通过" if ok_chk else "Frame 公开校验未通过"




    raise ValueError(f"暂未实现该投影目标的隔离生成器：{target_id}")


def ensure_inspect_repo(inspect_repo: Path, remote_url: str, remote_head: str, timeout_sec: float) -> str:
    """Maintain a lightweight read-only blobless cache completely separate from staging_path."""
    inspect_repo.mkdir(parents=True, exist_ok=True)
    if not (inspect_repo / ".git").exists():
        sync.run_git(["git", "init", "--initial-branch", "main"], inspect_repo, timeout=15)
        sync.run_git(["git", "remote", "add", "origin", remote_url], inspect_repo, timeout=15)
        sync.run_git(["git", "config", "remote.origin.promisor", "true"], inspect_repo, timeout=15)
        sync.run_git(["git", "config", "remote.origin.partialclonefilter", "blob:none"], inspect_repo, timeout=15)
    else:
        sync.run_git(["git", "remote", "set-url", "origin", remote_url], inspect_repo, timeout=15)

    ref = "refs/remotes/origin/main"
    cached = sync.run_git(["git", "rev-parse", "--verify", ref], inspect_repo, timeout=15)
    if cached.returncode != 0 or cached.stdout.strip() != remote_head:
        fetch = sync.run_git(
            ["git", "fetch", "--depth=1", "--filter=blob:none", "--no-tags", "origin", f"+refs/heads/main:{ref}"],
            inspect_repo,
            timeout=max(10, int(timeout_sec)),
        )
        if fetch.returncode != 0:
            raise RuntimeError(fetch.stderr.strip() or "拉取远端元数据失败")
    return ref


def inspect_projection_target(
    target_id: str,
    policy: dict[str, Any],
    *,
    inspect_repo: Path,
    workspace_root: Path = WORKSPACE_ROOT,
    timeout_sec: float = 20.0,
) -> TargetStatusSnapshot:
    """Read-only inspection comparing isolated rendered output against remote HEAD."""
    now = now_label()
    entry = policy.get("managed_platform_publishers", {}).get(target_id)
    if not isinstance(entry, dict):
        return TargetStatusSnapshot(
            target_id=target_id,
            state="error",
            checked_at=now,
            error_message=f"注册表中未找到目标：{target_id}",
            recovery_hint="请检查 shared/governance/agent_governance.yaml 中的 managed_platform_publishers。",
        )

    remotes = entry.get("remote_urls", [])
    remote_url = str(remotes[0]) if isinstance(remotes, list) and remotes else ""
    local_head = workspace_head(workspace_root)

    try:
        ls_res = sync.run_git(["git", "ls-remote", remote_url, "refs/heads/main"], timeout=max(5, int(timeout_sec)))
    except subprocess.TimeoutExpired:
        return TargetStatusSnapshot(
            target_id=target_id,
            state="error",
            checked_at=now,
            local_head=local_head,
            summary_text="连接远端超时",
            error_message=f"查询远端超时（>{int(timeout_sec)}s）",
            recovery_hint="请检查网络或 SSH 连接后点击「刷新」单独重试。",
        )
    if ls_res.returncode != 0:
        return TargetStatusSnapshot(
            target_id=target_id,
            state="error",
            checked_at=now,
            local_head=local_head,
            summary_text="无法访问远端仓库",
            error_message=ls_res.stderr.strip() or "git ls-remote 失败",
            recovery_hint="请确认网络连通及 GitHub SSH 权限后单独重试。",
        )

    remote_head = ls_res.stdout.split()[0] if ls_res.stdout.strip() else ""
    remote_tree: dict[str, str] = {}
    provenance: dict[str, Any] | None = None
    if remote_head:
        try:
            ref = ensure_inspect_repo(inspect_repo, remote_url, remote_head, timeout_sec)
            remote_tree = _read_remote_tree(inspect_repo, ref)
            provenance = _read_remote_provenance(inspect_repo, ref)
        except Exception as exc:
            return TargetStatusSnapshot(
                target_id=target_id,
                state="error",
                checked_at=now,
                remote_head=remote_head,
                remote_short_head=remote_head[:7],
                local_head=local_head,
                summary_text="拉取远端树元数据失败",
                error_message=str(exc),
                recovery_hint="请稍后单独重试此仓库。",
            )

    provenance_rev = ""
    if isinstance(provenance, dict):
        provenance_rev = str(provenance.get("source_revision") or provenance.get("workspace_commit") or "")

    gen_dir = Path(tempfile.mkdtemp(prefix=f"proj-inspect-{target_id}-"))
    try:
        render_isolated_target(target_id, gen_dir, policy, workspace_root=workspace_root)
        local_blobs = hash_directory_blobs(gen_dir)
    except Exception as exc:
        shutil.rmtree(gen_dir, ignore_errors=True)
        return TargetStatusSnapshot(
            target_id=target_id,
            state="error",
            checked_at=now,
            last_success_at=now if remote_head else "",
            remote_head=remote_head,
            remote_short_head=remote_head[:7],
            provenance_revision=provenance_rev,
            local_head=local_head,
            summary_text="隔离生成检查失败",
            error_message=str(exc),
            recovery_hint="请修复本地源码或契约错误后点击「刷新」重试。",
        )

    changes: list[InspectionChange] = []
    all_paths = sorted((set(local_blobs) | set(remote_tree)) - {"PROJECTION_SOURCE.json"})
    for rel in all_paths:
        in_local = rel in local_blobs
        in_remote = rel in remote_tree
        if in_local and not in_remote:
            changes.append(InspectionChange(rel, "added", "本次生成新增公开文件"))
        elif in_remote and not in_local:
            changes.append(InspectionChange(rel, "deleted", "远端存在但当前生成已移除"))
        elif local_blobs[rel] != remote_tree[rel]:
            changes.append(InspectionChange(rel, "modified", "内容与远端已发布版本不同"))

    layout = TARGET_LAYOUTS.get(target_id, {})
    prefixes: tuple[str, ...] = tuple(layout.get("source_prefixes", ()))
    dirty_files = workspace_dirty_files(workspace_root)
    committed_files = workspace_committed_since(provenance_rev, workspace_root)

    def matches_target(path: str) -> bool:
        return any(path.startswith(p) for p in prefixes) if prefixes else False

    dirty_in_target = [p for p in dirty_files if matches_target(p)]
    committed_in_target = [p for p in committed_files if matches_target(p)]
    local_uncommitted = bool(dirty_in_target)
    committed_pending = bool(committed_in_target) and any(
        c.kind in ("added", "modified", "deleted") for c in changes
    )

    generated_set = set(local_blobs)
    for rel in sorted(set(dirty_in_target) | set(committed_in_target)):
        if rel in generated_set:
            continue
        if target_id == "ai_workbench" and rel.startswith("packages/ai-workbench/"):
            if rel.removeprefix("packages/ai-workbench/") in generated_set:
                continue
        if rel.startswith("scripts/publishing/readme_templates/") or "/distribution/public-projection/templates/" in rel:
            continue
        changes.append(
            InspectionChange(
                path=rel,
                kind="unscoped_local",
                summary="本次改动触及源码目录但未纳入公开契约",
                source_path=rel,
            )
        )

    remote_extra = False
    if remote_head:
        if not provenance_rev:
            remote_extra = True
        else:
            anc = sync.run_git(
                ["git", "merge-base", "--is-ancestor", provenance_rev, "HEAD"],
                workspace_root,
                timeout=15,
            )
            if anc.returncode != 0:
                remote_extra = True

    source_fp = hashlib.sha256(
        json.dumps(sorted(local_blobs.items()), ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]

    has_pub_diff = any(c.kind in ("added", "modified", "deleted") for c in changes)
    if remote_extra:
        state: Literal["synced", "pending", "remote_drift"] = "remote_drift"
        summary = "远端存在额外修改或来源标记无法追溯到当前主线"
        hint = "请先核对远端提交差异，确认无意外覆盖风险后再发布。"
    elif has_pub_diff:
        state = "pending"
        summary = "本地生成结果与远端已发布内容存在差异"
        hint = ""
    else:
        state = "synced"
        summary = "本地生成结果与远端已发布内容一致"
        hint = ""

    return TargetStatusSnapshot(
        target_id=target_id,
        state=state,
        checked_at=now,
        last_success_at=now,
        remote_head=remote_head,
        remote_short_head=remote_head[:7],
        provenance_revision=provenance_rev,
        local_head=local_head,
        local_uncommitted=local_uncommitted,
        committed_pending=committed_pending,
        remote_extra_changes=remote_extra,
        changes=tuple(changes),
        summary_text=summary,
        recovery_hint=hint,
        source_fingerprint=source_fp,
        generated_dir=gen_dir,
    )


def diff_projection_file(
    target_id: str,
    rel_path: str,
    *,
    inspect_repo: Path,
    generated_dir: Path | None,
    workspace_root: Path = WORKSPACE_ROOT,
) -> FileDiffSnapshot:
    """Read-only diff between remote published file and isolated rendered file."""
    local_file = (generated_dir / rel_path) if generated_dir else None

    if (local_file is None or not local_file.is_file()) and (workspace_root / rel_path).is_file():
        ws_file = workspace_root / rel_path
        try:
            text = ws_file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = "（二进制文件）"
        return FileDiffSnapshot(
            target_id=target_id,
            path=rel_path,
            kind="unscoped_local",
            before_label="公开仓库",
            after_label="本地源码（未纳入公开范围）",
            before_text="",
            after_text=text,
            unified_diff=f"此文件位于工作区源码中，但未纳入 {target_id} 的公开契约，不会被发布。\n",
            note="如需公开此文件，请先经授权更新对应 projection-contract.json。",
        )

    before_text = ""
    after_text = ""
    is_binary = False
    if (inspect_repo / ".git").exists():
        show = sync.run_git(["git", "show", f"refs/remotes/origin/main:{rel_path}"], inspect_repo, timeout=20)
        if show.returncode == 0:
            before_text = show.stdout

    if local_file and local_file.is_file():
        try:
            after_text = local_file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            is_binary = True
            after_text = "（二进制文件，略去文本对比）"

    kind: Literal["added", "modified", "deleted"] = (
        "added" if not before_text and after_text else "deleted" if before_text and not after_text else "modified"
    )
    if is_binary:
        unified = "二进制文件发生变化，无法按行对比。"
    else:
        unified = "".join(
            difflib.unified_diff(
                before_text.splitlines(keepends=True),
                after_text.splitlines(keepends=True),
                fromfile=f"远端/{rel_path}",
                tofile=f"当前生成/{rel_path}",
            )
        ) or "（文本内容无差异）"
    return FileDiffSnapshot(
        target_id=target_id,
        path=rel_path,
        kind=kind,
        before_label="远端已发布版本",
        after_label="当前隔离生成版本",
        before_text=before_text,
        after_text=after_text,
        unified_diff=unified,
        is_binary=is_binary,
    )


def build_isolated_preview(
    target_id: str,
    policy: dict[str, Any],
    *,
    inspect_repo: Path,
    workspace_root: Path = WORKSPACE_ROOT,
) -> LocalPreviewSnapshot:
    """Render an isolated offline local preview without touching staging or remotes."""
    out_dir = Path(tempfile.mkdtemp(prefix=f"proj-local-preview-{target_id}-"))
    ok, summary = render_isolated_target(target_id, out_dir, policy, workspace_root=workspace_root)
    files = tuple(sorted(p.relative_to(out_dir).as_posix() for p in out_dir.rglob("*") if p.is_file()))
    readme_files: dict[str, str] = {}
    for candidate in ("README.zh-CN.md", "README.md"):
        p = out_dir / candidate
        if p.is_file():
            readme_files[candidate] = p.read_text(encoding="utf-8")
    image_checks = check_markdown_images(out_dir, readme_files)
    warnings: list[str] = []
    if not ok:
        warnings.append(summary)
    for chk in image_checks:
        if not chk.exists:
            warnings.append(f"{chk.source_markdown} 引用的图片缺失：{chk.image_ref}")

    blobs = hash_directory_blobs(out_dir)
    source_fp = hashlib.sha256(
        json.dumps(sorted(blobs.items()), ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]
    remote_head = ""
    if (inspect_repo / ".git").exists():
        ref_res = sync.run_git(["git", "rev-parse", "--verify", "refs/remotes/origin/main"], inspect_repo, timeout=10)
        if ref_res.returncode == 0:
            remote_head = ref_res.stdout.strip()

    return LocalPreviewSnapshot(
        target_id=target_id,
        output_dir=str(out_dir),
        files=files,
        readme_files=readme_files,
        image_checks=tuple(image_checks),
        checks_passed=ok and not any(not c.exists for c in image_checks),
        check_summary=summary,
        warnings=tuple(warnings),
        source_fingerprint=source_fp,
        remote_head=remote_head,
        created_at=now_label(),
    )


def start_remote_preview_session(
    target_id: str,
    policy: dict[str, Any],
    *,
    agent: str,
    record_id: str,
    allow_dirty: bool = True,
    workspace_root: Path = WORKSPACE_ROOT,
    workspace_clean_fn: Callable[[Path, str], bool] | None = None,
    workspace_head_fn: Callable[[], str] | None = None,
    import_module_fn: Callable[[str], Any] = importlib.import_module,
) -> RemotePreviewHandle:
    """Create a non-blocking temporary remote preview branch via the unified pipeline."""
    plan = build_projection_plan(
        policy,
        target_id,
        mode="preview",
        record_id=record_id,
        agent=agent,
        skip_tests=True,
        force_dirty=allow_dirty,
        workspace_root=workspace_root,
        validate_scripts=False,
    )
    module = import_module_fn(plan.publisher_script.removesuffix(".py").replace("/", "."))
    result = execute_projection_plan(
        plan,
        policy,
        module.configure,
        workspace_root=workspace_root,
        interactive_preview=False,
        workspace_clean_fn=workspace_clean_fn,
        workspace_head_fn=workspace_head_fn,
    )
    web_base = remote_url_to_web_url(result.preview_remote_url)
    return RemotePreviewHandle(
        target_id=target_id,
        branch_name=result.preview_branch,
        commit_sha=result.preview_commit,
        remote_url=result.preview_remote_url,
        preview_url=f"{web_base}/tree/{result.preview_branch}",
        staging_path=str(plan.staging_path),
        created_at=now_label(),
    )


def cleanup_remote_preview_session(
    *,
    staging_path: str,
    branch_name: str,
    commit_sha: str,
    preview_url: str,
) -> PreviewCleanupOutcome:
    """Delete a temporary remote preview branch using guarded ref-lease semantics."""
    staging = Path(staging_path)
    checkout = staging / "checkout"
    try:
        with sync.projection_cache_lock(staging):
            sync.cleanup_preview_branch(checkout, branch_name, commit_sha)
        return PreviewCleanupOutcome(
            cleaned=True,
            branch_name=branch_name,
            message=f"已安全清理临时预览分支：{branch_name}",
            branch_url=preview_url,
        )
    except Exception as exc:
        return PreviewCleanupOutcome(
            cleaned=False,
            branch_name=branch_name,
            message=f"未能自动清理临时分支 {branch_name}：{exc}",
            branch_url=preview_url,
            manual_action=f"请访问 {preview_url} 核实是否已被他人修改，确认无误后在 GitHub 手动删除该分支。",
        )


def run_governed_publish_batch(
    target_ids: Sequence[str],
    policy: dict[str, Any],
    *,
    agent: str,
    record_id: str,
    expected_fingerprints: dict[str, tuple[str, str]],
    inspect_fn: Callable[[str], Any],
    workspace_root: Path = WORKSPACE_ROOT,
    workspace_clean_fn: Callable[[Path, str], bool] | None = None,
    sync_public_projections_mod: Any = None,
    on_step: Callable[[StepProgressEvent], None] | None = None,
) -> dict[str, TargetBatchOutcome]:
    """Run governed per-target pre-checks, push, and remote HEAD verification."""
    if sync_public_projections_mod is None:
        from scripts.publishing import sync_public_projections as sync_public_projections_mod

    clean_check = workspace_clean_fn or workspace_state.workspace_clean_for_record
    publishers = sync_public_projections_mod.registered_publishers(policy)
    results: dict[str, TargetBatchOutcome] = {}

    def emit(ev: StepProgressEvent, collector: list[StepProgressEvent]) -> None:
        collector.append(ev)
        if on_step is not None:
            on_step(ev)

    for tid in target_ids:
        steps: list[StepProgressEvent] = []
        entry = policy.get("managed_platform_publishers", {}).get(tid, {})
        remote_urls = entry.get("remote_urls", []) if isinstance(entry, dict) else []
        remote_url = str(remote_urls[0]) if remote_urls else ""
        web_url = remote_url_to_web_url(remote_url)

        # Stage 1 / Step 1: Recheck source & remote baseline
        emit(StepProgressEvent(tid, "recheck", "1. 发布前重查源文件与远端", "running", "正在核对最新状态…"), steps)
        fresh = inspect_fn(tid)
        if fresh.state == "error":
            ev = StepProgressEvent(
                tid, "recheck", "1. 发布前重查源文件与远端", "blocked",
                fresh.error_message, fresh.recovery_hint or "请恢复网络或修复错误后重试。",
            )
            emit(ev, steps)
            results[tid] = TargetBatchOutcome(tid, "blocked", ev.detail, ev.step_title, ev.next_action, web_url=web_url, steps=tuple(steps))
            continue
        expected = expected_fingerprints.get(tid)
        if expected and expected != (fresh.source_fingerprint, fresh.remote_head):
            ev = StepProgressEvent(
                tid, "recheck", "1. 发布前重查源文件与远端", "blocked",
                "源文件或远端提交在预览后发生了变化",
                "请先回到看板刷新并重新执行「本地预览」，确认无误后再发起发布。",
            )
            emit(ev, steps)
            results[tid] = TargetBatchOutcome(tid, "blocked", ev.detail, ev.step_title, ev.next_action, web_url=web_url, steps=tuple(steps))
            continue
        if fresh.remote_extra_changes:
            ev = StepProgressEvent(
                tid, "recheck", "1. 发布前重查源文件与远端", "blocked",
                "远端存在未追溯的额外修改",
                "请先核对远端差异，避免直接覆盖远端提交。",
            )
            emit(ev, steps)
            results[tid] = TargetBatchOutcome(tid, "blocked", ev.detail, ev.step_title, ev.next_action, web_url=web_url, steps=tuple(steps))
            continue
        emit(StepProgressEvent(tid, "recheck", "1. 发布前重查源文件与远端", "passed", "源文件与远端基线一致"), steps)

        # Stage 2 / Step 2: Workspace clean / concurrent edit check
        emit(StepProgressEvent(tid, "workspace_clean", "2. 工作树与并发改动检查", "running", "正在检查未提交改动…"), steps)
        if not record_id.strip():
            ev = StepProgressEvent(
                tid, "authorization", "3. 代理授权与任务记录检查", "blocked",
                "未填写具备 external_write 权限的任务记录 ID",
                "请先使用 `workspace records start --operation workspace_write --operation external_write` 创建活跃任务并填入 ID。",
            )
            emit(ev, steps)
            results[tid] = TargetBatchOutcome(tid, "blocked", ev.detail, ev.step_title, ev.next_action, web_url=web_url, steps=tuple(steps))
            continue
        if not clean_check(workspace_root, record_id):
            ev = StepProgressEvent(
                tid, "workspace_clean", "2. 工作树与并发改动检查", "blocked",
                "工作区存在未提交改动或其他会话的修改，已停止以防夹带无关文件",
                "请先在 dev 分支仅提交本次目标改动，完成代码审查与回执后再继续发布。",
            )
            emit(ev, steps)
            results[tid] = TargetBatchOutcome(tid, "blocked", ev.detail, ev.step_title, ev.next_action, web_url=web_url, steps=tuple(steps))
            continue
        emit(StepProgressEvent(tid, "workspace_clean", "2. 工作树与并发改动检查", "passed", "工作树干净"), steps)

        # Stage 2 / Step 3: Authorization check
        emit(StepProgressEvent(tid, "authorization", "3. 代理授权与任务记录检查", "running", f"正在校验代理 {agent} 权限…"), steps)
        try:
            sync.require_managed_publish_authorization(
                publisher_id=tid,
                publisher_script=publishers[tid],
                record_id=record_id,
                staging_path=str(entry["staging_path"]),
                remote_url=remote_url,
                agent=agent,
            )
        except Exception as exc:
            ev = StepProgressEvent(
                tid, "authorization", "3. 代理授权与任务记录检查", "blocked",
                str(exc),
                "请确认任务记录处于活跃状态且包含 external_write，并使用具备发布权限的已登记代理（如 codex）。",
            )
            emit(ev, steps)
            results[tid] = TargetBatchOutcome(tid, "blocked", ev.detail, ev.step_title, ev.next_action, web_url=web_url, steps=tuple(steps))
            continue
        emit(StepProgressEvent(tid, "authorization", "3. 代理授权与任务记录检查", "passed", f"代理 {agent} 授权校验通过"), steps)

        # Stage 2 / Step 4: Integrated main check
        emit(StepProgressEvent(tid, "main_integration", "4. 主线集成与推送校验", "running", "正在检查 HEAD / main / origin/main…"), steps)
        main_err = sync_public_projections_mod.integrated_main_error(
            sync_public_projections_mod.git_ref("HEAD"),
            sync_public_projections_mod.git_ref("refs/heads/main"),
            sync_public_projections_mod.git_ref("refs/remotes/origin/main"),
        )
        if main_err:
            ev = StepProgressEvent(
                tid, "main_integration", "4. 主线集成与推送校验", "blocked",
                f"当前尚未完成主线集成：{main_err}",
                "请按 git_integration_policy.md 完成 code-review、note-merge-review、main worktree ff-only 集成并推送 origin/main 后点击重试。",
            )
            emit(ev, steps)
            results[tid] = TargetBatchOutcome(tid, "blocked", ev.detail, ev.step_title, ev.next_action, web_url=web_url, steps=tuple(steps))
            continue
        emit(StepProgressEvent(tid, "main_integration", "4. 主线集成与推送校验", "passed", "当前 HEAD 与 main、origin/main 一致"), steps)

        # Stage 3+4 / Step 5: Invoke registered publisher (--push)
        emit(StepProgressEvent(tid, "push", "5. 投影生成、校验与推送", "running", f"正在运行 {tid} 发布器…"), steps)
        rc = sync_public_projections_mod.sync_publishers(
            publishers,
            [tid],
            record_id=record_id,
            agent=agent,
            push=True,
            skip_tests=False,
        )
        if rc != 0:
            ev = StepProgressEvent(
                tid, "push", "5. 投影生成、校验与推送", "failed",
                f"发布器退出码 {rc}",
                "请查看终端输出排查校验或推送错误，修复后仅勾选此仓库重试。",
            )
            emit(ev, steps)
            results[tid] = TargetBatchOutcome(tid, "failed", ev.detail, ev.step_title, ev.next_action, web_url=web_url, steps=tuple(steps))
            continue
        emit(StepProgressEvent(tid, "push", "5. 投影生成、校验与推送", "passed", "发布器推送成功"), steps)

        # Stage 5 / Step 6: Verify remote HEAD matches published commit
        emit(StepProgressEvent(tid, "verify_remote", "6. 远端结果核实", "running", "正在核实远端 HEAD…"), steps)
        checkout_dir = Path(str(entry["staging_path"])) / "checkout"
        local_published = sync.run_git(["git", "rev-parse", "HEAD"], checkout_dir, timeout=15)
        expected_head = local_published.stdout.strip() if local_published.returncode == 0 else ""
        ls_after = sync.run_git(["git", "ls-remote", remote_url, "refs/heads/main"], timeout=20)
        published_head = ls_after.stdout.split()[0] if ls_after.returncode == 0 and ls_after.stdout.strip() else ""
        if (
            local_published.returncode != 0
            or not expected_head
            or ls_after.returncode != 0
            or not published_head
            or published_head != expected_head
        ):
            reason = (
                ls_after.stderr.strip()
                if ls_after.returncode != 0 and ls_after.stderr.strip()
                else (
                    f"远端 HEAD（{published_head[:7] or '空'}）与已发布提交（{expected_head[:7] or '未知'}）不一致"
                    if expected_head
                    else "无法读取本地发布提交号以核对远端结果"
                )
            )
            ev = StepProgressEvent(
                tid, "verify_remote", "6. 远端结果核实", "failed",
                f"远端核实失败：{reason}",
                "请检查网络、远端分支与 staging checkout 状态，确认远端提交后再决定是否重试。",
            )
            emit(ev, steps)
            results[tid] = TargetBatchOutcome(
                tid, "failed", ev.detail, ev.step_title, ev.next_action,
                published_head=published_head, web_url=web_url, steps=tuple(steps),
            )
            continue
        emit(
            StepProgressEvent(
                tid, "verify_remote", "6. 远端结果核实", "passed",
                f"远端 HEAD 已确认：{published_head[:7]}",
            ),
            steps,
        )
        results[tid] = TargetBatchOutcome(
            target_id=tid,
            status="succeeded",
            message=f"发布成功，远端版本 {published_head[:7]}",
            published_head=published_head,
            web_url=web_url,
            steps=tuple(steps),
        )

    return results

"""Pure, deterministic compiler from declarative projection catalog to manifest projections.

Compiles:
    (skill catalog + declarative projection catalog + platform adapters + local roots)
    -> immutable ``CompiledProjectionPlan`` & manifest-compatible ``projections`` list.

Design invariants:
- Deny-by-default: skills receive zero projections unless explicitly assigned a profile
  or platform eligibility in the declarative catalog.
- Pure & deterministic: no filesystem writes, no environment dependence, canonical ordering.
- Fail-fast validation: rejects unknown skills, unknown profiles, unknown platforms,
  guarded skills with non-empty projections, unresolved local root placeholders, and
  ID or normalized ``link_path`` collisions.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Mapping, Sequence

import yaml

from scripts.workspace.local_config import has_unresolved_placeholder
from scripts.workspace.manifest_loader import load_manifest

DEFAULT_PROJECTION_CATALOG_FILENAME = "workspace_projections.yaml"

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class ProjectionCompileError(ValueError):
    """Raised when declarative projection catalog inputs are invalid."""


class ProjectionCollisionError(ProjectionCompileError):
    """Raised when two compiled projections collide on ID or normalized link_path."""


@dataclass(frozen=True)
class CompiledProjection:
    """Single immutable compiled projection entry."""

    id: str
    name: str
    platform: str
    link_path: str
    target_path: str
    required: bool = True
    kind: str = "skill"
    required_files: tuple[str, ...] = ()
    source_skill_id: str | None = None

    def to_manifest_dict(self) -> dict[str, Any]:
        """Serialize to the exact ``workspace_manifest.yaml`` projection shape."""
        payload: dict[str, Any] = {
            "id": self.id,
        }
        if self.kind != "skill":
            payload["kind"] = self.kind
        if self.required_files:
            payload["required_files"] = list(self.required_files)
        payload["name"] = self.name
        payload["platform"] = self.platform
        payload["link_path"] = self.link_path
        payload["target_path"] = self.target_path
        payload["required"] = self.required
        return payload


@dataclass(frozen=True)
class CompiledProjectionPlan:
    """Immutable deterministic output of compiling a declarative projection catalog."""

    schema_version: str
    default_policy: str
    entries: tuple[CompiledProjection, ...]
    excluded_skills: tuple[str, ...]
    uncatalogued_skills: tuple[str, ...]

    def to_manifest_projections(self) -> list[dict[str, Any]]:
        """Return a manifest-compatible ``projections`` list in canonical order."""
        return [entry.to_manifest_dict() for entry in self.entries]


@dataclass(frozen=True)
class ProjectionParityDiff:
    """Semantic parity comparison result between compiled and legacy projections."""

    missing_ids: tuple[str, ...]
    extra_ids: tuple[str, ...]
    field_diffs: tuple[str, ...]
    normalized_legacy_paths: tuple[tuple[str, str, str], ...]

    @property
    def is_equivalent(self) -> bool:
        return not (self.missing_ids or self.extra_ids or self.field_diffs)


@dataclass(frozen=True)
class ManifestSyncResult:
    """Result of regenerating workspace_manifest.yaml projections from the catalog."""

    changed: bool
    dry_run: bool
    projection_count: int
    previous_count: int
    diff: ProjectionParityDiff
    manifest_path: Path


def _is_windows_style_path(path_value: str) -> bool:
    return "\\" in path_value or bool(_WINDOWS_DRIVE_RE.match(path_value))


def normalize_link_path(path_value: str) -> str:
    """Normalize doubled separators cleanly while preserving Windows vs POSIX style."""
    if _is_windows_style_path(path_value):
        return str(PureWindowsPath(path_value))
    return str(PurePosixPath(path_value))


def _collision_key_for_link_path(path_value: str) -> str:
    normalized = normalize_link_path(path_value)
    if _is_windows_style_path(normalized):
        return normalized.lower()
    return normalized


def _parent_of_root(root_value: str) -> str:
    if _is_windows_style_path(root_value):
        return str(PureWindowsPath(root_value).parent)
    return str(PurePosixPath(root_value).parent)


def _render_link_template(template: str, variables: Mapping[str, str]) -> str:
    try:
        rendered = template.format_map(variables)
    except KeyError as exc:
        raise ProjectionCompileError(
            f"link_template {template!r} references unknown variable {exc.args[0]!r}"
        ) from exc
    if has_unresolved_placeholder(rendered):
        raise ProjectionCompileError(
            f"rendered link_path still contains unresolved placeholder: {rendered!r}"
        )
    return normalize_link_path(rendered)


def _validate_resolved_root(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProjectionCompileError(f"required local root {label!r} is missing or empty")
    if has_unresolved_placeholder(value):
        raise ProjectionCompileError(
            f"required local root {label!r} contains an unresolved placeholder: {value!r}"
        )
    return value


def load_projection_catalog(path: Path) -> dict[str, Any]:
    """Load a declarative projection catalog (JSON-compatible YAML)."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ProjectionCompileError(f"cannot read projection catalog {path}: {exc}") from exc
    try:
        payload = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProjectionCompileError(f"cannot parse projection catalog {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ProjectionCompileError(f"projection catalog must be a mapping object: {path}")
    return payload


def _parse_platform_adapters(catalog: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    adapters = catalog.get("platform_adapters")
    if not isinstance(adapters, dict) or not adapters:
        raise ProjectionCompileError("projection catalog must declare a non-empty 'platform_adapters' object")
    parsed: dict[str, dict[str, Any]] = {}
    for platform, spec in adapters.items():
        if not isinstance(platform, str) or not platform.strip():
            raise ProjectionCompileError(f"invalid platform adapter key: {platform!r}")
        if not isinstance(spec, dict):
            raise ProjectionCompileError(f"platform adapter {platform!r} must be an object")
        for req_key in ("root_key", "id_template", "name_template", "link_template"):
            val = spec.get(req_key)
            if not isinstance(val, str) or not val.strip():
                raise ProjectionCompileError(
                    f"platform adapter {platform!r} is missing non-empty string {req_key!r}"
                )
        default_required = spec.get("default_required", True)
        if not isinstance(default_required, bool):
            raise ProjectionCompileError(
                f"platform adapter {platform!r} default_required must be boolean"
            )
        parsed[platform] = {
            "root_key": spec["root_key"],
            "id_template": spec["id_template"],
            "name_template": spec["name_template"],
            "link_template": spec["link_template"],
            "default_required": default_required,
        }
    return parsed


def _parse_profiles(
    catalog: Mapping[str, Any],
    known_platforms: set[str],
) -> dict[str, tuple[str, ...]]:
    profiles = catalog.get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        raise ProjectionCompileError("projection catalog must declare a non-empty 'profiles' object")
    parsed: dict[str, tuple[str, ...]] = {}
    for profile_name, spec in profiles.items():
        if not isinstance(profile_name, str) or not profile_name.strip():
            raise ProjectionCompileError(f"invalid profile name: {profile_name!r}")
        if not isinstance(spec, dict):
            raise ProjectionCompileError(f"profile {profile_name!r} must be an object")
        platforms = spec.get("platforms")
        if not isinstance(platforms, list) or any(not isinstance(p, str) for p in platforms):
            raise ProjectionCompileError(f"profile {profile_name!r} must declare 'platforms' as a list of strings")
        unknown = sorted(set(platforms) - known_platforms)
        if unknown:
            raise ProjectionCompileError(
                f"profile {profile_name!r} references unknown platform(s): {', '.join(unknown)}"
            )
        if len(platforms) != len(set(platforms)):
            raise ProjectionCompileError(f"profile {profile_name!r} contains duplicate platform entries")
        parsed[profile_name] = tuple(platforms)
    return parsed


def compile_projections(
    *,
    skills: Sequence[Mapping[str, Any]],
    catalog: Mapping[str, Any],
    platform_roots: Mapping[str, str],
    source_of_truth: str,
    strict_skill_coverage: bool = False,
) -> CompiledProjectionPlan:
    """Compile declarative projection catalog + skill registry + local roots into a plan.

    Parameters
    ----------
    skills:
        Registered skills from the manifest/skill catalogs (each having ``id`` and ``source_path``).
    catalog:
        Parsed declarative projection catalog (``workspace_projections.yaml``).
    platform_roots:
        Mapping of platform root key -> concrete absolute local root path.
    source_of_truth:
        Concrete absolute local workspace source root.
    strict_skill_coverage:
        If True, fail when any registered skill is neither in ``catalog["skills"]`` nor
        ``catalog["excluded_skills"]``. When False (default), uncatalogued skills receive
        zero projections under the deny-by-default policy and are recorded in
        ``plan.uncatalogued_skills``.
    """
    schema_version = catalog.get("schema_version")
    if not isinstance(schema_version, str) or not schema_version.strip():
        raise ProjectionCompileError("projection catalog must declare a non-empty 'schema_version'")

    default_policy = catalog.get("default_policy")
    if default_policy != "deny":
        raise ProjectionCompileError(
            f"projection catalog default_policy must be 'deny' (got {default_policy!r})"
        )

    adapters = _parse_platform_adapters(catalog)
    known_platforms = set(adapters)
    profiles = _parse_profiles(catalog, known_platforms)

    skills_by_id: dict[str, Mapping[str, Any]] = {}
    for skill in skills:
        sid = skill.get("id")
        if not isinstance(sid, str) or not sid.strip():
            raise ProjectionCompileError("skill registry contains a skill missing a non-empty 'id'")
        if sid in skills_by_id:
            raise ProjectionCompileError(f"duplicate skill id in skill registry: {sid!r}")
        source_path = skill.get("source_path")
        if not isinstance(source_path, str) or not source_path.strip():
            raise ProjectionCompileError(f"skill {sid!r} is missing a non-empty 'source_path'")
        skills_by_id[sid] = skill

    catalog_skills = catalog.get("skills", {})
    if not isinstance(catalog_skills, dict):
        raise ProjectionCompileError("projection catalog 'skills' must be an object")

    excluded_raw = catalog.get("excluded_skills", {})
    if not isinstance(excluded_raw, dict):
        raise ProjectionCompileError("projection catalog 'excluded_skills' must be an object")

    overlap = sorted(set(catalog_skills) & set(excluded_raw))
    if overlap:
        raise ProjectionCompileError(
            f"skills cannot appear in both 'skills' and 'excluded_skills': {', '.join(overlap)}"
        )

    unknown_catalog_skills = sorted(set(catalog_skills) - set(skills_by_id))
    if unknown_catalog_skills:
        raise ProjectionCompileError(
            f"projection catalog references unknown skill(s): {', '.join(unknown_catalog_skills)}"
        )

    unknown_excluded_skills = sorted(set(excluded_raw) - set(skills_by_id))
    if unknown_excluded_skills:
        raise ProjectionCompileError(
            f"projection catalog 'excluded_skills' references unknown skill(s): "
            f"{', '.join(unknown_excluded_skills)}"
        )

    uncatalogued = sorted(set(skills_by_id) - set(catalog_skills) - set(excluded_raw))
    if strict_skill_coverage and uncatalogued:
        raise ProjectionCompileError(
            f"strict_skill_coverage enabled: uncatalogued skill(s) must be assigned a profile "
            f"or listed in excluded_skills: {', '.join(uncatalogued)}"
        )

    resolved_sot = _validate_resolved_root(source_of_truth, label="source_of_truth")

    compiled: list[CompiledProjection] = []
    seen_ids: dict[str, str] = {}
    seen_links: dict[str, str] = {}

    def _register(entry: CompiledProjection) -> None:
        if entry.id in seen_ids:
            raise ProjectionCollisionError(
                f"duplicate projection id {entry.id!r} (already defined by {seen_ids[entry.id]})"
            )
        link_key = _collision_key_for_link_path(entry.link_path)
        if link_key in seen_links:
            raise ProjectionCollisionError(
                f"link_path collision at {entry.link_path!r} between "
                f"{seen_links[link_key]!r} and {entry.id!r}"
            )
        seen_ids[entry.id] = entry.source_skill_id or entry.id
        seen_links[link_key] = entry.id
        compiled.append(entry)

    allowed_skill_rule_keys = {"profile", "add_platforms", "exclude_platforms", "exceptions", "required"}
    allowed_exception_keys = {"id", "name", "link_template", "required", "target_path", "kind", "required_files"}

    for skill_id in sorted(catalog_skills):
        rule = catalog_skills[skill_id]
        if not isinstance(rule, dict):
            raise ProjectionCompileError(f"catalog rule for skill {skill_id!r} must be an object")
        unknown_rule_keys = sorted(set(rule) - allowed_skill_rule_keys)
        if unknown_rule_keys:
            raise ProjectionCompileError(
                f"skill {skill_id!r} rule contains unknown key(s): {', '.join(unknown_rule_keys)}"
            )

        selected_platforms: list[str] = []
        if "profile" in rule:
            profile_name = rule["profile"]
            if not isinstance(profile_name, str) or profile_name not in profiles:
                raise ProjectionCompileError(
                    f"skill {skill_id!r} references unknown profile {profile_name!r}"
                )
            selected_platforms.extend(profiles[profile_name])

        add_platforms = rule.get("add_platforms", [])
        if not isinstance(add_platforms, list) or any(not isinstance(p, str) for p in add_platforms):
            raise ProjectionCompileError(f"skill {skill_id!r} add_platforms must be a list of strings")
        for plat in add_platforms:
            if plat not in known_platforms:
                raise ProjectionCompileError(
                    f"skill {skill_id!r} add_platforms references unknown platform {plat!r}"
                )
            if plat not in selected_platforms:
                selected_platforms.append(plat)

        exclude_platforms = rule.get("exclude_platforms", [])
        if not isinstance(exclude_platforms, list) or any(not isinstance(p, str) for p in exclude_platforms):
            raise ProjectionCompileError(f"skill {skill_id!r} exclude_platforms must be a list of strings")
        for plat in exclude_platforms:
            if plat not in known_platforms:
                raise ProjectionCompileError(
                    f"skill {skill_id!r} exclude_platforms references unknown platform {plat!r}"
                )
        selected_platforms = [p for p in selected_platforms if p not in set(exclude_platforms)]

        skill_meta = skills_by_id[skill_id]
        if skill_meta.get("discovery_mode") == "guarded_agent_only" and selected_platforms:
            raise ProjectionCompileError(
                f"guarded_agent_only skill {skill_id!r} cannot be projected to platforms: "
                f"{', '.join(selected_platforms)}"
            )

        exceptions = rule.get("exceptions", {})
        if not isinstance(exceptions, dict):
            raise ProjectionCompileError(f"skill {skill_id!r} exceptions must be an object")
        for exc_platform, exc_spec in exceptions.items():
            if exc_platform not in known_platforms:
                raise ProjectionCompileError(
                    f"skill {skill_id!r} exception references unknown platform {exc_platform!r}"
                )
            if exc_platform not in selected_platforms:
                raise ProjectionCompileError(
                    f"skill {skill_id!r} defines exception for disabled platform {exc_platform!r}"
                )
            if not isinstance(exc_spec, dict):
                raise ProjectionCompileError(
                    f"skill {skill_id!r} exception for {exc_platform!r} must be an object"
                )
            bad_exc_keys = sorted(set(exc_spec) - allowed_exception_keys)
            if bad_exc_keys:
                raise ProjectionCompileError(
                    f"skill {skill_id!r} exception for {exc_platform!r} has unknown key(s): "
                    f"{', '.join(bad_exc_keys)}"
                )

        rule_required = rule.get("required")
        if rule_required is not None and not isinstance(rule_required, bool):
            raise ProjectionCompileError(f"skill {skill_id!r} 'required' must be boolean")

        source_path = str(skill_meta["source_path"]).replace("\\", "/")

        for platform in sorted(selected_platforms):
            adapter = adapters[platform]
            root_key = adapter["root_key"]
            if root_key not in platform_roots:
                raise ProjectionCompileError(
                    f"platform {platform!r} requires platform_roots.{root_key!r} to be configured"
                )
            resolved_plat_root = _validate_resolved_root(
                platform_roots[root_key],
                label=f"platform_roots.{root_key}",
            )
            template_vars = {
                "skill_id": skill_id,
                "platform": platform,
                "platform_root": resolved_plat_root,
                "platform_root_parent": _parent_of_root(resolved_plat_root),
                "source_of_truth": resolved_sot,
            }
            exc_spec = exceptions.get(platform, {})
            proj_id = exc_spec.get("id") or adapter["id_template"].format_map(template_vars)
            proj_name = exc_spec.get("name") or adapter["name_template"].format_map(template_vars)
            link_template = exc_spec.get("link_template") or adapter["link_template"]
            link_path = _render_link_template(link_template, template_vars)
            target_path = str(exc_spec.get("target_path", source_path)).replace("\\", "/")
            kind = str(exc_spec.get("kind", "skill"))
            req_files_raw = exc_spec.get("required_files", [])
            if not isinstance(req_files_raw, list) or any(not isinstance(x, str) or not x for x in req_files_raw):
                raise ProjectionCompileError(
                    f"skill {skill_id!r} exception required_files must be a list of non-empty strings"
                )
            if "required" in exc_spec:
                if not isinstance(exc_spec["required"], bool):
                    raise ProjectionCompileError(
                        f"skill {skill_id!r} exception for {platform!r} 'required' must be boolean"
                    )
                required = exc_spec["required"]
            elif rule_required is not None:
                required = rule_required
            else:
                required = adapter["default_required"]

            _register(
                CompiledProjection(
                    id=str(proj_id),
                    name=str(proj_name),
                    platform=platform,
                    link_path=link_path,
                    target_path=target_path,
                    required=required,
                    kind=kind,
                    required_files=tuple(req_files_raw),
                    source_skill_id=skill_id,
                )
            )

    agents = catalog.get("agents", [])
    if not isinstance(agents, list):
        raise ProjectionCompileError("projection catalog 'agents' must be a list")
    for idx, agent in enumerate(agents):
        if not isinstance(agent, dict):
            raise ProjectionCompileError(f"agents[{idx}] must be an object")
        agent_id = agent.get("id")
        agent_name = agent.get("name")
        platform = agent.get("platform")
        link_template = agent.get("link_template")
        target_path = agent.get("target_path")
        kind = agent.get("kind", "agent")
        required = agent.get("required", True)
        required_files = agent.get("required_files")
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ProjectionCompileError(f"agents[{idx}] missing non-empty 'id'")
        if not isinstance(agent_name, str) or not agent_name.strip():
            raise ProjectionCompileError(f"agent {agent_id!r} missing non-empty 'name'")
        if platform not in known_platforms:
            raise ProjectionCompileError(f"agent {agent_id!r} references unknown platform {platform!r}")
        if kind != "agent":
            raise ProjectionCompileError(f"agent {agent_id!r} must declare kind='agent' (got {kind!r})")
        if not isinstance(link_template, str) or not link_template.strip():
            raise ProjectionCompileError(f"agent {agent_id!r} missing non-empty 'link_template'")
        if not isinstance(target_path, str) or not target_path.strip():
            raise ProjectionCompileError(f"agent {agent_id!r} missing non-empty 'target_path'")
        if not isinstance(required, bool):
            raise ProjectionCompileError(f"agent {agent_id!r} 'required' must be boolean")
        if (
            not isinstance(required_files, list)
            or not required_files
            or any(not isinstance(f, str) or not f.strip() for f in required_files)
        ):
            raise ProjectionCompileError(
                f"agent {agent_id!r} must declare non-empty 'required_files'"
            )

        adapter = adapters[platform]
        root_key = adapter["root_key"]
        if root_key not in platform_roots:
            raise ProjectionCompileError(
                f"agent {agent_id!r} requires platform_roots.{root_key!r} to be configured"
            )
        resolved_plat_root = _validate_resolved_root(
            platform_roots[root_key],
            label=f"platform_roots.{root_key}",
        )
        template_vars = {
            "agent_id": agent_id,
            "platform": platform,
            "platform_root": resolved_plat_root,
            "platform_root_parent": _parent_of_root(resolved_plat_root),
            "source_of_truth": resolved_sot,
        }
        link_path = _render_link_template(link_template, template_vars)
        _register(
            CompiledProjection(
                id=agent_id,
                name=agent_name,
                platform=platform,
                link_path=link_path,
                target_path=target_path.replace("\\", "/"),
                required=required,
                kind=kind,
                required_files=tuple(required_files),
                source_skill_id=None,
            )
        )

    canonical_entries = tuple(sorted(compiled, key=lambda item: (item.platform, item.id)))
    return CompiledProjectionPlan(
        schema_version=schema_version,
        default_policy=default_policy,
        entries=canonical_entries,
        excluded_skills=tuple(sorted(excluded_raw)),
        uncatalogued_skills=tuple(uncatalogued),
    )


def compile_from_workspace(
    workspace_root: Path,
    *,
    manifest_path: Path | None = None,
    catalog_path: Path | None = None,
    local_config_path: Path | None = None,
    strict_skill_coverage: bool = True,
) -> CompiledProjectionPlan:
    """Load manifest + local config + projection catalog from a workspace and compile."""
    resolved_manifest_path = manifest_path or (workspace_root / "workspace_manifest.yaml")
    resolved_catalog_path = catalog_path or (workspace_root / DEFAULT_PROJECTION_CATALOG_FILENAME)
    manifest = load_manifest(
        resolved_manifest_path,
        local_config_path=local_config_path,
        apply_local_overrides=True,
        require_resolved_paths=False,
    )
    catalog = load_projection_catalog(resolved_catalog_path)
    return compile_projections(
        skills=manifest.get("skills", []),
        catalog=catalog,
        platform_roots=manifest.get("platform_roots", {}),
        source_of_truth=str(manifest.get("workspace", {}).get("source_of_truth", "")),
        strict_skill_coverage=strict_skill_coverage,
    )


def compare_projection_sets(
    compiled: Sequence[Mapping[str, Any]],
    legacy: Sequence[Mapping[str, Any]],
    *,
    normalize_separators: bool = True,
) -> ProjectionParityDiff:
    """Compare compiled projections against legacy ``workspace_manifest.yaml`` projections."""
    compiled_by_id = {str(p["id"]): p for p in compiled}
    legacy_by_id = {str(p["id"]): p for p in legacy}

    missing_ids = tuple(sorted(set(legacy_by_id) - set(compiled_by_id)))
    extra_ids = tuple(sorted(set(compiled_by_id) - set(legacy_by_id)))
    field_diffs: list[str] = []
    normalized_legacy_paths: list[tuple[str, str, str]] = []

    for pid in sorted(set(compiled_by_id) & set(legacy_by_id)):
        comp = compiled_by_id[pid]
        leg = legacy_by_id[pid]

        comp_kind = comp.get("kind", "skill")
        leg_kind = leg.get("kind", "skill")
        if comp_kind != leg_kind:
            field_diffs.append(f"{pid}.kind: compiled={comp_kind!r} vs legacy={leg_kind!r}")

        for key in ("platform", "name"):
            if comp.get(key) != leg.get(key):
                field_diffs.append(f"{pid}.{key}: compiled={comp.get(key)!r} vs legacy={leg.get(key)!r}")

        comp_req = bool(comp.get("required", True))
        leg_req = bool(leg.get("required", True))
        if comp_req != leg_req:
            field_diffs.append(f"{pid}.required: compiled={comp_req!r} vs legacy={leg_req!r}")

        comp_req_files = list(comp.get("required_files", []))
        leg_req_files = list(leg.get("required_files", []))
        if comp_req_files != leg_req_files:
            field_diffs.append(
                f"{pid}.required_files: compiled={comp_req_files!r} vs legacy={leg_req_files!r}"
            )

        comp_target = str(comp.get("target_path", "")).replace("\\", "/")
        leg_target = str(leg.get("target_path", "")).replace("\\", "/")
        if comp_target != leg_target:
            field_diffs.append(f"{pid}.target_path: compiled={comp_target!r} vs legacy={leg_target!r}")

        comp_link = str(comp.get("link_path", ""))
        leg_link_raw = str(leg.get("link_path", ""))
        leg_link = normalize_link_path(leg_link_raw) if normalize_separators else leg_link_raw
        if normalize_separators and leg_link != leg_link_raw:
            normalized_legacy_paths.append((pid, leg_link_raw, leg_link))
        if comp_link != leg_link:
            field_diffs.append(f"{pid}.link_path: compiled={comp_link!r} vs legacy={leg_link!r}")

    return ProjectionParityDiff(
        missing_ids=missing_ids,
        extra_ids=extra_ids,
        field_diffs=tuple(field_diffs),
        normalized_legacy_paths=tuple(normalized_legacy_paths),
    )


def sync_manifest_projections(
    workspace_root: Path,
    *,
    manifest_path: Path | None = None,
    catalog_path: Path | None = None,
    local_config_path: Path | None = None,
    dry_run: bool = False,
    strict_skill_coverage: bool = True,
) -> ManifestSyncResult:
    """Deterministically regenerate ``workspace_manifest.yaml`` ``projections:`` from catalog.

    Preserves all non-``projections`` manifest sections and line-ending style.
    """
    resolved_manifest_path = manifest_path or (workspace_root / "workspace_manifest.yaml")
    raw_bytes = resolved_manifest_path.read_bytes()
    has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
    raw_text = raw_bytes.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in raw_text else "\n"
    raw_manifest = json.loads(raw_text)
    if not isinstance(raw_manifest, dict):
        raise ProjectionCompileError(f"manifest must contain a JSON object: {resolved_manifest_path}")

    existing_projections = raw_manifest.get("projections", [])
    if not isinstance(existing_projections, list):
        raise ProjectionCompileError("manifest 'projections' must be a list")

    plan = compile_from_workspace(
        workspace_root,
        manifest_path=resolved_manifest_path,
        catalog_path=catalog_path,
        local_config_path=local_config_path,
        strict_skill_coverage=strict_skill_coverage,
    )
    compiled_projections = plan.to_manifest_projections()
    diff = compare_projection_sets(compiled_projections, existing_projections, normalize_separators=True)
    changed = existing_projections != compiled_projections

    if changed and not dry_run:
        raw_manifest["projections"] = compiled_projections
        serialized = json.dumps(raw_manifest, indent=2, ensure_ascii=False) + "\n"
        if newline == "\r\n":
            serialized = serialized.replace("\n", "\r\n")
        encoding = "utf-8-sig" if has_bom else "utf-8"
        resolved_manifest_path.write_bytes(serialized.encode(encoding))

    return ManifestSyncResult(
        changed=changed,
        dry_run=dry_run,
        projection_count=len(compiled_projections),
        previous_count=len(existing_projections),
        diff=diff,
        manifest_path=resolved_manifest_path,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compile declarative workspace projections and verify parity with legacy manifest."
    )
    parser.add_argument(
        "--workspace-root",
        type=Path,
        default=Path.cwd(),
        help="Workspace root directory (defaults to current working directory).",
    )
    parser.add_argument(
        "--check-parity",
        action="store_true",
        help="Verify 0-semantic-diff parity against workspace_manifest.yaml.",
    )
    parser.add_argument(
        "--sync-manifest",
        action="store_true",
        help="Regenerate workspace_manifest.yaml projections from workspace_projections.yaml.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="With --sync-manifest, report planned changes without modifying workspace_manifest.yaml.",
    )
    parser.add_argument(
        "--emit-json",
        action="store_true",
        help="Print compiled projections list as deterministic JSON.",
    )
    args = parser.parse_args(argv)

    root = args.workspace_root.resolve()

    if args.sync_manifest:
        result = sync_manifest_projections(
            root,
            dry_run=args.dry_run,
            strict_skill_coverage=True,
        )
        mode = "DRY-RUN" if result.dry_run else "SYNC"
        status = "WOULD_UPDATE" if (result.dry_run and result.changed) else ("UPDATED" if result.changed else "UP_TO_DATE")
        print(
            f"[{mode}] {status}: {result.projection_count} projections "
            f"(previous={result.previous_count}, "
            f"normalized_separators={len(result.diff.normalized_legacy_paths)}, "
            f"semantic_equivalent={result.diff.is_equivalent})."
        )
        if not args.check_parity and not args.emit_json:
            return 0

    plan = compile_from_workspace(root, strict_skill_coverage=True)
    compiled_projections = plan.to_manifest_projections()

    if args.emit_json:
        print(json.dumps(compiled_projections, indent=2, ensure_ascii=False))

    if args.check_parity or (not args.emit_json and not args.sync_manifest):
        legacy_manifest = load_manifest(root / "workspace_manifest.yaml")
        legacy_projections = legacy_manifest.get("projections", [])
        diff = compare_projection_sets(compiled_projections, legacy_projections, normalize_separators=True)
        print(
            f"Compiled {len(compiled_projections)} projections vs {len(legacy_projections)} legacy "
            f"(normalized_legacy_separators={len(diff.normalized_legacy_paths)})."
        )
        if not diff.is_equivalent:
            if diff.missing_ids:
                print(f"MISSING IDs: {', '.join(diff.missing_ids)}", file=sys.stderr)
            if diff.extra_ids:
                print(f"EXTRA IDs: {', '.join(diff.extra_ids)}", file=sys.stderr)
            for item in diff.field_diffs:
                print(f"DIFF: {item}", file=sys.stderr)
            return 1
        print("PARITY_OK: 0 semantic diff.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

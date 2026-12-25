"""Validate manifest fields, execution modes and path portability."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any


@dataclass
class Finding:
    severity: str
    message: str


class State:
    def __init__(self) -> None:
        self.errors: list[Finding] = []
        self.warnings: list[Finding] = []
        self.info: list[Finding] = []
        self.path_checks: list[dict[str, Any]] = []
        self.projection_checks: list[dict[str, Any]] = []
        self.absolute_fields: list[dict[str, str]] = []
        self.relative_candidates: list[dict[str, str]] = []

    def add(self, severity: str, message: str) -> None:
        finding = Finding(severity, message)
        if severity == "ERROR":
            self.errors.append(finding)
        elif severity == "WARNING":
            self.warnings.append(finding)
        else:
            self.info.append(finding)


def check_required_fields(manifest: dict[str, Any], state: State) -> None:
    top = [
        "workspace",
        "platform_roots",
        "session_stores",
        "output_roots",
        "shared",
        "packages",
        "skills",
        "projections",
        "protocols",
        "discovery",
        "failure_policy",
    ]
    for key in top:
        if key not in manifest:
            state.add("ERROR", f"manifest missing top-level field: {key}")

    workspace = manifest.get("workspace", {})
    for key in ["workspace_name", "workspace_version", "source_of_truth", "manifest_path"]:
        if key not in workspace:
            state.add("ERROR", f"manifest workspace metadata missing field: {key}")

    if "required_missing" not in manifest.get("failure_policy", {}):
        state.add("ERROR", "failure_policy.required_missing is missing")
    if "optional_missing" not in manifest.get("failure_policy", {}):
        state.add("ERROR", "failure_policy.optional_missing is missing")

    session_stores = manifest.get("session_stores", {})
    for tool in ("claude",):
        store = session_stores.get(tool)
        if not isinstance(store, dict):
            state.add("ERROR", f"session_stores.{tool} must be an object")
            continue
        data_root = str(store.get("data_root", ""))
        if not data_root or not Path(data_root).is_absolute():
            state.add("ERROR", f"session_stores.{tool}.data_root must be an absolute local path")

    workspace_output_root = str(manifest.get("output_roots", {}).get("workspace", ""))
    if not workspace_output_root or not Path(workspace_output_root).is_absolute():
        state.add("ERROR", "output_roots.workspace must be an absolute local path")

    discovery = manifest.get("discovery", {})
    if "max_parent_depth" not in discovery:
        state.add("ERROR", "discovery.max_parent_depth is missing")
    if "forbidden" not in discovery:
        state.add("ERROR", "discovery.forbidden is missing")

    valid_roles = {
        "production",
        "maintenance",
        "feedback_diagnosis",
        "runtime_character",
        "governance",
    }
    valid_authorities = {
        "runtime_output_only",
        "diagnosis_text_only",
        "diagnosis_record_write",
        "source_patch",
        "generator_write",
        "environment_audit",
        "environment_migration_apply",
        "environment_cleanup_apply",
    }
    valid_execution_modes = {
        "text_only",
        "record_write",
        "source_patch",
        "environment_write",
    }
    projection_ids = {
        str(item.get("id", ""))
        for item in manifest.get("projections", [])
        if isinstance(item, dict)
    }
    package_ids: set[str] = set()
    valid_protocol_profiles = {"generic", "character-runtime-loop"}
    for package in manifest.get("packages", []):
        if not isinstance(package, dict):
            state.add("ERROR", "packages entries must be objects")
            continue
        package_id = str(package.get("id", ""))
        if not package_id:
            state.add("ERROR", "package id is missing")
        elif package_id in package_ids:
            state.add("ERROR", f"duplicate package id: {package_id}")
        package_ids.add(package_id)
        profile = package.get("protocol_profile")
        if profile not in valid_protocol_profiles:
            state.add("ERROR", f"packages[{package_id}].protocol_profile is missing or invalid: {profile}")
        for field in ("source_path", "shared_path", "protocol_manifest", "package_catalog"):
            if not str(package.get(field, "")).strip():
                state.add("ERROR", f"packages[{package_id}].{field} is required")

    for skill in manifest.get("skills", []):
        skill_id = str(skill.get("id", ""))
        package_id = str(skill.get("package_id", ""))
        if package_id and package_id not in package_ids:
            state.add("ERROR", f"skills[{skill_id}] uses unknown package_id: {package_id}")
        protocol_dependencies = skill.get("protocol_dependencies", [])
        if not isinstance(protocol_dependencies, list):
            state.add("ERROR", f"skills[{skill_id}].protocol_dependencies must be a list")
        role = skill.get("role")
        if role not in valid_roles:
            state.add("ERROR", f"skills[{skill_id}].role is missing or invalid: {role}")

        authority = skill.get("authority")
        check_mode_contract(
            authority,
            valid_authorities,
            f"skills[{skill_id}].authority",
            state,
        )
        execution_modes = skill.get("execution_modes")
        check_mode_contract(
            execution_modes,
            valid_execution_modes,
            f"skills[{skill_id}].execution_modes",
            state,
        )

        exposures = skill.get("exposures")
        guarded_only = skill.get("discovery_mode") == "guarded_agent_only"
        if guarded_only:
            agents = skill.get("guarded_agents")
            if not package_id or not isinstance(agents, list) or not agents or any(not isinstance(agent, str) or not agent for agent in agents):
                state.add("ERROR", f"skills[{skill_id}] guarded discovery requires a package and explicit agents")
            if exposures != []:
                state.add("ERROR", f"skills[{skill_id}] guarded discovery must not declare platform exposures")
            continue
        if not isinstance(exposures, list) or not exposures:
            state.add("ERROR", f"skills[{skill_id}].exposures must be a non-empty list")
            continue
        seen_platforms: set[str] = set()
        for exposure in exposures:
            if not isinstance(exposure, dict):
                state.add("ERROR", f"skills[{skill_id}].exposures entries must be objects")
                continue
            platform = str(exposure.get("platform", ""))
            projection_id = str(exposure.get("projection_id", ""))
            if platform not in manifest.get("platform_roots", {}):
                state.add("ERROR", f"skills[{skill_id}] exposure uses unknown platform: {platform}")
            if projection_id not in projection_ids:
                state.add("ERROR", f"skills[{skill_id}] exposure references unknown projection: {projection_id}")
            if platform in seen_platforms:
                state.add("WARNING", f"skills[{skill_id}] has multiple exposures for platform: {platform}")
            seen_platforms.add(platform)

    plugin_skills = manifest.get("plugin_skills", [])
    if not isinstance(plugin_skills, list):
        state.add("ERROR", "manifest plugin_skills must be a list")
    else:
        seen_plugin_ids: set[str] = set()
        for plugin_skill in plugin_skills:
            if not isinstance(plugin_skill, dict):
                state.add("ERROR", "plugin_skills entries must be objects")
                continue
            skill_id = str(plugin_skill.get("id", ""))
            qualified_id = str(plugin_skill.get("qualified_id", ""))
            plugin_id = str(plugin_skill.get("plugin_id", ""))
            if not skill_id or not qualified_id or not plugin_id:
                state.add(
                    "ERROR",
                    "plugin_skills entries require id, qualified_id, and plugin_id",
                )
            if skill_id in seen_plugin_ids:
                state.add("ERROR", f"duplicate plugin skill id: {skill_id}")
            seen_plugin_ids.add(skill_id)
            if plugin_skill.get("role") not in valid_roles:
                state.add(
                    "ERROR",
                    f"plugin_skills[{skill_id}].role is missing or invalid: "
                    f"{plugin_skill.get('role')}",
                )
            check_mode_contract(
                plugin_skill.get("execution_modes"),
                valid_execution_modes,
                f"plugin_skills[{skill_id}].execution_modes",
                state,
            )


def check_mode_contract(
    contract: Any,
    valid_values: set[str],
    label: str,
    state: State,
) -> None:
    if not isinstance(contract, dict):
        state.add("ERROR", f"{label} must be an object with default and allowed")
        return
    default = contract.get("default")
    allowed = contract.get("allowed")
    if default not in valid_values:
        state.add("ERROR", f"{label}.default is missing or invalid: {default}")
    if not isinstance(allowed, list) or not allowed:
        state.add("ERROR", f"{label}.allowed must be a non-empty list")
        return
    invalid = [value for value in allowed if value not in valid_values]
    if invalid:
        state.add("ERROR", f"{label}.allowed contains invalid values: {invalid}")
    if default not in allowed:
        state.add("ERROR", f"{label}.default must also appear in allowed")


def check_absolute_paths(manifest: dict[str, Any], state: State) -> None:
    def walk(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                walk(child, f"{path}.{key}" if path else str(key))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{path}[{index}]")
        elif isinstance(value, str) and (Path(value).is_absolute() or PureWindowsPath(value).is_absolute()):
            allowed = (
                path == "workspace.source_of_truth"
                or path.startswith("platform_roots.")
                or path.startswith("session_stores.")
                or path.startswith("output_roots.")
                or path.startswith("runtime_roots.")
                or path.startswith("external_roots.")
                or path.startswith("shared.projection_paths.")
                or path.endswith(".projection_path")
                or path.endswith(".link_path")
            )
            state.absolute_fields.append({"field": path, "value": value, "allowed": str(allowed)})
            if allowed:
                state.add("INFO", f"explained absolute path field: {path}")
            else:
                state.add("WARNING", f"absolute path field may need portability review: {path}")

    walk(manifest, "")

    for skill in manifest.get("skills", []):
        projection_path = str(skill.get("projection_path", ""))
        if Path(projection_path).is_absolute():
            state.relative_candidates.append(
                {
                    "field": f"skills[{skill.get('id')}].projection_path",
                    "reason": "can be derived from platform_roots plus skill id when scripts support it",
                }
            )

    for projection in manifest.get("projections", []):
        link_path = str(projection.get("link_path", ""))
        if Path(link_path).is_absolute():
            state.relative_candidates.append(
                {
                    "field": f"projections[{projection.get('id')}].link_path",
                    "reason": "platform-local deployment path; could be templated from platform_roots in a future manifest version",
                }
            )

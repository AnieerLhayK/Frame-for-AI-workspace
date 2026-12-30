#!/usr/bin/env python3
"""Validate workspace_manifest.yaml for portability and consistency."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import Any

WORKSPACE_ROOT = Path.cwd()
MANIFEST_PATH = WORKSPACE_ROOT / "workspace_manifest.yaml"
REPORT_PATH = WORKSPACE_ROOT / "reports" / "current" / "manifest_validation_report.md"

from scripts.validation.manifest_contracts import Finding
from scripts.validation.manifest_contracts import State as State
from scripts.validation.manifest_contracts import check_absolute_paths as check_absolute_paths
from scripts.validation.manifest_contracts import check_required_fields as check_required_fields
from scripts.workspace.manifest_loader import load_manifest as load_workspace_manifest
from scripts.workspace.projection_compiler import (
    DEFAULT_PROJECTION_CATALOG_FILENAME,
    ProjectionCompileError,
    compare_projection_sets,
    compile_projections,
    load_projection_catalog,
)


def load_manifest(state: State) -> dict[str, Any] | None:
    if not MANIFEST_PATH.is_file():
        state.add("ERROR", "workspace_manifest.yaml is missing")
        return None
    try:
        manifest = load_workspace_manifest(MANIFEST_PATH)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        state.add("ERROR", f"workspace manifest or skill catalog is invalid: {exc}")
        return None
    state.add("INFO", "workspace manifest and skill catalogs parsed")
    return manifest


def resolve_path(workspace_root: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return workspace_root / Path(value.replace("/", "\\"))


def path_exists(path: Path, expect_dir: bool | None = None) -> bool:
    if expect_dir is True:
        return path.is_dir()
    if expect_dir is False:
        return path.is_file()
    return path.exists()


def get_source_commit() -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=WORKSPACE_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def git_common_root() -> Path | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=WORKSPACE_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        common = Path(result.stdout.strip())
        if not common.is_absolute():
            common = (WORKSPACE_ROOT / common).resolve()
        return common.parent if common.name == ".git" else None
    except Exception:
        return None


def manifest_last_modified() -> str:
    try:
        result = subprocess.run(
            ["git", "log", "-1", "--format=%cI", "--", "workspace_manifest.yaml"],
            cwd=WORKSPACE_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def check_paths(manifest: dict[str, Any], state: State) -> None:
    workspace_root = WORKSPACE_ROOT

    source_of_truth = Path(str(manifest.get("workspace", {}).get("source_of_truth", "")))
    common_root = git_common_root()
    accepted_roots = {WORKSPACE_ROOT.resolve()}
    if common_root is not None:
        accepted_roots.add(common_root.resolve())
    if source_of_truth.resolve() not in accepted_roots:
        state.add(
            "WARNING",
            f"workspace.source_of_truth does not match current working directory: {source_of_truth} vs {WORKSPACE_ROOT}",
        )
    else:
        state.add("INFO", "workspace.source_of_truth matches current working directory")

    shared = manifest.get("shared", {})
    shared_source = resolve_path(workspace_root, str(shared.get("source_path", "")))
    record_path_check(state, "shared.source_path", str(shared.get("source_path", "")), shared_source, True, True)

    package_protocol_ids: dict[str, set[str]] = {}
    for package in manifest.get("packages", []):
        if not isinstance(package, dict):
            continue
        package_id = str(package.get("id", ""))
        for field in ("source_path", "shared_path"):
            declared = str(package.get(field, ""))
            resolved = resolve_path(workspace_root, declared)
            record_path_check(
                state,
                f"packages[{package_id}].{field}",
                declared,
                resolved,
                True,
                True,
            )
            if resolved.is_dir() and not any(resolved.iterdir()):
                state.add("ERROR", f"declared package directory is empty: packages[{package_id}].{field}")
        for field in ("runtime_path", "engineering_path", "reports_path"):
            if field not in package:
                state.add("INFO", f"optional package path not declared: packages[{package_id}].{field}")
                continue
            declared = str(package.get(field, ""))
            resolved = resolve_path(workspace_root, declared)
            record_path_check(state, f"packages[{package_id}].{field}", declared, resolved, True, True)
            if resolved.is_dir() and not any(resolved.iterdir()):
                state.add("ERROR", f"declared optional package directory is empty: packages[{package_id}].{field}")
        protocol_manifest_value = str(package.get("protocol_manifest", ""))
        protocol_manifest_path = resolve_path(workspace_root, protocol_manifest_value)
        record_path_check(
            state,
            f"packages[{package_id}].protocol_manifest",
            protocol_manifest_value,
            protocol_manifest_path,
            False,
            True,
        )
        protocol_ids: set[str] = set()
        if protocol_manifest_path.is_file():
            try:
                package_manifest = json.loads(
                    protocol_manifest_path.read_text(encoding="utf-8-sig")
                )
                protocol_ids = {
                    str(entry.get("id", ""))
                    for entry in package_manifest.get("shared_protocols", [])
                    if isinstance(entry, dict)
                }
            except json.JSONDecodeError as exc:
                state.add(
                    "ERROR",
                    f"package protocol manifest is not valid JSON: {package_id}: {exc}",
                )
        package_protocol_ids[package_id] = protocol_ids
        package_catalog_value = str(package.get("package_catalog", ""))
        package_catalog_path = resolve_path(workspace_root, package_catalog_value)
        record_path_check(
            state,
            f"packages[{package_id}].package_catalog",
            package_catalog_value,
            package_catalog_path,
            False,
            True,
        )

    for skill in manifest.get("skills", []):
        skill_id = str(skill.get("id", ""))
        package_id = str(skill.get("package_id", ""))
        skill_source = resolve_path(workspace_root, str(skill.get("source_path", "")))
        record_path_check(state, f"skills[{skill_id}].source_path", str(skill.get("source_path", "")), skill_source, True, True)
        if package_id:
            registered_ids = package_protocol_ids.get(package_id, set())
            for protocol_id in skill.get("protocol_dependencies", []):
                if str(protocol_id) not in registered_ids:
                    state.add(
                        "ERROR",
                        f"skills[{skill_id}] references unregistered package protocol: {protocol_id}",
                    )
        for rel in skill.get("required_files", []):
            required_path = resolve_path(skill_source, str(rel))
            record_path_check(state, f"skills[{skill_id}].required_files:{rel}", str(rel), required_path, None, True)

    for protocol in manifest.get("protocols", []):
        protocol_id = str(protocol.get("id", ""))
        protocol_path = resolve_path(workspace_root, str(protocol.get("path", "")))
        record_path_check(state, f"protocols[{protocol_id}].path", str(protocol.get("path", "")), protocol_path, False, bool(protocol.get("required", False)))

    projections_by_id = {
        str(projection.get("id", "")): projection
        for projection in manifest.get("projections", [])
        if isinstance(projection, dict)
    }
    expected_targets_by_projection: dict[str, str] = {}
    for skill in manifest.get("skills", []):
        skill_id = str(skill.get("id", ""))
        source_path = str(skill.get("source_path", ""))
        skill_source = resolve_path(workspace_root, source_path)
        exposures = skill.get("exposures", [])
        for exposure in exposures if isinstance(exposures, list) else []:
            if not isinstance(exposure, dict):
                continue
            projection_id = str(exposure.get("projection_id", ""))
            projection = projections_by_id.get(projection_id, {})
            if projection and str(projection.get("platform", "")) != str(exposure.get("platform", "")):
                state.add(
                    "ERROR",
                    f"skills[{skill_id}] exposure platform does not match projection {projection_id}",
                )
            expected_targets_by_projection[projection_id] = source_path

        if exposures:
            primary = exposures[0]
            primary_projection = projections_by_id.get(str(primary.get("projection_id", "")), {})
            legacy_platform = str(skill.get("platform", ""))
            legacy_projection_path = str(skill.get("projection_path", ""))
            if legacy_platform != str(primary.get("platform", "")):
                state.add(
                    "ERROR",
                    f"skills[{skill_id}].platform must match the first exposure during compatibility phase",
                )
            if legacy_projection_path != str(primary_projection.get("link_path", "")):
                state.add(
                    "ERROR",
                    f"skills[{skill_id}].projection_path must match the first exposure during compatibility phase",
                )

        skill_entrypoint = skill_source / "SKILL.md"
        if skill_entrypoint.is_file():
            frontmatter_name = read_frontmatter_name(skill_entrypoint)
            if not frontmatter_name:
                state.add(
                    "ERROR",
                    f"skill entrypoint is missing frontmatter name: {skill_id}",
                )
            elif frontmatter_name != skill_id:
                state.add(
                    "ERROR",
                    f"skill id/frontmatter name conflict: {skill_id} vs {frontmatter_name}",
                )
    for platform in manifest.get("platform_roots", {}).keys():
        expected_targets_by_projection[f"{platform}.shared"] = str(shared.get("source_path", ""))

    for projection in manifest.get("projections", []):
        projection_id = str(projection.get("id", ""))
        kind = projection.get("kind", "skill")
        if kind == "agent":
            target = resolve_path(workspace_root, str(projection.get("target_path", ""))).resolve()
            agent_root = (workspace_root / "agents").resolve()
            entries = projection.get("required_files", [])
            valid = isinstance(entries, list) and bool(entries)
            if not target.is_relative_to(agent_root):
                valid = False
            for entry in entries if isinstance(entries, list) else []:
                if not isinstance(entry, str) or not entry or Path(entry).is_absolute() or PureWindowsPath(entry).is_absolute():
                    valid = False
                    continue
                candidate = (target / entry).resolve()
                if not candidate.is_relative_to(target) or not candidate.is_file():
                    valid = False
            if valid:
                expected_targets_by_projection[projection_id] = str(projection["target_path"])
                state.add("INFO", f"agent projection entrypoints verified: {projection_id}")
            else:
                state.add("ERROR", f"agent projection requires bounded existing entrypoints under agents/: {projection_id}")
        elif kind != "skill":
            state.add("ERROR", f"unknown projection kind: {projection_id}: {kind}")
        if projection_id not in expected_targets_by_projection:
            state.add("WARNING", f"projection is not referenced by any skill exposure: {projection_id}")
        link_path = resolve_path(workspace_root, str(projection.get("link_path", "")))
        target_path = resolve_path(workspace_root, str(projection.get("target_path", "")))
        target_exists = target_path.is_dir()
        link_exists = link_path.exists()
        expected_target_value = expected_targets_by_projection.get(projection_id, str(projection.get("target_path", "")))
        target_expected = resolve_path(workspace_root, expected_target_value).resolve()
        source_match = target_path.resolve() == target_expected
        state.projection_checks.append(
            {
                "id": projection_id,
                "link_path": str(link_path),
                "target_path": str(target_path),
                "link_exists": link_exists,
                "target_exists": target_exists,
                "target_matches_source": source_match,
            }
        )
        if not target_exists and projection.get("required", False):
            state.add("ERROR", f"required projection target missing: {projection_id} -> {target_path}")
        if not source_match:
            state.add(
                "ERROR",
                f"projection target does not match manifest source path: {projection_id} declares {projection.get('target_path')} expected {expected_target_value}",
            )
        if link_exists:
            state.add("INFO", f"projection link path exists: {projection_id}")
        else:
            state.add("WARNING", f"projection link path missing: {projection_id} -> {link_path}")


def read_frontmatter_name(path: Path) -> str:
    lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    for line in lines[1:]:
        stripped = line.strip()
        if stripped == "---":
            break
        if stripped.startswith("name:"):
            return stripped.split(":", 1)[1].strip().strip("\"'")
    return ""


def record_path_check(
    state: State,
    field: str,
    declared: str,
    resolved: Path,
    expect_dir: bool | None,
    required: bool,
) -> None:
    exists = path_exists(resolved, expect_dir)
    state.path_checks.append(
        {
            "field": field,
            "declared": declared,
            "resolved": str(resolved),
            "required": required,
            "exists": exists,
        }
    )
    if exists:
        state.add("INFO", f"path exists: {field}")
    elif required:
        state.add("ERROR", f"required path missing: {field} -> {resolved}")
    else:
        state.add("WARNING", f"optional path missing: {field} -> {resolved}")


def markdown_table(rows: list[dict[str, Any]], headers: list[str]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(header, "")) for header in headers) + " |")
    return lines


def finding_lines(findings: list[Finding]) -> list[str]:
    if not findings:
        return ["- None."]
    return [f"- {finding.severity}: {finding.message}" for finding in findings]


def write_report(state: State, manifest: dict[str, Any] | None) -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    lines = [
        "---",
        "report_name: manifest_validation_report",
        f"generated_at: {now}",
        "generated_by: scripts/validation/validate_manifest.py",
        f"source_root: {manifest.get('workspace', {}).get('source_of_truth', WORKSPACE_ROOT) if manifest else WORKSPACE_ROOT}",
        "manifest_path: workspace_manifest.yaml",
        f"manifest_version: {manifest.get('workspace', {}).get('workspace_version', 'unknown') if manifest else 'unknown'}",
        f"manifest_last_modified: {manifest_last_modified()}",
        f"source_commit: {get_source_commit()}",
        "report_scope: manifest portability and consistency validation",
        "report_is_snapshot: true",
        "truth_source:",
        "  - workspace_manifest.yaml",
        "  - shared/",
        "  - current git commit",
        "staleness_policy: regenerate after manifest, package, protocol, or validator changes",
        "---",
        "",
        "Report is a snapshot. Manifest is the source of truth. If this report conflicts with the manifest, trust the manifest and rerun validation.",
        "",
        "# Manifest Validation Report",
        "",
        "## Summary",
        "",
        f"- Errors: `{len(state.errors)}`",
        f"- Warnings: `{len(state.warnings)}`",
        f"- Info: `{len(state.info)}`",
        "",
        "## Errors",
        "",
        *finding_lines(state.errors),
        "",
        "## Warnings",
        "",
        *finding_lines(state.warnings),
        "",
        "## Path Checks",
        "",
        *markdown_table(state.path_checks, ["field", "declared", "resolved", "required", "exists"]),
        "",
        "## Projection Checks",
        "",
        *markdown_table(state.projection_checks, ["id", "link_path", "target_path", "link_exists", "target_exists", "target_matches_source"]),
        "",
        "## Absolute Path Fields",
        "",
        *markdown_table(state.absolute_fields, ["field", "value", "allowed"]),
        "",
        "## Future Relative Candidates",
        "",
        *markdown_table(state.relative_candidates, ["field", "reason"]),
    ]
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def check_projection_catalog_drift(manifest: dict[str, Any], state: State) -> None:
    """Verify 0 semantic drift between authoritative workspace_projections.yaml and manifest projections."""
    catalog_path = WORKSPACE_ROOT / DEFAULT_PROJECTION_CATALOG_FILENAME
    if not catalog_path.is_file():
        state.add("INFO", f"declarative projection catalog not present; skipping drift check: {catalog_path.name}")
        return
    if not manifest.get("skill_catalogs") and not manifest.get("projections"):
        state.add("INFO", "public template manifest has no active projections; skipping catalog drift check")
        return

    sync_hint = "Run: python -m scripts.workspace.projection_compiler --sync-manifest"
    try:
        catalog = load_projection_catalog(catalog_path)
        plan = compile_projections(
            skills=manifest.get("skills", []),
            catalog=catalog,
            platform_roots=manifest.get("platform_roots", {}),
            source_of_truth=str(manifest.get("workspace", {}).get("source_of_truth", "")),
            strict_skill_coverage=True,
        )
    except ProjectionCompileError as exc:
        state.add(
            "ERROR",
            f"declarative projection catalog compilation failed: {exc}. Fix {catalog_path.name} and {sync_hint}",
        )
        return

    compiled = plan.to_manifest_projections()
    legacy = manifest.get("projections", [])
    diff = compare_projection_sets(compiled, legacy, normalize_separators=True)
    if not diff.is_equivalent:
        details: list[str] = []
        if diff.missing_ids:
            details.append(f"missing_in_compiled={list(diff.missing_ids)}")
        if diff.extra_ids:
            details.append(f"missing_in_manifest={list(diff.extra_ids)}")
        if diff.field_diffs:
            details.append(f"field_diffs={list(diff.field_diffs[:5])}")
        state.add(
            "ERROR",
            f"projection drift detected between {catalog_path.name} and workspace_manifest.yaml "
            f"({'; '.join(details)}). {sync_hint}",
        )
        return

    if diff.normalized_legacy_paths:
        state.add(
            "WARNING",
            f"workspace_manifest.yaml contains {len(diff.normalized_legacy_paths)} unnormalized "
            f"link_path separator(s). {sync_hint}",
        )
    else:
        state.add(
            "INFO",
            f"projection catalog parity verified: {len(compiled)} projections match {catalog_path.name} with 0 semantic drift",
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Validate without writing the snapshot report.")
    args = parser.parse_args(argv)
    state = State()
    manifest = load_manifest(state)
    if manifest is not None:
        check_required_fields(manifest, state)
        check_paths(manifest, state)
        check_projection_catalog_drift(manifest, state)
        check_absolute_paths(manifest, state)
    if not args.check:
        write_report(state, manifest)
        print(f"Manifest validation report: {REPORT_PATH.relative_to(WORKSPACE_ROOT).as_posix()}")
    print(f"ERROR: {len(state.errors)}")
    print(f"WARNING: {len(state.warnings)}")
    for finding in state.errors:
        print(f"ERROR: {finding.message}")
    for finding in state.warnings:
        print(f"WARNING: {finding.message}")
    return 1 if state.errors else 0


if __name__ == "__main__":
    sys.exit(main())

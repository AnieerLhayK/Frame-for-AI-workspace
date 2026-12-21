from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PureWindowsPath
from typing import Any, Callable, Iterator

import yaml

from scripts.workspace.manifest_loader import load_manifest as load_workspace_manifest
from scripts.workspace.runtime import WORKSPACE_ROOT
from scripts.workspace.skills.contracts import (
    enhanced_contract_findings,
)

MANIFEST_PATH = WORKSPACE_ROOT / "workspace_manifest.yaml"
DSH_SKILL_CATALOG = WORKSPACE_ROOT / "shared/governance/dsh_skill_catalog.yaml"
SKILL_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*$")
FRONTMATTER_PATTERN = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
UNRESOLVED_ENV_VAR_PATTERN = re.compile(
    r"(?:%[^%\\/]+%|\$\{[^}]+\}|\$[A-Za-z_][A-Za-z0-9_]*)"
)


def load_manifest(path: Path = MANIFEST_PATH) -> dict[str, Any]:
    return load_workspace_manifest(path)


def workspace_root(manifest: dict[str, Any]) -> Path:
    value = manifest.get("workspace", {}).get("source_of_truth")
    if not value:
        raise ValueError("manifest workspace.source_of_truth is missing")
    return Path(str(value)).resolve()


def dsh_skill_root(manifest: dict[str, Any]) -> Path:
    runtime_roots = manifest.get("runtime_roots")
    value = runtime_roots.get("dsh_skills") if isinstance(runtime_roots, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise ValueError("manifest runtime_roots.dsh_skills is missing")
    target = Path(os.path.expandvars(value))
    if not target.is_absolute():
        raise ValueError("manifest runtime_roots.dsh_skills must be an absolute path")
    return target.resolve()


def resolve_workspace_path(root: Path, value: str) -> Path:
    candidate = Path(value)
    resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"path must stay inside workspace source root: {value}") from exc
    return resolved


def manifest_skill(manifest: dict[str, Any], skill_id: str) -> dict[str, Any] | None:
    return next(
        (
            skill
            for skill in manifest.get("skills", [])
            if isinstance(skill, dict) and str(skill.get("id")) == skill_id
        ),
        None,
    )


def manifest_skill_by_source(
    manifest: dict[str, Any],
    source_path: str,
) -> dict[str, Any] | None:
    normalized = source_path.replace("\\", "/").strip("/")
    return next(
        (
            skill
            for skill in manifest.get("skills", [])
            if isinstance(skill, dict)
            and str(skill.get("source_path", "")).replace("\\", "/").strip("/")
            == normalized
        ),
        None,
    )


def source_path_requires_contract(source_path: str) -> bool:
    """Standalone source packages live under the manifest's skills/ root."""
    normalized = source_path.replace("\\", "/").strip("/")
    return normalized.startswith("skills/")


def projection_by_id(manifest: dict[str, Any], projection_id: str) -> dict[str, Any] | None:
    return next(
        (
            projection
            for projection in manifest.get("projections", [])
            if isinstance(projection, dict) and str(projection.get("id")) == projection_id
        ),
        None,
    )


def parse_frontmatter(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        return None, str(exc)
    match = FRONTMATTER_PATTERN.match(text)
    if not match:
        return None, "SKILL.md must start with YAML frontmatter"
    try:
        payload = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        return None, f"invalid YAML frontmatter: {exc}"
    if not isinstance(payload, dict):
        return None, "YAML frontmatter must be a mapping"
    return payload, None


def projection_state(link_path: Path, target_path: Path) -> str:
    if not target_path.is_dir():
        return "MISSING_TARGET"
    if not os.path.lexists(link_path):
        return "MISSING"
    try:
        current = os.path.normcase(os.path.abspath(os.path.realpath(link_path)))
        expected = os.path.normcase(os.path.abspath(target_path))
        if current == expected:
            return "OK"
    except OSError:
        pass
    return "BLOCKED_EXISTING_ITEM"


def default_antigravity_skills_config() -> Path:
    override = os.environ.get("ANTIGRAVITY_SKILLS_CONFIG", "").strip()
    if override:
        expanded = os.path.expanduser(os.path.expandvars(override))
        if UNRESOLVED_ENV_VAR_PATTERN.search(expanded):
            raise ValueError(f"unresolved environment variable in ANTIGRAVITY_SKILLS_CONFIG: {override}")
        candidate = Path(expanded)
        if not candidate.is_absolute():
            raise ValueError(f"ANTIGRAVITY_SKILLS_CONFIG must resolve to an absolute path: {override}")
        return candidate
    return Path.home() / ".gemini" / "config" / "skills.json"


def _is_link_or_reparse(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400):
        return True
    try:
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return False


def _antigravity_config_blocked(config_path: Path) -> bool:
    for candidate in (config_path, *config_path.parents):
        if _is_link_or_reparse(candidate):
            return True
    return False


def _is_drive_relative_path(path_value: str) -> bool:
    win_path = PureWindowsPath(path_value)
    return bool(win_path.drive) and not win_path.root


def _normalize_dir_key(path_value: str | Path, *, base_dir: Path | None = None) -> str:
    candidate = Path(str(path_value))
    if not candidate.is_absolute() and base_dir is not None:
        candidate = base_dir / candidate
    return os.path.normcase(os.path.normpath(os.path.abspath(str(candidate))))


def _strict_json_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"nonstandard JSON constant: {value}")


def _strict_json_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"non-finite JSON float: {value}")
    return parsed


def _read_antigravity_config_bytes(config_path: Path) -> tuple[bytes | None, str]:
    if _antigravity_config_blocked(config_path):
        return None, "BLOCKED_CONFIG_LINK"
    try:
        st = os.lstat(config_path)
    except (FileNotFoundError, NotADirectoryError):
        return None, "MISSING_CONFIG_FILE"
    except OSError:
        return None, "BLOCKED_CONFIG_LINK"
    if not stat.S_ISREG(st.st_mode):
        return None, "INVALID_CONFIG"
    try:
        return config_path.read_bytes(), "OK"
    except OSError:
        return None, "INVALID_CONFIG"


def _load_antigravity_skills_config_with_snapshot(
    config_path: Path,
) -> tuple[dict[str, Any] | None, str, bytes | None]:
    raw_bytes, read_state = _read_antigravity_config_bytes(config_path)
    if read_state != "OK" or raw_bytes is None:
        return None, read_state, None
    try:
        text = raw_bytes.decode("utf-8-sig")
        data = json.loads(
            text,
            object_pairs_hook=_strict_json_object_pairs,
            parse_constant=_reject_json_constant,
            parse_float=_strict_json_float,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None, "INVALID_CONFIG", raw_bytes
    if not isinstance(data, dict):
        return None, "INVALID_CONFIG", raw_bytes
    entries = data.get("entries")
    if "entries" in data and not isinstance(entries, list):
        return None, "INVALID_CONFIG", raw_bytes
    for entry in entries or []:
        if not isinstance(entry, dict):
            return None, "INVALID_CONFIG", raw_bytes
        entry_path = entry.get("path")
        if not isinstance(entry_path, str) or not entry_path.strip() or _is_drive_relative_path(entry_path):
            return None, "INVALID_CONFIG", raw_bytes
        if "include_only" in entry and entry["include_only"] is not None:
            include_only = entry["include_only"]
            if not isinstance(include_only, list) or not all(isinstance(item, str) for item in include_only):
                return None, "INVALID_CONFIG", raw_bytes
    return data, "OK", raw_bytes


def _load_antigravity_skills_config(config_path: Path) -> tuple[dict[str, Any] | None, str]:
    data, load_state, _ = _load_antigravity_skills_config_with_snapshot(config_path)
    return data, load_state


def antigravity_skills_config_state(config_path: Path, source: Path) -> str:
    data, load_state = _load_antigravity_skills_config(config_path)
    if load_state != "OK" or data is None:
        return load_state
    parent_key = _normalize_dir_key(source.parent)
    skill_name = source.name
    for entry in data.get("entries", []):
        if _normalize_dir_key(entry["path"], base_dir=config_path.parent) != parent_key:
            continue
        include_only = entry.get("include_only")
        if include_only is None or skill_name in include_only:
            return "OK"
    return "MISSING_CONFIG_ENTRY"


def _acquire_os_lock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _release_os_lock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def _antigravity_config_lock(
    config_path: Path,
    *,
    timeout_sec: float = 5.0,
    poll_sec: float = 0.02,
) -> Iterator[None]:
    if _antigravity_config_blocked(config_path):
        raise ValueError("Antigravity skills config path is a symlink or reparse point")
    config_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = config_path.with_name(f".{config_path.name}.lock")
    if _antigravity_config_blocked(lock_path):
        raise ValueError("Antigravity skills config path is a symlink or reparse point")
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    locked = False
    try:
        deadline = time.monotonic() + timeout_sec
        while True:
            try:
                _acquire_os_lock(fd)
                locked = True
                break
            except (BlockingIOError, PermissionError, OSError):
                if time.monotonic() >= deadline:
                    raise OSError(f"timed out waiting for Antigravity skills config lock: {lock_path}")
                time.sleep(poll_sec)
        yield
    finally:
        if locked:
            try:
                _release_os_lock(fd)
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass


def sync_antigravity_skills_config(config_path: Path, source: Path) -> str:
    if _antigravity_config_blocked(config_path):
        raise ValueError("Antigravity skills config path is a symlink or reparse point")
    with _antigravity_config_lock(config_path):
        for attempt in range(2):
            data, load_state, snapshot_bytes = _load_antigravity_skills_config_with_snapshot(config_path)
            if load_state == "BLOCKED_CONFIG_LINK":
                raise ValueError("Antigravity skills config path is a symlink or reparse point")
            if load_state == "INVALID_CONFIG":
                raise ValueError("Antigravity skills config is invalid JSON or has an unexpected schema")
            expected_read_state = "MISSING_CONFIG_FILE" if load_state == "MISSING_CONFIG_FILE" else "OK"
            if load_state == "MISSING_CONFIG_FILE" or data is None:
                data = {"entries": []}
            entries = data.setdefault("entries", [])
            parent_key = _normalize_dir_key(source.parent)
            skill_name = source.name
            matching_entry: dict[str, Any] | None = None
            for entry in entries:
                if _normalize_dir_key(entry["path"], base_dir=config_path.parent) != parent_key:
                    continue
                include_only = entry.get("include_only")
                if include_only is None or skill_name in include_only:
                    return "OK"
                if matching_entry is None:
                    matching_entry = entry
            if matching_entry is not None:
                matching_entry["include_only"] = sorted(set(matching_entry["include_only"]) | {skill_name})
            else:
                entries.append(
                    {
                        "path": source.parent.as_posix(),
                        "include_only": [skill_name],
                    }
                )
            content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    newline="\n",
                    dir=config_path.parent,
                    prefix=".skills.",
                    suffix=".tmp",
                    delete=False,
                ) as handle:
                    tmp_path = Path(handle.name)
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                # Detect intervening changes from writers that do not hold the OS lock.
                current_bytes, current_state = _read_antigravity_config_bytes(config_path)
                if current_state == "BLOCKED_CONFIG_LINK":
                    raise ValueError("Antigravity skills config path is a symlink or reparse point")
                if current_state == "INVALID_CONFIG":
                    raise ValueError("Antigravity skills config is invalid JSON or has an unexpected schema")
                if (current_state, current_bytes) != (expected_read_state, snapshot_bytes):
                    if attempt == 0:
                        continue
                    raise OSError("Antigravity skills config was modified concurrently")
                os.replace(tmp_path, config_path)
                tmp_path = None
                return "UPDATED"
            finally:
                if tmp_path is not None and tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
    raise OSError("Antigravity skills config was modified concurrently")


def list_skills(
    manifest: dict[str, Any],
    *,
    platform: str | None = None,
    antigravity_config: Path | None = None,
) -> dict[str, Any]:
    root = workspace_root(manifest)
    resolved_ag_config: Path | None = antigravity_config
    rows: list[dict[str, Any]] = []
    for skill in manifest.get("skills", []):
        if not isinstance(skill, dict):
            continue
        exposures = [
            exposure
            for exposure in skill.get("exposures", [])
            if isinstance(exposure, dict)
            and (platform is None or str(exposure.get("platform")) == platform)
        ]
        if platform is not None and not exposures:
            continue
        source = resolve_workspace_path(root, str(skill.get("source_path", "")))
        projections: list[dict[str, str]] = []
        for exposure in exposures:
            projection = projection_by_id(manifest, str(exposure.get("projection_id", "")))
            if not projection:
                projections.append(
                    {
                        "platform": str(exposure.get("platform", "")),
                        "projection_id": str(exposure.get("projection_id", "")),
                        "state": "MISSING_MANIFEST_ENTRY",
                    }
                )
                continue
            link = Path(os.path.abspath(str(projection.get("link_path", ""))))
            target = resolve_workspace_path(root, str(projection.get("target_path", "")))
            platform_name = str(projection.get("platform", ""))
            state = projection_state(link, target)
            entry_row: dict[str, str] = {
                "platform": platform_name,
                "projection_id": str(projection.get("id", "")),
                "state": state,
            }
            if platform_name == "antigravity":
                if resolved_ag_config is None:
                    resolved_ag_config = default_antigravity_skills_config()
                cfg_state = antigravity_skills_config_state(resolved_ag_config, target)
                entry_row["config_state"] = cfg_state
                if state == "OK" and cfg_state != "OK":
                    entry_row["state"] = (
                        "CONFIG_DRIFT"
                        if cfg_state in {"MISSING_CONFIG_ENTRY", "MISSING_CONFIG_FILE"}
                        else cfg_state
                    )
            projections.append(entry_row)
        rows.append(
            {
                "id": str(skill.get("id", "")),
                "role": str(skill.get("role", "")),
                "source_path": str(skill.get("source_path", "")),
                "source_state": "OK" if source.is_dir() else "MISSING",
                "projections": projections,
            }
        )
    return {"status": "PASS", "skills": rows}


def render_dsh_skill_pointer(row: dict[str, Any], root: Path) -> str:
    """Render a discovery pointer; the original skill remains the authority."""
    skill_id, trigger, source = row.get("id"), row.get("trigger"), row.get("source_path")
    if not isinstance(skill_id, str) or not SKILL_ID_PATTERN.fullmatch(skill_id):
        raise ValueError("invalid skill id")
    if trigger not in {"automatic", "explicit"} or not isinstance(source, str) or not source:
        raise ValueError("skill is not discoverable")
    source_file = resolve_workspace_path(root.resolve(), source) / "SKILL.md"
    description = str(row.get("description") or f"Use the approved {skill_id} workflow.")
    disabled = "true" if trigger == "explicit" else "false"
    adaptation = row.get("adaptation_note")
    if adaptation is not None and (not isinstance(adaptation, str) or not adaptation.strip() or '\n' in adaptation or '\r' in adaptation):
        raise ValueError("invalid DSH adaptation note")
    adaptation_text = f"DSH invocation adaptation: {adaptation}\n\n" if adaptation else ""
    return (f"---\nname: {skill_id}\ndescription: {json.dumps(description, ensure_ascii=False)}\n"
            f"disable-model-invocation: {disabled}\nuser-invocable: true\n---\n\n"
            f"{adaptation_text}"
            f"Read and follow the authoritative instructions at `{source_file.as_posix()}`. "
            "Resolve its relative links from its own directory.\n")


def preview_dsh_skills(manifest: dict[str, Any], catalog_path: Path = DSH_SKILL_CATALOG) -> dict[str, Any]:
    """Preview approved sources; this never modifies discovery or grants authority."""
    try:
        catalog = yaml.safe_load(catalog_path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise ValueError("DSH skill catalog is not configured on this host") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid DSH skill catalog: {exc}") from exc
    if not isinstance(catalog, dict) or catalog.get("schema_version") != 1 or not isinstance(catalog.get("skills"), list):
        raise ValueError("invalid DSH skill catalog")
    root = workspace_root(manifest)
    rows, seen, errors = [], set(), []
    for item in catalog["skills"]:
        if not isinstance(item, dict):
            raise ValueError("invalid DSH skill entry")
        skill_id, trigger = item.get("id"), item.get("trigger")
        if not isinstance(skill_id, str) or not SKILL_ID_PATTERN.fullmatch(skill_id) or skill_id in seen:
            raise ValueError("invalid or duplicate DSH skill id")
        if trigger not in {"automatic", "explicit", "dependency_only"}:
            raise ValueError(f"invalid DSH trigger for {skill_id}")
        seen.add(skill_id)
        registered_id = item.get("registered_skill_id", skill_id)
        if not isinstance(registered_id, str) or not SKILL_ID_PATTERN.fullmatch(registered_id):
            raise ValueError(f"invalid registered skill id for {skill_id}")
        registered = manifest_skill(manifest, registered_id)
        if not registered:
            if registered_id != skill_id:
                raise ValueError(f"registered DSH alias target not found: {registered_id}")
            character_root = "packages/character-system/engineering/generation/character-generator/characters"
            if (item.get("approved_unregistered") is not True or trigger != "explicit" or
                    item.get("source_path") != f"{character_root}/{skill_id}"):
                raise ValueError(f"unregistered DSH skill is not approved: {skill_id}")
        source_value = registered.get("source_path") if registered else item.get("source_path")
        if not source_value:
            raise ValueError(f"unregistered DSH skill lacks a source: {skill_id}")
        source = resolve_workspace_path(root, str(source_value))
        metadata, error = parse_frontmatter(source / "SKILL.md")
        if error:
            errors.append(f"{skill_id}: {error}")
        state = "invalid" if error else ("registration_required" if registered is None else "ready_for_review")
        if metadata and trigger == "automatic" and metadata.get("disable-model-invocation") is True:
            state = "adaptation_required"
        override, adaptation = item.get("description_override"), item.get("adaptation_note")
        if override is not None or adaptation is not None:
            if (not isinstance(override, str) or not override.strip() or '\n' in override or '\r' in override or
                    not isinstance(adaptation, str) or not adaptation.strip() or '\n' in adaptation or '\r' in adaptation):
                raise ValueError(f"invalid DSH adaptation for {skill_id}")
            if state != "adaptation_required":
                raise ValueError(f"unexpected DSH invocation adaptation for {skill_id}")
            state = "adaptation_ready_for_verification"
        rows.append({"id": skill_id, "trigger": trigger, "source_path": str(source_value),
                     "registered": registered is not None, "state": state,
                     "description": override if override is not None else metadata.get("description", "") if metadata else "",
                     "adaptation_note": adaptation,
                     "authority": registered.get("authority", {}) if registered else {},
                     "execution_modes": registered.get("execution_modes", {}) if registered else {}})
    return {"status": "ERROR" if errors else "PASS", "skills": rows, "findings": errors,
            "activation_performed": False, "kind": "dsh_preview"}


def sync_dsh_skills(manifest: dict[str, Any], target: Path, *, catalog_path: Path = DSH_SKILL_CATALOG,
                    apply: bool = False, overwrite: str | None = None, skill_id: str | None = None,
                    authorize: Callable[[Path], None] | None = None) -> dict[str, Any]:
    if apply and not skill_id:
        return {'status': 'BLOCKED', 'kind': 'dsh_sync', 'message': 'apply requires an explicit skill selection'}
    if target.is_symlink() or getattr(target, 'is_junction', lambda: False)():
        return {'status': 'BLOCKED', 'kind': 'dsh_sync', 'message': 'DSH projection root is a link'}
    preview = preview_dsh_skills(manifest, catalog_path)
    if preview['status'] != 'PASS':
        return preview
    root = workspace_root(manifest)
    rows = [row for row in preview['skills'] if row['trigger'] != 'dependency_only' and row['state'] != 'registration_required']
    if skill_id:
        rows = [row for row in rows if row['id'] == skill_id]
        if not rows:
            return {'status': 'BLOCKED', 'kind': 'dsh_sync', 'message': 'selected skill is not a discoverable catalog entry'}
    if any(row['state'] not in {'ready_for_review', 'adaptation_ready_for_verification'} for row in rows):
        return {'status': 'BLOCKED', 'kind': 'dsh_sync', 'message': 'catalog contains unresolved candidates'}
    if overwrite and overwrite not in {row['id'] for row in rows}:
        return {'status': 'BLOCKED', 'kind': 'dsh_sync', 'message': 'overwrite id is not a discoverable catalog entry'}
    changes = []
    for row in rows:
        path = target / row['id'] / 'SKILL.md'
        expected = render_dsh_skill_pointer(row, root)
        if path.is_symlink() or (path.parent.exists() and (path.parent.is_symlink() or getattr(path.parent, 'is_junction', lambda: False)() or not path.parent.is_dir())):
            state = 'blocked'
        elif not path.exists():
            state = 'missing'
        elif not path.is_file():
            state = 'blocked'
        else:
            state = 'current' if path.read_text(encoding='utf-8-sig') == expected else 'drift'
        changes.append({'id': row['id'], 'state': state, 'path': str(path), 'content': expected})
    extras = sorted(p.name for p in target.iterdir() if p.is_dir() and p.name not in {r['id'] for r in preview['skills']}) if target.is_dir() else []
    blocked = [c for c in changes if c['state'] == 'blocked' or (c['state'] == 'drift' and c['id'] != overwrite)]
    if apply and blocked:
        status = 'BLOCKED'
    elif apply:
        writes = [c for c in changes if c['state'] == 'missing' or (c['state'] == 'drift' and c['id'] == overwrite)]
        if authorize is None:
            raise ValueError('write authorization is required')
        for item in writes:
            authorize(Path(item['path']))
        for item in writes:
            path = Path(item['path'])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(item['content'], encoding='utf-8', newline='\n')
        status = 'APPLIED'
    else:
        status = 'PLAN'
    for item in changes:
        del item['content']
    return {'status': status, 'kind': 'dsh_sync', 'changes': changes, 'extra_directories': extras}


def validate_skill(
    manifest: dict[str, Any],
    target: str,
) -> dict[str, Any]:
    root = workspace_root(manifest)
    registered = manifest_skill(manifest, target) or manifest_skill_by_source(
        manifest, target
    )
    source_value = str(registered.get("source_path")) if registered else target
    try:
        source = resolve_workspace_path(root, source_value)
    except ValueError as exc:
        return {"status": "ERROR", "target": target, "findings": [str(exc)]}

    expected_id = str(registered.get("id")) if registered else source.name
    findings: list[str] = []
    warnings: list[str] = []
    if not source.is_dir():
        findings.append(f"missing skill source directory: {source}")
    else:
        skill_md = source / "SKILL.md"
        if not skill_md.is_file():
            findings.append("missing required file: SKILL.md")
        else:
            metadata, error = parse_frontmatter(skill_md)
            if error:
                findings.append(error)
            else:
                name = str(metadata.get("name", "")).strip()
                description = str(metadata.get("description", "")).strip()
                if name != expected_id:
                    findings.append(
                        f"frontmatter name must match skill id '{expected_id}', found '{name}'"
                    )
                if not description:
                    findings.append("frontmatter description must be non-empty")
                if source_path_requires_contract(source_value) and "metadata" not in metadata:
                    findings.append("standalone skill requires frontmatter metadata")
                allow_owned_reports = bool(registered and source_value.replace("\\", "/").startswith("packages/") and "reports" in registered.get("optional_files", []))
                allow_generated_characters = bool(registered and source_value.replace("\\", "/").startswith("packages/") and "characters" in registered.get("optional_files", []))
                findings.extend(enhanced_contract_findings(source, metadata, allow_owned_reports=allow_owned_reports, allow_generated_characters=allow_generated_characters, approved_generated_characters=registered.get("approved_generated_characters", ()) if registered else (), require_contract=source_path_requires_contract(source_value)))
        if registered:
            for relative in registered.get("required_files", []):
                if not (source / Path(str(relative))).exists():
                    findings.append(f"missing manifest-required file: {relative}")
        else:
            readme = source / "README.md"
            if not readme.is_file():
                warnings.append(
                    "README.md is absent; standalone SKILL.md packages may omit it"
                )
            warnings.append(
                "skill is not registered in workspace_manifest.yaml; validation covered only the source package"
            )

    return {
        "status": "ERROR" if findings else ("WARN" if warnings else "PASS"),
        "target": target,
        "skill_id": expected_id,
        "source_path": str(source),
        "registered": registered is not None,
        "findings": findings,
        "warnings": warnings,
    }


def init_skill(
    manifest: dict[str, Any],
    skill_id: str,
    source_path: str,
    description: str,
) -> dict[str, Any]:
    if not SKILL_ID_PATTERN.fullmatch(skill_id):
        return {
            "status": "ERROR",
            "message": "skill id must use lowercase letters, numbers, and hyphens",
        }
    if manifest_skill(manifest, skill_id):
        return {"status": "BLOCKED", "message": f"skill is already registered: {skill_id}"}
    root = workspace_root(manifest)
    try:
        source = resolve_workspace_path(root, source_path)
    except ValueError as exc:
        return {"status": "BLOCKED", "message": str(exc)}
    if source.exists():
        return {"status": "BLOCKED", "message": f"source path already exists: {source}"}

    files = {
        "SKILL.md": (
            "---\n"
            f"name: {skill_id}\n"
            f"description: {json.dumps(description, ensure_ascii=False)}\n"
            "---\n\n"
            f"# {skill_id}\n\n"
            "## Use When\n\n"
            "- Define the tasks that should trigger this skill.\n\n"
            "## Workflow\n\n"
            "1. Read only the references required for the current task.\n"
            "2. Perform the bounded skill workflow.\n"
            "3. Validate the result before returning it.\n\n"
            "## Boundaries\n\n"
            "- Do not expand authority beyond this skill's declared task contract.\n"
        ),
        "README.md": (
            f"# {skill_id}\n\n"
            f"{description}\n\n"
            "This package is source code. Register it in `workspace_manifest.yaml` "
            "before platform exposure.\n"
        ),
        "references/README.md": "# References\n\nAdd knowledge that should be loaded only when needed.\n",
        "scripts/README.md": "# Scripts\n\nAdd deterministic helpers here when the workflow needs them.\n",
        "tests/README.md": "# Tests\n\nAdd focused structure and behavior tests here.\n",
        "assets/README.md": "# Assets\n\nAdd reusable templates or static assets here.\n",
    }
    for relative, content in files.items():
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return {
        "status": "CREATED",
        "skill_id": skill_id,
        "source_path": str(source),
        "created_files": sorted(files),
        "next": [
            "Review and replace the scaffold placeholders.",
            "Register the skill and its projections in workspace_manifest.yaml.",
            f"Run workspace skill validate {skill_id} after registration.",
            f"Run workspace skill expose {skill_id} --platform <platform> before adding --apply.",
        ],
    }


def create_projection(link_path: Path, target_path: Path) -> None:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link_path), str(target_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise OSError(result.stderr.strip() or result.stdout.strip())
        return
    os.symlink(target_path, link_path, target_is_directory=True)


def expose_skill(
    manifest: dict[str, Any],
    skill_id: str,
    platform: str | None,
    *,
    apply: bool = False,
    creator: Callable[[Path, Path], None] = create_projection,
    antigravity_config: Path | None = None,
) -> dict[str, Any]:
    skill = manifest_skill(manifest, skill_id)
    if not skill:
        return {"status": "ERROR", "message": f"skill is not registered: {skill_id}"}
    exposures = [
        exposure
        for exposure in skill.get("exposures", [])
        if isinstance(exposure, dict)
        and (platform is None or str(exposure.get("platform")) == platform)
    ]
    if not exposures:
        return {
            "status": "ERROR",
            "message": f"no manifest exposure for skill '{skill_id}'"
            + (f" on platform '{platform}'" if platform else ""),
        }
    if platform is None and len(exposures) > 1:
        choices = sorted(str(item.get("platform", "")) for item in exposures)
        return {
            "status": "BLOCKED",
            "message": "multiple platforms are registered; pass --platform",
            "platforms": choices,
        }

    exposure = exposures[0]
    projection_id = str(exposure.get("projection_id", ""))
    projection = projection_by_id(manifest, projection_id)
    if not projection:
        return {
            "status": "ERROR",
            "message": f"missing manifest projection: {projection_id}",
        }
    root = workspace_root(manifest)
    source = resolve_workspace_path(root, str(projection.get("target_path", "")))
    link = Path(os.path.abspath(str(projection.get("link_path", ""))))
    platform_name = str(projection.get("platform", ""))
    state = projection_state(link, source)
    payload: dict[str, Any] = {
        "status": state,
        "skill_id": skill_id,
        "platform": platform_name,
        "projection_id": projection_id,
        "source_path": str(source),
        "link_path": str(link),
        "apply": apply,
    }
    if state == "MISSING_TARGET":
        payload["status"] = "BLOCKED"
        payload["message"] = "manifest-selected source directory is missing"
        return payload
    if state == "BLOCKED_EXISTING_ITEM":
        payload["status"] = "BLOCKED"
        payload["message"] = "existing file, directory, or incorrect link was preserved"
        return payload

    if platform_name == "antigravity":
        cfg_path = (
            antigravity_config if antigravity_config is not None else default_antigravity_skills_config()
        )
        cfg_state = antigravity_skills_config_state(cfg_path, source)
        payload["config_path"] = str(cfg_path)
        payload["config_state"] = cfg_state
        if cfg_state == "BLOCKED_CONFIG_LINK":
            payload["status"] = "BLOCKED"
            payload["message"] = "Antigravity skills config path is a symlink or reparse point"
            return payload
        if cfg_state == "INVALID_CONFIG":
            payload["status"] = "ERROR"
            payload["message"] = "Antigravity skills config is invalid JSON or has an unexpected schema"
            return payload
        if state == "OK" and cfg_state == "OK":
            payload["status"] = "OK"
            payload["message"] = "projection and Antigravity skills.json entry are already in sync"
            return payload
        if not apply:
            payload["status"] = "PLAN"
            if state == "MISSING" and cfg_state != "OK":
                payload["message"] = (
                    "projection and Antigravity skills.json entry are missing; "
                    "rerun with --apply to create and sync both"
                )
            elif state == "MISSING":
                payload["message"] = (
                    "projection is missing (Antigravity skills.json entry already exists); "
                    "rerun with --apply to create it"
                )
            else:
                payload["message"] = (
                    "projection exists, but Antigravity skills.json entry is missing; "
                    "rerun with --apply to sync it"
                )
            return payload
        created_link = False
        if state == "MISSING":
            try:
                creator(link, source)
            except OSError as exc:
                payload["status"] = "ERROR"
                payload["message"] = f"failed to create projection: {exc}"
                return payload
            created_link = True
        if cfg_state != "OK":
            try:
                sync_antigravity_skills_config(cfg_path, source)
            except (OSError, ValueError) as exc:
                payload["status"] = "ERROR"
                prefix = "projection created, but " if created_link else ""
                payload["message"] = f"{prefix}failed to sync Antigravity skills.json: {exc}"
                return payload
            payload["config_state"] = "OK"
        if created_link and cfg_state != "OK":
            payload["status"] = "CREATED"
            payload["message"] = "projection created from manifest and synced to Antigravity skills.json"
        elif created_link:
            payload["status"] = "CREATED"
            payload["message"] = "projection created from manifest (Antigravity skills.json already in sync)"
        else:
            payload["status"] = "UPDATED"
            payload["message"] = "synced skill entry to Antigravity skills.json"
        return payload

    if state == "OK":
        payload["message"] = "projection already points to the manifest-selected source"
        return payload
    if not apply:
        payload["status"] = "PLAN"
        payload["message"] = "projection is missing; rerun with --apply to create it"
        return payload
    try:
        creator(link, source)
    except OSError as exc:
        payload["status"] = "ERROR"
        payload["message"] = f"failed to create projection: {exc}"
        return payload
    payload["status"] = "CREATED"
    payload["message"] = "projection created from manifest"
    return payload


def render(payload: dict[str, Any], output_format: str) -> None:
    if output_format == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    if payload.get("kind") == "dsh_sync":
        print(f"DSH sync: {payload['status']}")
        for item in payload.get('changes', []):
            if item['state'] != 'current':
                print(f"- {item['id']}: {item['state']}")
        for item in payload.get('extra_directories', []):
            print(f"- {item}: unregistered (preserved)")
        if payload.get('message'):
            print(payload['message'])
        return
    if payload.get("kind") == "dsh_preview":
        print("DSH skill candidates (preview only)")
        for skill in payload["skills"]:
            print(f"- {skill['id']}: trigger={skill['trigger']} state={skill['state']}")
        return
    if "skills" in payload:
        print("Skill Registry")
        for skill in payload["skills"]:
            projection_text = ", ".join(
                f"{item['platform']}={item['state']}" for item in skill["projections"]
            ) or "(none)"
            print(
                f"- {skill['id']}: source={skill['source_state']} "
                f"role={skill['role']} projections={projection_text}"
            )
        return
    print(f"Status: {payload['status']}")
    for key in (
        "skill_id",
        "source_path",
        "platform",
        "link_path",
        "config_path",
        "config_state",
        "message",
    ):
        if payload.get(key):
            print(f"{key.replace('_', ' ').title()}: {payload[key]}")
    for finding in payload.get("findings", []):
        print(f"ERROR: {finding}")
    for warning in payload.get("warnings", []):
        print(f"WARNING: {warning}")
    for item in payload.get("next", []):
        print(f"NEXT: {item}")


def exit_code(payload: dict[str, Any]) -> int:
    if payload.get("status") in {"ERROR", "BLOCKED"}:
        return 1
    if payload.get("status") == "WARN":
        return 2
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage workspace skill source packages.")
    commands = parser.add_subparsers(dest="action", required=True)

    init = commands.add_parser("init")
    init.add_argument("skill_id")
    init.add_argument("--source-path", required=True)
    init.add_argument("--description", required=True)
    init.add_argument("--format", choices=("text", "json"), default="text")

    validate = commands.add_parser("validate")
    validate.add_argument("target")
    validate.add_argument("--format", choices=("text", "json"), default="text")

    list_parser = commands.add_parser("list")
    list_parser.add_argument("--platform")
    list_parser.add_argument("--format", choices=("text", "json"), default="text")

    dsh_preview = commands.add_parser("dsh-preview")
    dsh_preview.add_argument("--format", choices=("text", "json"), default="text")

    dsh_sync = commands.add_parser("dsh-sync")
    dsh_sync.add_argument("--apply", action="store_true")
    dsh_sync.add_argument("--overwrite")
    dsh_sync.add_argument("--skill")
    dsh_sync.add_argument("--record-id")
    dsh_sync.add_argument("--agent", default="codex")
    dsh_sync.add_argument("--lease")
    dsh_sync.add_argument("--format", choices=("text", "json"), default="text")

    expose = commands.add_parser("expose")
    expose.add_argument("skill_id")
    expose.add_argument("--platform")
    expose.add_argument("--apply", action="store_true")
    expose.add_argument("--format", choices=("text", "json"), default="text")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        manifest = load_manifest()
        if args.action == "init":
            payload = init_skill(
                manifest,
                args.skill_id,
                args.source_path,
                args.description,
            )
        elif args.action == "validate":
            payload = validate_skill(manifest, args.target)
        elif args.action == "list":
            payload = list_skills(manifest, platform=args.platform)
        elif args.action == "dsh-preview":
            payload = preview_dsh_skills(manifest)
        elif args.action == "dsh-sync":
            if args.apply and (not args.record_id or not args.skill):
                raise ValueError('--apply requires --record-id and --skill')
            def authorize(path: Path) -> None:
                command = [sys.executable, '-m', 'scripts.workspace.workspace_cli', 'agent', 'check',
                           '--agent', args.agent, '--operation', 'write', '--path', str(path), '--record-id', args.record_id]
                if args.lease:
                    command += ['--lease', args.lease]
                result = subprocess.run(command, capture_output=True, text=True)
                if result.returncode:
                    raise ValueError(result.stdout.strip() or result.stderr.strip() or 'authorization denied')
            payload = sync_dsh_skills(manifest, dsh_skill_root(manifest), apply=args.apply,
                                      overwrite=args.overwrite, skill_id=args.skill, authorize=authorize if args.apply else None)
        else:
            payload = expose_skill(
                manifest,
                args.skill_id,
                args.platform,
                apply=args.apply,
            )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        payload = {"status": "ERROR", "message": str(exc)}
    render(payload, args.format)
    return exit_code(payload)


if __name__ == "__main__":
    raise SystemExit(main())

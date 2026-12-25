"""Inspect local skill portability and distribution contracts."""
from __future__ import annotations

import ast
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

import yaml

RUNTIME_SCAN_DIRECTORIES = ("scripts", "config", "agents")


RUNTIME_SCAN_SUFFIXES = {".py", ".ps1", ".sh", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg"}


HOST_REQUIREMENTS = {"windows", "windows-powershell", "workspace-cli", "optional-workspace-manifest"}


HOST_REQUIREMENT_PREFIXES = ("host-",)


DISTRIBUTION_VALUES = {"internal-only", "review-required", "redistributable"}


MARKDOWN_LINK_PATTERN = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


PORTABILITY_VALUES = {"portable", "host-adapted", "workspace-bound"}


def runtime_contract_files(source: Path) -> list[Path]:
    """Return executable/configuration surfaces, excluding documentation examples."""
    files = [source / "SKILL.md"]
    for directory_name in RUNTIME_SCAN_DIRECTORIES:
        directory = source / directory_name
        if not directory.is_dir():
            continue
        for path in directory.rglob("*"):
            relative = path.relative_to(source)
            if not path.is_file() or "__pycache__" in relative.parts:
                continue
            if path.suffix.lower() in RUNTIME_SCAN_SUFFIXES:
                files.append(path)
    return files


def assignment_strings(path: Path) -> list[str]:
    """Extract literal Python assignment values, not detector expressions or prose."""
    if path.suffix.lower() != ".py":
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, SyntaxError):
        return []
    values: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        names = [target.id.lower() for target in targets if isinstance(target, ast.Name)]
        if any(name.endswith(("_markers", "_patterns")) for name in names):
            continue
        if node.value is None:
            continue
        if any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Attribute)
            and isinstance(child.func.value, ast.Name)
            and child.func.value.id == "re"
            and child.func.attr == "compile"
            for child in ast.walk(node.value)
        ):
            continue
        for child in ast.walk(node.value):
            if isinstance(child, ast.Constant) and isinstance(child.value, str):
                values.append(child.value)
    return values


def normalized_host_couplings(source: Path) -> set[str]:
    """Find host-bound runtime references without treating reference material as code."""
    couplings: set[str] = set()
    for path in runtime_contract_files(source):
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        values = assignment_strings(path) if path.suffix.lower() == ".py" else [text]
        normalized_values = [
            re.sub(r"/+", "/", value.replace("\\", "/").lower()) for value in values
        ]
        if any(re.search(r"\b[a-z]:/", value) for value in normalized_values):
            couplings.add("windows-path")
        if any("workspace_manifest.yaml" in value for value in normalized_values):
            couplings.add("workspace-manifest")
        if any(
            re.search(r"(?:^|[^a-z0-9_-])workspace(?:\.cmd)?\s+(?:records|task|agent|skill)\b", value)
            for value in normalized_values
        ):
            couplings.add("workspace-cli")
    return couplings


def has_host_requirement(requires: list[str]) -> bool:
    return any(
        requirement in HOST_REQUIREMENTS
        or requirement.startswith(HOST_REQUIREMENT_PREFIXES)
        for requirement in requires
    )


def ignored_python_caches(source: Path, candidates: list[str]) -> set[str]:
    """Ignore local bytecode only when Git excludes it from source delivery.

    check-ignore consults the index, so force-added bytecode still fails validation.
    Standalone packages and failed Git checks retain the strict artifact check.
    """
    if not candidates:
        return set()
    try:
        result = subprocess.run(
            ["git", "check-ignore", "--stdin", "-z"],
            cwd=source,
            input="\0".join(candidates) + "\0",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if result.returncode not in (0, 1):
        return set()
    return set(result.stdout.rstrip("\0").split("\0"))


def generated_character_exclusions(source: Path, enabled: bool, approved: object = ()) -> tuple[set[str], str | None]:
    """Prune ignored generated characters without traversing their private contents."""
    root = source / "characters"
    if not enabled:
        return set(), None
    if not isinstance(approved, (list, tuple)) or any(
        not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name)
        for name in approved
    ):
        return {"characters"}, "invalid approved generated character names"
    approved_names = {name.casefold() for name in approved}
    try:
        try:
            info = root.lstat()
        except FileNotFoundError:
            return set(), None
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            return {"characters"}, "generated character directory is a reparse point or symbolic link"
        if not stat.S_ISDIR(info.st_mode):
            return {"characters"}, "generated character path is not a directory"
        candidates = [f"characters/{entry.name}" for entry in root.iterdir()]
        for entry in root.iterdir():
            if entry.name.casefold() in approved_names:
                entry_info = entry.lstat()
                if stat.S_ISLNK(entry_info.st_mode) or getattr(entry_info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400) or not stat.S_ISDIR(entry_info.st_mode):
                    return set(candidates), "approved generated character must be a real directory"
        tracked = subprocess.run(
            ["git", "ls-files", "-z", "--", "characters"], cwd=source,
            capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
        )
        staged = subprocess.run(
            ["git", "ls-files", "--stage", "-z", "--", "characters"], cwd=source,
            capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
        )
        ignored = subprocess.run(
            ["git", "check-ignore", "--stdin", "-z"], cwd=source,
            input="\0".join(candidates) + ("\0" if candidates else ""),
            capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
        )
        if tracked.returncode != 0 or staged.returncode != 0 or ignored.returncode not in (0, 1):
            raise ValueError("Git could not verify generated character exclusions")
        tracked_paths = [path.replace("\\", "/").casefold() for path in tracked.stdout.split("\0") if path]
        for item in staged.stdout.split("\0"):
            if not item:
                continue
            details, path = item.split("\t", 1)
            parts = path.replace("\\", "/").casefold().split("/")
            if len(parts) < 3 or parts[1] not in approved_names:
                continue
            if (details.split()[0] == "120000" or
                    any(part in {"corpus", "raw_material", "archives", "backups", "__pycache__"} for part in parts[2:]) or
                    Path(parts[-1]).suffix in {".pyc", ".db", ".sqlite", ".log"}):
                return set(candidates), "approved generated character contains prohibited tracked material or links"
        ignored_paths = {path.casefold() for path in ignored.stdout.split("\0") if path}
        placeholder = "characters/.gitkeep"
        unexpected_tracked = [path for path in tracked_paths if path != placeholder
                              and not any(path.startswith(f"characters/{name}/") for name in approved_names)]
        unexpected_unignored = [path for path in candidates if path.casefold() not in ignored_paths
                                and path.split("/", 1)[1].casefold() not in approved_names
                                and not (path.casefold() == placeholder and placeholder in tracked_paths)]
        if unexpected_tracked or unexpected_unignored:
            return set(candidates), "runtime artifacts or unignored entries in generated character directory"
        return set(candidates), None
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return {"characters"}, f"cannot verify generated character exclusions: {error}"


def skill_source_paths(source: Path, exclusions: set[str]) -> list[Path]:
    """Enumerate owned source without descending into excluded generated trees."""
    paths: list[Path] = []
    for root, dirs, files in os.walk(source, followlinks=False):
        base = Path(root)
        dirs[:] = [name for name in dirs if (base / name).relative_to(source).as_posix() not in exclusions]
        paths.extend(base / name for name in dirs)
        paths.extend(base / name for name in files if (base / name).relative_to(source).as_posix() not in exclusions)
    return paths


def enhanced_contract_findings(source: Path, metadata: dict[str, Any], *, allow_owned_reports: bool = False, allow_generated_characters: bool = False, approved_generated_characters: object = (), require_contract: bool = False) -> list[str]:
    findings: list[str] = []
    exclusions, exclusion_error = generated_character_exclusions(source, allow_generated_characters, approved_generated_characters)
    if exclusion_error:
        findings.append(exclusion_error)
    source_paths = skill_source_paths(source, exclusions)
    if "disable-model-invocation" in metadata and not isinstance(metadata["disable-model-invocation"], bool):
        findings.append("disable-model-invocation must be a boolean")
    contract = metadata.get("metadata")
    has_contract = isinstance(contract, dict) and (require_contract or bool({"portability", "distribution", "requires"} & contract.keys()))
    if contract is not None and not isinstance(contract, dict):
        findings.append("frontmatter metadata must be a mapping")

    portability: str | None = None
    requires: list[str] | None = None
    if has_contract:
        portability = contract.get("portability")
        distribution = contract.get("distribution")
        raw_requires = contract.get("requires")
        if portability not in PORTABILITY_VALUES:
            findings.append(
                "metadata.portability must be one of: " + ", ".join(sorted(PORTABILITY_VALUES))
            )
        if distribution not in DISTRIBUTION_VALUES:
            findings.append(
                "metadata.distribution must be one of: " + ", ".join(sorted(DISTRIBUTION_VALUES))
            )
        if not isinstance(raw_requires, list) or any(
            not isinstance(item, str) or not item.strip() for item in raw_requires
        ):
            findings.append("metadata.requires must be a list of non-empty strings")
        elif len(raw_requires) != len(set(raw_requires)):
            findings.append("metadata.requires must not contain duplicates")
        else:
            requires = raw_requires

    openai_path = source / "agents" / "openai.yaml"
    if not openai_path.is_file():
        if has_contract:
            findings.append("missing required file: agents/openai.yaml")
    else:
        try:
            openai = yaml.safe_load(openai_path.read_text(encoding="utf-8-sig"))
        except (OSError, yaml.YAMLError) as exc:
            findings.append(f"invalid agents/openai.yaml: {exc}")
        else:
            policy = openai.get("policy") if isinstance(openai, dict) else None
            actual = policy.get("allow_implicit_invocation") if isinstance(policy, dict) else None
            expected = metadata.get("disable-model-invocation") is not True
            if actual is not expected:
                findings.append(
                    "agents/openai.yaml policy.allow_implicit_invocation must mirror "
                    f"SKILL.md invocation policy ({str(expected).lower()})"
                )

    for markdown in (path for path in source_paths if path.suffix.lower() == ".md" and path.is_file()):
        if "reports" in markdown.relative_to(source).parts:
            continue
        try:
            content = markdown.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        for match in MARKDOWN_LINK_PATTERN.finditer(content):
            target = match.group(1).split("#", 1)[0].strip()
            if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            if not (markdown.parent / target).exists():
                relative = markdown.relative_to(source).as_posix()
                findings.append(f"broken local Markdown link: {relative} -> {target}")

    pollution = []
    caches = []
    for path in source_paths:
        relative = path.relative_to(source)
        if "__pycache__" in relative.parts or path.suffix == ".pyc":
            caches.append(relative.as_posix())
        elif ("reports" in relative.parts and not (allow_owned_reports and relative.parts[0] == "reports")
              and path.is_file() and path.name != ".gitkeep"):
            pollution.append(relative.as_posix())
    pollution.extend(sorted(set(caches) - ignored_python_caches(source, caches)))
    if pollution:
        findings.append("runtime artifacts must stay outside the skill source: " + ", ".join(sorted(pollution)[:10]))

    if portability in PORTABILITY_VALUES and requires is not None:
        couplings = normalized_host_couplings(source)
        if portability == "portable":
            host_requirements = [
                requirement
                for requirement in requires
                if requirement in HOST_REQUIREMENTS
                or requirement.startswith(HOST_REQUIREMENT_PREFIXES)
            ]
            if host_requirements:
                findings.append(
                    "portable skill cannot require host capabilities: "
                    + ", ".join(sorted(host_requirements))
                )
            if couplings:
                findings.append(
                    "portable skill contains host coupling in runtime surfaces: "
                    + ", ".join(sorted(couplings))
                )
        elif couplings and not has_host_requirement(requires):
            findings.append(
                "host-coupled skill metadata.requires must declare a host capability: "
                + ", ".join(sorted(couplings))
            )
        if "workspace-cli" in couplings and "workspace-cli" not in requires:
            findings.append("Workspace CLI coupling requires metadata.requires to include workspace-cli")
        if "workspace-manifest" in couplings and not {"workspace-cli", "workspace-manifest", "optional-workspace-manifest"}.intersection(requires):
            findings.append(
                "Workspace manifest coupling requires metadata.requires to include optional-workspace-manifest"
            )
        if "windows-path" in couplings and not {"windows", "windows-powershell"}.intersection(requires):
            findings.append(
                "Windows path coupling requires metadata.requires to include windows or windows-powershell"
            )
    return findings

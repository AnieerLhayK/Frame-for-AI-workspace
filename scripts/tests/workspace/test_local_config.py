from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from scripts.workspace.local_config import (
    ALLOWED_LOCAL_TOP_KEYS,
    LOCAL_CONFIG_FILENAME,
    LOCAL_CONFIG_TEMPLATE_FILENAME,
    LocalConfigError,
    apply_local_config,
    load_local_config,
    resolve_machine_manifest,
    validate_local_config,
    validate_resolved_machine_paths,
)
from scripts.workspace.manifest_loader import load_manifest
from scripts.workspace.projection_compiler import compile_from_workspace

WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


def _template_manifest_payload() -> dict:
    return {
        "workspace": {
            "workspace_name": "fixture-workspace",
            "workspace_version": "1.3.0",
            "source_of_truth": "${WORKSPACE_ROOT}",
            "manifest_path": "workspace_manifest.yaml",
        },
        "platform_roots": {
            "codex": "${DATA_ROOT}/codex/skills",
            "claude": "${USER_HOME}/.claude/skills",
            "antigravity": "${DATA_ROOT}/antigravity/skills",
        },
        "session_stores": {
            "claude": {
                "data_root": "${DATA_ROOT}/claude",
                "projects_path": "projects",
                "project_identity": "workspace-root",
            }
        },
        "output_roots": {
            "workspace": "${DATA_ROOT}/out/workspace",
        },
        "runtime_roots": {
            "staging": "${DATA_ROOT}/codex/cache/staging",
        },
        "external_roots": {
            "research": "${DATA_ROOT}/research",
        },
        "protocols": [
            {"id": "workspace_policy", "path": "shared/workspace/workspace_policy.md", "required": True}
        ],
        "failure_policy": {
            "required_missing": "error_stop",
            "optional_missing": "warning_degraded_mode",
        },
        "skills": [
            {"id": "demo-skill", "source_path": "skills/internal/engineering/demo-skill"},
        ],
    }


def _fixture_projection_catalog() -> dict:
    return {
        "schema_version": "1.0.0",
        "default_policy": "deny",
        "platform_adapters": {
            "codex": {
                "root_key": "codex",
                "id_template": "codex.{skill_id}",
                "name_template": "codex {skill_id}",
                "link_template": "{platform_root}/{skill_id}",
                "default_required": True,
            },
            "claude": {
                "root_key": "claude",
                "id_template": "claude.{skill_id}",
                "name_template": "claude {skill_id}",
                "link_template": "{platform_root}/{skill_id}",
                "default_required": True,
            },
            "antigravity": {
                "root_key": "antigravity",
                "id_template": "antigravity.{skill_id}",
                "name_template": "antigravity {skill_id}",
                "link_template": "{platform_root}/{skill_id}",
                "default_required": True,
            },
        },
        "profiles": {
            "core-dev": {"platforms": ["codex", "claude", "antigravity"]},
        },
        "excluded_skills": {},
        "skills": {
            "demo-skill": {"profile": "core-dev"},
        },
        "agents": [],
    }


class TrackedTemplateHygieneTests(unittest.TestCase):
    def test_template_exists_has_only_allowed_keys_and_no_machine_paths(self) -> None:
        template_path = WORKSPACE_ROOT / LOCAL_CONFIG_TEMPLATE_FILENAME
        self.assertTrue(template_path.is_file(), f"Missing {LOCAL_CONFIG_TEMPLATE_FILENAME}")
        parsed = load_local_config(template_path, allow_placeholders=True)
        self.assertTrue(set(parsed).issubset(ALLOWED_LOCAL_TOP_KEYS))

        raw_text = template_path.read_text(encoding="utf-8-sig")
        self.assertNotRegex(raw_text, re.compile(r"[A-Za-z]:[\\/]"))
        self.assertNotRegex(raw_text, re.compile(r"(?i)/users/|/home/"))

    def test_local_override_is_gitignored(self) -> None:
        gitignore_path = WORKSPACE_ROOT / ".gitignore"
        lines = [line.strip() for line in gitignore_path.read_text(encoding="utf-8").splitlines()]
        self.assertIn(LOCAL_CONFIG_FILENAME, lines)


class LocalConfigSeparationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _write_json(self, relative: str, payload: dict) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path

    def test_clean_checkout_without_local_config_rejects_unresolved_required_paths(self) -> None:
        manifest_path = self._write_json("workspace_manifest.yaml", _template_manifest_payload())
        # Non-strict load still works for inspection/template tooling.
        loaded = load_manifest(manifest_path, require_resolved_paths=False)
        self.assertEqual(loaded["workspace"]["source_of_truth"], "${WORKSPACE_ROOT}")

        # Strict resolution fails cleanly when workspace.local.yaml is absent.
        with self.assertRaisesRegex(LocalConfigError, "Unresolved or missing required machine paths"):
            load_manifest(manifest_path, require_resolved_paths=True)

        with self.assertRaisesRegex(LocalConfigError, "workspace.source_of_truth"):
            resolve_machine_manifest(loaded, workspace_root=self.root, require_resolved=True)

    def test_missing_required_paths_are_rejected(self) -> None:
        minimal = {
            "workspace": {"source_of_truth": r"X:\work"},
            "platform_roots": {},
            "output_roots": {},
        }
        with self.assertRaisesRegex(LocalConfigError, "platform_roots"):
            validate_resolved_machine_paths(minimal)

        missing_output = {
            "workspace": {"source_of_truth": r"X:\work"},
            "platform_roots": {"codex": r"X:\data\codex\skills"},
            "output_roots": {},
        }
        with self.assertRaisesRegex(LocalConfigError, "output_roots.workspace"):
            validate_resolved_machine_paths(missing_output)

    def test_rejects_unknown_keys_policy_overrides_and_placeholders(self) -> None:
        for disallowed_key in (
            "unknown_key",
            "protocols",
            "failure_policy",
            "discovery",
            "packages",
            "skills",
            "projections",
            "private_storage",
            "workspace",
        ):
            with self.subTest(disallowed_key=disallowed_key):
                with self.assertRaisesRegex(LocalConfigError, "disallowed or unknown keys"):
                    validate_local_config({disallowed_key: {}}, allow_placeholders=False)

        with self.assertRaisesRegex(LocalConfigError, "disallowed keys"):
            validate_local_config(
                {"session_stores": {"claude": {"data_root": r"X:\claude", "project_identity": "hijack"}}},
                allow_placeholders=False,
            )

        with self.assertRaisesRegex(LocalConfigError, "unresolved placeholder"):
            validate_local_config({"source_of_truth": "${WORKSPACE_ROOT}"}, allow_placeholders=False)

    def test_two_different_machine_root_configs_override_and_compile_cleanly(self) -> None:
        manifest_path = self._write_json("workspace_manifest.yaml", _template_manifest_payload())
        catalog_path = self._write_json("workspace_projections.yaml", _fixture_projection_catalog())

        machine_a_local = self._write_json(
            "machine_a.local.yaml",
            {
                "source_of_truth": r"X:\dev-a\workspace",
                "platform_roots": {
                    "codex": r"X:\dev-a\data\codex\skills",
                    "claude": r"X:\dev-a\profile\.claude\skills",
                    "antigravity": r"X:\dev-a\data\antigravity\skills",
                },
                "session_stores": {
                    "claude": {"data_root": r"X:\dev-a\data\claude", "projects_path": "projects"},
                },
                "output_roots": {"workspace": r"X:\dev-a\out\workspace"},
                "runtime_roots": {"staging": r"X:\dev-a\data\staging"},
                "external_roots": {"research": r"X:\dev-a\research"},
            },
        )
        machine_b_local = self._write_json(
            "machine_b.local.yaml",
            {
                "source_of_truth": "/opt/dev-b/workspace",
                "platform_roots": {
                    "codex": "/opt/dev-b/data/codex/skills",
                    "claude": "/home/devb/.claude/skills",
                    "antigravity": "/opt/dev-b/data/antigravity/skills",
                },
                "session_stores": {
                    "claude": {"data_root": "/opt/dev-b/data/claude"},
                },
                "output_roots": {"workspace": "/opt/dev-b/out/workspace"},
                "runtime_roots": {"staging": "/opt/dev-b/data/staging"},
                "external_roots": {"research": "/opt/dev-b/research"},
            },
        )

        manifest_a = load_manifest(manifest_path, local_config_path=machine_a_local, require_resolved_paths=True)
        manifest_b = load_manifest(manifest_path, local_config_path=machine_b_local, require_resolved_paths=True)

        # Policy & non-path metadata remain identical and untouched.
        self.assertEqual(manifest_a["protocols"], manifest_b["protocols"])
        self.assertEqual(manifest_a["failure_policy"], manifest_b["failure_policy"])
        self.assertEqual(manifest_a["session_stores"]["claude"]["project_identity"], "workspace-root")
        self.assertEqual(manifest_b["session_stores"]["claude"]["project_identity"], "workspace-root")

        plan_a = compile_from_workspace(
            self.root,
            manifest_path=manifest_path,
            catalog_path=catalog_path,
            local_config_path=machine_a_local,
            strict_skill_coverage=True,
        )
        plan_b = compile_from_workspace(
            self.root,
            manifest_path=manifest_path,
            catalog_path=catalog_path,
            local_config_path=machine_b_local,
            strict_skill_coverage=True,
        )
        links_a = {e.id: e.link_path for e in plan_a.entries}
        links_b = {e.id: e.link_path for e in plan_b.entries}
        self.assertEqual(links_a["codex.demo-skill"], r"X:\dev-a\data\codex\skills\demo-skill")
        self.assertEqual(links_a["claude.demo-skill"], r"X:\dev-a\profile\.claude\skills\demo-skill")
        self.assertEqual(links_b["codex.demo-skill"], "/opt/dev-b/data/codex/skills/demo-skill")
        self.assertEqual(links_b["claude.demo-skill"], "/home/devb/.claude/skills/demo-skill")

    def test_auto_discovers_workspace_local_yaml_when_present(self) -> None:
        manifest_path = self._write_json("workspace_manifest.yaml", _template_manifest_payload())
        self._write_json(
            LOCAL_CONFIG_FILENAME,
            {
                "source_of_truth": r"Y:\auto\workspace",
                "platform_roots": {
                    "codex": r"Y:\auto\codex\skills",
                    "claude": r"Y:\auto\claude\skills",
                    "antigravity": r"Y:\auto\agy\skills",
                },
                "session_stores": {"claude": {"data_root": r"Y:\auto\claude-data"}},
                "output_roots": {"workspace": r"Y:\auto\out"},
                "runtime_roots": {"staging": r"Y:\auto\staging"},
                "external_roots": {"research": r"Y:\auto\research"},
            },
        )
        loaded = load_manifest(manifest_path, require_resolved_paths=True)
        self.assertEqual(loaded["workspace"]["source_of_truth"], r"Y:\auto\workspace")
        self.assertEqual(loaded["platform_roots"]["codex"], r"Y:\auto\codex\skills")

    def test_apply_local_config_does_not_mutate_input_manifest(self) -> None:
        base = _template_manifest_payload()
        updated = apply_local_config(base, {"source_of_truth": r"Z:\clean"})
        self.assertEqual(base["workspace"]["source_of_truth"], "${WORKSPACE_ROOT}")
        self.assertEqual(updated["workspace"]["source_of_truth"], r"Z:\clean")


if __name__ == "__main__":
    unittest.main()

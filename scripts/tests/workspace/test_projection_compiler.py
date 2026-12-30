from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from scripts.workspace.manifest_loader import load_manifest
from scripts.workspace.projection_compiler import (
    DEFAULT_PROJECTION_CATALOG_FILENAME,
    ProjectionCollisionError,
    ProjectionCompileError,
    compare_projection_sets,
    compile_from_workspace,
    compile_projections,
    normalize_link_path,
    sync_manifest_projections,
)

WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


def _base_catalog() -> dict:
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
            "guarded-none": {"platforms": []},
            "codex-only": {"platforms": ["codex"]},
            "dual-codex-agy": {"platforms": ["codex", "antigravity"]},
            "core-dev": {"platforms": ["codex", "claude", "antigravity"]},
        },
        "excluded_skills": {},
        "skills": {},
        "agents": [],
    }


def _machine_a_roots() -> tuple[str, dict[str, str]]:
    return (
        r"X:\machine-a\workspace",
        {
            "codex": r"X:\machine-a\data\codex\skills",
            "claude": r"X:\machine-a\home\.claude\skills",
            "antigravity": r"X:\machine-a\data\antigravity\skills",
        },
    )


def _machine_b_roots() -> tuple[str, dict[str, str]]:
    return (
        "/srv/machine-b/workspace",
        {
            "codex": "/srv/machine-b/data/codex/skills",
            "claude": "/home/devb/.claude/skills",
            "antigravity": "/srv/machine-b/data/antigravity/skills",
        },
    )


class LiveWorkspaceParityTests(unittest.TestCase):
    def test_zero_semantic_diff_against_legacy_workspace_manifest(self) -> None:
        manifest_path = WORKSPACE_ROOT / "workspace_manifest.yaml"
        catalog_path = WORKSPACE_ROOT / DEFAULT_PROJECTION_CATALOG_FILENAME
        if not catalog_path.is_file():
            self.skipTest("workspace_projections.yaml not present in this checkout")
        legacy_manifest = load_manifest(manifest_path)
        if not legacy_manifest.get("skill_catalogs") or not legacy_manifest.get("projections"):
            self.skipTest("public template manifest has no active projections to compare")

        plan = compile_from_workspace(WORKSPACE_ROOT, strict_skill_coverage=True)
        compiled = plan.to_manifest_projections()
        legacy = legacy_manifest["projections"]

        diff = compare_projection_sets(compiled, legacy, normalize_separators=True)
        self.assertEqual(diff.missing_ids, ())
        self.assertEqual(diff.extra_ids, ())
        self.assertEqual(diff.field_diffs, ())
        self.assertTrue(diff.is_equivalent)
        self.assertEqual(len(compiled), len(legacy))
        self.assertEqual(plan.excluded_skills, ("ai-workbench-maintainer",))
        self.assertEqual(plan.uncatalogued_skills, ())

        # Every compiled link_path must have normalized separators (no doubled backslashes).
        for entry in compiled:
            self.assertNotIn("\\\\", entry["link_path"])
            self.assertEqual(entry["link_path"], normalize_link_path(entry["link_path"]))

        # Deterministic output across repeated compilations.
        plan_again = compile_from_workspace(WORKSPACE_ROOT, strict_skill_coverage=True)
        self.assertEqual(
            json.dumps(compiled, sort_keys=True),
            json.dumps(plan_again.to_manifest_projections(), sort_keys=True),
        )


class ProjectionCompilerUnitTests(unittest.TestCase):
    def test_deny_by_default_excludes_uncatalogued_skills(self) -> None:
        sot, roots = _machine_a_roots()
        skills = [
            {"id": "alpha", "source_path": "skills/internal/engineering/alpha"},
            {"id": "unlisted", "source_path": "skills/internal/engineering/unlisted"},
            {"id": "guarded", "source_path": "packages/demo/skills/guarded", "discovery_mode": "guarded_agent_only"},
        ]
        catalog = _base_catalog()
        catalog["skills"] = {"alpha": {"profile": "codex-only"}}
        catalog["excluded_skills"] = {"guarded": {"reason": "guarded_agent_only"}}

        plan = compile_projections(
            skills=skills,
            catalog=catalog,
            platform_roots=roots,
            source_of_truth=sot,
            strict_skill_coverage=False,
        )
        self.assertEqual([e.id for e in plan.entries], ["codex.alpha"])
        self.assertEqual(plan.excluded_skills, ("guarded",))
        self.assertEqual(plan.uncatalogued_skills, ("unlisted",))

        with self.assertRaisesRegex(ProjectionCompileError, "uncatalogued skill"):
            compile_projections(
                skills=skills,
                catalog=catalog,
                platform_roots=roots,
                source_of_truth=sot,
                strict_skill_coverage=True,
            )

    def test_rejects_non_deny_default_policy(self) -> None:
        sot, roots = _machine_a_roots()
        catalog = _base_catalog()
        catalog["default_policy"] = "allow"
        with self.assertRaisesRegex(ProjectionCompileError, "default_policy must be 'deny'"):
            compile_projections(skills=[], catalog=catalog, platform_roots=roots, source_of_truth=sot)

    def test_profiles_overrides_exceptions_and_agents(self) -> None:
        sot, roots = _machine_a_roots()
        skills = [
            {"id": "alpha", "source_path": "skills/internal/engineering/alpha"},
            {"id": "beta", "source_path": "skills/external/engineering/beta"},
        ]
        catalog = _base_catalog()
        catalog["skills"] = {
            "alpha": {
                "profile": "core-dev",
                "exclude_platforms": ["antigravity"],
                "exceptions": {
                    "claude": {"name": "claude alpha (global)"},
                },
            },
            "beta": {
                "profile": "codex-only",
                "add_platforms": ["antigravity"],
                "exceptions": {
                    "codex": {
                        "id": "codex.beta-compat",
                        "name": "beta compat",
                        "link_template": "{source_of_truth}/custom/beta",
                        "required": False,
                    }
                },
            },
        }
        catalog["agents"] = [
            {
                "id": "codex.sample-agent",
                "kind": "agent",
                "name": "codex sample agent",
                "platform": "codex",
                "link_template": "{platform_root_parent}/agents",
                "target_path": "agents/sample",
                "required_files": ["Sample.toml"],
                "required": True,
            }
        ]

        plan = compile_projections(
            skills=skills,
            catalog=catalog,
            platform_roots=roots,
            source_of_truth=sot,
            strict_skill_coverage=True,
        )
        by_id = {entry["id"]: entry for entry in plan.to_manifest_projections()}
        self.assertEqual(
            set(by_id),
            {"codex.alpha", "claude.alpha", "codex.beta-compat", "antigravity.beta", "codex.sample-agent"},
        )
        self.assertEqual(by_id["claude.alpha"]["name"], "claude alpha (global)")
        self.assertEqual(by_id["claude.alpha"]["link_path"], r"X:\machine-a\home\.claude\skills\alpha")
        self.assertEqual(by_id["codex.beta-compat"]["link_path"], r"X:\machine-a\workspace\custom\beta")
        self.assertIs(by_id["codex.beta-compat"]["required"], False)
        self.assertEqual(by_id["codex.sample-agent"]["kind"], "agent")
        self.assertEqual(by_id["codex.sample-agent"]["required_files"], ["Sample.toml"])
        self.assertEqual(by_id["codex.sample-agent"]["link_path"], r"X:\machine-a\data\codex\agents")

    def test_determinism_independent_of_input_order(self) -> None:
        sot, roots = _machine_a_roots()
        skills_a = [
            {"id": "z-skill", "source_path": "skills/internal/engineering/z-skill"},
            {"id": "a-skill", "source_path": "skills/internal/engineering/a-skill"},
        ]
        skills_b = list(reversed(skills_a))
        catalog_a = _base_catalog()
        catalog_a["skills"] = {
            "z-skill": {"profile": "core-dev"},
            "a-skill": {"profile": "dual-codex-agy"},
        }
        catalog_b = _base_catalog()
        catalog_b["skills"] = {
            "a-skill": {"profile": "dual-codex-agy"},
            "z-skill": {"profile": "core-dev"},
        }
        plan_a = compile_projections(skills=skills_a, catalog=catalog_a, platform_roots=roots, source_of_truth=sot)
        plan_b = compile_projections(skills=skills_b, catalog=catalog_b, platform_roots=roots, source_of_truth=sot)
        self.assertEqual(plan_a.to_manifest_projections(), plan_b.to_manifest_projections())

    def test_collision_detection_for_id_and_link_path(self) -> None:
        sot, roots = _machine_a_roots()
        skills = [
            {"id": "first", "source_path": "skills/internal/engineering/first"},
            {"id": "second", "source_path": "skills/internal/engineering/second"},
        ]
        # Duplicate projection ID
        catalog_dup_id = _base_catalog()
        catalog_dup_id["skills"] = {
            "first": {"profile": "codex-only", "exceptions": {"codex": {"id": "codex.shared"}}},
            "second": {"profile": "codex-only", "exceptions": {"codex": {"id": "codex.shared"}}},
        }
        with self.assertRaisesRegex(ProjectionCollisionError, "duplicate projection id"):
            compile_projections(skills=skills, catalog=catalog_dup_id, platform_roots=roots, source_of_truth=sot)

        # Duplicate normalized link_path (including Windows case-insensitivity and doubled slash)
        catalog_dup_link = _base_catalog()
        catalog_dup_link["skills"] = {
            "first": {
                "profile": "codex-only",
                "exceptions": {"codex": {"link_template": "{platform_root}/SharedTarget"}},
            },
            "second": {
                "profile": "codex-only",
                "exceptions": {"codex": {"link_template": "{platform_root}//sharedtarget"}},
            },
        }
        with self.assertRaisesRegex(ProjectionCollisionError, "link_path collision"):
            compile_projections(skills=skills, catalog=catalog_dup_link, platform_roots=roots, source_of_truth=sot)

    def test_negative_validations_unknown_skills_profiles_platforms_and_guarded(self) -> None:
        sot, roots = _machine_a_roots()
        skills = [
            {"id": "alpha", "source_path": "skills/internal/engineering/alpha"},
            {"id": "guarded", "source_path": "packages/p/skills/guarded", "discovery_mode": "guarded_agent_only"},
        ]

        # Unknown skill in catalog
        cat = _base_catalog()
        cat["skills"] = {"ghost": {"profile": "codex-only"}}
        with self.assertRaisesRegex(ProjectionCompileError, "unknown skill"):
            compile_projections(skills=skills, catalog=cat, platform_roots=roots, source_of_truth=sot)

        # Unknown profile
        cat = _base_catalog()
        cat["skills"] = {"alpha": {"profile": "nonexistent-profile"}}
        with self.assertRaisesRegex(ProjectionCompileError, "unknown profile"):
            compile_projections(skills=skills, catalog=cat, platform_roots=roots, source_of_truth=sot)

        # Unknown platform in profile
        cat = _base_catalog()
        cat["profiles"]["bad"] = {"platforms": ["mars"]}
        with self.assertRaisesRegex(ProjectionCompileError, "unknown platform"):
            compile_projections(skills=skills, catalog=cat, platform_roots=roots, source_of_truth=sot)

        # Exception for disabled platform
        cat = _base_catalog()
        cat["skills"] = {"alpha": {"profile": "codex-only", "exceptions": {"claude": {"name": "bad"}}}}
        with self.assertRaisesRegex(ProjectionCompileError, "disabled platform"):
            compile_projections(skills=skills, catalog=cat, platform_roots=roots, source_of_truth=sot)

        # Guarded skill projected to platform
        cat = _base_catalog()
        cat["skills"] = {"guarded": {"profile": "codex-only"}}
        with self.assertRaisesRegex(ProjectionCompileError, "guarded_agent_only"):
            compile_projections(skills=skills, catalog=cat, platform_roots=roots, source_of_truth=sot)

        # Unresolved local root placeholder
        cat = _base_catalog()
        cat["skills"] = {"alpha": {"profile": "codex-only"}}
        bad_roots = copy.deepcopy(roots)
        bad_roots["codex"] = "${DATA_ROOT}/codex/skills"
        with self.assertRaisesRegex(ProjectionCompileError, "unresolved placeholder"):
            compile_projections(skills=skills, catalog=cat, platform_roots=bad_roots, source_of_truth=sot)

        # Agent missing required_files
        cat = _base_catalog()
        cat["agents"] = [{
            "id": "codex.bad-agent",
            "kind": "agent",
            "name": "bad",
            "platform": "codex",
            "link_template": "{platform_root_parent}/agents",
            "target_path": "agents/bad",
            "required_files": [],
        }]
        with self.assertRaisesRegex(ProjectionCompileError, "required_files"):
            compile_projections(skills=skills, catalog=cat, platform_roots=roots, source_of_truth=sot)

    def test_two_different_machine_root_configs_compile_cleanly(self) -> None:
        skills = [{"id": "tdd", "source_path": "skills/external/engineering/tdd"}]
        catalog = _base_catalog()
        catalog["skills"] = {"tdd": {"profile": "core-dev"}}
        catalog["agents"] = [
            {
                "id": "codex.chat",
                "kind": "agent",
                "name": "codex chat",
                "platform": "codex",
                "link_template": "{source_of_truth}/.codex/agents",
                "target_path": "agents",
                "required_files": ["chat.toml"],
            }
        ]

        sot_a, roots_a = _machine_a_roots()
        sot_b, roots_b = _machine_b_roots()
        plan_a = compile_projections(skills=skills, catalog=catalog, platform_roots=roots_a, source_of_truth=sot_a)
        plan_b = compile_projections(skills=skills, catalog=catalog, platform_roots=roots_b, source_of_truth=sot_b)

        map_a = {e.id: e.link_path for e in plan_a.entries}
        map_b = {e.id: e.link_path for e in plan_b.entries}
        self.assertEqual(set(map_a), set(map_b))
        self.assertEqual(map_a["codex.tdd"], r"X:\machine-a\data\codex\skills\tdd")
        self.assertEqual(map_a["claude.tdd"], r"X:\machine-a\home\.claude\skills\tdd")
        self.assertEqual(map_a["codex.chat"], r"X:\machine-a\workspace\.codex\agents")
        self.assertEqual(map_b["codex.tdd"], "/srv/machine-b/data/codex/skills/tdd")
        self.assertEqual(map_b["claude.tdd"], "/home/devb/.claude/skills/tdd")
        self.assertEqual(map_b["codex.chat"], "/srv/machine-b/workspace/.codex/agents")

    def test_sync_manifest_dry_run_update_and_idempotency(self) -> None:
        import tempfile

        sot, roots = _machine_a_roots()
        catalog = _base_catalog()
        catalog["skills"] = {"alpha": {"profile": "core-dev"}}
        manifest_payload = {
            "workspace": {"workspace_name": "demo", "source_of_truth": sot},
            "platform_roots": roots,
            "protocols": [{"id": "workspace_policy", "path": "shared/workspace/workspace_policy.md"}],
            "skills": [{"id": "alpha", "source_path": "skills/internal/engineering/alpha"}],
            "projections": [
                {
                    "id": "claude.alpha",
                    "name": "claude alpha",
                    "platform": "claude",
                    "link_path": r"X:\machine-a\home\.claude\skills\\alpha",
                    "target_path": "skills/internal/engineering/alpha",
                    "required": True,
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = root / "workspace_manifest.yaml"
            catalog_path = root / DEFAULT_PROJECTION_CATALOG_FILENAME
            original_text = json.dumps(manifest_payload, indent=2) + "\n"
            manifest_path.write_text(original_text, encoding="utf-8")
            catalog_path.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")

            dry = sync_manifest_projections(root, dry_run=True, strict_skill_coverage=True)
            self.assertTrue(dry.changed)
            self.assertTrue(dry.dry_run)
            self.assertEqual(dry.projection_count, 3)
            self.assertEqual(manifest_path.read_text(encoding="utf-8"), original_text)

            applied = sync_manifest_projections(root, dry_run=False, strict_skill_coverage=True)
            self.assertTrue(applied.changed)
            self.assertFalse(applied.dry_run)
            self.assertEqual(applied.projection_count, 3)

            updated = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["protocols"], manifest_payload["protocols"])
            self.assertEqual(len(updated["projections"]), 3)
            claude_entry = next(p for p in updated["projections"] if p["id"] == "claude.alpha")
            self.assertEqual(claude_entry["link_path"], r"X:\machine-a\home\.claude\skills\alpha")

            second = sync_manifest_projections(root, dry_run=False, strict_skill_coverage=True)
            self.assertFalse(second.changed)


if __name__ == "__main__":
    unittest.main()

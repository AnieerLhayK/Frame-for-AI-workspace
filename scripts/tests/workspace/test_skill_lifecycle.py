from __future__ import annotations

import subprocess
import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.workspace.skill_lifecycle import (
    antigravity_skills_config_state,
    default_antigravity_skills_config,
    expose_skill,
    init_skill,
    list_skills,
    preview_dsh_skills,
    render_dsh_skill_pointer,
    projection_state,
    sync_antigravity_skills_config,
    validate_skill,
)


class SkillLifecycleTests(unittest.TestCase):
    def run_dsh_sync_command(self, catalog, *args, allow=True):
        from scripts.workspace import skill_lifecycle as lifecycle
        original_preview = lifecycle.preview_dsh_skills
        output = io.StringIO()
        auth = subprocess.CompletedProcess([], 0 if allow else 2, stdout='' if allow else 'denied', stderr='')
        with patch.object(lifecycle, 'load_manifest', return_value=self.manifest), \
             patch.object(lifecycle, 'preview_dsh_skills', side_effect=lambda manifest, _: original_preview(manifest, catalog)), \
             patch.object(lifecycle.subprocess, 'run', return_value=auth), \
             patch.object(sys, 'argv', ['workspace-skill', 'dsh-sync', '--format', 'json', *args]), \
             contextlib.redirect_stdout(output):
            code = lifecycle.main()
        return code, json.loads(output.getvalue())

    def test_dsh_sync_preview_does_not_create_pointer(self) -> None:
        self.create_valid_skill()
        catalog = self.root / 'catalog.yaml'
        catalog.write_text('schema_version: 1\nskills:\n  - {id: demo, trigger: explicit}\n', encoding='utf-8')
        target = self.root / 'dsh'
        _, result = self.run_dsh_sync_command(catalog)
        self.assertEqual(result['changes'][0]['state'], 'missing')
        self.assertFalse(target.exists())

    def test_dsh_sync_creates_and_preserves_drift_until_targeted_overwrite(self) -> None:
        self.create_valid_skill()
        catalog = self.root / 'catalog.yaml'
        catalog.write_text('schema_version: 1\nskills:\n  - {id: demo, trigger: explicit}\n', encoding='utf-8')
        target = self.root / 'dsh'
        def sync(*args):
            return self.run_dsh_sync_command(catalog, '--apply', '--record-id', 'TASK-1', '--skill', 'demo', *args)[1]
        self.assertEqual(sync()['status'], 'APPLIED')
        pointer = target / 'demo' / 'SKILL.md'
        self.assertIn('user-invocable: true', pointer.read_text(encoding='utf-8'))
        self.assertEqual(sync()['changes'][0]['state'], 'current')
        pointer.write_text('custom', encoding='utf-8')
        (target / 'unmanaged').mkdir()
        blocked = sync()
        self.assertEqual(blocked['status'], 'BLOCKED')
        self.assertEqual(pointer.read_text(encoding='utf-8'), 'custom')
        self.assertEqual(blocked['extra_directories'], ['unmanaged'])
        self.assertEqual(sync('--overwrite', 'demo')['status'], 'APPLIED')

    def test_dsh_sync_denied_authorization_leaves_pointer_absent(self) -> None:
        self.create_valid_skill()
        catalog = self.root / 'catalog.yaml'
        catalog.write_text('schema_version: 1\nskills:\n  - {id: demo, trigger: explicit}\n', encoding='utf-8')
        code, result = self.run_dsh_sync_command(catalog, '--apply', '--record-id', 'TASK-1', '--skill', 'demo', allow=False)
        self.assertNotEqual(code, 0)
        self.assertIn('denied', result['message'])
        self.assertFalse((self.root / 'dsh').exists())

    def test_dsh_sync_rejects_outside_source_before_creating_files(self) -> None:
        self.manifest['skills'][0]['source_path'] = '../outside'
        catalog = self.root / 'catalog.yaml'
        catalog.write_text('schema_version: 1\nskills:\n  - {id: demo, trigger: explicit}\n', encoding='utf-8')
        code, result = self.run_dsh_sync_command(catalog, '--apply', '--record-id', 'TASK-1', '--skill', 'demo')
        self.assertNotEqual(code, 0)
        self.assertIn('inside workspace', result['message'])
        self.assertFalse((self.root / 'dsh').exists())

    def test_dsh_sync_rejects_unknown_selected_skill(self) -> None:
        self.create_valid_skill()
        catalog = self.root / 'catalog.yaml'
        catalog.write_text('schema_version: 1\nskills:\n  - {id: demo, trigger: explicit}\n', encoding='utf-8')
        code, result = self.run_dsh_sync_command(catalog, '--apply', '--record-id', 'TASK-1', '--skill', 'unknown')
        self.assertNotEqual(code, 0)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertFalse((self.root / 'dsh').exists())

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.skill_source = self.root / "skills" / "demo"
        self.link_path = self.root / "platform" / "demo"
        self.manifest = {
            "workspace": {"source_of_truth": str(self.root)},
            "runtime_roots": {"dsh_skills": str(self.root / "dsh")},
            "skills": [
                {
                    "id": "demo",
                    "role": "production",
                    "source_path": "skills/demo",
                    "required_files": ["SKILL.md", "README.md"],
                    "exposures": [
                        {
                            "platform": "codex",
                            "projection_id": "codex.demo",
                        }
                    ],
                }
            ],
            "projections": [
                {
                    "id": "codex.demo",
                    "platform": "codex",
                    "link_path": str(self.link_path),
                    "target_path": "skills/demo",
                }
            ],
        }

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def create_valid_skill(self) -> None:
        self.skill_source.mkdir(parents=True)
        (self.skill_source / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Demo skill.\nmetadata:\n"
            "  portability: portable\n  distribution: review-required\n  requires: [python]\n"
            "---\n\n# demo\n",
            encoding="utf-8",
        )
        (self.skill_source / "agents").mkdir()
        (self.skill_source / "agents" / "openai.yaml").write_text(
            "policy:\n  allow_implicit_invocation: true\n", encoding="utf-8"
        )
        (self.skill_source / "README.md").write_text("# demo\n", encoding="utf-8")

    def test_init_creates_bounded_source_scaffold(self) -> None:
        manifest = {
            "workspace": {"source_of_truth": str(self.root)},
            "skills": [],
            "projections": [],
        }
        result = init_skill(
            manifest,
            "new-skill",
            "skills/new-skill",
            "A new test skill.",
        )

        self.assertEqual(result["status"], "CREATED")
        source = self.root / "skills" / "new-skill"
        self.assertTrue((source / "SKILL.md").is_file())
        self.assertTrue((source / "references" / "README.md").is_file())
        self.assertIn("name: new-skill", (source / "SKILL.md").read_text(encoding="utf-8"))

    def test_init_refuses_path_outside_workspace(self) -> None:
        manifest = {
            "workspace": {"source_of_truth": str(self.root)},
            "skills": [],
            "projections": [],
        }
        result = init_skill(
            manifest,
            "new-skill",
            "../outside",
            "A new test skill.",
        )
        self.assertEqual(result["status"], "BLOCKED")

    def test_validate_registered_skill(self) -> None:
        self.create_valid_skill()
        result = validate_skill(self.manifest, "demo")
        self.assertEqual(result["status"], "PASS")
        self.assertTrue(result["registered"])

    def test_ignored_local_bytecode_passes_but_tracked_bytecode_fails(self) -> None:
        self.create_valid_skill()
        subprocess.run(["git", "init", str(self.root)], check=True, capture_output=True)
        (self.root / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
        cache = self.skill_source / "scripts" / "__pycache__" / "demo.pyc"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b"cache")

        self.assertEqual(validate_skill(self.manifest, "demo")["status"], "PASS")

        subprocess.run(
            ["git", "add", "-f", "--", str(cache)],
            cwd=self.root, check=True, capture_output=True,
        )
        findings = validate_skill(self.manifest, "demo")["findings"]
        self.assertTrue(any("demo.pyc" in finding for finding in findings))

    def test_ignored_reports_still_fail_validation(self) -> None:
        self.create_valid_skill()
        subprocess.run(["git", "init", str(self.root)], check=True, capture_output=True)
        (self.root / ".gitignore").write_text("reports/\n", encoding="utf-8")
        report = self.skill_source / "reports" / "run.log"
        report.parent.mkdir()
        report.write_text("runtime output", encoding="utf-8")

        findings = validate_skill(self.manifest, "demo")["findings"]
        self.assertTrue(any("reports/run.log" in finding for finding in findings))

    def test_validate_registered_skill_without_unrequired_readme(self) -> None:
        self.create_valid_skill()
        (self.skill_source / "README.md").unlink()
        self.manifest["skills"][0]["required_files"] = ["SKILL.md"]
        result = validate_skill(self.manifest, "demo")
        self.assertEqual(result["status"], "PASS")

    def test_validate_accepts_registered_source_path(self) -> None:
        self.create_valid_skill()
        result = validate_skill(self.manifest, "skills/demo")
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["skill_id"], "demo")

    def test_validate_reports_frontmatter_name_mismatch(self) -> None:
        self.create_valid_skill()
        (self.skill_source / "SKILL.md").write_text(
            "---\nname: wrong\ndescription: Demo skill.\n---\n",
            encoding="utf-8",
        )
        result = validate_skill(self.manifest, "demo")
        self.assertEqual(result["status"], "ERROR")
        self.assertIn("frontmatter name", result["findings"][0])

    def test_validate_enhanced_contract_and_invocation_mirror(self) -> None:
        self.skill_source.mkdir(parents=True)
        (self.skill_source / "agents").mkdir()
        (self.skill_source / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Demo skill.\ndisable-model-invocation: true\n"
            "metadata:\n  portability: portable\n  distribution: review-required\n"
            "  requires: [python]\n---\n\n# demo\n",
            encoding="utf-8",
        )
        (self.skill_source / "agents" / "openai.yaml").write_text(
            "interface:\n  display_name: Demo\npolicy:\n  allow_implicit_invocation: false\n",
            encoding="utf-8",
        )
        (self.skill_source / "README.md").write_text("# demo\n", encoding="utf-8")
        result = validate_skill(self.manifest, "demo")
        self.assertEqual(result["status"], "PASS")

    def test_validate_rejects_non_boolean_invocation_flag(self) -> None:
        self.create_valid_skill()
        skill = self.skill_source / "SKILL.md"
        content = skill.read_text(encoding="utf-8")
        skill.write_text(content.replace("description: Demo skill.",
            'description: Demo skill.\ndisable-model-invocation: "true"'), encoding="utf-8")
        result = validate_skill(self.manifest, "demo")
        self.assertEqual(result["status"], "ERROR")
        self.assertIn("disable-model-invocation must be a boolean", "\n".join(result["findings"]))

    def test_registered_package_skill_accepts_owned_maintenance_reports(self) -> None:
        self.skill_source = self.root / "packages" / "demo"
        self.manifest["skills"][0]["source_path"] = "packages/demo"
        self.manifest["skills"][0]["optional_files"] = ["reports"]
        self.skill_source.mkdir(parents=True)
        (self.skill_source / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Demo skill.\nmetadata:\n  hermes:\n    related_skills: []\n---\n",
            encoding="utf-8")
        (self.skill_source / "README.md").write_text("# demo\n", encoding="utf-8")
        (self.skill_source / "reports").mkdir()
        (self.skill_source / "reports" / "maintenance.md").write_text("# Maintenance\n", encoding="utf-8")
        result = validate_skill(self.manifest, "demo")
        self.assertEqual(result["status"], "PASS", result["findings"])
        nested = self.skill_source / "scripts" / "reports"
        nested.mkdir(parents=True)
        (nested / "runtime.log").write_text("runtime output", encoding="utf-8")
        result = validate_skill(self.manifest, "demo")
        self.assertEqual(result["status"], "ERROR")
        self.assertIn("runtime artifacts", "\n".join(result["findings"]))

    def test_registered_package_ignores_generated_characters_but_checks_source(self) -> None:
        self.skill_source = self.root / "packages" / "demo"
        self.manifest["skills"][0]["source_path"] = "packages/demo"
        self.manifest["skills"][0]["optional_files"] = ["characters"]
        self.create_valid_skill()
        subprocess.run(["git", "init", "--quiet", str(self.root)], check=True)
        (self.skill_source / ".gitignore").write_text("characters/*\n!characters/.gitkeep\n", encoding="utf-8")
        generated = self.skill_source / "characters" / "sample"
        (generated / "reports").mkdir(parents=True)
        placeholder = self.skill_source / "characters" / ".gitkeep"
        placeholder.write_text("", encoding="utf-8")
        subprocess.run(["git", "add", "--", str(placeholder)], cwd=self.root, check=True)
        (generated / "reports" / "result.md").write_text("generated", encoding="utf-8")
        (generated / "generated.md").write_text("[private](missing.md)", encoding="utf-8")
        result = validate_skill(self.manifest, "demo")
        self.assertEqual(result["status"], "PASS", result["findings"])
        source_reports = self.skill_source / "scripts" / "reports"
        source_reports.mkdir(parents=True)
        (source_reports / "runtime.log").write_text("unowned", encoding="utf-8")
        result = validate_skill(self.manifest, "demo")
        self.assertIn("runtime artifacts", "\n".join(result["findings"]))

    def test_validate_checks_mixed_case_markdown_links(self) -> None:
        self.create_valid_skill()
        (self.skill_source / "Guide.MD").write_text("[missing](nope.md)", encoding="utf-8")
        result = validate_skill(self.manifest, "demo")
        self.assertIn("broken local Markdown link: Guide.MD", "\n".join(result["findings"]))

    def test_generated_character_reparse_root_is_not_enumerated(self) -> None:
        self.skill_source = self.root / "packages" / "demo"
        self.manifest["skills"][0]["source_path"] = "packages/demo"
        self.manifest["skills"][0]["optional_files"] = ["characters"]
        self.create_valid_skill()
        generated_root = self.skill_source / "characters"
        generated_root.mkdir()
        original_lstat = Path.lstat
        original_iterdir = Path.iterdir
        def guarded_lstat(path, *args, **kwargs):
            if path == generated_root:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
            return original_lstat(path, *args, **kwargs)
        def guarded_iterdir(path):
            if path == generated_root:
                raise AssertionError("generated reparse point was enumerated")
            return original_iterdir(path)
        with patch.object(Path, "lstat", guarded_lstat), patch.object(Path, "iterdir", guarded_iterdir):
            result = validate_skill(self.manifest, "demo")
        self.assertEqual(result["status"], "ERROR")
        self.assertIn("reparse", "\n".join(result["findings"]).lower())

    def test_generated_character_exclusion_does_not_hide_tracked_files(self) -> None:
        self.skill_source = self.root / "packages" / "demo"
        self.manifest["skills"][0]["source_path"] = "packages/demo"
        self.manifest["skills"][0]["optional_files"] = ["characters"]
        self.create_valid_skill()
        subprocess.run(["git", "init", "--quiet", str(self.root)], check=True)
        (self.skill_source / ".gitignore").write_text("characters/*\n", encoding="utf-8")
        report = self.skill_source / "characters" / "sample" / "reports" / "result.md"
        report.parent.mkdir(parents=True)
        report.write_text("tracked artifact", encoding="utf-8")
        subprocess.run(["git", "add", "-f", "--", str(report)], cwd=self.root, check=True)
        result = validate_skill(self.manifest, "demo")
        self.assertIn("runtime artifacts", "\n".join(result["findings"]))
        self.manifest["skills"][0]["approved_generated_characters"] = ["sample"]
        result = validate_skill(self.manifest, "demo")
        self.assertEqual(result["status"], "PASS", result["findings"])
        corpus = self.skill_source / "characters" / "sample" / "corpus" / "private.txt"
        corpus.parent.mkdir()
        corpus.write_text("private", encoding="utf-8")
        subprocess.run(["git", "add", "-f", "--", str(corpus)], cwd=self.root, check=True)
        self.assertIn("prohibited tracked material", "\n".join(validate_skill(self.manifest, "demo")["findings"]))
        subprocess.run(["git", "rm", "--cached", "-q", "--", str(corpus)], cwd=self.root, check=True)
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.root,
                              input="../outside", text=True, capture_output=True, check=True).stdout.strip()
        subprocess.run(["git", "update-index", "--add", "--cacheinfo", "120000", blob,
                        "packages/demo/characters/sample/link"], cwd=self.root, check=True)
        self.assertIn("prohibited tracked material", "\n".join(validate_skill(self.manifest, "demo")["findings"]))
        self.manifest["skills"][0]["approved_generated_characters"] = ["../sample"]
        result = validate_skill(self.manifest, "demo")
        self.assertIn("invalid approved generated character", "\n".join(result["findings"]))

    def test_validate_rejects_invocation_drift_and_runtime_artifacts(self) -> None:
        self.skill_source.mkdir(parents=True)
        (self.skill_source / "agents").mkdir()
        (self.skill_source / "scripts" / "__pycache__").mkdir(parents=True)
        (self.skill_source / "scripts" / "__pycache__" / "demo.pyc").write_bytes(b"cache")
        (self.skill_source / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Demo skill.\n"
            "metadata:\n  portability: portable\n  distribution: review-required\n"
            "  requires: [python]\n---\n\n# demo\n",
            encoding="utf-8",
        )
        (self.skill_source / "agents" / "openai.yaml").write_text(
            "policy:\n  allow_implicit_invocation: false\n",
            encoding="utf-8",
        )
        (self.skill_source / "README.md").write_text("[missing](nope.md)\n", encoding="utf-8")
        result = validate_skill(self.manifest, "demo")
        self.assertEqual(result["status"], "ERROR")
        joined = "\n".join(result["findings"])
        self.assertIn("must mirror", joined)
        self.assertIn("runtime artifacts", joined)
        self.assertIn("broken local Markdown link", joined)

    def test_metadata_absence_does_not_bypass_general_package_checks(self) -> None:
        self.create_valid_skill()
        (self.skill_source / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Demo skill.\n---\n\n# demo\n",
            encoding="utf-8",
        )
        (self.skill_source / "agents" / "openai.yaml").write_text(
            "policy:\n  allow_implicit_invocation: false\n", encoding="utf-8"
        )
        (self.skill_source / "README.md").write_text("[missing](nope.md)\n", encoding="utf-8")
        (self.skill_source / "scripts" / "__pycache__").mkdir(parents=True)
        (self.skill_source / "scripts" / "__pycache__" / "demo.pyc").write_bytes(b"cache")

        result = validate_skill(self.manifest, "demo")

        joined = "\n".join(result["findings"])
        self.assertIn("standalone skill requires frontmatter metadata", joined)
        self.assertIn("must mirror", joined)
        self.assertIn("broken local Markdown link", joined)
        self.assertIn("runtime artifacts", joined)

    def test_metadata_contract_requires_openai_policy_file(self) -> None:
        self.skill_source.mkdir(parents=True)
        (self.skill_source / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Demo skill.\nmetadata:\n"
            "  portability: portable\n  distribution: review-required\n  requires: [python]\n"
            "---\n",
            encoding="utf-8",
        )
        (self.skill_source / "README.md").write_text("# demo\n", encoding="utf-8")

        result = validate_skill(self.manifest, "demo")

        self.assertIn("missing required file: agents/openai.yaml", result["findings"])

    def test_portable_host_coupling_scans_runtime_not_reference_examples(self) -> None:
        self.skill_source.mkdir(parents=True)
        (self.skill_source / "agents").mkdir()
        (self.skill_source / "scripts").mkdir()
        (self.skill_source / "references").mkdir()
        (self.skill_source / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Demo skill.\nmetadata:\n"
            "  portability: portable\n  distribution: review-required\n  requires: [python, windows]\n"
            "---\n\n# demo\n",
            encoding="utf-8",
        )
        (self.skill_source / "agents" / "openai.yaml").write_text(
            "policy:\n  allow_implicit_invocation: true\n", encoding="utf-8"
        )
        (self.skill_source / "scripts" / "run.py").write_text(
            'ROOT = "E:\\\\Work\\\\runtime"\n', encoding="utf-8"
        )
        (self.skill_source / "references" / "example.md").write_text(
            "workspace records start --example\n", encoding="utf-8"
        )
        (self.skill_source / "README.md").write_text("# demo\n", encoding="utf-8")

        result = validate_skill(self.manifest, "demo")

        joined = "\n".join(result["findings"])
        self.assertIn("portable skill cannot require host capabilities: windows", joined)
        self.assertIn("portable skill contains host coupling in runtime surfaces: windows-path", joined)
        self.assertNotIn("workspace-cli", joined)

    def test_workspace_bound_runtime_requires_workspace_cli_metadata(self) -> None:
        self.skill_source.mkdir(parents=True)
        (self.skill_source / "agents").mkdir()
        (self.skill_source / "config").mkdir()
        (self.skill_source / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Demo skill.\nmetadata:\n"
            "  portability: workspace-bound\n  distribution: review-required\n  requires: [python, host-write-authorization]\n"
            "---\n",
            encoding="utf-8",
        )
        (self.skill_source / "agents" / "openai.yaml").write_text(
            "policy:\n  allow_implicit_invocation: true\n", encoding="utf-8"
        )
        (self.skill_source / "config" / "runtime.yaml").write_text(
            "command: workspace records start --task-type demo\n", encoding="utf-8"
        )
        (self.skill_source / "README.md").write_text("# demo\n", encoding="utf-8")

        result = validate_skill(self.manifest, "demo")

        self.assertIn(
            "Workspace CLI coupling requires metadata.requires to include workspace-cli",
            result["findings"],
        )

    def test_host_adapted_windows_runtime_requires_windows_metadata(self) -> None:
        self.skill_source.mkdir(parents=True)
        (self.skill_source / "agents").mkdir()
        (self.skill_source / "scripts").mkdir()
        (self.skill_source / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Demo skill.\nmetadata:\n"
            "  portability: host-adapted\n  distribution: review-required\n"
            "  requires: [python, host-write-authorization]\n---\n",
            encoding="utf-8",
        )
        (self.skill_source / "agents" / "openai.yaml").write_text(
            "policy:\n  allow_implicit_invocation: true\n", encoding="utf-8"
        )
        (self.skill_source / "scripts" / "run.ps1").write_text(
            "$root = 'E:/Work/runtime'\n", encoding="utf-8"
        )
        (self.skill_source / "README.md").write_text("# demo\n", encoding="utf-8")

        result = validate_skill(self.manifest, "demo")

        self.assertIn(
            "Windows path coupling requires metadata.requires to include windows or windows-powershell",
            result["findings"],
        )

    def test_optional_manifest_fallback_is_not_a_workspace_cli_dependency(self) -> None:
        self.skill_source.mkdir(parents=True)
        (self.skill_source / "agents").mkdir()
        (self.skill_source / "scripts").mkdir()
        (self.skill_source / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Demo skill.\nmetadata:\n"
            "  portability: host-adapted\n  distribution: review-required\n"
            "  requires: [python, windows, optional-workspace-manifest]\n---\n",
            encoding="utf-8",
        )
        (self.skill_source / "agents" / "openai.yaml").write_text(
            "policy:\n  allow_implicit_invocation: true\n", encoding="utf-8"
        )
        (self.skill_source / "scripts" / "output_paths.py").write_text(
            'DEFAULT_MANIFEST = "workspace_manifest.yaml"\n', encoding="utf-8"
        )
        (self.skill_source / "README.md").write_text("# demo\n", encoding="utf-8")

        result = validate_skill(self.manifest, "demo")

        self.assertEqual(result["status"], "PASS")

    def test_python_detector_constants_do_not_count_as_runtime_host_paths(self) -> None:
        self.create_valid_skill()
        (self.skill_source / "scripts").mkdir()
        (self.skill_source / "scripts" / "scanner.py").write_text(
            "import re\n"
            'RESIDUAL_MARKERS = ("E:/Work/runtime", "workspace_manifest.yaml")\n'
            'RESIDUAL_PATTERNS = ("workspace records",)\n'
            'HOST_PATTERN = re.compile(r"E:/Work/runtime")\n',
            encoding="utf-8",
        )

        result = validate_skill(self.manifest, "demo")

        self.assertEqual(result["status"], "PASS")

    def test_list_reports_source_and_projection_state(self) -> None:
        self.create_valid_skill()
        result = list_skills(self.manifest)
        self.assertEqual(result["skills"][0]["source_state"], "OK")
        self.assertEqual(result["skills"][0]["projections"][0]["state"], "MISSING")

    def test_projection_state_detects_broken_or_incorrect_link(self) -> None:
        self.create_valid_skill()
        with (
            patch("scripts.workspace.skill_lifecycle.os.path.lexists", return_value=True),
            patch(
                "scripts.workspace.skill_lifecycle.os.path.realpath",
                return_value=str(self.root / "old-target"),
            ),
        ):
            state = projection_state(self.link_path, self.skill_source)
        self.assertEqual(state, "BLOCKED_EXISTING_ITEM")

    def test_expose_defaults_to_plan_without_writing(self) -> None:
        self.create_valid_skill()
        result = expose_skill(self.manifest, "demo", "codex")
        self.assertEqual(result["status"], "PLAN")
        self.assertFalse(self.link_path.exists())

    def test_expose_apply_uses_selected_projection_creator(self) -> None:
        self.create_valid_skill()
        calls: list[tuple[Path, Path]] = []

        def creator(link: Path, target: Path) -> None:
            calls.append((link, target))

        result = expose_skill(
            self.manifest,
            "demo",
            "codex",
            apply=True,
            creator=creator,
        )
        self.assertEqual(result["status"], "CREATED")
        self.assertEqual(calls, [(self.link_path.resolve(), self.skill_source.resolve())])

    def test_expose_preserves_existing_real_directory(self) -> None:
        self.create_valid_skill()
        self.link_path.mkdir(parents=True)
        result = expose_skill(
            self.manifest,
            "demo",
            "codex",
            apply=True,
        )
        self.assertEqual(result["status"], "BLOCKED")
        self.assertTrue(self.link_path.is_dir())

    def test_dsh_preview_lists_only_approved_skills_without_enabling_them(self) -> None:
        self.skill_source.mkdir(parents=True)
        (self.skill_source / "SKILL.md").write_text(
            "---\nname: demo\ndescription: A demo.\ndisable-model-invocation: true\n---\n", encoding="utf-8"
        )
        dependency = self.root / "skills" / "grilling"
        dependency.mkdir(parents=True)
        (dependency / "SKILL.md").write_text("---\nname: grilling\ndescription: Dependency.\n---\n", encoding="utf-8")
        self.manifest["skills"].append({"id": "grilling", "source_path": "skills/grilling"})
        catalog = self.root / "catalog.yaml"
        catalog.write_text("schema_version: 1\nskills:\n  - {id: demo, trigger: automatic}\n  - {id: grilling, trigger: dependency_only}\n", encoding="utf-8")
        payload = preview_dsh_skills(self.manifest, catalog)
        rows = {row["id"]: row for row in payload["skills"]}
        self.assertEqual(payload["status"], "PASS")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows["demo"]["trigger"], "automatic")
        self.assertEqual(rows["grilling"]["trigger"], "dependency_only")
        self.assertEqual(rows["demo"]["state"], "adaptation_required")
        self.assertNotIn("showcase-packer", rows)
        self.assertNotIn("putogether", rows)
        self.assertFalse(payload["activation_performed"])

    def test_dsh_pointer_preserves_source_and_explicit_trigger(self) -> None:
        row = {"id": "demo", "trigger": "explicit", "source_path": "skills/demo", "description": "Demo trigger."}
        pointer = render_dsh_skill_pointer(row, self.root)
        self.assertIn("disable-model-invocation: true", pointer)
        self.assertIn(str(self.root / "skills/demo/SKILL.md").replace('\\', '/'), pointer)

    def test_dsh_pointer_explains_owner_approved_invocation_adaptation(self) -> None:
        row = {"id": "demo", "trigger": "automatic", "source_path": "skills/demo",
               "description": "Use for accessible responses.", "adaptation_note": "Owner approved automatic discovery despite the source's explicit invocation setting."}
        pointer = render_dsh_skill_pointer(row, self.root)
        self.assertIn("disable-model-invocation: false", pointer)
        self.assertIn(row["adaptation_note"], pointer)

    def test_dsh_pointer_rejects_internal_dependency_and_escape(self) -> None:
        with self.assertRaises(ValueError):
            render_dsh_skill_pointer({"id": "demo", "trigger": "dependency_only", "source_path": "skills/demo"}, self.root)
        with self.assertRaises(ValueError):
            render_dsh_skill_pointer({"id": "demo", "trigger": "automatic", "source_path": "../private"}, self.root)

    def test_dsh_preview_rejects_unregistered_source(self) -> None:
        catalog = self.root / "catalog.yaml"
        catalog.write_text("schema_version: 1\nskills:\n  - {id: unknown, trigger: automatic, source_path: skills/demo}\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unregistered DSH skill is not approved"):
            preview_dsh_skills(self.manifest, catalog)

    def test_dsh_preview_records_explicit_invocation_adaptation(self) -> None:
        self.skill_source.mkdir(parents=True)
        (self.skill_source / 'SKILL.md').write_text('---\nname: demo\ndescription: Invoke explicitly.\ndisable-model-invocation: true\n---\n', encoding='utf-8')
        catalog = self.root / 'catalog.yaml'
        catalog.write_text('schema_version: 1\nskills:\n  - id: demo\n    trigger: automatic\n    description_override: Accessible output.\n    adaptation_note: Owner approved automatic discovery.\n', encoding='utf-8')
        row = preview_dsh_skills(self.manifest, catalog)['skills'][0]
        self.assertEqual(row['state'], 'adaptation_ready_for_verification')
        self.assertEqual(row['description'], 'Accessible output.')
        self.assertIn('Owner approved', row['adaptation_note'])

    def test_dsh_preview_reports_invalid_catalog(self) -> None:
        catalog = self.root / "catalog.yaml"
        catalog.write_text("schema_version: [", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "invalid DSH skill catalog"):
            preview_dsh_skills(self.manifest, catalog)

    def test_dsh_alias_resolves_registered_authority(self) -> None:
        self.create_valid_skill()
        catalog = self.root / "catalog.yaml"
        catalog.write_text("schema_version: 1\nskills:\n  - {id: legacy, trigger: explicit, registered_skill_id: demo}\n", encoding="utf-8")
        row = preview_dsh_skills(self.manifest, catalog)["skills"][0]
        self.assertTrue(row["registered"])
        self.assertEqual(row["source_path"], "skills/demo")
        self.assertEqual(row["state"], "ready_for_review")

    def test_dsh_preview_reports_missing_private_catalog(self) -> None:
        with self.assertRaisesRegex(ValueError, "DSH skill catalog is not configured"):
            preview_dsh_skills(self.manifest, self.root / "missing.yaml")

    def test_dsh_preview_marks_approved_unregistered_skill_for_registration(self) -> None:
        source = self.root / "packages/character-system/engineering/generation/character-generator/characters/test-character"
        source.mkdir(parents=True)
        (source / "SKILL.md").write_text("---\nname: test-character\ndescription: Style.\n---\n", encoding="utf-8")
        catalog = self.root / "catalog.yaml"
        catalog.write_text("schema_version: 1\nskills:\n  - {id: test-character, trigger: explicit, approved_unregistered: true, source_path: packages/character-system/engineering/generation/character-generator/characters/test-character}\n", encoding="utf-8")
        result = preview_dsh_skills(self.manifest, catalog)
        self.assertEqual(result["skills"][0]["state"], "registration_required")
        self.assertFalse(result["activation_performed"])

    def _add_antigravity_exposure(self) -> Path:
        ag_link = self.root / "antigravity" / "demo"
        self.manifest["skills"][0]["exposures"].append(
            {"platform": "antigravity", "projection_id": "antigravity.demo"}
        )
        self.manifest["projections"].append(
            {
                "id": "antigravity.demo",
                "platform": "antigravity",
                "link_path": str(ag_link),
                "target_path": "skills/demo",
            }
        )
        return ag_link

    def test_antigravity_expose_plan_detects_missing_skills_json_entry_even_when_link_ok(self) -> None:
        self.create_valid_skill()
        ag_link = self._add_antigravity_exposure()
        ag_config = self.root / "gemini" / "config" / "skills.json"
        ag_config.parent.mkdir(parents=True)
        ag_config.write_text(
            json.dumps({"entries": [{"path": self.skill_source.parent.as_posix(), "include_only": ["other"]}]}),
            encoding="utf-8",
        )
        with patch("scripts.workspace.skill_lifecycle.projection_state", return_value="OK"):
            result = expose_skill(
                self.manifest,
                "demo",
                "antigravity",
                apply=False,
                antigravity_config=ag_config,
            )
        self.assertEqual(result["status"], "PLAN")
        self.assertEqual(result["config_state"], "MISSING_CONFIG_ENTRY")
        self.assertIn("skills.json", result["message"])
        self.assertFalse(ag_link.exists())

    def test_antigravity_expose_apply_creates_link_and_syncs_existing_and_new_buckets(self) -> None:
        self.create_valid_skill()
        ag_link = self._add_antigravity_exposure()
        ag_config = self.root / "gemini" / "config" / "skills.json"
        ag_config.parent.mkdir(parents=True)
        ag_config.write_text(
            json.dumps(
                {
                    "entries": [
                        {"path": self.skill_source.parent.as_posix(), "include_only": ["zeta", "alpha"]},
                        {"path": "D:/unrelated/bucket", "include_only": ["keep-me"]},
                    ]
                }
            ),
            encoding="utf-8",
        )
        calls: list[tuple[Path, Path]] = []

        def creator(link: Path, target: Path) -> None:
            calls.append((link, target))

        result = expose_skill(
            self.manifest,
            "demo",
            "antigravity",
            apply=True,
            creator=creator,
            antigravity_config=ag_config,
        )
        self.assertEqual(result["status"], "CREATED")
        self.assertEqual(result["config_state"], "OK")
        self.assertEqual(calls, [(ag_link.resolve(), self.skill_source.resolve())])

        saved = json.loads(ag_config.read_text(encoding="utf-8"))
        self.assertEqual(saved["entries"][0]["include_only"], ["alpha", "demo", "zeta"])
        self.assertEqual(saved["entries"][1], {"path": "D:/unrelated/bucket", "include_only": ["keep-me"]})

        with patch("scripts.workspace.skill_lifecycle.projection_state", return_value="OK"):
            second = expose_skill(
                self.manifest,
                "demo",
                "antigravity",
                apply=True,
                creator=creator,
                antigravity_config=ag_config,
            )
        self.assertEqual(second["status"], "OK")
        self.assertEqual(second["config_state"], "OK")
        self.assertEqual(len(calls), 1)

    def test_antigravity_expose_apply_updates_config_only_and_creates_new_config_file(self) -> None:
        self.create_valid_skill()
        self._add_antigravity_exposure()
        ag_config = self.root / "fresh-gemini" / "config" / "skills.json"
        with patch("scripts.workspace.skill_lifecycle.projection_state", return_value="OK"):
            result = expose_skill(
                self.manifest,
                "demo",
                "antigravity",
                apply=True,
                antigravity_config=ag_config,
            )
        self.assertEqual(result["status"], "UPDATED")
        self.assertEqual(result["config_state"], "OK")
        saved = json.loads(ag_config.read_text(encoding="utf-8"))
        self.assertEqual(
            saved,
            {
                "entries": [
                    {
                        "path": self.skill_source.parent.as_posix(),
                        "include_only": ["demo"],
                    }
                ]
            },
        )

    def test_antigravity_list_surfaces_config_drift_and_clears_after_sync(self) -> None:
        self.create_valid_skill()
        self._add_antigravity_exposure()
        ag_config = self.root / "gemini" / "config" / "skills.json"
        ag_config.parent.mkdir(parents=True)
        ag_config.write_text(json.dumps({"entries": []}), encoding="utf-8")

        with patch("scripts.workspace.skill_lifecycle.projection_state", return_value="OK"):
            drifted = list_skills(self.manifest, platform="antigravity", antigravity_config=ag_config)
        proj = drifted["skills"][0]["projections"][0]
        self.assertEqual(proj["state"], "CONFIG_DRIFT")
        self.assertEqual(proj["config_state"], "MISSING_CONFIG_ENTRY")

        self.assertEqual(sync_antigravity_skills_config(ag_config, self.skill_source.resolve()), "UPDATED")
        self.assertEqual(antigravity_skills_config_state(ag_config, self.skill_source.resolve()), "OK")

        with patch("scripts.workspace.skill_lifecycle.projection_state", return_value="OK"):
            synced = list_skills(self.manifest, platform="antigravity", antigravity_config=ag_config)
        proj_after = synced["skills"][0]["projections"][0]
        self.assertEqual(proj_after["state"], "OK")
        self.assertEqual(proj_after["config_state"], "OK")

    def test_antigravity_config_fails_closed_on_malformed_json_and_reparse_link(self) -> None:
        self.create_valid_skill()
        self._add_antigravity_exposure()
        ag_config = self.root / "gemini" / "config" / "skills.json"
        ag_config.parent.mkdir(parents=True)
        ag_config.write_text("{not valid json", encoding="utf-8")

        malformed = expose_skill(
            self.manifest,
            "demo",
            "antigravity",
            apply=True,
            antigravity_config=ag_config,
        )
        self.assertEqual(malformed["status"], "ERROR")
        self.assertEqual(malformed["config_state"], "INVALID_CONFIG")

        ag_config.write_text(json.dumps({"entries": []}), encoding="utf-8")
        with patch("scripts.workspace.skill_lifecycle._is_link_or_reparse", return_value=True):
            blocked = expose_skill(
                self.manifest,
                "demo",
                "antigravity",
                apply=True,
                antigravity_config=ag_config,
            )
        self.assertEqual(blocked["status"], "BLOCKED")
        self.assertEqual(blocked["config_state"], "BLOCKED_CONFIG_LINK")

    def test_antigravity_config_blocks_linked_grandparent_and_lstat_errors(self) -> None:
        self.create_valid_skill()
        self._add_antigravity_exposure()
        grandparent = self.root / "linked-gemini"
        grandparent.mkdir()
        ag_config = grandparent / "config" / "skills.json"

        real_lstat = __import__("os").lstat

        def linked_grandparent_lstat(path, *args, **kwargs):
            if Path(path) == grandparent:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
            return real_lstat(path, *args, **kwargs)

        with patch("scripts.workspace.skill_lifecycle.os.lstat", side_effect=linked_grandparent_lstat):
            blocked = expose_skill(
                self.manifest,
                "demo",
                "antigravity",
                apply=True,
                antigravity_config=ag_config,
            )
        self.assertEqual(blocked["status"], "BLOCKED")
        self.assertEqual(blocked["config_state"], "BLOCKED_CONFIG_LINK")
        self.assertFalse(ag_config.parent.exists())

        def denied_lstat(path, *args, **kwargs):
            if Path(path) == grandparent:
                raise PermissionError("access denied")
            return real_lstat(path, *args, **kwargs)

        with patch("scripts.workspace.skill_lifecycle.os.lstat", side_effect=denied_lstat):
            denied = expose_skill(
                self.manifest,
                "demo",
                "antigravity",
                apply=True,
                antigravity_config=ag_config,
            )
        self.assertEqual(denied["status"], "BLOCKED")
        self.assertEqual(denied["config_state"], "BLOCKED_CONFIG_LINK")

    def test_antigravity_config_rejects_invalid_utf8_duplicate_keys_and_nonstandard_constants(self) -> None:
        self.create_valid_skill()
        self._add_antigravity_exposure()
        ag_config = self.root / "gemini" / "config" / "skills.json"
        ag_config.parent.mkdir(parents=True)

        invalid_payloads = [
            b"\xff\xfeinvalid-utf8",
            b'{"entries": [], "entries": []}',
            b'{"entries": [], "extra": NaN}',
        ]
        for payload_bytes in invalid_payloads:
            ag_config.write_bytes(payload_bytes)
            with patch("scripts.workspace.skill_lifecycle.projection_state", return_value="OK"):
                listed = list_skills(self.manifest, antigravity_config=ag_config)
            projections = {item["platform"]: item for item in listed["skills"][0]["projections"]}
            self.assertEqual(projections["codex"]["state"], "OK")
            self.assertEqual(projections["antigravity"]["state"], "INVALID_CONFIG")
            self.assertEqual(projections["antigravity"]["config_state"], "INVALID_CONFIG")

            result = expose_skill(
                self.manifest,
                "demo",
                "antigravity",
                apply=True,
                antigravity_config=ag_config,
            )
            self.assertEqual(result["status"], "ERROR")
            self.assertEqual(result["config_state"], "INVALID_CONFIG")
            self.assertEqual(ag_config.read_bytes(), payload_bytes)

    def test_antigravity_config_sync_serializes_concurrent_writers(self) -> None:
        import concurrent.futures

        ag_config = self.root / "gemini" / "config" / "skills.json"
        ag_config.parent.mkdir(parents=True)
        ag_config.write_text(json.dumps({"entries": []}), encoding="utf-8")

        sources = [self.root / "skills" / f"skill-{idx}" for idx in range(6)]
        for src in sources:
            src.mkdir(parents=True)

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(sync_antigravity_skills_config, ag_config, src.resolve()) for src in sources]
            results = [fut.result() for fut in futures]

        self.assertTrue(all(res == "UPDATED" for res in results))
        saved = json.loads(ag_config.read_text(encoding="utf-8"))
        self.assertEqual(len(saved["entries"]), 1)
        self.assertEqual(saved["entries"][0]["include_only"], [f"skill-{idx}" for idx in range(6)])

    def test_antigravity_config_env_override_validation_and_lazy_list(self) -> None:
        with patch("os.environ", {**os.environ, "ANTIGRAVITY_SKILLS_CONFIG": "~/.gemini/config/skills.json"}):
            resolved = default_antigravity_skills_config()
            self.assertTrue(resolved.is_absolute())
            self.assertEqual(resolved.name, "skills.json")

        with patch("os.environ", {**os.environ, "ANTIGRAVITY_SKILLS_CONFIG": "relative/skills.json"}):
            with self.assertRaisesRegex(ValueError, "absolute path"):
                default_antigravity_skills_config()

        with patch("os.environ", {**os.environ, "ANTIGRAVITY_SKILLS_CONFIG": "%UNSET_AG_VAR%/skills.json"}):
            with self.assertRaisesRegex(ValueError, "unresolved environment variable"):
                default_antigravity_skills_config()

        self.create_valid_skill()
        with patch("scripts.workspace.skill_lifecycle.Path.home", side_effect=RuntimeError("no home")):
            codex_only = list_skills(self.manifest, platform="codex")
        self.assertEqual(codex_only["status"], "PASS")
        self.assertEqual(codex_only["skills"][0]["projections"][0]["platform"], "codex")

    def test_antigravity_config_rejects_float_overflow_drive_relative_and_punctuated_env_vars(self) -> None:
        self.create_valid_skill()
        self._add_antigravity_exposure()
        ag_config = self.root / "gemini" / "config" / "skills.json"
        ag_config.parent.mkdir(parents=True)

        for payload_bytes in (
            b'{"entries": [], "overflow": 1e400}',
            b'{"entries": [], "overflow": -1e400}',
            b'{"entries": [{"path": "C:skills", "include_only": ["demo"]}]}',
        ):
            ag_config.write_bytes(payload_bytes)
            result = expose_skill(
                self.manifest,
                "demo",
                "antigravity",
                apply=True,
                antigravity_config=ag_config,
            )
            self.assertEqual(result["status"], "ERROR")
            self.assertEqual(result["config_state"], "INVALID_CONFIG")
            self.assertEqual(ag_config.read_bytes(), payload_bytes)

        for bad_override in (
            "D:/%UNSET-9283%/skills.json",
            "D:/%UNSET(x86)%/skills.json",
            "D:/${UNSET-VAR}/skills.json",
        ):
            with patch("os.environ", {**os.environ, "ANTIGRAVITY_SKILLS_CONFIG": bad_override}):
                with self.assertRaisesRegex(ValueError, "unresolved environment variable"):
                    default_antigravity_skills_config()

    def test_antigravity_config_aborts_on_missing_to_invalid_concurrent_transition(self) -> None:
        self.create_valid_skill()
        ag_config = self.root / "gemini" / "config" / "skills.json"
        calls = {"count": 0}

        def transition_read(path: Path):
            calls["count"] += 1
            if calls["count"] == 1:
                return None, "MISSING_CONFIG_FILE"
            return None, "INVALID_CONFIG"

        with patch("scripts.workspace.skill_lifecycle._read_antigravity_config_bytes", side_effect=transition_read):
            with self.assertRaisesRegex(ValueError, "invalid JSON"):
                sync_antigravity_skills_config(ag_config, self.skill_source.resolve())
        self.assertFalse(ag_config.exists())


if __name__ == "__main__":
    unittest.main()

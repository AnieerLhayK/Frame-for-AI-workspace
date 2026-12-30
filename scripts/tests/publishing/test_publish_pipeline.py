"""Unit tests for the unified, versioned publishing pipeline and guardrails."""
from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path
import subprocess

import pytest

from scripts.publishing import publish_pipeline as pipeline
from scripts.publishing import registered_repo_sync as sync
from scripts.publishing.publish_policy import should_exclude


def _sample_policy(tmp_path: Path, *, script: str = "scripts/publishing/sync_public_repo.py") -> dict:
    return {
        "managed_platform_publishers": {
            "demo_pub": {
                "publisher_script": script,
                "staging_path": str(tmp_path / "staging-demo"),
                "remote_urls": ["https://example.invalid/owner/demo.git"],
                "contract_file": "scripts/publishing/readme_templates/frame/projection-contract.json",
            }
        },
        "git_branch_governance": {
            "governance_approvers": ["codex", "user"],
        },
    }


def test_plan_contracts_are_versioned_and_immutable(tmp_path: Path) -> None:
    policy = _sample_policy(tmp_path)
    plan = pipeline.build_publish_plan(
        policy,
        ["demo_pub"],
        mode="dry-run",
        record_id="TASK-20261230-001",
        agent="codex",
        validate_scripts=False,
    )
    assert plan.schema_version == pipeline.PLAN_SCHEMA_VERSION
    assert plan.stages == ("plan", "validate", "render", "apply", "verify")
    assert len(plan.targets) == 1
    target = plan.targets[0]
    assert target.schema_version == pipeline.PLAN_SCHEMA_VERSION
    assert target.publisher_id == "demo_pub"
    assert target.mode == "dry-run"
    assert plan.to_dict()["schema_version"] == "1.0"

    with pytest.raises(FrozenInstanceError):
        plan.mode = "push"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        target.record_id = "TASK-OTHER"  # type: ignore[misc]


def test_plan_rejects_incomplete_inputs(tmp_path: Path) -> None:
    policy = _sample_policy(tmp_path)

    with pytest.raises(ValueError, match="record_id"):
        pipeline.build_publish_plan(
            policy, ["demo_pub"], mode="dry-run", record_id="  ", agent="codex", validate_scripts=False
        )
    with pytest.raises(ValueError, match="agent"):
        pipeline.build_publish_plan(
            policy, ["demo_pub"], mode="dry-run", record_id="TASK-1", agent="", validate_scripts=False
        )
    with pytest.raises(ValueError, match="only for a preview"):
        pipeline.build_publish_plan(
            policy,
            ["demo_pub"],
            mode="push",
            record_id="TASK-1",
            agent="codex",
            force_dirty=True,
            validate_scripts=False,
        )
    with pytest.raises(ValueError, match="explicit --publisher"):
        pipeline.build_publish_plan(
            policy, [], mode="preview", record_id="TASK-1", agent="codex", validate_scripts=False
        )
    with pytest.raises(ValueError, match="unknown publisher"):
        pipeline.build_publish_plan(
            policy, ["missing_pub"], mode="dry-run", record_id="TASK-1", agent="codex", validate_scripts=False
        )


def test_plan_rejects_target_collisions(tmp_path: Path) -> None:
    shared_staging = str(tmp_path / "shared-staging")
    policy_staging_collision = {
        "managed_platform_publishers": {
            "pub_a": {
                "publisher_script": "scripts/publishing/sync_public_repo.py",
                "staging_path": shared_staging,
                "remote_urls": ["https://example.invalid/owner/a.git"],
            },
            "pub_b": {
                "publisher_script": "scripts/publishing/sync_public_repo.py",
                "staging_path": shared_staging,
                "remote_urls": ["https://example.invalid/owner/b.git"],
            },
        }
    }
    with pytest.raises(ValueError, match="staging_path collision"):
        pipeline.discover_target_specs(policy_staging_collision, validate_scripts=False)

    policy_remote_collision = {
        "managed_platform_publishers": {
            "pub_a": {
                "publisher_script": "scripts/publishing/sync_public_repo.py",
                "staging_path": str(tmp_path / "a"),
                "remote_urls": ["https://example.invalid/owner/same.git"],
            },
            "pub_b": {
                "publisher_script": "scripts/publishing/sync_public_repo.py",
                "staging_path": str(tmp_path / "b"),
                "remote_urls": ["https://example.invalid/owner/same.git"],
            },
        }
    }
    with pytest.raises(ValueError, match="remote_url collision"):
        pipeline.discover_target_specs(policy_remote_collision, validate_scripts=False)

    valid_policy = _sample_policy(tmp_path)
    with pytest.raises(ValueError, match="duplicate publisher target"):
        pipeline.build_publish_plan(
            valid_policy,
            ["demo_pub", "demo_pub"],
            mode="dry-run",
            record_id="TASK-1",
            agent="codex",
            validate_scripts=False,
        )


@pytest.mark.parametrize(
    "bad_path",
    ["", "   ", "../escape.txt", "a/../../escape.txt", "/etc/passwd", "C:/Windows/win.ini", "sub/./file.txt"],
)
def test_validate_destination_path_rejects_escapes(tmp_path: Path, bad_path: str) -> None:
    with pytest.raises(ValueError):
        pipeline.validate_destination_path(tmp_path, bad_path)

    safe = pipeline.validate_destination_path(tmp_path, "docs/guide.md")
    assert safe == (tmp_path / "docs" / "guide.md").resolve()


def test_verify_rendered_projection_rejects_empty_and_workspace_local_yaml(tmp_path: Path) -> None:
    # Empty directory (or .git only) is rejected
    empty_dir = tmp_path / "empty"
    (empty_dir / ".git").mkdir(parents=True)
    with pytest.raises(ValueError, match="Unexpected empty projection"):
        pipeline.verify_rendered_projection(empty_dir)

    # workspace.local.yaml is rejected both by publish_policy and pipeline guardrail
    assert should_exclude("workspace.local.yaml") is True
    leaked_dir = tmp_path / "leaked"
    leaked_dir.mkdir()
    (leaked_dir / "README.md").write_text("# ok\n", encoding="utf-8")
    (leaked_dir / "workspace.local.yaml").write_text("machine: local\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Forbidden local-only file"):
        pipeline.verify_rendered_projection(leaked_dir)

    # Clean non-empty projection passes
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    (clean_dir / "README.md").write_text("# ok\n", encoding="utf-8")
    assert pipeline.verify_rendered_projection(clean_dir) == ("README.md",)


def test_execute_projection_plan_runs_explicit_five_stages_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = _sample_policy(tmp_path)
    staging = Path(policy["managed_platform_publishers"]["demo_pub"]["staging_path"])
    checkout = staging / "checkout"
    checkout.mkdir(parents=True)

    rev = "a" * 40
    monkeypatch.setattr(sync, "require_managed_publish_authorization", lambda **kw: None)
    monkeypatch.setattr(sync, "prepare_initializable_staging", lambda *a, **kw: None)
    monkeypatch.setattr(sync, "clear_verified_export", lambda path: None)
    monkeypatch.setattr(
        sync,
        "run_git",
        lambda cmd, cwd=None, timeout=180: subprocess.CompletedProcess(cmd, 0, stdout=rev + "\n", stderr=""),
    )

    plan = pipeline.build_projection_plan(
        policy,
        "demo_pub",
        mode="dry-run",
        record_id="TASK-20261230-001",
        agent="codex",
        validate_scripts=False,
    )

    def configure(_policy):
        def export(path: Path, revision: str, args) -> None:
            (path / "README.md").write_text(f"rev={revision}\n", encoding="utf-8")

        return export, None

    observed_stages: list[str] = []
    result = pipeline.execute_projection_plan(
        plan,
        policy,
        configure,
        workspace_root=tmp_path,
        workspace_clean_fn=lambda root, rec: True,
        on_stage=lambda sr: observed_stages.append(sr.stage),
    )
    assert result.status == "succeeded"
    assert observed_stages == ["plan", "validate", "render", "apply", "verify"]
    assert result.rendered_files == ("README.md",)
    assert result.source_revision == rev


def test_execute_projection_plan_rejects_empty_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = _sample_policy(tmp_path)
    staging = Path(policy["managed_platform_publishers"]["demo_pub"]["staging_path"])
    (staging / "checkout").mkdir(parents=True)

    rev = "a" * 40
    monkeypatch.setattr(sync, "require_managed_publish_authorization", lambda **kw: None)
    monkeypatch.setattr(sync, "prepare_initializable_staging", lambda *a, **kw: None)
    monkeypatch.setattr(
        sync,
        "run_git",
        lambda cmd, cwd=None, timeout=180: subprocess.CompletedProcess(cmd, 0, stdout=rev + "\n", stderr=""),
    )

    plan = pipeline.build_projection_plan(
        policy,
        "demo_pub",
        mode="dry-run",
        record_id="TASK-20261230-001",
        agent="codex",
        validate_scripts=False,
    )

    with pytest.raises(ValueError, match="Unexpected empty projection"):
        pipeline.execute_projection_plan(
            plan,
            policy,
            lambda _p: (lambda checkout, revision, args: None, None),
            workspace_root=tmp_path,
            workspace_clean_fn=lambda root, rec: True,
        )

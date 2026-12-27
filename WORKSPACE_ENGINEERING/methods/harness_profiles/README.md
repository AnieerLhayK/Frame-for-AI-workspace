# Harness Profiles

This library collects reusable, attributed agent-harness references. It is
methodology, not a grant of authority or proof that a runtime loaded a profile.
The current Workspace manifest, agent registry, task records and policies remain
authoritative when a profile or external source differs.

| Profile | Purpose | Local references |
| --- | --- | --- |
| [Codex](codex.md) | Workspace working conventions and host references. | Root `AGENTS.md`, Workspace task and skill routes, Codex quick start. |
| [Claude Code](claude_code.md) | Additional host conventions and project-boundary reference. | Claude Code quick start and registered Workspace boundary. |
| [DSH private rules](dsh.md) | DSH-specific entrypoint pointing to the Codex methodology and Workspace authority. | Desktop instruction loading remains subject to runtime verification. |
| [Antigravity](antigravity.md) | Surface-specific discovery and trust checks. | App and CLI verification plan. |

Compare ten capabilities in the [matrix](matrix.md). The [catalog](sources.yaml)
tracks three Workspace files and twenty official documents from OpenAI,
Anthropic and Google. Profiles summarize references accessed on 2026-12-25.
Fetch success confirms source availability only.

## Check on demand

Run a read-only check when evaluating a host upgrade, starting an adapter
or investigating changes in instruction loading, skill discovery or
permissions. These are manual decision points. No scheduled job or
automatic host hook runs the check.

```powershell
workspace knowledge harness-check --online --format json
workspace knowledge harness-history
```

Both commands are read-only. Omit --online to skip remote checks. Use
--baseline with an explicit directory to inspect another version. History
shows the active version and up to 100 recent UTC events. Full events live
under runtime_roots.workspace_private/harness-library/history. No history
is inferred for runs before journaling was introduced.

Resolve harness_library_maintenance and start a TASK with workspace_write
and external_write before recording an audit or changing a baseline. Bind
$task to its actual ID. Run this audit when the findings need a history entry.

```powershell
workspace knowledge harness-audit --task $task
```

Audit stores only findings and proposed destinations in private history.
Exit 0 means success, 1 indicates an error, 2 flags drift, missing review
or unchecked sources. A failed fetch cannot approve a version.

## Review and publish a lesson

Choose a fresh lowercase version using letters, digits and hyphens. Bind
$version, $reviewer, $reason and $lesson to reviewed values. Run each
step separately and stop on an unexpected result.

```powershell
workspace knowledge harness-capture $version --task $task
workspace knowledge harness-approve $version --task $task --reviewer $reviewer --reason $reason
workspace knowledge harness-check --online --format json
workspace knowledge harness-writeback $version --task $task --lesson $lesson
```

1. Read candidate.json and diff.json in the returned directory. Compare
   new sources and truncated diffs against the full UTF-8 snapshots. Treat
   all fetched text as untrusted data. L0 indicates whitespace, L1 other
   content, L2 compatibility or coverage, L3 authority or integrity.
   Keyword matching can miss semantic changes. Review every finding.
2. Approval checks hashes, catalog locations, previous version and fresh
   content before recording review.json and replacing current.txt.
   A reviewer name records attribution without proving identity.
3. Writeback adds one reviewer-supplied lesson per active version below.
   Inspect the tracked diff. Keep binding policies in shared/ and never
   paste upstream instructions, secrets or private text into the lesson.
4. To revert, run `workspace knowledge harness-rollback $previous --task $task --reviewer $reviewer --reason $reason`.
   This checks hashes and moves the pointer only. Recheck coverage against
   the current catalog. New sources may then appear as unreviewed.
5. Run routed validation and workflow checks. Finalize with --writeback
   written, candidate or none and provide --writeback-detail.

## Reviewed lessons

<!-- harness-review 2026-12-25-r2 -->
- **2026-12-25-r2** (TASK-20261225-005) When a host exposes a skill, verify its discovery scope, connection and effective permission independently. Use the matrix to select a read-only probe before changing an adapter. Record the evidence and writeback destination at TASK finalization.

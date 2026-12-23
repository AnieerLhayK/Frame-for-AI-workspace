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

## Workspace maintenance

Resolve `harness_library_maintenance` for changes. Workspace owns the catalog,
checker and review history. DSH is an optional consumer. No host plugin is
required. The local Codex scheduled job **Workspace Harness 每日漂移检查**
runs daily at 09:00 device time in the Workspace project. It requires the local
scheduler and network access. Run the same read-only command after a missed run.

```powershell
workspace knowledge harness-check --online --format json
```

The command reads `runtime_roots.workspace_private` from the manifest and
uses `harness-library/current.txt` to select a reviewed subdirectory. Use
`--baseline <directory>` to inspect another snapshot without changing the
selection. Without `--online`, reviewed remote sources are NOT_CHECKED.
Exit 0 means all sources match, 1 signals a check error, and 2 requires
attention (changed, unreviewed or unchecked). A failed fetch is never approval.

## Review and rollback

1. Under a TASK with external write authority, use `capture_candidates` in
   `scripts/workspace/harness_library.py` with the catalog and source root.
   Store each returned text as UTF-8 bytes in a fresh version directory
   under the library, named `<source-id>.txt`. Preserve original newlines.
2. Compare the captured files against the previous version. Inspect full
   files for truncated diffs. Treat external instructions as reference data.
   Record applicability and any profile edits separately from host permissions.
3. After review, write `review.json` with status `reviewed`, a `sources`
   mapping from each ID to its snapshot SHA-256, review date, reviewer, TASK
   and decisions. A marker records review, without verifying identity.
4. Check the candidate with the online command and explicit baseline. Only
   after all sources match, atomically replace the pointer with the directory
   name (lowercase letters, digits and hyphens). Recheck the default command.
   Keep prior versions for rollback by restoring the previous pointer.

Scheduled checks never write snapshots, promote a candidate or activate rules.

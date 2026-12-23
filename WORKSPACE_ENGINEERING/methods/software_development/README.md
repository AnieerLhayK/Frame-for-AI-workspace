# Software Development

[中文索引](README.zh-CN.md)

Choose a symptom to find a decision, a verification procedure and its Git evidence. The first 12 lessons draw on ai-workbench. The articles are in Chinese.

## Find a symptom

- 1–2 [Dependency upgrades and isolation checks](dependencies.md)
- 3–5 [Concurrent saves, draft integrity and recovery](consistent_reads.md)
- 6–7 [Process identity and shutdown deadlines](processes.md)
- 8–10 [Stale UI state, Qt completion and cleanup failures](async_jobs.md)
- 11–12 [Missing modules and shortcut icons in deployed copies](delivery.md)

## Review and maintain

See [Local Tool Workbench Patterns](../local_tool_workbench.md) for broader delivery principles. Verification steps are proposed checks. They do not certify the current release. Commit IDs refer to the Workspace repository. For example, run `git show 3bd6bce7 -- packages/ai-workbench`.

Extend an existing lesson when the same conditions call for the same decision. Split it when the decision differs. Describe the symptom, cause, action, limits and a check that could disprove the advice. Follow [Knowledge Provenance](../knowledge_provenance.md) for evidence level, status and review date. Link superseded advice to its replacement and update the index.

These articles are optional references. Consult the relevant source and tests for current behavior and Workspace policy for authority.

# Workspace Engineering Knowledge Base

`WORKSPACE_ENGINEERING/` is the reusable engineering knowledge layer for
designing, operating, evolving, and sharing AI workspaces.

It covers more than Skill construction:

- workspace and repository architecture;
- Agent identity, registration, authority, and lifecycle;
- source, projection, data, cache, Session, and output boundaries;
- task routing, context budgets, and developer interfaces;
- governance, validation, reporting, portability, and release practices;
- Skill Engineering as one specialized subdomain.

This layer is a reference book built from reviewed experience. It is not the
current workspace status, an enforceable policy, a raw link collection, or a
claim that every pattern is universally correct.

## Relationship To Other Layers

- `PROJECT_CONTEXT/`: current workspace state, active memory, tasks, and handoff.
- `shared/`: enforceable contracts for this workspace.
- `workspace_manifest.yaml`: machine-readable current workspace facts.
- `reports/`: generated or authored snapshots.
- `WORKSPACE_ENGINEERING/`: reusable methodology and evidence-backed lessons.

When these layers disagree about current behavior, the knowledge base does not
override Manifest, policy, source, or current Git state.

## Finding Entries

`PROJECT_CONTEXT/knowledge/index.yaml` and `PROJECT_CONTEXT/knowledge/topics/*.yaml` are the single searchable index for entries under `WORKSPACE_ENGINEERING/` (query with `workspace knowledge list`). This README defines structure, boundaries, and authoring rules; it does not mirror individual topic entries.

## Book Structure

The directory uses broad lifecycle buckets rather than one directory for
every kind of experience. Fine-grained types and evidence levels belong in
the document headers and knowledge index, not in a growing directory tree.

- `methods/`: reusable methods, patterns, anti-patterns, harness profiles, and guidance (`methods/skill_engineering/` is the Skill-specific subdomain).
  - [Software Development](methods/software_development/README.md) groups ai-workbench lessons and verification steps by symptom.
- `proposals/`: bounded plans and evaluations that have not yet become stable reusable methods.
- `evidence/`: observed or validated experience, including case studies, experiments, retrospectives, and reports.
- `templates/`: reusable authoring structures. Runtime packet templates belong to the package that owns the runtime, not this knowledge layer.
- `PUBLISH.md`: workspace-specific operational runbook for public projection publishing (not reusable methodology).

## When To Add Knowledge

Add an entry only when a completed task produces at least one of:

1. A reusable pattern or decision framework.
2. A recurring anti-pattern.
3. A real incident or migration case.
4. A validated or refuted experiment.
5. A material change in long-term risk or architecture.

Ordinary task status stays in `PROJECT_CONTEXT/tasks/ledger/`.

## Completion Writeback Check

At the end of a workspace maintenance task, the agent should make a short
knowledge writeback decision:

- **Write back** when the task produced a reusable method, anti-pattern,
  incident, migration lesson, experiment result, or architecture tradeoff.
- **Record no writeback** when the task only changed local state, applied an
  existing rule, refreshed reports, or fixed a narrow defect without a reusable
  lesson.

Use the smallest durable home. Add operational continuity to
`PROJECT_CONTEXT/tasks/ledger/`, reusable methodology to this directory, and
enforceable rules to `shared/` only when a policy contract actually changes.

## Evidence Levels And Header

Each method or evidence document should start directly below its H1 title with a standardized 3-field header:

```markdown
- Evidence level: Observed | Validated locally | Repeated | External reference | Retired
- Status: active | historical | superseded | retired
- Updated: YYYY-MM-DD
```

Evidence level meanings:

- **Observed**: seen in a real environment but not yet reproduced.
- **Validated locally**: tested in this workspace or another controlled project.
- **Repeated**: confirmed across more than one task or environment.
- **External reference**: adapted from an attributed source and not yet fully
  validated locally.
- **Retired**: preserved for history but no longer recommended.

## Sharing Principle

Write so another AI engineer can understand the context, tradeoffs, failure
modes, and verification steps without needing this machine's private data.
Remove secrets, private corpus material, local identity details, and volatile
absolute paths from shareable guidance.

External ideas may be incorporated only through
`methods/knowledge_provenance.md`. Summarize and transform them into locally reviewed
engineering knowledge; do not copy substantial third-party material or erase
its origin.

## Legacy Path Mapping

In the 2026-07 consolidation, root method docs moved to `methods/`, `skill_engineering/` moved to `methods/skill_engineering/`, `case_studies/`/`experiments/`/`reports/` moved to `evidence/`, and `plans/` moved to `proposals/`.

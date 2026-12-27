# Glossary

## project write grant

A local operator's permission for the standalone bridge to apply scoped changes
to one named project. It grants no authority over desktop conversations.

## desktop conversation grant

Permission to send messages to one identified local conversation. The receiving
client controls the actions it takes. This permission does not grant project writes.

## todo board

The current collection of work that remains to be done, is waiting for a
trigger, or needs real-use feedback. A todo identifies follow-up work; it does
not authorize execution or replace an execution TASK when one is required.

## automatic disk scan

A scheduled or default metadata inventory whose configuration controls scope,
automatic promotion thresholds and budgets. A candidate is evidence for review,
not cleanup authority.

## manual deep scan

A one-run read-only inspection of directories explicitly requested by the user.
Automatic size thresholds and review-only promotion restrictions do not gate
selection; protected boundaries and a shared total budget remain effective.

## approved cleanup batch

An exact set of paths and dispositions approved after the user reviews their
purpose, impact and recovery limits. Approval covers only those actions in the
current chat; records and time-limited path authorization implement that approval
without extending it to future scheduled runs.

## masking

Replacing selected sensitive values with obscured tokens. Coverage is bounded by
the selected values and output surfaces; masking does not establish anonymity.

## pseudonymization

Replacing identifying entities with consistent aliases while a separately held
private mapping or retained context can still reconnect them. Stable aliases
preserve relationships and may permit linkage across outputs.

## anonymization

A context-dependent outcome in which people cannot reasonably be identified from
the released material and relevant outside information. A masking count, privacy
score, pseudonym or processing-strength label alone does not establish it.

## Privacy-Ruler

A Codex-only material de-identification capability invoked explicitly by the
user or a user-started downstream skill. Low, medium (default) and high describe
treatment strength; public disclosure always uses high. It produces technically
checked copies pending human review, private batch mappings, and declared
coverage and residual risks; it does not grant publication authority.

## personal archive

An owner-maintained private record of biographical facts, self-reported experiences
and interpretations. Confirmation refers to an explicitly reviewed version and
does not change a claim's nature. Callers retrieve only task-relevant confirmed
records with provenance and applicability periods; discovery grants no write or
publication authority.

## managed MCP installation

A local deployment of an MCP server whose installation recipe, dependency locks
and maintenance patches are owned by Workspace. Installed vendor files are
deployment artifacts; persistent server state and diagnostic logs have separate
lifecycles and do not belong to the dependency tree. Sharing an installation does
not imply sharing every client's permissions or conversation state.

## ai-workbench

A personal helper-tool source package in the authoritative Workspace. Its
muti-ai desktop entry opens a native Qt window containing independent Commander
and Hermes controls. Real local operations use detached per-tool workers;
explicit demo and portable previews remain independent of private host governance.
Its MIT public projection has independent history and is synchronized through
the registered ai_workbench publisher. Workspace remains source authority.

## muti-ai

The personal desktop control surface of ai-workbench, spelled muti-ai. One entry,
independent switches inside persisted collapsible AI categories, and persisted
light/dark settings. ChatGPT contains Commander, Hermes contains Hermes Bot;
Claude and Codex offer new/resume project terminal actions; OpenCode has no
launcher. A shared project selector persists externally. Terminal dispatch
confirms handoff, not Agent readiness, and has no stop switch. Closing
the window preserves actual services and submitted operations.

## lifecycle completion seam

The callback interface between a tool controller and its adapter. Pending states
remain pending until completion; failure retains the last confirmed running
state. Simulation success does not prove real service readiness.

## Sci-system

A generic workspace package for staged scientific data processing, analysis,
and presentation capability. It owns package-local shared protocols and skills;
its first member is the unexposed development skill project-showcase-pack.
Data intake, processing, analysis, reproducibility, and visualization remain
separately planned stages.

## vivado-experiments-operator

A domain package for Vivado experiment operation, data and evidence curation,
and report workflows. It contains the migrated Writing Rexports and VivadoEr
development skills. Vivado-specific behavior belongs here; generic methods may
later be extracted into Sci-system. Original course materials and projects remain
external, and skill registration alone does not authorize experiment operations.

## experiment-workflow

Sci-system's planned domain-neutral experiment module spanning operation, data
and evidence curation, and reporting. It currently reserves those stages without
an executable capability. Domain packages retain tool-specific behavior; future
reuse of the generic layer requires later design.

## project-showcase-pack

An unexposed Sci-system development skill that prepares a research-period
showcase package. It requires the scientific presentation contract, a read-only
preview before an explicit build confirmation, an external export-root boundary,
and per-file risk exceptions.

## scientific presentation contract

The Sci-system shared protocol requiring research question and audience, data
provenance and state, analysis state, evidence-linked claims, uncertainty,
limitations, and a decision-oriented narrative.

## Showcase-Packer

A native, domain-neutral workflow that assembles a reviewed portable package from
explicitly scoped materials. It keeps source material read-only, previews all
candidate copies before any build, and structures the result around data,
approach, conclusions, evidence, limitations, and next actions.

## source-of-truth

The authoritative source for a given decision. For paths and workspace registry data, this is `workspace_manifest.yaml`.

## projection surface

A platform-facing runtime entry point declared under `workspace_manifest.yaml -> platform_roots` and `projections[]`. It should point back to source and not become an independent source root.

## role

The ecosystem responsibility of a skill, such as production, maintenance, feedback diagnosis, or runtime character behavior.

## authority

The durable effects a skill may produce. Authority is fixed by the skill contract and is not granted by platform exposure.

## execution mode

The task-level operating level, such as `text_only`, `record_write`, or `source_patch`. It activates only a permitted subset of the skill's authority.

## exposure

A manifest declaration connecting one source skill to a platform projection. Exposure controls discovery and invocation, not ownership or write permission.

## protocol layers

Root `shared/` contains workspace-global governance. Package-local `shared/`
contains domain protocols used only by skills that declare that package.

## runtime loop

The durable operating loop for runtime drift: diagnosis, handoff, maintainer decision, patch note, validation note, optional generalization note, and ledger update.

## diagnosis packet

A runtime failure record produced by `style-doctor` before maintenance work begins.

## handoff packet

A record that transfers a diagnosis from `style-doctor` to `character-maintainer` for review.

## patch ledger

The runtime loop index of patch decisions and validation/generalization status.

## generalization backlog

The place for lessons that might affect generator or shared protocol design after maintainer review.

## manifest

`workspace_manifest.yaml`, the machine-readable root registry for workspace roots, catalog locations, packages, projections, protocols, discovery, failure handling, and portability metadata. Skill records are owned by their catalogs and exposed to runtime consumers through the Workspace manifest loader.

## skill catalog

An owner-local index of skill registrations. Standalone catalogs group category registries under `skills/` or `skills/external/`; each package owns its `package_manifest.json`. Catalogs preserve registration metadata close to the sources they govern.

## manifest loader

The single Workspace reader that validates and aggregates owner-local catalogs into the runtime-compatible `skills[]` view. Consumers use this view instead of reading or merging individual catalog files.

## validator

A script that checks workspace contracts. Current validators include `scripts/validation/validate_protocols.py` and `scripts/validation/validate_manifest.py`.

## report snapshot

A report generated at a point in time. It may contain absolute paths and old commit IDs. It does not override manifest-routed protocols or current Git state.

## drift

A mismatch between intended behavior and actual behavior. In this workspace it often means style, protocol, report, projection, or path drift.

## ZYC evolution

Manual and runtime-driven evolution of the ZYC-inspired character skill. It is character-specific by default.

## generator generalization

The process of promoting a validated lesson from character maintenance into generator or shared protocol design. It requires explicit review and should not happen from one patch alone.

## planning record

A `PLAN-…` record that describes prospective work, its dependencies, acceptance criteria, claim, and execution links. It coordinates work but grants no write authority.

## execution record

A `TASK-…` outcome record created when work actually begins. It is the only planning-domain record that can carry active write authorization.

## claim

A time-bounded coordination reservation on a ready planning record. Claims expire after 24 hours and prevent duplicate work; they do not grant authority.

## remote-only repository

An external GitHub repository intentionally retained without a local checkout.
It is recorded in `PROJECT_CONTEXT/references/remote_only_repositories.yaml`,
not in workspace skill registration or a local launcher map.

## pending retirement

A remote-only registry state for a local checkout proposed for retirement but
not yet proven removed. It grants no deletion authority.

## local launcher registry

A machine-local map such as `${DATA_ROOT}/claude\project_roots.json` that may
refer only to existing local roots. A retirement removes only entries that
exactly match the retired checkout path.

## development branch

The shared line of unfinished and completed development, used concurrently by all agents. This workspace uses `dev`.

## stable integration branch

The line containing complete batches that passed validation and code-review. This workspace uses `main`.

## suitable worktree

An existing checkout for the target repository and required branch or commit
whose active work is compatible with the task and can be coordinated and
preserved within its authorized scope.

## branch and worktree reuse

The default practice of using a repository's configured collaboration branch
and a suitable existing checkout. New branches and worktrees require a
repository rule, an isolation workflow, an explicit user request, or the absence
of a safe reusable checkout.

## DeepSeek Harness workspace governance adapter

The historical, local Cordis boundary for the retired Web workspace pilot.
It is not the official Desktop runtime's authorization adapter; installing
Desktop does not transfer the pilot's authority or enable Workspace writes.

## DeepSeek Harness guarded Workspace transport

A dedicated official Harness SDK session whose tool calls are checked against
its own active Workspace task and restricted project and skill boundaries. It
does not change the authority of the ordinary Desktop application.

## DeepSeek Harness Desktop transition

Replacement of the independent browser-based Web launch path by the official
native Desktop application. Desktop retains its own internal local Host, starts
with fresh product data, and does not inherit old Web sessions, credentials,
executable dependencies, or temporary Workspace pilot authority.

## two-phase controlled promotion

A permission process that grants a time-limited, isolated trial lease first and
requires a separate review task before any permanent authority change. Passing
a pilot never automatically changes an agent's registered role.

## concurrent development session

A session with its own active TASK that may edit the shared development branch alongside other sessions, including the same files. Sessions coordinate overlapping edits and serialize Git mutations.

## LiteLLM logical model route

A stable, Claude Code-facing model name declared in LiteLLM `model_list`. It maps independently to an upstream provider model ID and optional API base, so Claude Code selection does not expose provider-specific names or credentials.

## USAGE_GUIDES

The workspace's invocation layer for platform skill loading, workspace CLI
onboarding, and the three public template guides. Skill roles and workflows are
authoritative in their owning `packages/` or `skills/` instructions.

## core governance

Instructions and executable controls that decide agent authority, task scope,
runtime enforcement, integration approval and publication configuration. Codex
owns this authority; ordinary development does not confer it.

## governance delivery approval

An explicit Codex or user decision permitting delivery of a reviewed governance
batch, bound to source and target commits. It covers integration and registered
publication, never editing governance. Changed commits require renewed approval.

## e-Chatter local library

A user's local collection of application sessions, folder classifications,
registered character versions, diagnoses, handoffs and accepted writing revisions.
Codex authentication grants model access; it does not identify, synchronize or
own this library.

## character registration and version

Registration declares a user-confirmed character and its developing/runtime
classification. A version is an immutable app-owned snapshot actually loaded for
a reply. Classification is a manual workflow label, not evidence of quality.

## engineering task and revision proposal

An isolated Generator, Maintainer or Doctor conversation associated with a chat
session and applicable character version. A revision proposal is a staging copy
awaiting review; accepting it saves a new application version without validating
behavior or overwriting imported originals.

## user-style mirror

An e-Diary-owned private snapshot of an upstream writing-style skill and its
required text references. A user explicitly accepts source updates by manual
synchronization. Its source identity is retained; its availability does not depend
on the upstream directory during generation.

## delayed evidence

Work material newly discovered or changed since its registered coverage baseline
whose underlying activity may precede the current report period. Discovery is not
an activity date; reports explain known time differences and uncertainty.

## retrospective baseline

Bounded prior self-descriptions and contextual reports used to understand a
person's continuing interests, priorities and approach. It is context for this
period's changes, not an independent source of facts or inferred personality.

## shared expression rules

Task-scoped meaning, evidence and wording guidance maintained in Speaking Like A
MAN's `references/shared-expression.md`. Consumers read the reference without
activating the complete skill. Character voice remains a task- and
character-specific judgment, not a stricter copy of MAN's stylistic preferences.

## Man Evolver

A maintenance workflow for evolving human-expression guidance from reviewed
feedback. It places shared lessons, cases and diagnostic cues with their owners
while preserving character-specific voice and existing maintenance authority.
Its one-way skill index describes maintenance objects; it neither grants
permissions nor records update history.

## expression scenario

Task-specific expression guidance selected for a clear use, such as a stage
review, explanation or diagnosis. A main scenario follows the requested
deliverable; another applies only to the portion that needs it. A caller may
provide its own supplement without activating the complete MAN skill.

## harness profile

A reviewed collection of host-specific agent workflow references and
adaptations. A profile describes how to work; selecting or loading it does not
grant the actor additional access or prove that the host enforces it.

## approved DSH skill candidate

A skill the owner has selected for consideration in DeepSeek Harness. Approval
of the candidate and its intended trigger is distinct from verified discovery,
permission to read personal material, and authority for the skill's effects.

# Decisions

## Separate Standalone Writes From Conversation Delivery

- decision: Keep project writes and desktop conversation grants independent.
- date: 2026-12-27, owner-approved Codex AGY Family specification.
- reason: A receiving client may already have powers beyond the sender's project.
- consequence: Standalone launches default to read-only, desktop delivery requires
  named conversations, and Workspace implementation calls keep TASK enforcement.

## Keep Active Todos In The Private Workspace Store

- decision: Maintain active todo items in `runtime_roots.workspace_private/todo`,
  using the existing private Git repository. Keep workspace Git entrypoints as
  pointers for current consumers and keep completed history in Git history.
- date: 2026-12-06, owner-confirmed todo migration and maintenance plan.
- reason: A single external board avoids accumulating daily work in source Git
  while retaining existing private storage and recovery history.
- consequence: Direct ordinary Markdown maintenance by an in-workspace agent with
  existing todo write authority and `record_write` needs no TASK; acting skill authority
  still applies. Executing the work described by a todo requires its normal
  task route and authorization.

## Restore Official CI Repair Instructions Before Building The Monitor

- decision: Own `gh-fix-ci` as a pinned official external skill under engineering,
  replacing the stale `github:gh-fix-ci` plugin declaration. Keep upstream body,
  assets and Apache-2.0 license unchanged; preserve the imported helper baseline
  in Git and document its later repository-origin adaptation. The UI metadata
  explicitly preserves default implicit invocation. Codex and Claude use managed
  projections; DSH qualification loads a project-local native skill copy.
- date: 2026-11-05, owner-approved PLAN-20261104-001 / TASK-20261104-005.
- reason: The installed GitHub plugin no longer contains the registered skill.
  Evaluate the existing workflow before introducing a replacement or permanent
  coding authority for another harness.
- consequence: Initial native qualification found correct DSH file edits but blocked
  shell provisioning, blocked Codex execution, and a passing Claude implicit
  case; Claude explicit repair succeeded without observable skill loading in the
  corrected trial. These are bounded synthetic results, not general reliability
  claims. Keep agent/model configurable and require actual tool/test receipts.
  Future product direction is a separate muti-ai CI panel, default DSH, automatic
  detection with manual repair start, and monitoring after window close. This
  phase adds no monitor, UI, merge capability, or permanent DSH permission.
  Evidence: `output_roots.workspace/ci-agent-qualification-20261104/evaluation.md`.

## CI Monitoring And Repair Are Separate Explicit Actions

- decision: Add a separate muti-ai CI panel with default DSH and configurable
  agent/model/command. A detached worker detects Actions failures; a user click
  starts one repair in an independent clone, producing a local patch and native
  test evidence. Merge remains outside the first version.
- date: 2026-11-05, user authorized sequenced completion without further prompts;
  TASK-20261105-002/003.
- reason: DSH can perform the workflow after granting WRITE_OWNER only to the
  current owner of private synthetic roots. Codex's supported per-process
  unelevated implementation avoids the failing elevated setup. Neither finding
  justifies full access or permanent Workspace authority for another harness.
- consequence: Preserve the first qualification as history. Record follow-up
  native results separately and retain invalidated control-file trials as
  inconclusive. Adapt gh-fix-ci's helper to validate HTTPS host and repository
  before run/job lookup; the original imported baseline remains in commit
  2c749c1c. A raw `/runs/number` substring is not proof of Actions origin.
  Runtime state belongs to the workbench's private data root. This version
  installs no OS startup task and does not perform real remote repairs or merges.

## Disk Scan Follow-up Stays In The Original Chat

- decision: Keep automatic disk scans read-only, allow explicit manual deep scans
  independent of automatic promotion thresholds, and execute exact user-approved
  cleanup through a separate Workspace adapter. Codex automatically manages the
  cleanup TASK and a maximum one-hour exact-path environment lease.
- date: 2026-11-02, user-confirmed PLAN-20261102-001 and implementation request.
- reason: A read-only scanner audit should protect unattended inventory without
  forcing the owner to create another chat or manually register authorized work.
- consequence: Scanner scripts retain destructive-operation auditing; cleanup
  has separate approval, preflight and execution receipts. Permanent deletion
  requires a displayed irreversible disposition and backup status. No permanent
  environment capability or future scheduled cleanup authority is granted.

## Grilling Remains A File Dependency Without A Codex Entry

- decision: Keep the registered grilling source and its Claude exposure; remove
  its declared Codex exposure and disable its resolved source in Codex's local
  skills.config. Upstream workflows read the interview
  primitive relative to their resolved real source paths.
- date: 2026-10-31, user-confirmed four-part todo closeout plan.
- reason: The owner wants a smaller Codex skill selector while preserving the
  interview primitive used by grill-me, grill-with-docs, ask-matt and architecture
  analysis. Disabling implicit invocation would still leave a dollar invocation.
- consequence: Fresh Codex discovery reports the retained source as disabled;
  upstream file reads remain supported. Automatic approval rejected unlinking
  the old junction (blocked by policy), so it is retained as a disabled legacy
  loading link, not retried through another deletion mechanism. Restoring
  discovery requires removing this local disable entry, restoring manifest
  exposure and verifying or recreating the projection through the guarded
  command. No second source copy is maintained.

## MAN First-Release Follow-up Closed By Owner Feedback

- decision: End the entire dedicated MAN first-release evaluation and optimization
  follow-up; retain the skill, case evidence and historical records. Revisit only
  demonstrated problems in real use.
- date: 2026-10-31, explicit owner choice during todo closeout planning.
- reason: The owner reports that the work is sufficiently complete and no longer
  wants this standing evaluation queue.
- consequence: Closure is an owner priority decision, not evidence that every
  proposed paired or four-platform evaluation passed. The retired todo snapshot
  is retained in PROJECT_CONTEXT/reports/man-first-release-review-closed-20261031.md.

## Personal Context Remains Separate From Writing Style

- decision: Keep private personal records in an external owner-controlled Git
  repository; Workspace stores discovery rules and private location metadata.
  A shared data-only archive Module supplies bounded cited context to CLI and
  diary callers. Style snapshots never include personal archive contents.
- date: 2026-10-28, owner-confirmed personal archive implementation plan.
- reason: Style evidence cannot establish biography; explicit confirmation and
  source attribution reduce factual drift without copying private content into
  portable code or public projections.
- consequence: Intake creates candidates, owner approval binds the shown content
  version, and diary generation remains read-only with personal/topic selection.

## WPS Uses An External Vendor Snapshot And Workspace-Owned Patches

- decision: Preserve the installed WPS source as a fingerprinted external vendor
  snapshot, recreate its independently locked Python environment, and maintain
  reproducible patches in Workspace rather than adopting the whole vendor tree
  as a source fork. The five Node MCP servers use one dedicated locked install;
  server state and bounded logs remain separate from dependencies.
- date: 2026-10-23, user-confirmed PLAN-20261023-001.
- reason: Per-server ignored installs obscured maintenance ownership and duplicated
  dependencies. A vendor snapshot preserves local behavior without creating an
  untracked maintenance fork or taking ownership of unrelated upstream code.
- consequence: Patch application stops on a fingerprint mismatch. Client cutover
  must preserve arguments, permissions and persistent state; old installations
  remain until replacements pass verification and old consumers exit. Root paths
  resolve through the manifest, not this decision record.

## muti-ai Separates Service Controls From Project Terminal Dispatch

- decision: Add Codex/Claude new and resume-latest terminal actions using a
  shared explicit project selector; keep ten recent directories externally.
  Catalog categories own launcher collections with service/terminal kinds.
- date: 2026-10-06, user-confirmed terminal launcher plan.
- consequence: Snapshot directories per dispatch, open Windows Terminal new
  windows, preserve CLI permissions and project filtering. Each tool rejects
  pending duplicates; deliberate subsequent windows are allowed. Handoff does
  not claim Agent readiness, and closing GUI leaves terminals alive. No terminal
  stop/session list. Claude Remote Control was withdrawn; OpenCode Web is todo.
- supersedes: the initial empty Claude/Codex category contents; existing service
  lifecycle and categorized presentation remain authoritative.

## ai-workbench Has A Registered MIT Public Projection

- decision: Publish AnieerLhayK/ai-workbench as public, main, with independent
  projection history and MIT for owned content. Workspace remains authoritative.
- date: 2026-10-06, user-approved first public projection plan.
- reason: Share limited personal helper applications and their maintenance methods.
- consequence: Explicit package allowlist, generated package/path/commit marker,
  no host/private/runtime data, registered aggregate publication only. External
  PRs return to Workspace; Issues welcome feedback without general support promises.
  README links Frame-for-AI-workspace. Credit Pi upstream/use/licenses when actual
  Pi applications are added. No installer is part of this release.

## muti-ai Groups Launchers In Collapsible AI Categories

- decision: Order ChatGPT, Claude, Codex, Hermes, OpenCode in one scrollable Qt
  window; ChatGPT contains Commander and Hermes contains Hermes Bot. Empty
  categories show no launcher. Multiple categories can stay expanded.
- date: 2026-10-06, accepted classification implementation plan.
- consequence: Persist expansion with theme, default ChatGPT/Hermes expanded;
  hidden controllers continue observation. Folding never sends service commands.
- supersedes: the always-visible two-switch presentation below.

## muti-ai Uses One Desktop Entry And Independent Real Controls

- decision: Keep source in ai-workbench; expose one muti-ai desktop entry and
  one Qt window with both tool switches visible. Each Controller owns its own
  state, backed by detached local workers. Closing UI preserves operations.
- date: 2026-10-06, accepted implementation plan and theme-settings amendment.
- reason: Make personal local operation usable before installer/public release.
- consequence: Settings select persisted light/dark theme without a shortcut;
  Commander uses @latest. Process state and connection health stay distinct.
  Archive old desktop entries reversibly after verification. Credentials,
  private local config and runtime data are never part of portable projection.
- supersedes: the initial simulation-only presentation below; the first-stage
  record remains historical. Classification and public projection decisions above
  now define those later stages.

## ai-workbench Starts With Local Simulation And Explicit Export

- decision: Keep ai-workbench source under packages/ai-workbench, use the existing
  Python 3.13.9 / PySide6 6.9.2 runtime and one Qt window with independent
  simulated Commander/Hermes pages. Keep its maintenance skill development-only
  and unexposed. Workspace remains authoritative.
- reason: Verify personal local usability and lifecycle interaction before real
  service control, installers or public distribution.
- date if known: 2026-10-05, user-approved first-stage implementation plan.
- consequence: Use explicit portable export files and a local staging preview;
  exclude this package precisely from Frame. Real adapters, authorization,
  desktop replacements, repository identity and licensing need later decisions.

## Sci-system expands by evidence-bearing stages

Sci-system begins with a package-local scientific presentation contract and one
unexposed development skill, project-showcase-pack. The user owns and
authorized its import from the configured research source; it is adapted for
scientific evidence state and output safety, but has no workspace projection.
Its authorized capability sequence is presentation and reporting, controlled
provenance and intake, processing and analysis, then reproducible automation
and visualization. A later stage requires an explicit design, task record,
fixtures, and authority decision; the current package does not authorize
research-data mutation, network access, or publication.

## Vivado Keeps Domain Ownership Alongside A Future Sci-system Generic Layer

- decision: Keep vivado-experiments-operator as the long-term owner of the
  Vivado-specific experiment flow. Reserve experiment-workflow in Sci-system
  for generic methods extracted later, with possible reuse by the domain package.
- reason: Preserve a useful Vivado workflow while allowing portable scientific
  methods to evolve without duplicating two independently maintained flows.
- date: 2026-10-31, user-confirmed design and implementation request.
- consequence: Register an empty package and a documentation-only generic
  scaffold now. Keep external resources at their existing sources and track
  development in the existing package-development roadmap. Migration and
  generalization acceptance criteria remain for later design; this decision
  establishes no runtime dependency or new execution authority.

## Showcase-Packer is a clean-room native skill

The unversioned, unlicensed research source `project-showcase-pack` is design
inspiration only and is neither migrated nor copied. `skills/internal/content/showcase-packer/`
is independently authored, with a user-confirmed preview-before-build gate and
default exclusion of high-risk material. Its derived output is confined to the
manifest-declared workspace output root and never changes source material.

## Manifest-Declared Workspace Is The Only Source Center

- decision: Treat `workspace_manifest.yaml -> workspace.source_of_truth` as the only source-of-truth workspace.
- reason: Prevent drift between platform projections and editable source.
- date if known: 2026-05-27 baseline governance.
- consequence: Git operations and source edits belong in the manifest-declared workspace root.

## Platform Directories Are Projection Surfaces

- decision: Platform directories declared by `workspace_manifest.yaml -> platform_roots` and `projections[]` are runtime projection surfaces.
- reason: Codex and OpenCode need platform entry points, but those paths should not become independent source roots.
- date if known: 2026-05-27 Git governance.
- consequence: Do not commit or maintain source from platform directories.

## Exposure Does Not Define Role Or Authority

- decision: Separate each skill's role, durable authority, execution mode, and platform exposure.
- reason: A skill may be useful on multiple platforms without changing what it is allowed to do.
- date if known: 2026-06-09 architecture compatibility phase.
- consequence: Agents and scripts must not infer ownership or write permission from the invoking platform or exposure path.

## Legacy Platform Fields Remain Compatibility Aliases

- decision: Keep `skills[].platform` and `skills[].projection_path` temporarily as aliases for the first `exposures[]` entry.
- reason: Existing scripts and external consumers may still depend on the old single-platform shape.
- date if known: 2026-06-09 architecture compatibility phase.
- consequence: New logic uses `exposures[]`; validators ensure legacy aliases stay synchronized until retirement.

## Shared Is Single-Source

- decision: `shared/` is a single protocol source, projected to platforms when needed.
- reason: Copying shared protocols into skills creates protocol drift.
- date if known: manifest established before current governance series.
- consequence: Skills reference shared protocols instead of embedding copies.

## Reports Are Snapshots

- decision: Reports summarize observations and are not source-of-truth documents.
- reason: Reports can become stale after manifest, shared policy, Git, or projection changes.
- date if known: 2026-05-27 report drift governance.
- consequence: If a report conflicts with manifest/shared/current Git, trust the source and regenerate the report.

## Manifest Is Machine-Readable Source Of Truth

- decision: `workspace_manifest.yaml` owns roots, skills, projections, protocols, discovery, failure policy, and portability metadata.
- reason: Centralized registry is safer than scattered path assumptions.
- date if known: manifest exists as workspace source before this context layer.
- consequence: Scripts should read the manifest rather than duplicate path arrays.

## Generator Does Not Maintain Mature Characters

- decision: `character-generator` creates initial scaffolds and generation workflow assets.
- reason: Mature characters accumulate manual evolution that generation templates should not overwrite.
- date if known: reinforced during report drift and runtime loop governance.
- consequence: Existing character repairs go to `character-maintainer`.

## Maintainer Does Not Directly Modify Generator

- decision: `character-maintainer` may record generalization notes but should not directly edit generator templates from one character patch.
- reason: Character-specific fixes can damage future generated characters if promoted too early.
- date if known: runtime loop governance.
- consequence: Generator changes require reviewed generalization evidence.

## Style-Doctor Does Not Apply Patches

- decision: `style-doctor` diagnoses runtime drift and creates diagnosis/handoff records.
- reason: Diagnosis and maintenance are separate responsibilities.
- date if known: runtime loop governance.
- consequence: Patches are accepted/rejected/deferred by `character-maintainer`.

## ZYC Experience Is Not Automatically Generalized

- decision: ZYC-specific runtime lessons default to character-specific.
- reason: ZYC is a mature manually evolved character with special style constraints.
- date if known: runtime loop governance.
- consequence: Generator promotion requires a maintainer-approved generalization note.

## Git Tracks Workspace, Not Platform Roots

- decision: Git baseline belongs to the manifest-declared workspace root; platform `.git` metadata is not primary.
- reason: Avoid competing histories and source confusion.
- date if known: 2026-05-27 Git governance.
- consequence: No live `.git.disabled-*` projection metadata remains. Historical
  reports may retain the old name, but registered publishers and manifest
  projections define current Git boundaries.

## Package Protocols And Asset Catalogs Have Separate Ownership

- decision: Validate each package's protocol manifest against a generic protocol schema and a declared domain profile; keep package-owned skills/tools in its separate package catalog.
- reason: Protocol consumers should not have to interpret asset inventory fields, while package owners still need auditable lifecycle state.
- date if known: 2026-09-25 Workspace skill taxonomy migration, superseding the 2026-08-30 combined inventory decision.
- consequence: `protocol_manifest.json` contains protocol data only; `package_manifest.json` owns package skill/tool inventory and registration status.

## Skill Registration Is Owned By Local Catalogs

- decision: Keep only catalog roots and package declarations in the root manifest; store standalone registrations in category registries and package-owned skill/tool records in each package's `package_manifest.json`. A single loader aggregates registered skills into the runtime `skills[]` view.
- reason: The root manifest had become a coordination bottleneck. Local ownership lowers contention while preserving one compatibility contract for runtime consumers and keeping package protocols focused on protocols.
- date if known: 2026-09-25 Workspace skill taxonomy migration.
- consequence: New consumers must use `scripts.workspace.manifest_loader`; do not scan catalog directories or restore per-skill root registrations. Category changes require a planned path/reference migration and an effective-registration parity check.

## Runtime-Loop History Is Audited Read-Only

- decision: Validate runtime-loop IDs, links, ledgers, states, and evidence but
  never auto-repair historical packets or ledgers.
- reason: Historical audit records must remain reviewable and must not be
  silently rewritten by a health check.
- date if known: 2026-08-30 workspace optimization batch 2.
- consequence: malformed, duplicate, broken, or inconsistent records are
  errors; unledgered history is a warning and strict mode exits 2.

## Task Routing Stays Declarative

- decision: Keep task routing in the task registry and resolve only registered
  context, scope, validation, and tool policy. Do not maintain a second prompt
  registry or inject task-specific prompt frames. Put durable behavior in the
  owning `packages/` or `skills/` instructions; keep `USAGE_GUIDES/` for platform
  loading, workspace CLI onboarding, and the three published template guides.
- reason: The prompt registry duplicated task and skill guidance, expanded the
  resolver/CLI surface, and created another path inventory to maintain.
- date if known: 2026-09-27 USAGE_GUIDES simplification.
- consequence: Retire prompt list/show and prompt-token reporting. The former
  knowledge lookup recommendation was superseded on 2026-09-29; use
  `workspace task list`, then resolve one exact task id.

## Full-Drive Discovery Is Forbidden

- decision: Bootstrap discovery is bounded upward from a known start path.
- reason: Full-drive scans are slow, unsafe, and can bind the project to unrelated folders.
- date if known: manifest portability/bootstrap discovery phase.
- consequence: Use `scripts/workspace/bootstrap_workspace.py` and manifest discovery policy.

## Agent Review Must Stay Independent

- decision: User judgment decides subjective style fit, but agent review must independently flag engineering and safety risk.
- reason: A character output can feel appealing while still drifting facts, overfitting motifs, weakening privacy boundaries, or generalizing a character-specific trick too early.
- date if known: 2026-06-04 ZYC validation case review.
- consequence: Validation notes should separate user aesthetic judgment from agent checks and record disagreement when needed.

## Script Implementations Live In Responsibility Packages

- decision: Keep script implementations in responsibility packages under
  `scripts/workspace/`, `scripts/validation/`, `scripts/publishing/`,
  `scripts/platform/`, and `scripts/reporting/`.
- reason: The root scripts directory had high coupling and repeated path and
  subprocess setup, while existing callers depend on legacy command and import
  paths.
- date if known: 2026-07-16 scripts governance migration.
- superseded: The root compatibility adapters were retired on 2026-07-27 by
  commit `3527b27`; no legacy root command or import adapter is maintained.
- consequence: Internal code imports package implementations and shared runtime
  helpers. `scripts/` remains a Python package marker, and tests mirror package
  domains under `scripts/tests/`.

## README Layers Are Navigation, Not Parallel Authority

- decision: Keep root README and section READMEs as concise navigation and
  contracts, while placing volatile facts in the manifest, shared policy, live
  status, or generated reports that own them.
- reason: Repeating paths, platform details, and maintenance procedures across
  bilingual READMEs causes drift and consumes startup context.
- date if known: 2026-07-16 README governance pass.
- consequence: Existing `README.zh-CN.md` companions are synchronized
  semantically; missing companions remain documented exceptions rather than
  automatic new files. Platform projections are not edited as source.

## Public Projection README Content Follows Publisher Boundaries

- decision: Map README facts to public repositories only through the registered
  publisher for that repository.
- reason: Frame and Chatty Ch System expose different
  source surfaces and must not become copies of the private workspace.
- date if known: 2026-07-16 README governance pass.
- consequence: Generated public README templates and package-facing README
  content stay aligned with their publisher; root workspace documentation is
  not copied wholesale into every remote.

## PLAN Records Do Not Authorize Execution

- decision: Keep local PLAN records beside task outcome records as optional prospective-work coordination; PLANs never grant authority and may link to a TASK only when execution starts.
- reason: Open work can outlive a Git baseline and must not silently gain workspace or external write authority.
- date if known: 2026-09-01 local tracker migration; persistence scope reviewed 2026-09-30.
- consequence: PLAN mutation and execution each require their own active TASK record; claims only coordinate ownership and expire after 24 hours. Cross-session MAP persistence is retired; Wayfinder is conversation-only.

## Remote-Only Repositories Use A Separate Registry And Explicit Retirement Gate

- decision: Record remote-only repositories separately from local project and
  launcher registries; expose their retirement workflow only to Codex through
  explicit `$kill-for-remote` invocation.
- reason: A nonexistent checkout cannot be a launch root, and deleting an
  external source tree needs stronger identity, confirmation, and audit gates
  than ordinary workspace maintenance.
- date if known: 2026-09-03 remote-only repository workflow.
- consequence: `pending_retirement` remains non-authorizing; an approved
  `cleanup_migration` run must pass a fresh GitHub audit and exact ID/path
  confirmation before the checkout is sent to the Windows Recycle Bin.

## Shared Development And Standing Delivery Authority

- decision: All agents develop concurrently on dev, including coordinated same-file edits; complete validated and reviewed batches fast-forward to main. Ordinary commits, dev/main pushes and registered publication have standing user authorization.
- reason: Agent-specific branches imposed synchronization overhead without matching task boundaries. Shared development retains parallel editing; sessions coordinate overlapping work and serialize Git mutations.
- date if known: 2026-09-08, explicitly confirmed by the user.
- consequence: Preserve capability scopes; stop on unfinished batches, stale evidence, divergence, conflicts or failed delivery. Retire codex/claude refs only after ancestry and worktree checks.

## Branches And Worktrees Are Reused By Default

- decision: Workspace-managed repository work starts from its configured collaboration branch and reuses a suitable existing worktree. New worktrees require a mandatory isolation workflow, an unavailable safe checkout for the required operation, a workspace that cannot safely contain the work after coordination, or an explicit user request. A worktree need does not itself authorize a new branch; branch creation is justified separately by the user, target repository rules, or a workflow requiring an independent commit line.
- reason: Per-task branches and checkouts add maintenance and coordination cost. Reuse keeps ordinary work on established collaboration lines while preserving isolation for workflows that require it.
- date if known: 2026-09-23, user-confirmed Git workflow rule.
- consequence: Reuse a suitable main checkout for integration; create one only when unavailable and keep using it. Target repository instructions take precedence over this Workspace default. Record the reason for each newly created branch or worktree.

## Claude LiteLLM Routes Are Locally Managed

- decision: Manage Claude Code-facing LiteLLM routes through the local interactive route manager; retain provider credentials only in Claude `settings.json -> env` and reference them from LiteLLM YAML as `os.environ/<VARIABLE>`.
- reason: A logical route decouples Claude Code selection from provider model IDs, while centralizing credential handling, backups, compatibility slots, and rollback.
- date if known: 2026-09-13 Claude LiteLLM V4.1 Flash migration.
- consequence: Add, update, remove, or reassign routes through `Configure-ClaudeLiteLLM.ps1`; do not place a literal provider credential in `litellm-config.yaml`.

## DeepSeek Harness Uses A Two-Phase, Default-Deny Promotion Path

- status: Historical Web-pilot decision; the 2026-10-09 Desktop transition retires
  that launch path and does not carry forward its temporary authority. The
  2026-11-12 shared-runtime-guard decision supersedes its `record_producer`
  registration; retained as history.
- decision: Keep DeepSeek Harness registered as `record_producer`; permit only
  a separately leased, at-most-24-hour `structural_write` pilot in an isolated
  worktree, protected by the local Cordis governance adapter.
- reason: Structural capability needs runtime enforcement, a narrow scope, and
  verifiable evidence; prompts, dynamic plugins, and broad tool permissions are
  not a security boundary.
- date if known: 2026-09-15 controlled-pilot implementation.
- consequence: Pin DSH and adapter versions, use local JSONL only, deny web,
  MCP, dynamic Cordis, subagents, remote Git, credential tools, and telemetry
  export. A separate reviewed TASK is required for permanent promotion.

## DeepSeek Workspace Access Uses The Shared Runtime Guard

- decision: Retire the dedicated guarded SDK identity and transport. Register
  Desktop (`deepseek-harness`) and headless CLI (`deepseek-harness-cli`)
  separately as `structural_maintainer`, with both using the shared DSH host
  guard and Workspace TASK, path and Git checks. Preserve explicit acting-Skill
  binding for package skills.
- reason: Users need the normal Desktop and terminal entry points to share
  current Workspace capabilities while keeping each DSH session attributable
  and all writes and Git delivery behind Workspace policy.
- consequence: No `deepseek-harness-workspace` SDK compatibility route remains.
  New DSH host tools default to deny until classified; the shared guard fails
  closed when identity, TASK, path, or Git preflight checks are unavailable.
- date if known: 2026-11-12; supersedes the 2026-11-08 dedicated SDK decision.

## DeepSeek Harness Uses Official Desktop With Fresh Product Data

- decision: Replace the independent Web/browser launch chain with the official
  Windows Desktop release. Start with a fresh managed Harness home; permanently
  remove the four user-confirmed old Web data/log targets without migration or
  another data backup, only after native Desktop startup is verified.
- reason: The user no longer needs the Web experience or its history and prefers
  the official native application over browser-launch workarounds.
- date if known: 2026-10-09, confirmed plan and explicit implementation request.
- consequence: Preserve source worktrees and shared caches. Desktop's internal
  Host is not a retired standalone Web service. Keep the registered
  `record_producer` role; neither a native UI nor registration prose grants
  Workspace tool-write authority. Prior host-policy denials remain binding.

## Codex Owns Core Governance; Claude Retains Development Delivery

- decision: Codex owns core governance. Claude is a development maintainer and can independently deliver ordinary batches. A mixed governance batch requires Codex or explicit user approval bound to source and target commits; approval permits integration and registered publication, not governance editing. Claude is no longer a structural reviewer or lease issuer.
- reason: Preserve ordinary development autonomy while removing equal governance authority. One shared authorization interface keeps runtime, workflow and delivery decisions consistent.
- date if known: 2026-10-02, user-confirmed specification PLAN-20261002-001.
- consequence: Protect core controls before ordinary path rules; deny unclassified writes; retain owned TASK and whole-batch checks. Retire both project CLAUDE.md imports only after npm upgrade and fresh root/nested AGENTS.md loading verification. This is cooperative workflow enforcement, not hostile-process isolation.

## Chatty Owns Corpus Preparation And Its Portable Public Toolchain

- decision: Include the QQ raw material filter in Chatty Ch System. Keep portable
  generation, content contract, checker, documentation, CI and tests in
  character-system/distribution/public-projection. Workspace remains the sole
  owner of host paths, remote registration, TASK authorization and synchronization.
- reason: Corpus preparation is a stage of the same character engineering system;
  separate public publishers duplicated maintenance without independent source ownership.
- date if known: 2026-10-05, user-confirmed and implementation-authorized plan.
- consequence: Preserve filter package and CLI identities and local data defaults
  through host configuration. Review and convert JSONL before generator handoff.
  Retire the separate filter publisher and annotate/archive its remote after Chatty
  validation, preserving all history, branches and contributions; do not delete it.
  Bilingual documentation incorporates useful ideas from both unmerged README PRs
  with attribution, without making remote changes authoritative.

## e-Chatter Uses Local Libraries And Application-Owned Revisions

- decision: Implement e-Chatter first in ai-workbench as an independently
  distributable Windows desktop application. Each user supplies their own Codex
  login and local character data. Bundle adapted engineering skills, not personal
  characters or a character-system runtime dependency.
- reason: Local ownership supports portable distribution while preserving the
  existing Codex account flow. A hosted multi-user service and account-synced
  library would require different storage and authorization contracts.
- date if known: 2026-10-17, user-approved implementation specification.
- consequence: Imported originals remain read-only; edits occur in task staging
  and are accepted as new application-owned versions. Diagnostics and handoffs
  live under application data. Future migration into character-system must resolve
  resource ownership separately. Saved revisions require subsequent trials before
  claiming improved character behavior.

## Writer A Connectivity Test Artifact Is Retired

- decision: Retire the generated `characters/writerA/` artifact and set the existing
  generator `configs/writerA.json` to `enabled: false`. Keep original corpus,
  example configuration and synthetic tests; Writer A labels there remain examples.
- date: 2026-10-22, user-confirmed character cleanup plan.
- reason: This was a connectivity-test output, not a maintained runtime character.
- consequence: Batch generation skips it. Do not recreate or expose it as a
  maintained character without a new explicit request. This retirement does not
  change ZYC/ZF style, generator scripts/templates or e-Chatter distributions.

## e-Diary Owns Manual Style Snapshots And Delayed Evidence

- decision: Keep user-style as an immutable private snapshot under application data,
  updated only by explicit manual sync; retain upstream identity and legacy source configuration.
- date: 2026-10-22, user-approved PLAN-20261022-001.
- reason: Generation must remain reproducible without live external skill dependencies
  or downstream maintenance in character-system.
- consequence: Ordinary-directory registration establishes a background-only content
  baseline. Later adopted changes belong to the current successful work report, with
  earlier activity dates disclosed rather than inferred from file modification time.
  Comparison reports retain originals and consume no coverage. Historical generated
  reports cannot independently prove facts; personal experience follows self-report.
  Saved entries retain retryable coverage bookkeeping independently of generation.
  The user accepted the actual comparison reports before Cover It was extracted.
  Cover It is a private, explicitly invoked, application-independent writing skill;
  inference scope belongs to each caller, rather than inheriting e-Diary privileges.

## Shared Expression Has One Editable Source

- decision: Speaking Like A MAN owns the shared expression reference; active
  consumers read it without invoking the full explicit-only skill. Existing
  exporters bundle generated reference copies, never separately maintained rules.
- reason: Reuse meaning/evidence discipline without imposing report-like directness
  on character voices or making standalone consumers install the complete skill.
- date if known: 2026-10-29.
- consequence: Build checks require complete, matching copies and local links;
  runtime read failures disclose the gap once and retain the consumer's own rules.
  Doctor remains character-only and advisory; maintenance/generalization ownership
  is unchanged. Only approved expression lessons enter the shared source.

## DeepSeek Desktop Promotion Requires Verified Mediation

- status: Owner-approved direction; implementation and Desktop validation pending.
- decision: Prefer DeepSeek Desktop for ordinary project maintenance only after
  its tool, terminal and plugin write paths are proven to enforce the active
  TASK and scoped authority. If verification fails, retain the current Desktop
  limits and use the existing guarded SDK for approved writes.
- reason: Tool discovery, instructions and process-local plugins cannot alone
  prove that every host-level write is mediated.
- consequence: The owner-approved DSH skill candidate catalog is a discovery
  input, not a grant. DSH-private memory may propose changes to Workspace memory;
  core governance, authoritative memory, main integration and publication remain
  separately authorized. Plugin and harness updates must not silently enlarge
  permissions or change active rules before the required review.

## Retire The DSH Host Workspace Guard

- decision: Retire the `workspace-kit` host authorization guard from both DSH
  profiles and remove `scripts/platform/dsh_workspace_kit/` and its test from
  HEAD. Keep the TASK rule in `AGENTS.md` and the profile methodology; rely on
  `workspace records`, `changes verify` and `workflow check` at commit and push.
  The source stays in Git history as the rollback path.
- date: 2026-11-13, user-approved retirement; TASK-20261112-033.
- reason: The guard failed closed on its own allowlist and root policy. Its tool allowlist
  admitted only its TASK/external tools and a short safe list, so every other
  host tool (memory, todo, subagent, job control, session tools) was denied, and
  shell commands required an active TASK plus a narrow command allowlist. An
  earlier revision omitted even its own TASK tools and deadlocked sessions that
  had no TASK. Its fixed workspace root blocked work in other directories (for
  example a Vivado project or an external course PDF), and the lease-backed
  external-write path added a second permission system on top of the DSH
  sandbox.
- consequence: DSH filesystem access is bounded by the selected permission preset
  again; the removed guard no longer enforces pre-write TASK binding or Git
  force-push limits, so those remain written rules reviewed at commit time.
  `workspace_task_*` and `workspace_external_*` tools no longer exist. Restoring
  the guard requires reverting the retirement commit, not just re-enabling a
  profile row.

## OpenCode Is Retired With Minimal Data Archive

- decision: Retire OpenCode completely from the Workspace and host machine, removing its agent registration, manifest platform/session roots, projections, runtime governance plugin, CLI installation, C-drive junctions, credentials, caches, and migration backups, while retaining only a minimal archive (`opencode.db` after WAL checkpoint, `prompt-history.jsonl`, and `opencode.json`) at `${DATA_ROOT}/opencode\archive\`.
- reason: The owner no longer uses OpenCode and requested full de-registration plus minimal data retention in an isolated `retire/opencode` worktree.
- date if known: 2026-12-17 (`TASK-20261216-004`).
- consequence: `opencode` is unregistered and denied by `agent_governance`; `validate_manifest`, `workspace_health`, `session_continuity`, `zyc-toolkit`, `character-generator`, and `ai-workbench` no longer carry active OpenCode registrations or dependencies.

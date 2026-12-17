# Agent Governance Policy

This policy separates access to skills from authority over the workspace.
Discovering or invoking a skill never grants permission to register that skill,
edit workspace structure, or change a platform projection.

## Surface Classification

| Surface | Examples | Required capability |
| --- | --- | --- |
| Platform projection | `.claude/skills/`, manifest platform roots, registered public projections | `platform_write` |
| Proposal record | `reports/agent-requests/` | `proposal_write` |
| Runtime record | diagnosis, handoff, approved runtime-loop records | `record_write` |
| Generated snapshot | `reports/current/` | `report_write` |
| Skill source | `skills/`, package runtime and engineering source | `source_write` |
| Core governance | instructions, authority and scope rules, guards, integration and publishing controls | `structural_write` |
| Development source | ordinary tools, skills, tests and usage documentation | `source_write` |
| Workflow records | TASK, PLAN and task ledger | `record_write` |
| Private todo | Ordinary Markdown files directly under manifest `runtime_roots.workspace_private/todo`; agent instructions excluded | `record_write` |

The ordered machine-readable form is `shared/governance/agent_governance.yaml`.
Core controls match before ordinary directories, including nested instruction files.
Mixed files stay protected; unclassified paths require structural authority.
Claude does not issue leases, review structural change requests, or perform
delivery/publication. Delivery approval is separate from editing authority; use
the Git integration policy.

All runtime adapters use the shared authorization interface. In-workspace active
agents with `record_write` and existing `PROJECT_CONTEXT/todo` write authority may
maintain direct private-todo Markdown files without a TASK; this does not
authorize their linked work or override skill authority. Other paths, nested paths and external targets retain their existing
checks. Claude native writes resolve an owned TASK by Claude session ID (or an explicit matching prelaunch
selection) and check its scope before writing. Shell execution requires an owned
TASK except for simple read-only commands and task creation; successful TASKs
permit only the finite audit-close commands and exact audit paths;
whole-batch workflow checks catch writes made through interpreters. These are
cooperative workflow controls, not isolation against hostile same-account processes.

`reports/agent-requests/` is a durable proposal surface and may be empty when
there are no pending requests. `reports/agent-experiments/<agent-id>/` is an
opt-in, bounded testing surface created only when a real experiment begins.
Neither surface is a current snapshot collection. Historical Hermes diagnostics belong under
`PROJECT_CONTEXT/reports/history/hermes/`.

### Managed Public Publishers

The public projections in `managed_platform_publishers` are not generic
external-environment writes. Each is a
registered platform projection with exactly one publisher script, disposable
staging path, and approved Git remote URL. Every publisher invocation must satisfy
all of the following before it creates a checkout, commits, or sends data:

1. the staging path and remote URL exactly match its declared publisher;
2. the invoking agent has scoped `platform_write`, or `delivery` with an owned
   TASK and the exact clean, integrated batch review and governance approval;
3. an active task record declares `external_write` for the external release;
4. the publisher's normal projection checks pass.

Custom staging paths or remote URLs are rejected by the managed publishers;
use a separate inspection workflow when a temporary local copy is needed. They
cannot be used to bypass the registered publication target.

After an applicable workspace source change is fast-forwarded to `main`, the
maintainer must invoke `scripts/publishing/sync_public_projections.py --push` with an
active `external_write` record. That orchestrator discovers every registered
publisher from `managed_platform_publishers`, so adding a future projection to
the registry automatically adds it to the required synchronization step. It
always regenerates and verifies each selected projection; a clean projection
simply produces no remote commit. Direct edits to public checkouts remain
forbidden.

Concrete identities do not live in that policy. They live in
`shared/governance/agent_registry.yaml`, which records status, registration type, aliases,
host classification, exact scopes, platform references, storage boundaries,
and lifecycle review data.

```text
Agent Registration Contract
-> capability and surface policy
-> manifest-backed platform verification
-> runtime access check
```

## Default Agent Classes

| Agent class | Default agents | Allowed durable effects |
| --- | --- | --- |
| Structural maintainer | Codex, DeepSeek Harness, DeepSeek Harness CLI, Google Antigravity (App, IDE, VS Code, CLI) | Records, source, core governance and reviewed platform deployment |
| Development maintainer | (reserved role) | Ordinary source and records, reviewed delivery through registered publishers |
| Basic developer | Claude Code | Scoped development source (`packages/**`, `skills/**`) and task/proposal records only; no delivery, push, or publication |
| Record producer | Hermes | Scoped diagnosis, handoff, agent report, and change request records |
| Consumer | Doubao Desktop (bounded office/presentation); unregistered agents | Read, temporary invocation, and change requests only (Doubao has `inherit_role: false`, `allow: []`) |

DeepSeek Harness and DeepSeek Harness CLI are registered as structural maintainers
for ordinary source, records and reviewed delivery, bounded by their selected
host permission presets and Workspace CLI checks (`workspace-kit` host guard
retired on 2026-11-13). Core-governance edits and approvals remain Codex or
explicit user authority, as required by AGENTS.md and the Git integration policy.

Agent identity does not replace a skill's own role and authority. For example,
Hermes may invoke `style-doctor` and write a diagnosis in the declared runtime
record scope, but it may not edit the doctor source or register a missing
projection.

### Hermes private skill approval

Workspace registrations and their projections remain read-only to Hermes,
including aliases, junction targets and attempts to shadow registered names.
Outside those registrations, the owner permits Hermes to maintain only its
own explicitly identified private skills through native per-change approval.
This external operation does not expand the Workspace `record_producer` role.
Generic file and executable tools cannot write the skill loading surface.

Foreground work may suggest a change when it has clear reusable value. The
owner agrees to preparation, reviews the exact native pending diff, and
approves one identifier. Background reviews cannot prepare skill drafts;
memory behavior is unchanged. The host adapter binds pending contents to the
target and baseline, rechecks native resolution before applying, and requires
native rollback evidence. Missing adapters, stale reviews and uncertain
ownership deny writes. The deployment rollback restores service with skill
and executable write tools disabled, never the former automatic skill policy.

For review commands, deployment validation and safe rollback, read
[the Hermes skill approval guide](../../USAGE_GUIDES/QUICK_START/hermes_skill_approval.md).

## Registration Lifecycle

Supported states are:

```text
proposed -> testing -> active -> suspended | retired
```

- `proposed` is always effective Consumer access.
- `testing` requires explicit capabilities, exact paths, and an expiry. It
  cannot inherit a whole role or obtain structural/platform write authority.
- `active` requires a valid identity contract, owner, review timestamp, policy
  role, platform references, and clean validation.
- `suspended` and `retired` are effective Consumer access and may not retain
  active lease references.
- Invalid or incomplete registrations degrade to Consumer. Missing values never
  expand authority.

Registration status is not identity proof. The registry is a reviewed local
contract; the current CLI cannot cryptographically prove which model or process
is invoking it.

## Platform Adapters And Candidates

Hermes retains the `record_producer` role, with Hermes hooks enforcing its
registered workspace boundaries.

DeepSeek Harness uses the official Desktop application with a fresh managed home.
Its old independent Web/browser entry and workspace-pilot adapter are retired.
Desktop still requires its own internal local Host; that component is not the
retired Web service. DSH Desktop (`deepseek-harness`) and the headless CLI
(`deepseek-harness-cli`) now have separate `structural_maintainer` registrations
so TASK ownership records which entry acted. Their effective Workspace
capabilities match Codex, while write authority still follows the shared TASK,
path, and agent checks; on DSH those checks run through the Workspace CLI at
commit and push, and the host sandbox supplies the project boundary.

DSH uses the DSH permission preset for filesystem isolation and the ordinary
Workspace CLI checks for authority. A session inspects Git status, resolves the
task route, creates its TASK with `workspace records start`, runs the routed
validation, and finalizes the record; `changes verify` and `workflow check` still
review the batch before commit and push. The Desktop profile defaults new
sessions to `workspace-write-quiet`; the headless launcher uses
`workspace-write` and grants Git metadata only through the Workspace `.git`
directory. Neither permission preset grants Workspace authority by itself. The
former host-level `workspace-kit` tool guard was retired on 2026-11-13: its
allowlist denied most host tools and its fixed workspace root blocked work
outside the Workspace; its source remains in Git history and no runtime guard
is installed.

DSH creates, inspects, updates, validates and finalizes its own TASK through the
Workspace CLI. Another session's TASK stays read-only. Mainline integration requires
the registered merge preflight and audit-close evidence; it cannot substitute
for an independent Standards and Spec review. Registered public publishers
still require their separate `external_write` authorization and publisher
checks.

The former `deepseek-harness-workspace` SDK identity and transport are retired.
DeepSeek Desktop and CLI use their separately registered identities. Do not
restore the old bridge as a compatibility path; any new host entry must use the
current registry, TASK, path and Git controls.

Filesystem access is bounded by the selected DSH permission preset, not by a host
tool guard. Direct or unregistered SDK launches are unsupported Workspace entry
points and receive no Workspace write authority. These checks do not authenticate
the operating-system user or protect against a concurrently privileged process
changing filesystem state.

Google Antigravity registers four `structural_maintainer` entry points
(`antigravity-app`, `antigravity-ide`, `antigravity-vscode`, `antigravity-cli`)
so TASK ownership records which entry acted. Native tools are bounded by the
Antigravity host sandbox and verified by the ordinary Workspace CLI checks
(`records start`, `workflow check`, `merge`) at commit and integration, while
`scripts/workspace/governance/antigravity_writer.py` remains available as an
optional loopback MCP guardrail for restricted launches (an ordinary-token CLI
copy has no OS-level write isolation without a dedicated restricted launch).
Its home, roaming, and IDE extension data live under the external data root
recorded in `shared/governance/agent_registry.yaml`.

## External Workspace Task Bridge

An active registered agent working from a different workspace may modify this
workspace only after it invokes `workspace records external-start` against this
workspace, declares its absolute client root, and exports the returned record
ID to its write adapter. It must use the ordinary `workspace agent check` for
each target path with the same `--external-client-root`; that check rejects a
record whose external origin, agent, or client root does not match. The bridge
records attribution and does not expand the agent's capabilities or path scope.

Before finalization, the same originating agent may call `workspace records
report-usage` with its host's explicit usage payload. The command accepts only
an active external-origin record, verifies the registered actor matches the
record origin, and writes `tokens.actual` and optional `currency_cost` while
the record is active. Provider credentials, transcripts, and arbitrary
external filesystem access remain outside this interface; a telemetry file must
be inside the declared external client root. Agent registration is a local
identity contract, not cryptographic proof of the invoking process.

## Missing Registration

When an agent cannot discover a needed skill:

1. It may temporarily read or invoke an explicitly supplied skill when the
   invoking platform supports that operation.
2. It must not edit `workspace_manifest.yaml`, platform roots, junctions, or
   workspace policies to make the registration permanent.
3. It should create a change request with:

   ```powershell
   workspace agent request --agent <agent> --mode review_only `
     --summary "<why registration is needed>" `
     --path workspace_manifest.yaml
   ```

4. Codex or the user reviews and performs the structural change.

## Temporary Leases

Temporary authority is represented by an external lease file, not a tracked
workspace registration. Lease files belong under the configured external lease
store and must include:

- agent identity;
- issuer and approval;
- exact capabilities and path scopes;
- start and expiry timestamps;
- isolation mode;
- status.

`structural_write` leases require an isolated worktree. A branch name alone is
not isolation because it still changes the current working tree.

Validate a proposed lease before use:

```powershell
workspace agent lease validate <lease-file>
```

Expired lease JSON files in the external lease store confer zero runtime
authority once `expires_at` passes and are retained as read-only audit history
by default. Periodic governance audits must verify that zero unintended active
leases remain, and may archive or prune expired lease files only under an
explicitly approved external cleanup task—never automatically during audits.

`workspace agent lease issue` creates a lease after explicit user approval of
the capability, exact paths, duration and purpose. Record the current session
and the user's approval text in the command. The command checks the active
TASK owner, session, scope, capability and lease policy; its approval text is
an operator attestation, not independent proof of the conversation. Never
invent approval or treat running the command as user approval. Issue one
capability per lease. Structural leases must name a registered isolated
worktree and its branch. Use `workspace agent lease revoke` with the same
TASK, session and agent to close a lease. Repeated revocation is safe.
Task-mediated authorization checks leases carrying TASK/session bindings
against the active TASK and its owner session. Legacy leases carrying neither
binding retain their existing validation behavior. External-origin TASKs do
not record a session, so their checks bind the lease to the TASK only.
Codex issues leases. When the recipient is another agent, the command also
requires an active Codex-owned issuer TASK and its session; the recipient's
TASK and session are checked separately. An external-origin TASK also requires its registered client root;
its supplied session is recorded as an attestation because external-start
does not record a session. External-origin records cannot issue leases for
external writes: use a separately registered Codex-owned workspace TASK with
`external_write` for that purpose.
For the owner-approved Workspace private-data migration, the dedicated
`workspace_private_data_migration` TASK may request `--private-git-tree` for
`environment_write` to the manifest-declared private repository's `.git`
directory. This is limited to Codex, the exact metadata tree, an active matching
TASK/session and at most one hour. It does not authorize worktree data, remotes,
other repositories or history rewriting; those remain separately scoped. The
lease rejects traversal and paths resolving outside the metadata tree.
For a user-approved `disk-scan-reporter` cleanup batch, Codex may automatically
start a `cleanup_migration` TASK and issue an `environment_write` lease for
only the exact approved targets, valid for at most one hour. Bind each target
as `cleanup-target-N=<absolute-path>` and bind the approved plan digest as
`cleanup-plan=<sha256>`. The cleanup adapter validates the TASK, acting skill,
plan, agent and lease before every action, and revokes the lease and finalizes
the TASK on success or failure. These target bindings add scope only to an
external write using this acting skill and a validated cleanup lease; they do
not grant capability or authorize a different action. No additional human
registration or chat is needed. This exception does not grant automatic
cleanup on a later scheduled run, except for the narrowly scoped 30-day
disk-scan report-retention policy in
`skills/internal/governance/disk-scan-reporter/references/cleanup.md`. That exception
still requires the dedicated TASK route, active lease, exact report-root scope,
strict generated-report filename checks and per-file authorization checks.

## Change Risk And Worktree Guidance

Change risk is derived from the machine-readable `change_risk_policy` and
existing `surface_classes` in `shared/governance/agent_governance.yaml`. Do not maintain a
second path list in this document.

A high-risk path remains editable by an agent with the required capability when the resolved
task declares it and routed validation passes. Explicit user confirmation is
still required for destructive or externally visible operations outside the
standing Git delivery authority in `git_integration_policy.md`, such as Skill
deletion or movement, platform projection changes, large moves, external data
migration, bulk cleanup, or Git history rewriting.

`worktree_recommended` is advisory for ordinary maintainers. Use it for
projection changes, Skill moves/deletes, large migrations, concurrent work, or
experiments that could pollute the current tree. A temporary
`structural_write` lease remains the one case where isolation is mandatory.

## Runtime Enforcement

Registration and Skill prose are policy inputs, not enforcement by themselves.
A platform that can mutate files must connect its tool dispatcher to
`workspace agent check` or an equivalent in-process authorization call before
the write occurs.

DSH Desktop and the headless CLI are the recorded exception. Their in-process
tool-dispatcher guard failed closed on its own allowlist and fixed root, and was retired on
2026-11-13 with the owner's explicit approval, so on that host the Workspace CLI
checks run at commit and push and the selected permission preset bounds the
filesystem. This is an accepted reduction for one host, not a precedent: any
other platform, or a re-enabled DSH guard, must satisfy the requirement above
before it is treated as a governed entry point.

Native project permissions and MCP root restrictions should narrow the surface
before the shared authorization check. They are defense in depth, not a
replacement for Agent and acting-Skill authority.

Effective write authority is the intersection of:

1. an active task outcome record whose declared operation matches the target
   (`workspace_write` or `external_write`; managed external publishers retain
   `external_write` for release audit);
2. the resolved task write scope;
3. the Agent capability and path scope;
4. the acting Skill execution mode, when a Skill is active;
5. an optional valid lease;
6. the platform tool boundary.

Any DENY blocks the tool before mutation. `workspace agent check` requires
`--record-id` for writes and chooses the matching registration operation from
the target path. Post-change verification accepts `--agent` and `--skill` so
Git evidence can be checked against the same identity and Skill contracts.
Prompt or memory guidance may explain the route, but it must never be the only
boundary; the DSH exception above is the one recorded acceptance.

## Lifecycle

1. **Request**: the agent writes only a proposal record.
2. **Review**: Codex or the user selects review-only, temporary
   lease, or isolated worktree execution.
3. **Execute**: the agent stays inside the approved capabilities and paths.
4. **Validate**: normal task, test, and Git validation still applies.
5. **Close**: merge or reject the branch; expire and remove the external lease;
   retain only the accepted workspace records and Git history.

Inspect registrations with:

```powershell
workspace agent list
workspace agent show <agent-id>
workspace agent validate <agent-id>
workspace agent doctor <agent-id>
```

These commands inspect and diagnose. They do not activate, suspend, retire,
install, expose, or delete an agent.

## Non-Goals

- This policy does not treat model confidence as authorization.
- It does not make every agent a structural maintainer.
- It does not permit shell or filesystem tools to bypass a denied capability.
- It does not copy skill source into temporary registration directories.

# Agent Onboarding Workflow

- Evidence level: Repeated (validated locally across DeepSeek Harness Desktop/CLI, Doubao Desktop, and Google Antigravity App/IDE/VS Code/CLI)
- Status: active
- Updated: 2026-12-14
- Scope: End-to-end engineering process for introducing, bounding, qualifying, promoting, and governing AI agents in a manifest-driven workspace
- Relationship to policy: Reusable methodology only. Concrete registrations, roles, capabilities, and enforceable boundaries live in `shared/governance/agent_registry.yaml`, `shared/governance/agent_governance.yaml`, and `shared/governance/agent_governance_policy.md`.

## Why A Staged Onboarding Workflow Matters

Introducing a new AI agent touches five independent surfaces:

1. **Identity & attribution**: which runtime entry point acted in TASK records and Git commits.
2. **Storage & runtime footprint**: where user data, caches, roaming state, and IDE extensions live on disk.
3. **Authority & write guardrails**: what files and operations the agent is permitted to modify and how those limits are checked.
4. **Skill & plugin exposure**: which workspace skills or third-party plugins the host can discover and invoke.
5. **Lifecycle & retirement**: how candidate or legacy entry points are promoted, audited, or cleanly retired.

Treating installation or skill visibility as authority collapses these five dimensions and causes recurring failure modes: unattributed edits, user-home disk sprawl, brittle host allowlists, or unreviewed third-party plugins silently mutating workspace assets.

## Staged Onboarding Pipeline

```text
Phase 0: Intake & Positioning
  -> Phase 1: Storage & Runtime Boundary Preparation
  -> Phase 2: Fail-Closed Initial Registration
  -> Phase 3: Guardrail, Skill Exposure & Plugin Qualification
  -> Phase 4: Controlled Verification & Promotion
  -> Phase 5: Ongoing Governance, Retirement & Writeback
```

### Phase 0: Intake & Positioning

Before installing, migrating data, or editing the registry, classify the candidate agent along two axes:

1. **Intended workspace role**:
   - **Maintainer (`structural_maintainer` / `development_maintainer`)**: performs ordinary workspace development, records, validation, and reviewed delivery (e.g., Codex, Claude Code, DSH Desktop/CLI, Antigravity App/IDE/VS Code/CLI).
   - **Scoped record producer (`record_producer`)**: writes only bounded diagnosis, handoff, or request records (e.g., Hermes, OpenCode).
   - **Bounded consumer / office assistant (`consumer`)**: handles presentation, slides, or office-document tasks outside the repository without workspace write or skill-exposure authority (e.g., Doubao Desktop).
2. **Distinct runtime entry points**:
   - Give every distinct host entry point its own registry ID (for example, `deepseek-harness` vs. `deepseek-harness-cli`, or `antigravity-app`, `antigravity-ide`, `antigravity-vscode`, and `antigravity-cli`).
   - Do not merge Desktop, IDE, extension, and CLI entry points under one ID; separate IDs preserve exact TASK ownership and allow entry-specific boundary notes.

**Exit check**: Intended role, entry-point inventory, and non-goals are stated explicitly. If the agent is a pure office/presentation tool, record its material boundary and stop before Phase 3 skill exposure or Phase 4 maintainer promotion.

### Phase 1: Storage & Runtime Boundary Preparation

Keep agent state outside the Git workspace and prevent unbounded user-home growth before daily use:

1. **Declare external roots**: Assign dedicated data, cache, and (where relevant) extension roots under `<external-data-root>/<agent>/`. Never place agent home directories, session databases, or caches inside the workspace repository.
2. **Relocate hardcoded user-home paths safely**: When a desktop or IDE host hardcodes paths under `<user-home>` or `<app-data>`, migrate under an explicit storage task using verified directory junctions (or host configuration flags when supported) and confirm the host restarts cleanly against the relocated roots (applied in Doubao Desktop's two-path junction migration and Antigravity's home/roaming/IDE-extension migration).
3. **Prefer fresh state over legacy inheritance**: When replacing an older Web or pilot wrapper with an official desktop application, initialize a fresh managed home instead of blindly importing legacy sessions, credentials, or unreviewed configuration (applied in the DSH official Desktop transition).
4. **Satisfy OS sandbox prerequisites once**: If the host sandbox relies on OS integrity labels or ACL propagation (for example, Windows Low-integrity label propagation for DSH's `workspace-write` sandbox), document and run a repeatable, verifiable one-time preparation script on new workspace roots before first use.
5. **Do not pre-create unused storage**: Registering a `proposed` candidate does not justify creating external data directories on disk.

**Exit check**: All active storage roots live outside the repository, relocated paths are verified after a full host restart, and no credentials or private corpora were copied into tracked files.

### Phase 2: Fail-Closed Initial Registration

Register the agent in `shared/governance/agent_registry.yaml` using the smallest safe privilege first:

1. Start new or unverified entry points as `proposed` or read-only `consumer` (or short-lived `testing` with explicit capabilities, exact low-risk paths, owner, and expiry). Antigravity's four entry points were first registered with read-only authority before any write promotion.
2. Populate concrete identity metadata: `id`, `display_name`, `aliases`, `host.id`, `host.kind`, `status`, `registration_type`, `role`, `trust_source`, `storage`, `session_store`, and `lifecycle`.
3. For intentionally restricted office/presentation agents (such as Doubao Desktop), set `role: consumer`, `capabilities: {inherit_role: false, allow: []}`, `skill_access: {mode: none, platforms: []}`, and record explicit `usage` fields (`classification`, `purpose`, `material_boundary`, `enforcement`) so intended human-mediated boundaries remain visible.
4. Run `workspace agent validate <agent-id>` and `workspace agent doctor <agent-id>` to confirm fail-closed schema compliance.

**Exit check**: Registry validation passes with zero ambiguity or alias collisions, and missing fields cannot escalate authority.

### Phase 3: Guardrail, Skill Exposure & Plugin Qualification

Configure how the agent discovers skills and how its writes are bounded.

#### 3.1 Skill Exposure (Exposure Is Not Authority)

- Choose `skill_access.mode` explicitly:
  - `none`: no workspace skill surface is exposed (appropriate for pure office agents or hosts that use separate curated discovery pointers).
  - `manifest_exposures`: expose only reviewed skills declared under `platform_roots.<platform>` in `workspace_manifest.yaml` (used for Codex, Claude Code, OpenCode, Hermes, and Antigravity).
- When a host supports default global skill discovery roots, disable unreviewed default roots (`includeDefaultRoots: false` in DSH Desktop) or ensure project-local discovery cannot silently grant workspace mutation authority.
- Keep internal helper skills excluded from user-facing discovery pointers where needed.

#### 3.2 Write Guardrails (Layered, Proportional Controls)

Match the write guardrail to the host's actual runtime architecture instead of forcing one brittle mechanism everywhere:

- **Baseline for sandboxed maintainers (Desktop / IDE / sandboxed CLI)**:
  - Rely on the host's workspace-scoped permission preset / sandbox (e.g., DSH `workspace-write-quiet` / `workspace-write` wrapper; Antigravity host sandbox) for filesystem boundaries, paired with Workspace CLI governance checks (`records start`, `changes verify`, `workflow check`, `merge` preflight) at commit and integration.
  - **Lesson from DSH `workspace-kit` retirement**: Avoid narrow host-level tool-name allowlists that intercept every tool call against a hardcoded workspace root; they break legitimate host tools and block work outside the workspace, eventually forcing retirement.
- **Optional loopback guardrail for restricted or unsandboxed launches**:
  - When an entry point (such as an ordinary-token CLI copy) lacks OS-level write isolation and a task requires strict TASK-bound write mediation, provide an opt-in loopback MCP writer (such as `scripts/workspace/governance/antigravity_writer.py`) verified under an isolated temporary lease, rather than forcing the bridge onto already-sandboxed native apps.
- **Explicit honesty on limits**: Record in `unresolved` what the host sandbox and Workspace CLI checks *do* and *do not* enforce (local registry entries are reviewed contracts, not cryptographic caller attestation or hostile-process isolation).

#### 3.3 Third-Party Plugin & Model-Tool Qualification

When a host supports third-party plugins (observed in DSH Desktop):

1. **Pin and stage before enabling**: Pin exact Git commit / package integrity, install without lifecycle scripts when feasible, and record provenance metadata alongside the staged plugin.
2. **Isolate paths and verify runtime overrides**: Confirm memory and skill directories cannot default into `<user-home>` or write directly into the approved skill catalog. Verify whether persisted runtime settings can override static `false` configuration flags.
3. **Validate the full effective model-tool schema**: Inspect all tools registered across *all* enabled plugins (not only the newly edited one). Ensure every JSON Schema satisfies provider rules (for example, `required` is an array of property names on the containing object schema, never a boolean on an individual property).
4. **Full restart + visible-response smoke test**: Fully quit and restart the host so registrations reload, open a new session, and run a harmless prompt (`"Reply only with OK; do not call tools."`). Pass only when the request succeeds without `INVALID_REQUEST` and visibly renders `OK`.

**Exit check**: Skill discovery matches the manifest/catalog, write guardrails are tested without breaking routine workflows, and any enabled plugin passes schema and live-reload smoke checks.

### Phase 4: Controlled Verification & Promotion

Before promoting an agent from read-only/`testing` to `active` (`permanent`):

1. **Behavioral boundary test**: Exercise both allowed and denied paths, TASK creation/ownership/finalization, and (where applicable) isolated temporary-lease checks and scope-verification tests.
2. **Cleanly retire superseded paths**: When an official entry point replaces a pilot, Web, or SDK bridge (as in DSH's legacy Web service and `deepseek-harness-workspace` SDK bridge), explicitly retire the old entry instead of keeping an unmaintained compatibility fallback.
3. **Promote with review**: Update `shared/governance/agent_registry.yaml` (`status: active`, `registration_type: permanent`, `reviewed_at`, accurate `unresolved` notes) and `shared/governance/agent_governance_policy.md`. Complete independent Standards/Spec review before mainline integration.

**Exit check**: Automated governance/CLI tests pass, independent review receipt is recorded, and legacy entry points are retired.

### Phase 5: Ongoing Governance, Retirement & Writeback

- Revisit `unresolved` entries whenever host versions, sandbox presets, or guardrails change; remove retired guardrails cleanly so no concept residue remains (see `methods/anti_patterns.md`).
- Periodically verify storage boundaries and skill exposure (`workspace agent doctor`, `platform_exposure_audit`).
- When onboarding reveals a reusable pattern, failure mode, or checklist item, write it back to `WORKSPACE_ENGINEERING/` and graduate recurring operational workflows into package-owned rules or skills.

## Comparative Matrix: Local Onboarding Cases

| Dimension | DeepSeek Harness (DSH) | Doubao Desktop (豆包) | Google Antigravity |
| --- | --- | --- | --- |
| **Entry points** | `deepseek-harness` (desktop), `deepseek-harness-cli` (CLI wrapper) | `doubao` (desktop) | `antigravity-app`, `antigravity-ide`, `antigravity-vscode`, `antigravity-cli` |
| **Role & authority** | `structural_maintainer` (ordinary dev/records/delivery; core governance approval stays Codex/user) | `consumer` (`inherit_role: false`, `allow: []`; office & presentation only) | `structural_maintainer` (promoted after read-only initial registration & lease/writer verification) |
| **Storage boundary** | Fresh managed external home + Windows Low-integrity label repair script | External data root via owner-approved two-path NTFS junction migration | External home, roaming/cache, and IDE extensions root via verified NTFS junctions |
| **Skill exposure** | Dedicated curated discovery pointers with `includeDefaultRoots: false`; `skill_access.mode: none` in registry | `skill_access.mode: none` (no workspace skill exposure) | `skill_access.mode: manifest_exposures` via `platform_roots.antigravity` |
| **Write guardrail** | Host permission presets (`workspace-write-quiet` / `workspace-write`) + Workspace CLI checks (`workspace-kit` host guard retired) | Human-mediated input/output selection outside workspace; no desktop file-isolation claim | Host sandbox + Workspace CLI checks; optional loopback MCP writer (`antigravity_writer.py`) for restricted launches |
| **Primary reusable lesson** | Retire brittle host tool-allowlist guards and legacy SDK/Web bridges; validate full plugin tool schemas after full restart | Not every onboarded agent needs write authority or skill exposure; document bounded office usage explicitly | Split multi-surface hosts into separate registry IDs; start read-only, verify isolated lease/writer, then promote |

## Common Anti-Patterns & Limits

- **Equating discovery with authority**: Finding a `SKILL.md` or opening the workspace folder never authorizes manifest edits, projection changes, or governance mutations.
- **Single shared ID for multi-surface hosts**: Combining Desktop, IDE, extension, and CLI under one registry entry hides which surface created a TASK or bypassed a sandbox.
- **Brittle host allowlist guards**: Maintaining a static host-side tool allowlist locked to one directory breaks legitimate multi-project use and creates maintenance drag; prefer host sandboxes plus strict commit/integration scope checks, reserving loopback writers for opt-in restricted launches.
- **Keeping retired bridges as fallbacks**: Leaving obsolete Web wrappers or SDK adapters enabled creates unmonitored write paths.
- **Overstating local enforcement**: Local YAML registries, cooperative CLI checks, and junction-based storage relocation do not provide cryptographic caller authentication or kernel-level isolation against a hostile same-account process.

## Provenance

```yaml
origin_type: local_experience
source_title: Local onboarding of DeepSeek Harness, Doubao Desktop, and Google Antigravity
source_url: null
author_or_project: agent-ecosystem-workspace
license_or_usage_note: Internal workspace methodology sanitized for general sharing
accessed_at: 2026-12-13
adaptation: Synthesized staged workflow and comparative matrix from reviewed governance policies, registry history, and local evidence
local_validation: repeated
applicability: Multi-agent workspaces separating identity, storage, skill exposure, and write authority
known_limits: Validated on Windows hosts with local CLI governance; OS-specific junction and integrity-label steps require platform equivalents on macOS/Linux
```

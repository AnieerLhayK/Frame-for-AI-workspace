# Antigravity–Codex Bridge Protocol

This protocol defines lightweight calling conventions, single-session continuity rules, governance protection, and two-sided quota/rate-limit recovery procedures for the local stdio MCP bridge (`scripts/mcp/codex_bridge/`).

It intentionally keeps the bridge surface minimal (exactly two tools: `codex_discuss_and_review` and `codex_implement`) and treats invocation timing as advisory guidance rather than rigid gating.

## 1. Advisory Invocation Guidance

Use judgment rather than rigid checklists when deciding whether to invoke Codex:

- **High-value uses of `codex_discuss_and_review`** (`read-only`):
  - Architecture and interface `debate` before cross-module or high-risk edits.
  - `defensive_review` for concurrency, lock safety, security/permission seams, or pre-integration audits.
  - Multi-turn `followup` on an open technical disagreement.
- **High-value uses of `codex_implement`** (`workspace-write`, requires active `TASK` and exact `allowed_paths`):
  - Bounded implementation tasks with clear acceptance criteria and verification commands.
  - Follow-up fixes within the same `TASK` after a partial or failed-check turn.
- **When Antigravity can proceed directly**:
  - Routine exploration, documentation, UI/browser verification, or straightforward edits within its own authority.
- **Hard governance boundary**:
  - Never use the bridge to bypass `governance_structure` restrictions; structural governance ownership remains controlled by `shared/governance/agent_governance.yaml`.

## 2. Single-Session Continuity

Within a single unit of work, **prefer staying in one Codex `session_id`** to preserve reasoning context and maximize prompt-cache reuse:

| Transition | Allowed? | Behavior |
| --- | --- | --- |
| `read-only` → `read-only` | Yes | Default for `debate` → `followup` → `defensive_review` on the same worktree and caller. |
| `read-only` → `workspace-write` | Yes (one-way) | Allowed when `worktree` and `caller_agent` match and `codex_implement` passes full pre-flight checks. Permanently binds the session to that `TASK` (`record_id`). |
| `workspace-write` → `workspace-write` (same `TASK`) | Yes | Retained after any clean (`audit.ok`) turn, including `partial`, failed checks, or quota-interrupted turns, so follow-up fixes continue in the same session. |
| `workspace-write` → `read-only` | No | Downgrade is denied. |
| `workspace-write (TASK-A)` → `workspace-write (TASK-B)` | No | Cross-TASK reuse is denied. |
| Any turn ending in `scope_violation` | Not registered | Out-of-scope edits are preserved without auto-revert; the session is not registered or upgraded. |

Start a fresh `session_id` only when there is a specific reason: switching to an unrelated topic, running an independent post-implementation `defensive_review` (to avoid confirmation bias and because write sessions cannot downgrade), or recovering from polluted context.

## 3. Calling Conventions & Quota Economy

- **Compact handoff inputs**: Structure `prompt` / `plan` concisely with:
  1. Goal and non-goals (what not to touch).
  2. Verified facts already established.
  3. Exact relative file paths, line ranges, or diff references (avoid pasting large workspace files verbatim; Codex reads files directly).
  4. Concrete acceptance criteria and verification commands (for `codex_implement`).
- **`reasoning_effort` & timeout guidance**:
  - Antigravity MCP clients enforce a ~180s hard timeout per tool call; `codex_discuss_and_review` defaults to `timeout_sec: 150` to leave headroom and avoid abrupt client disconnects.
  - `low` / `medium`: routine follow-ups, small scoped reviews, straightforward bounded edits, or large-diff reviews that must finish within the 180s MCP window (`timeout_sec`: 150).
  - `high`: focused architecture debate, defensive security/concurrency review on narrowed `scope_paths`, or multi-file `codex_implement` (`timeout_sec`: 150 for MCP review; up to 600 for direct/long-running `codex_implement`).
  - `xhigh`: subtle race conditions, governance guardrails, or hard root-cause analysis on tightly scoped files.

## 4. Two-Sided Quota / Rate-Limit Handling & Recovery SOP

The bridge **never performs silent retries**. Instead, `scripts/mcp/codex_bridge/diagnostics.py` classifies failed turns into `error_kind` (`quota_exhausted`, `rate_limited`, `timed_out`, `schema_fallback`, `process_error`) and `retryable`, exposed in both tool responses and `invocations.ndjson`.

### 4.1 When Codex Hits Rate Limit or Quota Exhaustion

1. **`status: "rate_limited"` (`retryable: true`)**:
   - Antigravity may attempt **at most one** explicit downgrade retry (e.g., lower `reasoning_effort` or a lighter model).
   - If the retry also fails, stop immediately—never enter a retry loop.
2. **`status: "quota_exhausted"` (`retryable: false`, e.g., 5h or weekly limit reached)**:
   - **Circuit-break immediately**. Do not retry.
   - **During `codex_discuss_and_review`**: Continue without Codex review if safe, and explicitly tell the user that Codex review was skipped due to quota exhaustion.
   - **During `codex_implement`**: Inspect `changed_files` and `git diff` first:
     - No file changes: Antigravity may take over within its own authority or pause for user direction.
     - Partial edits exist: Read the diff carefully. Take over and finish verification only if the change is clear and self-contained; otherwise hold the working tree untouched and report status to the user.
3. **Post-recovery audit**:
   - Once Codex quota resets, do not redo completed work from scratch. Run a focused `defensive_review` against the recorded diff scope (or resume the saved `session_id` if still eligible) to close the audit gap before commit/integration.

### 4.2 When Antigravity Hits Quota Exhaustion

1. **Switching Antigravity models**:
   - Switching models within the same Antigravity surface (`caller_agent`) does **not** break Codex session continuity; keep passing the existing `codex_session_id`.
2. **Milestone checkpoints**:
   - After major `codex_discuss_and_review` consensus or `codex_implement` turns, record concise progress in the active `TASK` record so abrupt interruptions do not lose state.
3. **Handing off to native Codex**:
   - If Antigravity becomes unavailable, the user can open Codex directly with the active `TASK-ID` (plus the recorded `codex_session_id` and working-tree `git diff`) to finish verification and integration.

### 4.3 Standard Checkpoint Format

- **When an active `TASK` exists**: Append a concise checkpoint note to the active `TASK` record (`notes`) containing:
  - `quota_side`: `codex` or `antigravity`
  - `codex_session_id`: saved ID or `N/A`
  - `skipped_or_pending`: what review or implementation step was deferred
  - `diff_scope`: modified files or commit/diff range
  - `recovery_action`: exact follow-up expected after quota recovery (e.g., `Hold commit; run Codex defensive_review on working-tree diff once 5h quota resets`)
- **When no `TASK` exists** (pure read-only discussion): Do not create an ad-hoc file; disclose the skipped review or interruption inline in the conversation reply.

## 5. Bridge Self-Governance

`scripts/mcp/__init__.py`, `scripts/mcp/codex_bridge/**`, `scripts/workspace/runtime_logging.py`, `mcp/configs/codex-bridge.mcp.json.template`, and `.agents/mcp_config.json` are classified under `governance_structure` in `shared/governance/agent_governance.yaml` (requiring `structural_write`), and `scripts/mcp/__init__.py`, `scripts/mcp/codex_bridge/**`, and `scripts/workspace/runtime_logging.py` are listed in `change_risk_policy.high_path_patterns`. Runtime instructions exposed via `FastMCP(..., instructions=...)` summarize this protocol and must stay semantically aligned with it.

# Shared Development And Stable Integration

`git_branch_governance` in `agent_governance.yaml` owns branch names and delivery
authority. Every agent develops on `dev`; `main` contains accepted stable batches.
Agent capabilities and path scopes still apply.

## Concurrent development

Each session starts its own TASK with `workspace_write`, `--owner-agent <agent>`
and `--owner-session <session-id>`. Multiple sessions may hold write authority
and edit the same file; they coordinate directly without exclusive writer or
file ownership locks. Preserve other sessions' edits. Never stage the whole
workspace blindly: inspect and stage only the intended task changes, using
hunks when a file contains another session's work.

Coordinate Git staging, commits, integration and pushes serially. Recheck the
index, working tree and tips when taking over a Git operation. An active TASK
is attribution, not proof of process identity. Other active development TASK owners must confirm their batch is complete
before integration; record each confirmation with `--ready-task <TASK-ID>` on
the batch review note. Missing confirmations stop integration, not editing.
Confirm a session stopped before cancelling abandoned records.

Use the shared workspace on `dev`. Do not switch branches or rewrite history
there. Integrate `main` in a suitable registered worktree. The initial migration
has one user-authorized exception: with other writers stopped and a clean tree,
create `dev` from verified `main` and switch the existing workspace once.
Preserve owned migration edits through a named stash and restore them afterwards.

## Branch and worktree reuse

This is the default for repositories managed by Workspace. A target repository's
explicit Git instructions take precedence; otherwise, reuse its configured
collaboration branch and an existing suitable worktree. For this Workspace,
agents share `dev` for development.

A worktree is suitable when it belongs to the target repository, is on the
required branch or commit, has no incompatible active operation, and its current
changes can be safely coordinated and preserved under the task scopes. A dirty
tree alone is not a reason to create another one.

Create a worktree only when the applicable repository policy or workflow
requires isolation, no suitable worktree exists for the required operation, the
current workspace cannot safely contain the work even after coordination, or
the user explicitly requests one. For `main` integration, reuse an existing
suitable `main` worktree. If none is available, create one using the host's
usual worktree location and reuse it for later integrations. Record the reason
when creating a worktree.

Decide separately whether a new branch is needed. A worktree request alone does
not justify creating a branch. Reuse the repository's collaboration branch when
the workflow permits; use a detached worktree when appropriate. Create a branch
only when the user or target repository requires it, or when the isolated
workflow needs an independent commit line. Record that reason as well.

The lease policy's structural isolation requirement remains mandatory. Other
worktree recommendations are signals to assess whether isolation is actually
needed; they do not require a new worktree by themselves.

## Automatic delivery

The user grants standing authority for ordinary commits, reviewed fast-forward
integration, ordinary pushes of `dev`/`main`, and registered publication. This
replaces per-delivery approval; it does not authorize unrelated deletion,
history rewriting, arbitrary remote targets, or bypassing capabilities.

1. At each task boundary inspect the whole `main...dev` batch. Commit complete
   work belonging to the task. Unfinished work holds the entire batch; do not
   cherry-pick around it.
2. Run affected routed validators, `git diff --check`, and `workspace workflow
   check <task-id> --record-id <TASK-ID> --include-committed`. This checks cumulative
   fast-forward commits and current edits against task scope. When concurrent
   TASKs contribute commits, repeat `--batch-task <TASK-ID>` to run an explicit
   aggregate check from their common baseline. Each additional path must match
   a participating TASK scope and its recorded agent capability; the output
   identifies covering TASKs. This read-only batch check does not expand any
   session's individual write authority. For coordinated
   edits to files already dirty when the TASK started, repeat the exact
   `--coordinated-path <file>`; path and capability checks still apply. Review the complete batch with
   `code-review main`. Resolve actionable findings before continuing.
3. On the reviewed source commit record completed review with `workspace records
   note-merge-review <TASK-ID> --status completed --source-branch dev
   --validation-command "<passed command>"` (repeat commands as needed). Commit
   only that TASK record as a receipt while records are in source Git. When
   private storage is active, first commit the current TASK record to the local
   private repository; the command appends the private note and writes a minimal
   `PROJECT_CONTEXT/tasks/review_receipts/<TASK-ID>.json` containing hashes and
   the private baseline commit, not record content. Commit only that receipt to
   source Git. Preflight verifies the private baseline and requires the current
   private record to differ only by the appended note. In either mode, preflight
   checks source/target hashes and permits exactly one receipt-only successor.
   Any other successor or changed target needs
   fresh validation and review. Historical skips cannot authorize integration.
4. Run `workspace merge main --head dev --agent <agent> --record-id <TASK-ID>`.
   This is read-only. With clean trees and successful preflight, recheck both
   tips and run `git merge --ff-only dev` in the main integration worktree.
   Coordinate with other sessions throughout integration.
5. Fetch and compare remote tips before ordinary pushes. Remote main must match
   the reviewed target or already equal the delivered source; remote dev must
   be its ancestor. Stop on divergence or push rejection; never force-push.
   Push dev/main, then invoke the registered aggregate publisher with the active
   TASK's `external_write` authority and existing capability/path checks.
6. Record delivery and finalize the TASK after validation and publication. Commit
   its final TASK, linked completed PLAN and day-ledger changes as an audit batch
   in their owning Git repository. Review that batch, validate records/plans and
   diff, then append a completed review with `--audit-close` and commit its single
   source-Git receipt. With private storage, the final TASK must already be committed
   privately before this note; its source receipt contains only hashes and the
   private baseline commit. Preflight accepts this successfully finalized TASK only
   for those exact audit paths.
   For an ordinary Codex delivery with active `workspace_write` and
   `external_write` registration, `workspace agent lease issue-delivery-audit`
   issues an explicitly user-authorized, at-most-one-hour command-only lease.
   `workspace agent lease close-private-audit` snapshots only that active task's
   record before review; after successful finalization it snapshots that record,
   its day ledger and linked PLAN. The command preserves unrelated unstaged
   private files, rejects any staged changes, and uses its recovery journal.
   This lease never authorizes ordinary private Git writes or another task.
   Integrate and push this reviewed audit batch without a new TASK or another
   finalization. Audit-only closure does not change published source and does
   not trigger another publication. This is the terminal delivery step.
   A completed audit-close receipt already present on main blocks another
   closure for the same TASK. Undelivered stale receipts may be renewed.
   Commit the finalized audit batch before recording its review. Append exactly
   one review note in the receipt commit; multiple appended notes or other
   field edits invalidate receipt-only coverage. If preflight stops, diagnose
   its exact finding and renew the receipt against the current committed batch.
   To commit the final private Git task's own closure after it has finalized,
   its existing private-Git lease may be used with `workspace agent lease
   close-private-audit`. This command creates the audit commit itself; it does
   not grant general Git metadata access after task finalization. The
   terminal check permits only that task record, its day ledger and linked PLAN;
   any other private worktree or index change blocks it. The task must have
   completed successfully with validation passed, and the lease must still be
   active and match the task owner and session.
   If that lease expires, `workspace agent lease reissue-private-audit` may
   reissue it with explicit user authorization; the replacement is limited to
   this terminal command and cannot authorize ordinary writes.
   Do not create successive TASKs to integrate each other's closure records or
   merge directly after a STOP. Record historical deviations truthfully in the
   corrective task; a later receipt does not retroactively authorize them.

A failed check, unresolved finding, dirty tree, divergence or conflict stops
integration. Preserve commits for human arbitration. Publication failure stops
delivery without resetting accepted history. Main audit paths retain their
limited existing exception; ordinary source writes on main remain denied.

## Development delivery and governance approval

Codex maintains core governance. Claude Code is registered as a
`basic_developer` without `delivery` authority: it may edit scoped development
source and create local commits on `dev`, but it cannot integrate `main`, push
to remotes, or invoke managed public publishers. A `development_maintainer`
(when registered) may edit ordinary source and independently deliver a fully
reviewed ordinary batch. The shared path classifier determines whether a batch
includes core governance, including deleted and renamed paths. Mixed batches
remain whole; do not cherry-pick around governance.

A `development_maintainer` may deliver a governance batch only after Codex or
the user explicitly approves the exact reviewed source and target. Record
approval in the existing merge review note using `--governance-approver codex
--approver-record-id <Codex-TASK> --approval-evidence <review-reference>`, or
`--governance-approver user --approval-evidence <explicit-user-instruction-reference>`.
A Codex approval needs an active Codex-owned TASK; non-approvers cannot issue
it. User evidence must point to an actual explicit instruction, not the standing
ordinary-delivery permission.

Approval covers integration and registered publication only. It never permits
Claude to edit controls. Changed source or target commits invalidate it; the
existing strictly checked single receipt-only successor remains allowed. The
same note authorizes publishing the integrated revision after main is pushed.
Normal final audit closure remains finite and needs no new governance approval
when it contains only the allowed audit files. Approval records are workflow
attribution, not cryptographic proof of process identity.

## Retiring agent branches

After dev/main delivery, fetch the exact old codex/claude refs. Verify each local
and remote tip is an ancestor of delivered main and no worktree occupies a
retiring branch. Delete only those named local and remote branches using ordinary
Git operations; recheck remote tips immediately before deletion. Unique commits,
changed remote tips or worktree occupancy stop retirement. Do not recreate agent
branches or synchronize them after delivery.

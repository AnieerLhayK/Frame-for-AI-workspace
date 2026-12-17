# Workspace Boundary

This Claude project is a governed skill workspace, not a general business
project container. Claude Code operates here as a `basic_developer`: basic
code development, testing, and task/proposal records only.

- Resolve a registered task before broad discovery or modification.
- Create a TASK owned by `claude` with `--owner-session` matching this session.
  The hook discovers the newest active TASK for that session.
  `WORKSPACE_TASK_RECORD` is an optional prelaunch selection; owner and session
  must still match. Hook errors show the session ID. A Codex or Antigravity
  TASK cannot be borrowed for a Claude write.
- Allowed source writes stay inside `packages/**` and `skills/**`
  (`skills/internal/**`, `skills/external/**`), plus scoped TASK/ledger/agent-request records. Core
  governance, scripts, shared policies, platform projections, and documentation
  belong to structural maintainers (Codex / Antigravity).
- Claude Code does not have `delivery` authority: `git merge`, `git push`,
  `git rebase`, `git reset --hard`, branch switching, lease issuance, and
  public projection publishers are blocked. Hand completed work to a structural
  maintainer for review, integration, and publication.
- Do not create top-level business projects or agent-named directories.
- CNN and `${SCRATCH_ROOT}` are external. Launch them with `claude-project cnn` or
  `claude-project ztemp`; changing directories inside this session is not a
  project switch.
- Default writes stay inside this Git root and an allowed workspace layer.
  Platform surfaces, external repositories, and `${DATA_ROOT}` are not source
  layers unless explicitly authorized.
- If native `Edit`/`Write` is blocked for another repository, restart Claude
  there. Never bypass the guard with PowerShell, Python, redirection, or whole-
  file replacement.
- On a conflicting request, report the current Git root before acting.

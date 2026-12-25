# Harness capability matrix

- Evidence level: External reference
- Status: active
- Updated: 2026-12-25

Read each entry as a place to check. A question mark means the catalog lacks
evidence for that host. It says nothing about whether the feature exists.

| Question | [Codex](codex.md) | [Claude Code](claude_code.md) | [Antigravity](antigravity.md) | [DSH](dsh.md) | Workspace verification |
| --- | --- | --- | --- | --- | --- |
| Which instructions apply? | AGENTS.md hierarchy | CLAUDE.md and local rules | AGENTS.md, GEMINI.md, modular triggers | Private rules and Codex adaptation | Resolve the task at the actual root |
| How is context bounded? | Scoped instructions, delegated threads | Scoped memory files, isolated agents | Rule triggers and skill budgets | Task-specific pointers | Inspect required context and budget |
| How do skills load? | Local skill directories and plugins | Skills and synced sources | .agents/skills/ | Registered discovery roots | Check actor and skill separately |
| How are tools connected? | MCP server configuration | MCP installation scopes | MCP Manager and project configuration | Host plugin and schema validation | Verify one authorized read |
| What restricts writes? | Sandbox and approvals | Permissions and managed settings | Surface-specific access lists | Permission preset | Require actor, operation and TASK scope |
| How is work delegated? | Subagent threads | Custom subagents | .agents/agents/ | ? | Name an owner and bound each write |
| What survives restart? | Project instructions | CLAUDE.md and auto memory | Project rules | Private entrypoint | Recheck branch, TASK and evidence |
| What triggers automation? | Trusted hooks | Lifecycle hooks | Project and global hooks | Retired host guard | Inspect actual scheduler and hook trust |
| Where is model choice made? | Agent model and reasoning options | Subagent configuration | Custom agent definition where supported | ? | Record actual client and model |
| How to diagnose failures? | Approval or sandbox evidence | Effective settings and hook output | Rules, trust and MCP visibility | Startup and tool schema probe | Reproduce in a fresh session |

## Applying the comparison

For a missing tool, check discovery, connection, authorization and execution
separately. For a changed default, compare an existing session with a fresh
one. Record the observed host version before promoting a reference to a local
claim. A drift score alone cannot establish a regression.

## Provenance

The linked profiles and [source catalog](sources.yaml) identify the official
OpenAI, Anthropic and Google references reviewed on 2026-12-25. The DSH column
uses existing local observations. This comparison paraphrases documentation
for troubleshooting. No cross-host runtime equivalence was tested.

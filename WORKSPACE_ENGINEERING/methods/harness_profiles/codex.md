# Codex Harness Profile

- Evidence level: External reference
- Status: active
- Updated: 2026-12-25
- Note: Workspace conventions apply independently of other hosts.

## Workspace sources

- `AGENTS.md` at the Workspace root: startup, task, authority and delivery rules.
- `USAGE_GUIDES/QUICK_START/codex.md`: current registered discovery and source rules.
- `shared/governance/agent_registry.yaml` and
  `shared/governance/agent_governance_policy.md`: actor identity and authority.
- `workspace_manifest.yaml` and its referenced skill catalogs: registered sources
  and projections. Discoverability does not grant execution authority.
- `workspace task resolve <task-id>` and `workspace workflow check`: current
  task-specific context, validation and scope. Do not guess unresolved bindings.

## Official references

- [Custom instructions with AGENTS.md](https://learn.chatgpt.com/docs/agent-configuration/agents-md).
- [Skill discovery](https://learn.chatgpt.com/docs/build-skills.md) and [MCP](https://learn.chatgpt.com/docs/extend/mcp.md?surface=cli). Verify local visibility before invoking a tool.
- [Sandbox and approvals](https://learn.chatgpt.com/docs/agent-approvals-security.md) and [hooks](https://learn.chatgpt.com/docs/hooks.md). Check trust separately from execution policy.
- [Subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents.md). Record the assigned scope and model when delegation is authorized.

The [Skills API guide](https://developers.openai.com/api/docs/guides/tools-skills.md) describes hosted and local shell execution. API examples do not register Workspace skills or confer tool permissions. Follow the current root instructions for private todos, TASK attribution and dev integration.

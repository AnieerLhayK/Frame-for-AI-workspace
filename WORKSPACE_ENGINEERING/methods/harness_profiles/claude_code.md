# Claude Code Harness Profile

- Evidence level: External reference
- Status: active
- Updated: 2026-12-25
- Note: Verify effective settings in each host.

## Workspace sources

- `USAGE_GUIDES/QUICK_START/claude_code.md`: local project switching,
  instruction loading and registered launch conventions.
- `.claude/project-boundary.json` and `.claude/rules/`: local Claude-specific
  project isolation inputs. Their meaning must not be assumed to transfer to a
  different host without implementation and testing.
- Root `AGENTS.md` and the Workspace manifest and governance policies: the
  shared source of task, write, delivery and authority requirements.

## Official references

- [Claude Code settings and precedence](https://code.claude.com/docs/en/settings).
- [Claude Code skills](https://code.claude.com/docs/en/skills).
- [Memory](https://code.claude.com/docs/en/memory) and [subagents](https://code.claude.com/docs/en/sub-agents). Distinguish persistent project guidance from delegated context.
- [Permissions](https://code.claude.com/docs/en/permissions) and [hooks](https://code.claude.com/docs/en/hooks). Review executable hooks and effective restrictions separately.
- [MCP](https://code.claude.com/docs/en/mcp). Confirm the installation scope before diagnosing a missing server.

Check managed restrictions and project-local settings, including error handling for non-interactive runs. Account sync, MCP discovery and path filters can change which skills appear. Confirm Workspace authorization separately before use.

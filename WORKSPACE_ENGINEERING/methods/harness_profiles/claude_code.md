# Claude Code Harness Profile

- Evidence level: External reference
- Status: active
- Updated: 2026-12-23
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

Check managed restrictions and project-local settings, including error handling for non-interactive runs. Account sync, MCP discovery and path filters can change which skills appear. Confirm Workspace authorization separately before use.

# Antigravity harness profile

- Evidence level: External reference
- Status: active
- Updated: 2026-12-25

## Inspect the effective surface

Record the App, CLI or IDE surface, build, account and project root before
diagnosis. Confirm project trust before inspecting hooks. The same directory
can expose different tools to two clients.

1. Check [rules](https://antigravity.google/docs/rules/) in AGENTS.md,
   GEMINI.md and .agents/rules/. Inspect the activation trigger and folder
   depth before assuming that a modular rule was loaded.
2. Check [skills](https://antigravity.google/docs/skills/) in .agents/skills/.
   Distinguish a visible description from a loaded SKILL.md. Review scripts
   and dependencies before invocation.
3. For [MCP](https://antigravity.google/docs/mcp/), compare the project
   .agents/mcp_config.json with the global ~/.gemini/config/mcp_config.json
   where supported. Use the CLI /mcp panel to verify server visibility.
   Never copy credentials into a diagnostic report.
4. Check [permissions](https://antigravity.google/docs/permissions/) in the
   selected surface. Record whether an action is denied, prompts or succeeds.
   A successful connection does not grant Workspace write authority.
5. Review [hooks](https://antigravity.google/docs/hooks/) under .agents/hooks.json
   before trusting a project. Inspect [custom subagents](https://antigravity.google/docs/subagents/)
   under .agents/agents/ and verify the delegated tools separately.

## Local verification plan

Use an isolated fixture with a harmless rule and a read-only skill. Record
which rule text is visible and which tools are listed after a fresh session.
Compare the App with the CLI using the same fixture. Stop before approving
unknown actions. Keep the existing project bridge separate from host discovery.

## Provenance

Google Antigravity official documentation linked above, accessed 2026-12-25.
Summarized for local diagnosis. Only source retrieval was verified. Host
behavior, account policies and client parity remain untested.

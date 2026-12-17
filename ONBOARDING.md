# ONBOARDING — Getting Started with Frame-for-AI-workspace

This template provides the framework for a governed AI workspace.
Follow these steps to set it up in your local environment. For the shortest
beginner path, start with `BEGINNER_GUIDE.md`.

## Prerequisites

- Python 3.11+
- Git
- (Optional) One or more AI coding platforms: Claude Code, Codex, Hermes, Antigravity

## Step 1: Clone

```bash
git clone <your-fork-url>
cd Frame-for-AI-workspace
```

## Step 2: Configure Template Variables

For a fresh public template with private storage inactive, use:

```bash
# Copy template files to real names
cp workspace_manifest.yaml.template workspace_manifest.yaml
cp mcp/configs/installed-local.mcp.json.template mcp/configs/installed-local.mcp.json
cp mcp/configs/wps-agent.mcp.json.template mcp/configs/wps-agent.mcp.json

# Edit each file and replace ${WORKSPACE_ROOT}, ${DATA_ROOT}, ${USER_HOME}
# with your actual local paths. See PATH_MAPPING_REFERENCE.md for details.
```

When `private_storage.active` is true, place the two rendered MCP files under
`runtime_roots.workspace_private/config/mcp/` instead. The runtime reads that
private location; the commands above apply only to the inactive public template.

Or run the conservative helper:

```bash
python scripts/setup_public_workspace.py
```

The helper prepares only the framework's own basic functions. It does
not configure provider credentials, AI-platform plugins, or external model
settings. Use it for a fresh public template with private storage inactive.

## Step 3: Install Dependencies

```bash
pip install -r scripts/requirements-context-tools.txt -r scripts/requirements-publish.txt
pip install pytest
```

## Step 4: Verify

```bash
# Run the test suite
python -m pytest scripts/tests -q

# Check workspace health
python -m scripts.workspace.workspace_cli health

# List available tasks
python -m scripts.workspace.workspace_cli task list

# Explain how a mechanism or path connects to the workspace
python -m scripts.workspace.workspace_cli explain mechanism task-routing
python -m scripts.workspace.workspace_cli explain path scripts/workspace/workspace_cli.py

# View agent registrations
python -m scripts.workspace.workspace_cli agent list
```

## Step 5: Register Your Own Skills

See `skills/<category>/registry.json` for standalone skill registrations and
`packages/<package>/package_manifest.json` for package-owned skills. The root
`workspace_manifest.yaml` points to the catalogs; runtime code reads the
aggregated `skills[]` view through the manifest loader.
Add a standalone skill under its primary category in `skills/`, then register
it in that category's registry. Keep package skills in their package.
Each skill needs:
1. A unique `id`
2. A `role` (governance, production, maintenance, feedback_diagnosis, runtime_character)
3. An `authority` block defining default and allowed capabilities
4. `execution_modes` specifying write permissions
5. `exposures[]` declaring which platforms can discover the skill

Use `python -m scripts.workspace.workspace_cli skill init <id>` to scaffold a new skill.

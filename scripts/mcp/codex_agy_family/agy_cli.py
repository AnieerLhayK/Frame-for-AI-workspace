"""Compatibility entry point for existing Workspace callers."""
import sys
from scripts.mcp.codex_agy_family import core

_module = core.agy_cli
sys.modules[__name__] = _module

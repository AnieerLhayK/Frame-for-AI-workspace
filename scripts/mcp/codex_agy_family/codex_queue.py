"""Compatibility entry point for existing Workspace callers."""
import sys
from scripts.mcp.codex_agy_family import core

_module = core.codex_queue
sys.modules[__name__] = _module

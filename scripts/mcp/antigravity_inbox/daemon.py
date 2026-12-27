"""Compatibility entry point for existing Workspace callers."""
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from scripts.mcp.codex_agy_family import core

_module = core.daemon
if __name__ == "__main__":
    raise SystemExit(_module.main())
sys.modules[__name__] = _module

"""Test setup.

api.py only depends on aiohttp and const.py, so load it without running the
integration's __init__.py (which imports Home Assistant).
"""

from __future__ import annotations

from pathlib import Path
import sys
import types

_PKG_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "pelican"

for name, path in (("custom_components", _PKG_DIR.parent), ("custom_components.pelican", _PKG_DIR)):
    if name not in sys.modules:
        module = types.ModuleType(name)
        module.__path__ = [str(path)]
        sys.modules[name] = module

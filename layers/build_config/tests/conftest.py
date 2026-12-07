"""Pytest conftest for ``layers/build_config`` tests.

Adds the package directory to ``sys.path`` so the flat modules under
``layers/build_config/*.py`` (``hash_layers``, ``change_detection``,
``detect_pipeline_node_change``) can be imported without a package
namespace.
"""

from __future__ import annotations

import sys
from pathlib import Path

_BUILD_CONFIG_DIR = Path(__file__).resolve().parent.parent
if str(_BUILD_CONFIG_DIR) not in sys.path:
    sys.path.insert(0, str(_BUILD_CONFIG_DIR))

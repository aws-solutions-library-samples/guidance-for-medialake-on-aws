"""Shared pytest fixtures for the ``neptune_client`` layer tests.

Wires the layer source onto ``sys.path`` so tests can ``import
neptune_client`` without installing the layer as a package.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure the layer source is importable BEFORE any neptune_client import.
_LAYER_PYTHON_DIR = Path(__file__).resolve().parent.parent / "python"
if str(_LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(_LAYER_PYTHON_DIR))

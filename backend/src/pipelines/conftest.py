"""Pytest configuration for pipelines in-tree tests.

Adds ``backend/src/pipelines`` to sys.path so bare ``from infra.*``,
``from domain.*``, and ``from workers.*`` imports resolve — mirroring
the Lambda runtime where these packages live at the code root.
"""

from __future__ import annotations

import sys
from pathlib import Path

_pipelines_src = str(Path(__file__).resolve().parent)
if _pipelines_src not in sys.path:
    sys.path.insert(0, _pipelines_src)

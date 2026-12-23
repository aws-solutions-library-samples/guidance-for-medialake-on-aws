"""Puts the layer's python/ directory on sys.path and provides the fake AWS world."""

import os
import sys
from pathlib import Path

import pytest

LAYER_PYTHON = Path(__file__).resolve().parents[2] / "src" / "deployment_residue" / "python"
if str(LAYER_PYTHON) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON))

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from .fakes import World  # noqa: E402


@pytest.fixture
def world() -> World:
    return World()

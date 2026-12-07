"""Conftest for CDK construct tests.

Creates symlinks so that CDK Code.from_asset() can resolve Lambda entry paths
like 'backend/src/integrations/api' when tests run from the infra/ directory.
"""

import os
from pathlib import Path

import pytest

_INFRA_ROOT = Path(__file__).resolve().parent.parent.parent
_REPO_ROOT = _INFRA_ROOT.parent


@pytest.fixture(autouse=True)
def _symlink_backend(tmp_path):
    """Create a backend symlink inside infra/ so Code.from_asset() resolves."""
    link = _INFRA_ROOT / "backend"
    target = _REPO_ROOT / "backend"
    created = False
    if not link.exists():
        os.symlink(target, link)
        created = True
    yield
    if created and link.is_symlink():
        link.unlink()

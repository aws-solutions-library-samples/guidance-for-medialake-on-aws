"""A pipeline body's ``name`` must not be a ``${var}`` reference.

A display-name variable (``substitute_into: display_name``) is applied to the created
pipeline's name, not substituted into the body, so ``"name": "${x}"`` leaves an
unresolvable reference and the import fails with TEMPLATE-013. Found on a live import
of learn-general-purpose-nodes 1.0.0/1.0.1; those released versions are exempt.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

PIPELINES = (
    Path(__file__).resolve().parents[4] / "extensions" / "templates" / "resources" / "pipelines"
)
#: Released before this check; superseded by 1.0.2. Release records are immutable.
EXEMPT = {("learn-general-purpose-nodes", "1.0.0"), ("learn-general-purpose-nodes", "1.0.1")}


def _bodies() -> list[Path]:
    return sorted(PIPELINES.glob("*/*/body.json"))


@pytest.mark.parametrize("path", _bodies(), ids=lambda p: f"{p.parent.parent.name}/{p.parent.name}")
def test_body_name_is_literal(path: Path) -> None:
    if (path.parent.parent.name, path.parent.name) in EXEMPT:
        pytest.skip("released before this check; superseded")
    name = json.loads(path.read_text()).get("name")
    assert not (isinstance(name, str) and "${" in name), (
        f"{path}: body name {name!r} references a variable; give it a literal name and let "
        "the display-name variable rename the pipeline"
    )

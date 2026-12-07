"""fail-execution (1.0.0): the provisioning stub fails, like the Fail state it stands for."""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import handler  # noqa: E402
from node_middleware import NodeInput  # noqa: E402

_stop = handler.__wrapped__
MANIFEST = json.loads((Path(__file__).parents[1] / "node-manifest.json").read_text())


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    logger: Any = field(default_factory=MagicMock)


def test_raises_code_and_message() -> None:
    with pytest.raises(ValueError, match=r"^NO_MATCH: nothing found$"):
        _stop(FakeCtx({"code": "NO_MATCH", "message": "nothing found"}), NodeInput(data={}))


def test_raises_code_alone() -> None:
    with pytest.raises(ValueError, match=r"^NO_MATCH$"):
        _stop(FakeCtx({"code": "NO_MATCH"}), NodeInput(data={}))


def _param(name: str) -> dict[str, Any]:
    return next(p for p in MANIFEST["parameters"] if p["name"] == name)


@pytest.mark.parametrize(
    ("value", "ok"),
    [("NO_MATCH", True), ("E2", True), ("no_match", False), ("_X", False), ("A-B", False)],
)
def test_code_pattern(value: str, ok: bool) -> None:
    assert bool(re.fullmatch(_param("code")["pattern"], value)) == ok


@pytest.mark.parametrize(("value", "ok"), [("Plain text.", True), ("{{nodes.a.output.x}}", False)])
def test_message_is_static(value: str, ok: bool) -> None:
    assert bool(re.fullmatch(_param("message")["pattern"], value)) == ok


def test_compiles_as_a_native_control() -> None:
    assert _param("flow_type")["default"] == "fail"
    assert MANIFEST["category"] == "flow"
    assert MANIFEST["connections"]["outputs"] == []

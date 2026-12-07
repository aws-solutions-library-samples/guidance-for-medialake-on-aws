"""Unit tests for the delay node (1.2.0).

The delay node compiles to a NATIVE Wait state; this Lambda is a
provisioning stub that must pass input through unchanged if ever invoked.

Run with:
    PYTHONPATH=layers/node-middleware-python/python pytest \
        extensions/nodes/delay/1.0.0/tests/ -q
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import handler  # noqa: E402
from node_middleware import NodeInput  # noqa: E402

_delay = handler.__wrapped__  # bypass the middleware envelope


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


class TestPassThrough:
    def test_input_passes_through_unchanged(self):
        data = {"a": 1, "nested": {"b": [2, 3]}}
        output = _delay(FakeCtx(config={"seconds": 30}), NodeInput(data=data))
        assert output.data == data

    def test_output_is_a_copy_not_the_same_dict(self):
        data = {"a": 1}
        output = _delay(FakeCtx(), NodeInput(data=data))
        assert output.data is not data

    def test_never_sleeps(self):
        """The wait happens in the state machine — a direct invocation
        returns immediately and only logs."""
        ctx = FakeCtx(config={"seconds": 3600})
        output = _delay(ctx, NodeInput(data={}))
        assert output.data == {}
        ctx.logger.info.assert_called_once()

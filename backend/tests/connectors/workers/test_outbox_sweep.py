"""The connector outbox sweep reports with the dimension the stack's alarms read."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

_HANDLER = Path(__file__).resolve().parents[3] / "src/connectors/workers/outbox_sweep/handler.py"


def test_the_alarm_dimension_matches_the_stack():
    stack = (
        Path(__file__).resolve().parents[4] / "infra/stacks/connector_service_stack.py"
    ).read_text()
    declared = re.search(r'CONNECTOR_OUTBOX_SWEEP_SERVICE = "([^"]+)"', stack).group(1)
    spec = importlib.util.spec_from_file_location("connector_outbox_sweep", _HANDLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert declared == module.METRICS_SERVICE

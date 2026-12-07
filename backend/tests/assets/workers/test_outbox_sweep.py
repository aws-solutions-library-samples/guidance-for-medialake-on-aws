"""The asset outbox sweep worker reports what the sweep did as metrics."""

from __future__ import annotations

from unittest.mock import patch

from shared_utilities.outbox import SweepResult


def test_the_sweep_reports_its_counts(lambda_context):
    from workers.outbox_sweep import handler as sweep_handler

    swept = SweepResult(
        published=3, failed=1, stuck=1, oldest_pending_seconds=420.0, errors=["OUTBOX#03: x"]
    )
    with (
        patch("shared_utilities.outbox.sweep", return_value=swept),
        patch.object(sweep_handler.metrics, "add_metric") as add_metric,
    ):
        out = sweep_handler.handler({}, lambda_context)

    assert out == {"published": 3, "failed": 1, "stuck": 1, "oldest_pending_seconds": 420.0}
    reported = {c.kwargs["name"]: c.kwargs["value"] for c in add_metric.call_args_list}
    assert reported == {
        "OutboxSwept": 3,
        "OutboxPublishFailed": 1,
        "OutboxStuck": 1,
        "OutboxOldestPendingSeconds": 420.0,
        "OutboxSweepErrors": 1,
    }


def test_the_alarm_dimension_matches_the_stack():
    """The stack's alarms read service=asset-outbox-sweep; a rename must change both."""
    import re
    from pathlib import Path

    from workers.outbox_sweep import handler as sweep_handler

    stack = (
        Path(__file__).resolve().parents[4] / "infra/stacks/asset_service_stack.py"
    ).read_text()
    assert re.search(r'OUTBOX_SWEEP_SERVICE = "([^"]+)"', stack).group(1) == (
        sweep_handler.METRICS_SERVICE
    )

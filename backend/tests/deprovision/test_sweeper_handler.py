"""Sweeper Lambda entry-point contract.

The handler is the only thing standing between a `cdk destroy` and a pile of
orphaned runtime resources, and it is invoked three different ways. These tests
pin the routing, because the failure modes are asymmetric and silent:

* A ``verify`` payload that fell through to the destructive branch would DELETE a
  live environment's runtime resources — the worst outcome in this file.
* Conversely, the CloudFormation Delete-time provider sends
  ``{"action": "sweep", "trigger": "cfn_delete"}``. If a payload change ever made
  that route to a no-op, teardown would silently stop sweeping and nothing would
  report it.

So: unrecognised input must keep the historical destructive behaviour, and only
an explicit ``verify`` may be read-only.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from deprovision.sweeper.handler import handler, run_sweep, run_verify


@pytest.fixture(autouse=True)
def _tables(monkeypatch):
    monkeypatch.setenv("SERVICE_TABLE_NAMES", "ml2-dev-connectors,ml2-dev-pipelines")
    monkeypatch.setenv("PROTECTED_PHYSICAL_IDS", "ml2-dev-deprovision-sweeper")
    monkeypatch.setenv("AWS_REGION", "us-east-1")


class TestActionRouting:
    def test_verify_action_never_sweeps(self):
        with (
            patch(
                "deprovision.sweeper.handler.verify_tables", return_value={"status": "ok"}
            ) as verify,
            patch("deprovision.sweeper.handler.sweep_tables") as sweep,
        ):
            handler({"action": "verify"}, None)
        verify.assert_called_once()
        sweep.assert_not_called()

    @pytest.mark.parametrize(
        "event",
        [
            {},
            None,
            {"action": "sweep"},
            {"action": "sweep", "trigger": "cfn_delete"},
            {"unrecognised": "payload"},
        ],
        ids=["empty", "none", "explicit-sweep", "cfn-delete", "unknown-keys"],
    )
    def test_everything_else_sweeps(self, event):
        """Unrecognised input must NOT become a silent no-op on the teardown path."""
        with patch("deprovision.sweeper.handler.sweep_tables") as sweep:
            sweep.return_value.to_dict.return_value = {"status": "success"}
            handler(event, None)
        sweep.assert_called_once()

    def test_action_is_case_insensitive(self):
        with (
            patch(
                "deprovision.sweeper.handler.verify_tables", return_value={"status": "ok"}
            ) as verify,
            patch("deprovision.sweeper.handler.sweep_tables") as sweep,
        ):
            handler({"action": "VERIFY"}, None)
        verify.assert_called_once()
        sweep.assert_not_called()


class TestClearRegistry:
    def test_clears_by_default(self):
        with patch("deprovision.sweeper.handler.sweep_tables") as sweep:
            sweep.return_value.to_dict.return_value = {}
            handler({"action": "sweep"}, None)
        assert sweep.call_args.kwargs["clear_registry"] is True

    def test_only_an_explicit_false_opts_out(self):
        with patch("deprovision.sweeper.handler.sweep_tables") as sweep:
            sweep.return_value.to_dict.return_value = {}
            handler({"action": "sweep", "clear_registry": False}, None)
        assert sweep.call_args.kwargs["clear_registry"] is False

    @pytest.mark.parametrize("value", [None, "false", 0, ""], ids=["none", "str", "zero", "empty"])
    def test_falsy_non_false_values_still_clear(self, value):
        """Guards the teardown path against a truthiness bug leaving rows behind."""
        with patch("deprovision.sweeper.handler.sweep_tables") as sweep:
            sweep.return_value.to_dict.return_value = {}
            handler({"action": "sweep", "clear_registry": value}, None)
        assert sweep.call_args.kwargs["clear_registry"] is True


class TestNoTablesConfigured:
    def test_sweep_reports_both_counters(self, monkeypatch):
        monkeypatch.setenv("SERVICE_TABLE_NAMES", "")
        result = run_sweep()
        assert result["deleted_count"] == 0
        assert result["already_absent_count"] == 0
        assert result["failed_count"] == 0
        assert result["missing_tables"] == []

    def test_verify_reports_every_verdict(self, monkeypatch):
        monkeypatch.setenv("SERVICE_TABLE_NAMES", "")
        report = run_verify()
        assert report["status"] == "ok"
        assert set(report["counts"]) == {"exists", "absent", "denied", "unknown"}
        assert report["missing_tables"] == []

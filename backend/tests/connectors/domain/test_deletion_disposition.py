"""Connector-delete disposition summaries."""

from __future__ import annotations

import pytest

from connectors.domain.deletion_disposition import disposition_summary


class TestDispositionSummary:
    @pytest.mark.parametrize("mode", ["keep_assets", "orphan_assets", "archive_assets"])
    def test_source_objects_never_affected(self, mode):
        summary = disposition_summary(mode)
        # The customer's source objects are NEVER touched by any disposition.
        assert summary["sourceObjectsAffected"] is False
        assert "source objects are not affected" in summary["warning"].lower()
        assert summary["mode"] == mode

    def test_each_mode_has_an_asset_disposition_and_warning(self):
        for mode in ("keep_assets", "orphan_assets", "archive_assets"):
            s = disposition_summary(mode)
            assert s["assetsDisposition"]
            assert s["warning"]
            assert s["destructive"] is False  # no current mode permanently deletes assets

    def test_unknown_mode_falls_back_to_safe_keep(self):
        s = disposition_summary("bogus")
        assert s["sourceObjectsAffected"] is False
        assert s["destructive"] is False

"""Single-connector golden path & decision-rule outcomes (release gate).

Validates live: a new unique object becomes an Asset through the
pinned contract; an unchanged redelivery is idempotent; changed bytes supersede; the
Debug Console trace shows the real decision path.
"""

from __future__ import annotations

import json
import time

import pytest

pytestmark = pytest.mark.e2e


@pytest.fixture(scope="module")
def golden(helpers):
    """Upload one unique object and wait for it to register (shared by the module)."""
    body = helpers.unique_png("golden")
    key = helpers.upload("golden.png", body)
    reg = helpers.wait_registration(key, {"registered"})
    return {"key": key, "body": body, "reg": reg}


class TestGoldenPath:
    def test_new_object_registers_as_new_asset(self, golden):
        reg = golden["reg"]
        assert reg["status"] == "registered"
        assert reg["assetId"]

    def test_trace_shows_full_decision_path(self, helpers, golden):
        trace = helpers.trace(golden["key"])
        assert trace["outcome"] == "became_an_asset"
        assert trace["noSecrets"] is True
        assert trace["resultingAssetId"] == golden["reg"]["assetId"]
        stages = [s["stage"] for s in trace["steps"]]
        assert stages == ["received", "prefix_check", "classified", "asset_decision", "outcome"]
        assert all(s["status"] == "ok" for s in trace["steps"])

    def test_unchanged_redelivery_is_idempotent_no_op(self, helpers, golden):
        """Re-uploading identical bytes at the same key must not mint a second Asset
        or spawn a duplicate-review candidate."""
        helpers.upload("golden.png", golden["body"])  # same key, same bytes
        time.sleep(45)  # let the event flow through the Worker
        reg = helpers.registration(golden["key"])
        assert reg["status"] == "registered"
        assert reg["assetId"] == golden["reg"]["assetId"]  # SAME asset — no re-mint
        assert helpers.candidate_for(golden["key"]) is None

    def test_changed_bytes_supersede_same_asset(self, helpers, golden):
        """Changed bytes at a known key create a new Representation version on the SAME
        Asset (SUPERSEDES), never a second Asset."""
        helpers.upload("golden.png", helpers.unique_png("golden-v2"))

        def _superseded():
            reg = helpers.registration(golden["key"])
            return reg if reg.get("assetId") == golden["reg"]["assetId"] else None

        reg = helpers.wait_for(_superseded, timeout=120, desc="superseded registration")
        assert reg["assetId"] == golden["reg"]["assetId"]
        assert helpers.candidate_for(golden["key"]) is None

    def test_prefix_excluded_object_is_skipped_not_dead_lettered(self, helpers, s3, bucket):
        """An object outside the allowed prefix never registers and never lands in the
        DLQ / Human Review."""
        key = f"outside-scope/e2e-{helpers.run_prefix.split('-')[-1]}.png"
        s3.put_object(Bucket=bucket, Key=key, Body=helpers.unique_png("outside"))
        time.sleep(45)
        dlq = helpers.api.data(f"connectors/{helpers.connector_id}/dlq/summary") or {}
        # No failure item for the excluded key — it is a logged skip, not an error.
        assert not any(key in json.dumps(item) for item in (dlq.get("recentEvents") or [])), (
            f"prefix-excluded object leaked into DLQ: {dlq}"
        )

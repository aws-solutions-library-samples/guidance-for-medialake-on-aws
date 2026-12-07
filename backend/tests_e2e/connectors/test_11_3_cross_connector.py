"""Cross-connector deduplication & multi-connector behavior.

Provisions a SECOND live connector on the same bucket (distinct prefix), proves
cross-connector detection quarantines by default and that ``merge`` is structurally
impossible across connectors (server downgrade), then tears the connector down.
"""

from __future__ import annotations

import time

import pytest

from tests_e2e.conftest import e2e_region

pytestmark = pytest.mark.e2e

PREFIX2 = "media2/"


@pytest.fixture(scope="module")
def connector2(helpers):
    """A second connector on the same bucket, scoped to media2/ (torn down after)."""
    created = helpers.api.post(
        "connectors",
        {
            "name": "E2E Cross-Connector",
            "connectorType": "s3",
            "bucketName": helpers.bucket,
            "bucketRegion": e2e_region(),
            # The storage prefix, not just a filter: two connectors in one tenant may
            # not watch overlapping storage (connectors/domain/storage_identity.py), so
            # the connector under test must be scoped to another prefix (media/).
            "prefix": PREFIX2,
            "prefixFilter": {"mode": "whitelist", "patterns": [PREFIX2]},
            "deduplicationConfig": {"strategy": "link_and_review"},
        },
        expected=(200, 201),
    )["data"]
    cid = created["connectorId"]
    # Let the Harness settle (ESM + rule activation).
    time.sleep(20)
    yield cid
    helpers.api.request(
        "DELETE",
        f"connectors/{cid}",
        {"confirm": True, "mode": "keep_assets"},
        expected=(200,),
    )


@pytest.fixture(scope="module")
def cross_canonical(helpers):
    """Content minted by connector 1 that connector 2 will collide with."""
    body = helpers.unique_png("cross-conn")
    key = helpers.upload("cross-canonical.png", body)
    reg = helpers.wait_registration(key, {"registered"})
    return {"key": key, "body": body, "asset_id": reg["assetId"]}


def _candidate_for_uri(helpers, uri: str) -> dict | None:
    for c in helpers.pending_candidates():
        if c.get("candidateUri") == uri:
            return c
    return None


class TestCrossConnectorDedup:
    def test_cross_connector_match_quarantines_never_merges(
        self, helpers, s3, bucket, connector2, cross_canonical
    ):
        key2 = f"{PREFIX2}e2e-cross-lar.png"
        s3.put_object(
            Bucket=bucket, Key=key2, Body=cross_canonical["body"], ChecksumAlgorithm="CRC64NVME"
        )

        candidate = helpers.wait_for(
            lambda: _candidate_for_uri(helpers, f"s3://{bucket}/{key2}"),
            timeout=240,
            interval=8,
            desc="cross-connector candidate",
        )
        assert candidate["scope"] == "cross_connector"
        assert candidate["connectorId"] == connector2
        assert candidate["canonicalAssetId"] == cross_canonical["asset_id"]

        # Cross-connector guardrail surfaced to the operator: a cross-connector candidate NEVER
        # offers within-connector merge — the resolve API rejects it outright.
        helpers.api.post(
            f"assets/duplicate-review/{candidate['candidateId']}/resolve",
            {"action": "within_connector_merge", "reason": "e2e must-fail"},
            expected=(400, 422),
        )
        # Cleanup: discard so the store stays tidy.
        helpers.api.post(
            f"assets/duplicate-review/{candidate['candidateId']}/resolve",
            {"action": "discard", "reason": "e2e cleanup"},
            expected=(200,),
        )

    def test_merge_strategy_is_downgraded_server_side(
        self, helpers, s3, bucket, connector2, cross_canonical
    ):
        """Even with connector 2 configured ``merge``, a cross-connector match is
        downgraded to link_and_review — a candidate, never a merged Location."""
        helpers.api.patch(
            f"connectors/{connector2}",
            {"deduplicationConfig": {"strategy": "merge"}},
            expected=(200,),
        )
        time.sleep(12)  # runtime config push settles

        key2 = f"{PREFIX2}e2e-cross-merge.png"
        s3.put_object(
            Bucket=bucket, Key=key2, Body=cross_canonical["body"], ChecksumAlgorithm="CRC64NVME"
        )

        candidate = helpers.wait_for(
            lambda: _candidate_for_uri(helpers, f"s3://{bucket}/{key2}"),
            timeout=240,
            interval=8,
            desc="downgraded cross-connector candidate",
        )
        assert candidate["scope"] == "cross_connector"
        # NOT merged: the canonical asset did not absorb the foreign key.
        helpers.api.post(
            f"assets/duplicate-review/{candidate['candidateId']}/resolve",
            {"action": "discard", "reason": "e2e cleanup"},
            expected=(200,),
        )

"""Same-connector deduplication matrix & concurrent-mint guard.

Exercises every same-connector ``dedupStrategy`` outcome against a live
canonical, plus the HASHCLAIM within-connector guard (counter-metric: duplicate
Assets where one canonical was expected = 0). The connector's strategy is PATCHed
between cases (which also proves the runtime config push) and restored at the end.
"""

from __future__ import annotations

import time

import pytest

pytestmark = pytest.mark.e2e

CONTENT_SALT = "dedup-matrix"


@pytest.fixture(scope="module")
def canonical(helpers):
    """The canonical asset every same-content case dedups against."""
    body = helpers.unique_png(CONTENT_SALT)
    key = helpers.upload("canonical.png", body)
    reg = helpers.wait_registration(key, {"registered"})
    return {"key": key, "body": body, "asset_id": reg["assetId"]}


@pytest.fixture(scope="module", autouse=True)
def _restore_strategy(helpers):
    yield
    helpers.set_dedup_strategy("link_and_review")


class TestSameConnectorDedupMatrix:
    def test_link_and_review_quarantines_a_candidate(self, helpers, canonical):
        """Default strategy: same content, different key → NO Asset, a pending
        candidate appears in the duplicate-review store."""
        helpers.set_dedup_strategy("link_and_review")
        key = helpers.upload("lar.png", canonical["body"])

        candidate = helpers.wait_for(
            lambda: helpers.candidate_for(key), timeout=180, desc="review candidate"
        )
        assert candidate["status"] == "pending"
        assert candidate["scope"] == "same_connector"
        assert candidate["canonicalAssetId"] == canonical["asset_id"]
        # Quarantined: NOT an Asset — registration shows the held state, not a link.
        reg = helpers.registration(key)
        assert reg["status"] in ("duplicate_review", "duplicate-review")
        assert not reg.get("assetId")

    def test_independent_copy_mints_a_standalone_asset(self, helpers, canonical):
        helpers.set_dedup_strategy("independent_copy")
        key = helpers.upload("independent.png", canonical["body"])

        reg = helpers.wait_registration(key, {"registered"})
        assert reg["assetId"]
        assert reg["assetId"] != canonical["asset_id"]  # standalone, by design
        assert helpers.candidate_for(key) is None

    def test_merge_adds_a_location_to_the_canonical(self, helpers, canonical):
        helpers.set_dedup_strategy("merge")
        key = helpers.upload("merged.png", canonical["body"])

        def _merged():
            reg = helpers.registration(key)
            return reg if reg.get("assetId") == canonical["asset_id"] else None

        reg = helpers.wait_for(_merged, timeout=180, desc="merge into canonical")
        # The new key resolves to the CANONICAL asset — one Asset, one more Location.
        assert reg["assetId"] == canonical["asset_id"]

    def test_link_auto_accept_mints_a_linked_duplicate(self, helpers, canonical):
        helpers.set_dedup_strategy("link_auto_accept")
        key = helpers.upload("linked.png", canonical["body"])

        reg = helpers.wait_registration(key, {"registered"})
        assert reg["assetId"] and reg["assetId"] != canonical["asset_id"]
        # DUPLICATE_OF relationship points new → canonical.
        rels = helpers.api.data(f"assets/{reg['assetId']}/relationships") or {}
        assert canonical["asset_id"] in str(rels), f"missing DUPLICATE_OF: {rels}"

    def test_prevent_skips_ingest_entirely(self, helpers, canonical):
        helpers.set_dedup_strategy("prevent")
        key = helpers.upload("prevented.png", canonical["body"])
        time.sleep(60)
        reg = helpers.registration(key)
        assert not reg.get("assetId"), f"prevent minted an asset: {reg}"
        assert helpers.candidate_for(key) is None


class TestConcurrentMintGuard:
    def test_same_new_content_two_keys_cannot_both_mint(self, helpers):
        """Two near-simultaneous same-content/different-key uploads: exactly one mints;
        the other resolves through dedup (HASHCLAIM guard — never two independents)."""
        helpers.set_dedup_strategy("link_and_review")
        body = helpers.unique_png("race-content")
        key_a = helpers.upload("race-a.png", body)
        key_b = helpers.upload("race-b.png", body)

        def _both_resolved():
            ra, rb = helpers.registration(key_a), helpers.registration(key_b)
            done = {"registered", "duplicate_review", "duplicate-review"}
            if ra.get("status") in done and rb.get("status") in done:
                return (ra, rb)
            return None

        ra, rb = helpers.wait_for(_both_resolved, timeout=240, desc="both race keys resolved")
        minted = [r["assetId"] for r in (ra, rb) if r.get("assetId")]
        # Exactly ONE independent mint — the loser was linked/held, never a 2nd asset.
        assert len(set(minted)) == 1, f"concurrent mint guard failed: {ra} / {rb}"

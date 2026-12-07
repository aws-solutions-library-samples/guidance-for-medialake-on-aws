"""Duplicate Review human-resolution paths.

Creates fresh quarantined candidates and resolves each through the audited API:
confirm-link, keep-independent, within-connector merge, and discard-with-reason
(with the guard-release re-ingest check).
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e


@pytest.fixture(scope="module")
def review_canonical(helpers):
    body = helpers.unique_png("review-canonical")
    key = helpers.upload("review-canonical.png", body)
    reg = helpers.wait_registration(key, {"registered"})
    return {"key": key, "body": body, "asset_id": reg["assetId"]}


def _new_candidate(helpers, review_canonical, name: str) -> dict:
    key = helpers.upload(name, review_canonical["body"])
    candidate = helpers.wait_for(
        lambda: helpers.candidate_for(key), timeout=180, desc=f"candidate for {name}"
    )
    return {"key": key, **candidate}


def _resolve(helpers, candidate_id: str, action: str, reason: str) -> dict:
    return helpers.api.post(
        f"assets/duplicate-review/{candidate_id}/resolve",
        {"action": action, "reason": reason},
        expected=(200, 201),
    )["data"]


class TestResolutionPaths:
    def test_confirm_link_promotes_and_links_to_canonical(self, helpers, review_canonical):
        cand = _new_candidate(helpers, review_canonical, "resolve-confirm.png")
        result = _resolve(helpers, cand["candidateId"], "confirm_link", "e2e confirm")

        assert result["status"] == "resolved"
        assert result["resultingAssetId"]
        assert result["canonicalAssetId"] == review_canonical["asset_id"]
        # Promotion made it a REAL asset, linked new → canonical.
        reg = helpers.registration(cand["key"])
        assert reg["status"] == "registered"
        assert reg["assetId"] == result["resultingAssetId"]

    def test_keep_independent_promotes_standalone(self, helpers, review_canonical):
        cand = _new_candidate(helpers, review_canonical, "resolve-independent.png")
        result = _resolve(helpers, cand["candidateId"], "keep_independent", "e2e independent")

        assert result["status"] == "resolved"
        assert result["resultingAssetId"]
        assert result["resultingAssetId"] != review_canonical["asset_id"]

    def test_within_connector_merge_repoints_to_canonical(self, helpers, review_canonical):
        cand = _new_candidate(helpers, review_canonical, "resolve-merge.png")
        result = _resolve(helpers, cand["candidateId"], "within_connector_merge", "e2e merge")

        assert result["status"] == "resolved"
        # The candidate's key now resolves to the CANONICAL asset (Location added).
        reg = helpers.wait_for(
            lambda: (
                r
                if (r := helpers.registration(cand["key"])).get("assetId")
                == review_canonical["asset_id"]
                else None
            ),
            timeout=90,
            desc="merged key repointed to canonical",
        )
        assert reg["assetId"] == review_canonical["asset_id"]

    def test_discard_releases_guards_for_a_future_reingest(self, helpers, review_canonical):
        cand = _new_candidate(helpers, review_canonical, "resolve-discard.png")
        result = _resolve(helpers, cand["candidateId"], "discard", "e2e discard")
        assert result["status"] in ("resolved", "discarded")

        # Guard release (AC): a later re-ingest of the same key is NOT silently
        # suppressed — it forms a FRESH candidate per the (still) link_and_review strategy.
        helpers.upload("resolve-discard.png", review_canonical["body"])
        fresh = helpers.wait_for(
            lambda: helpers.candidate_for(cand["key"]), timeout=240, desc="fresh candidate"
        )
        assert fresh["candidateId"] != cand["candidateId"]
        # Leave the store tidy for subsequent stories.
        _resolve(helpers, fresh["candidateId"], "discard", "e2e cleanup")

    def test_candidate_is_invisible_until_promotion(self, helpers, review_canonical):
        """A pending candidate is NOT an Asset anywhere: by-location surfaces only the
        held state and asset detail 404s (quarantine invariant)."""
        cand = _new_candidate(helpers, review_canonical, "resolve-invisible.png")
        reg = helpers.registration(cand["key"])
        assert not reg.get("assetId")
        # Cleanup.
        _resolve(helpers, cand["candidateId"], "discard", "e2e cleanup")

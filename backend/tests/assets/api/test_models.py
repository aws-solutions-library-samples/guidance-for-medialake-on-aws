"""Response-model contract tests for the Assets API tree read."""

from __future__ import annotations

from api.models import AssetTreeResponse


def _tree(**location_overrides) -> dict:
    location = {
        "location_id": "loc-1",
        "component_id": "comp-1",
        "provider": "s3",
        "uri": "s3://derived/tenant/t1/assets/a1/representations/rep-1/sha256-abc/vocals.wav",
        "origin": "managed",
        "storage_class": "STANDARD",
        "storage_status": "available",
    }
    location.update(location_overrides)
    return {
        "asset_id": "a1",
        "title": "x",
        "status": "active",
        "asset_type": "audio",
        "representations": [
            {
                "representation_id": "rep-1",
                "purposes": ["stem_vocals"],
                "structure": "single_file",
                "components": [
                    {
                        "component_id": "comp-1",
                        "kind": "audio",
                        "format": "wav",
                        "locations": [location],
                    }
                ],
            }
        ],
        "relationships": [],
    }


def _first_location(tree: dict) -> dict:
    payload = AssetTreeResponse.from_tree(tree).model_dump(mode="json", by_alias=True)
    return payload["representations"][0]["components"][0]["locations"][0]


class TestTheLocationOriginIsReadable:
    """A client has to be able to tell deliverable bytes from bytes it cannot fetch.

    The Files panel offers per-file playback, which only works for managed bytes: a connector
    location lives in a bucket the media distribution does not serve. Without `origin` a
    caller must either hide the control on files it could play, or offer it on files it
    cannot and hand the reader a 403.
    """

    def test_managed_origin_survives_the_response_model(self):
        assert _first_location(_tree())["origin"] == "managed"

    def test_connector_origin_survives_too(self):
        # The negative case is the one that has to be distinguishable; a client that saw only
        # managed values could not tell absence from "not managed".
        assert _first_location(_tree(origin="connector"))["origin"] == "connector"

    def test_a_location_with_no_origin_reads_as_null_rather_than_missing(self):
        # 1 of the 117 rows on the test asset carries no origin. A conservative client treats
        # unknown as not-deliverable, which it can only do if the key is present.
        tree = _tree()
        tree["representations"][0]["components"][0]["locations"][0].pop("origin")

        assert _first_location(tree)["origin"] is None


def test_the_asset_read_carries_each_representations_stamp_verbatim():
    """The stamp's own keys are already the contract's camelCase; the read must not
    re-case them (`writtenAt`, `inlinePrompt`, `nameAtWrite`)."""
    from api.models import AssetTreeResponse

    stamp = {
        "contractVersion": 1,
        "origin": "model",
        "actor": {"kind": "user", "id": "u-1"},
        "contributions": [
            {
                "role": "generation",
                "invocationId": "job-1",
                "assurance": "asserted",
                "model": {"kind": "model", "id": "m", "nameAtWrite": "Higgsfield SOUL V2"},
                "inlinePrompt": {"id": "sha256:" + "a" * 64, "text": "a lighthouse", "length": 12},
            }
        ],
        "derivedFrom": [],
        "writtenAt": "2026-10-03T20:31:00Z",
    }
    tree = {
        "asset_id": "a1",
        "tenant_id": "t1",
        "representations": [
            {"representation_id": "rep-1", "purposes": ["source/original"], "provenance": stamp}
        ],
    }
    payload = AssetTreeResponse.from_tree(tree).model_dump(mode="json", by_alias=True)
    assert payload["representations"][0]["provenance"] == stamp


def test_stored_numbers_on_the_stamp_read_back_as_numbers():
    """DynamoDB returns ``Decimal``; the read must not turn ``length``/``seed`` into strings."""
    from decimal import Decimal

    from api.models import AssetTreeResponse

    tree = {
        "asset_id": "a1",
        "tenant_id": "t1",
        "representations": [
            {
                "representation_id": "rep-1",
                "provenance": {
                    "origin": "model",
                    "contributions": [
                        {
                            "inlinePrompt": {"length": Decimal(118)},
                            "parameters": {"seed": Decimal(42), "cfg": Decimal("7.5")},
                        }
                    ],
                },
            }
        ],
    }
    payload = AssetTreeResponse.from_tree(tree).model_dump(mode="json", by_alias=True)
    c = payload["representations"][0]["provenance"]["contributions"][0]
    assert c["inlinePrompt"]["length"] == 118 and c["parameters"] == {"seed": 42, "cfg": 7.5}


def test_the_asset_read_names_its_source_file():
    from api.models import AssetTreeResponse

    tree = {"asset_id": "a1", "tenant_id": "t1", "source_representation_id": "rep-1"}
    payload = AssetTreeResponse.from_tree(tree).model_dump(mode="json", by_alias=True)
    assert payload["sourceRepresentationId"] == "rep-1"

    bare = AssetTreeResponse.from_tree({"asset_id": "a1", "tenant_id": "t1"})
    assert bare.model_dump(mode="json", by_alias=True)["sourceRepresentationId"] is None


class TestTheLocationCarriesItsStorageTieringFacts:
    """The Files rail derives its tier pill from the asset tree, not from a second read. The three
    facts the derivation needs beyond the class
    and status are the Intelligent-Tiering access tier (an IT object in Archive Access is
    offline), the `medialake-tier` tag last written (a colder move waiting for the
    lifecycle rule reads as `queued`), and the restored copy's expiry.

    Found live: the Worker had tagged the object and the Location carried `tier_tag`, but
    the response model dropped it, so after a refresh the deck showed no pill at all.
    """

    def test_tier_tag_access_tier_and_restore_expiry_survive_the_response_model(self):
        loc = _first_location(
            _tree(
                tier_tag="STANDARD_IA",
                access_tier="ARCHIVE_ACCESS",
                restore_expiry="2026-12-05T00:00:00Z",
            )
        )
        assert loc["tierTag"] == "STANDARD_IA"
        assert loc["accessTier"] == "ARCHIVE_ACCESS"
        assert loc["restoreExpiry"] == "2026-12-05T00:00:00Z"

    def test_they_read_as_null_rather_than_missing_on_an_untouched_location(self):
        loc = _first_location(_tree())
        assert loc["tierTag"] is None and loc["accessTier"] is None

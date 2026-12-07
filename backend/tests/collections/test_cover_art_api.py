"""Route tests for PUT/DELETE /collections/{id}/cover-art/{slot}.

The collection card's image. What is worth asserting is the boundaries and the
supersede bookkeeping — the parts that fail quietly rather than loudly:

* a stored object the follow-on write then failed to reference must be TAGGED,
  or the lifecycle rule (which only reclaims tagged objects) leaves it forever;
* re-choosing identical bytes must NOT tag the current cover, because a
  content-addressed key means the "previous" object is the same object;
* an attributed image with an incomplete credit must be refused before storage.

"""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

TABLE = "test-collections-cover-art"
TENANT = "tenant-1"
OWNER = "user-owner"
BUCKET = "example-test-display-bucket"

os.environ.setdefault("COLLECTIONS_TABLE_NAME", TABLE)
os.environ.setdefault("DISPLAY_BUCKET", BUCKET)

_src = str(Path(__file__).resolve().parents[2] / "src")
_collections_src = str(Path(__file__).resolve().parents[2] / "src" / "collections")
for _p in (_src, _collections_src):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def png_bytes(width: int = 800, height: int = 1200) -> bytes:
    """A PNG whose IHDR carries real dimensions (display_art reads the header)."""
    return (
        b"\x89PNG\r\n\x1a\n"
        + (13).to_bytes(4, "big")
        + b"IHDR"
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
        + b"\x08\x06\x00\x00\x00"
        + b"\x00" * 64
    )


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _create_table(dynamodb):
    return dynamodb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI4PK", "AttributeType": "S"},
            {"AttributeName": "GSI4SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI4",
                "KeySchema": [
                    {"AttributeName": "GSI4PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI4SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _event(method: str, path: str, body=None, query: dict[str, str] | None = None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": query,
        "multiValueQueryStringParameters": ({k: [v] for k, v in query.items()} if query else None),
        "headers": {
            "Content-Type": "application/json",
            "Host": "t.execute-api.us-east-1.amazonaws.com",
        },
        "multiValueHeaders": {},
        "requestContext": {
            "accountId": "1",
            "apiId": "t",
            "httpMethod": method,
            "identity": {"sourceIp": "127.0.0.1"},
            "path": path,
            "protocol": "HTTP/1.1",
            "requestId": "r",
            "requestTime": "01/Jan/2026:00:00:00 +0000",
            "requestTimeEpoch": 0,
            "resourceId": "r",
            "resourcePath": path,
            "stage": "test",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "stageVariables": None,
    }


def _fake_context(user_id=OWNER):
    ctx = MagicMock()
    ctx.tenant_id = TENANT
    ctx.user_id = user_id
    ctx.is_admin = False
    ctx.teams = []
    ctx.raw_claims = {}
    return ctx


class _NullPublisher:
    def publish(self, event):  # noqa: ANN001, ARG002
        return None


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("DISPLAY_BUCKET", BUCKET)
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)

        # Reset the layer's cached S3 client so it binds inside this moto context.
        from shared_utilities import display_art

        display_art._s3_client = None

        import dependencies as deps
        from handler import app

        deps.TABLE_NAME = TABLE

        from domain.services import CollectionsService
        from infra.repositories import CollectionsRepository

        CollectionsService(CollectionsRepository(TABLE, TENANT)).seed_default_type(TENANT)

        def call(method, path, body=None, ctx=None, query=None):
            with (
                patch.object(deps, "get_current_context", return_value=ctx or _fake_context()),
                patch.object(deps, "EventBridgePublisher", _NullPublisher),
            ):
                raw = app.resolve(_event(method, path, body, query), MagicMock())
            parsed = json.loads(raw["body"]) if raw.get("body") else {}
            return raw["statusCode"], parsed

        call.s3 = s3  # type: ignore[attr-defined]
        yield call
        display_art._s3_client = None


def _collection(api) -> str:
    status, payload = api("POST", "/collections", {"name": "Campaign"})
    assert status == 201, payload
    return payload["data"]["collectionId"]


def _tags(s3, key: str) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in s3.get_object_tagging(Bucket=BUCKET, Key=key)["TagSet"]}


class TestWriteCoverArt:
    def test_stores_the_image_and_records_it_on_the_collection(self, api):
        cid = _collection(api)
        status, payload = api(
            "PUT", f"/collections/{cid}/cover-art/poster", {"imageBase64": _b64(png_bytes())}
        )

        assert status == 200, payload
        cover = payload["data"]["coverArt"]["poster"]
        assert cover["mediaPath"].startswith("/media/display/")
        assert f"/collection/{cid}/poster/" in cover["mediaPath"]
        assert cover["aspect"] == "2:3"
        assert cover["origin"] == "human"
        # The object is really there, under the collection's own prefix.
        api.s3.head_object(Bucket=BUCKET, Key=cover["objectKey"])

    def test_is_never_a_catalog_asset(self, api):
        """No Asset/Representation is created, so asset search can never see it.

        Asserted through the collection's own asset_count: a cover that counted as
        a member would be the first symptom of the object having been registered.
        """
        cid = _collection(api)
        _, payload = api(
            "PUT", f"/collections/{cid}/cover-art/poster", {"imageBase64": _b64(png_bytes())}
        )
        assert payload["data"]["assetCount"] == 0

    def test_slots_are_independent(self, api):
        cid = _collection(api)
        api("PUT", f"/collections/{cid}/cover-art/poster", {"imageBase64": _b64(png_bytes())})
        status, payload = api(
            "PUT",
            f"/collections/{cid}/cover-art/banner",
            {"imageBase64": _b64(png_bytes(1600, 900))},
        )
        assert status == 200
        assert set(payload["data"]["coverArt"]) == {"poster", "banner"}

    def test_unknown_slot_is_refused(self, api):
        cid = _collection(api)
        status, _ = api(
            "PUT", f"/collections/{cid}/cover-art/hero", {"imageBase64": _b64(png_bytes())}
        )
        assert status == 400

    def test_bad_base64_is_refused(self, api):
        cid = _collection(api)
        status, _ = api(
            "PUT", f"/collections/{cid}/cover-art/poster", {"imageBase64": "not base64!!"}
        )
        assert status == 400

    def test_svg_is_refused_by_the_shared_ingest_policy(self, api):
        cid = _collection(api)
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>x()</script></svg>'
        status, _ = api("PUT", f"/collections/{cid}/cover-art/poster", {"imageBase64": _b64(svg)})
        assert status == 400

    def test_crop_and_source_asset_ride_along_as_provenance(self, api):
        """The stored bytes are already cropped; the rect records the framing a
        later re-crop should open with."""
        cid = _collection(api)
        _, payload = api(
            "PUT",
            f"/collections/{cid}/cover-art/poster",
            {
                "imageBase64": _b64(png_bytes()),
                "crop": {"x": 10, "y": 20, "width": 400, "height": 600},
                "sourceAssetId": "a-7",
            },
        )
        cover = payload["data"]["coverArt"]["poster"]
        assert cover["crop"]["width"] == 400
        assert cover["sourceAssetId"] == "a-7"


class TestAttribution:
    def test_attributed_art_without_credit_is_refused(self, api):
        cid = _collection(api)
        status, _ = api(
            "PUT",
            f"/collections/{cid}/cover-art/poster",
            {
                "imageBase64": _b64(png_bytes()),
                "attribution": {"attributionRequired": True, "creatorName": "A. Photographer"},
            },
        )
        assert status == 400
        assert api.s3.list_objects_v2(Bucket=BUCKET).get("KeyCount", 0) == 0

    def test_complete_attribution_is_stored(self, api):
        cid = _collection(api)
        status, payload = api(
            "PUT",
            f"/collections/{cid}/cover-art/poster",
            {
                "imageBase64": _b64(png_bytes()),
                "attribution": {
                    "attributionRequired": True,
                    "creatorName": "A. Photographer",
                    "licenseCode": "CC-BY-4.0",
                    "licenseUrl": "https://creativecommons.org/licenses/by/4.0/",
                    "sourcePageUrl": "https://commons.wikimedia.org/wiki/File:X.jpg",
                    "modifications": ["cropped"],
                },
            },
        )
        assert status == 200
        stored = payload["data"]["coverArt"]["poster"]["attribution"]
        assert stored["licenseCode"] == "CC-BY-4.0"
        assert stored["modifications"] == ["cropped"]


class TestSupersedeBookkeeping:
    def test_the_replaced_object_is_tagged_not_deleted(self, api):
        """Tag, so a wrong choice stays recoverable for the retention window."""
        cid = _collection(api)
        _, first = api(
            "PUT", f"/collections/{cid}/cover-art/poster", {"imageBase64": _b64(png_bytes())}
        )
        old_key = first["data"]["coverArt"]["poster"]["objectKey"]

        _, second = api(
            "PUT",
            f"/collections/{cid}/cover-art/poster",
            {"imageBase64": _b64(png_bytes(801, 1200))},
        )
        new_key = second["data"]["coverArt"]["poster"]["objectKey"]

        assert new_key != old_key
        assert _tags(api.s3, old_key) == {"medialake-superseded": "true"}
        api.s3.head_object(Bucket=BUCKET, Key=old_key)  # still recoverable
        assert _tags(api.s3, new_key) == {}

    def test_re_choosing_identical_bytes_does_not_tag_the_current_cover(self, api):
        """Identical bytes produce the same content-addressed key.

        The "previous" object IS the current one, so tagging it would schedule the
        live cover for deletion.
        """
        cid = _collection(api)
        body = {"imageBase64": _b64(png_bytes())}
        _, first = api("PUT", f"/collections/{cid}/cover-art/poster", body)
        key = first["data"]["coverArt"]["poster"]["objectKey"]

        api("PUT", f"/collections/{cid}/cover-art/poster", body)

        assert _tags(api.s3, key) == {}

    def test_a_previously_superseded_object_is_untagged_when_chosen_again(self, api):
        cid = _collection(api)
        original = {"imageBase64": _b64(png_bytes())}
        _, first = api("PUT", f"/collections/{cid}/cover-art/poster", original)
        key = first["data"]["coverArt"]["poster"]["objectKey"]

        api(
            "PUT",
            f"/collections/{cid}/cover-art/poster",
            {"imageBase64": _b64(png_bytes(801, 1200))},
        )
        assert _tags(api.s3, key) == {"medialake-superseded": "true"}

        api("PUT", f"/collections/{cid}/cover-art/poster", original)
        assert _tags(api.s3, key) == {}, (
            "re-selecting art must clear its supersede tag, or the lifecycle rule "
            "deletes the cover that is now live"
        )

    def test_a_forbidden_write_abandons_the_stored_object(self, api):
        """The bytes land before authorization is checked by the service.

        Nothing will reference them, and the lifecycle rule only reclaims TAGGED
        objects — so the route has to tag its own orphan on the failure path.
        """
        cid = _collection(api)
        status, _ = api(
            "PUT",
            f"/collections/{cid}/cover-art/poster",
            {"imageBase64": _b64(png_bytes())},
            ctx=_fake_context(user_id="a-stranger"),
        )
        assert status == 403
        keys = [obj["Key"] for obj in api.s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]
        assert keys, "the object was stored before the authorization failure"
        for key in keys:
            assert _tags(api.s3, key) == {"medialake-superseded": "true"}


class TestDeleteCoverArt:
    def test_clears_the_slot_and_tags_the_object(self, api):
        cid = _collection(api)
        _, created = api(
            "PUT", f"/collections/{cid}/cover-art/poster", {"imageBase64": _b64(png_bytes())}
        )
        key = created["data"]["coverArt"]["poster"]["objectKey"]

        status, payload = api("DELETE", f"/collections/{cid}/cover-art/poster")

        assert status == 200
        assert "poster" not in payload["data"].get("coverArt", {})
        assert _tags(api.s3, key) == {"medialake-superseded": "true"}

    def test_deleting_an_empty_slot_is_not_an_error(self, api):
        cid = _collection(api)
        status, _ = api("DELETE", f"/collections/{cid}/cover-art/poster")
        assert status == 200


_ATTRIBUTION = {
    "attributionRequired": True,
    "creatorName": "A. Photographer",
    "licenseCode": "CC-BY-4.0",
    "licenseUrl": "https://creativecommons.org/licenses/by/4.0/",
    "sourcePageUrl": "https://commons.wikimedia.org/wiki/File:X.jpg",
}


def _credits(api, ctx=None, **query):
    status, payload = api("GET", "/collections/art-credits", ctx=ctx, query=query or None)
    assert status == 200, payload
    return payload["data"]["items"]


class TestCoverArtCredits:
    """GET /collections/art-credits — the collections half of the credits surface.

    What matters here is not that the list renders: it is that the list cannot
    disagree with what is on screen, and cannot become a way to see collections the
    caller has no access to.
    """

    def test_lists_attributed_covers(self, api):
        cid = _collection(api)
        api(
            "PUT",
            f"/collections/{cid}/cover-art/poster",
            {"imageBase64": _b64(png_bytes()), "attribution": _ATTRIBUTION},
        )

        items = _credits(api)

        assert len(items) == 1
        assert items[0]["collectionId"] == cid
        assert items[0]["collectionName"] == "Campaign"
        assert items[0]["slot"] == "poster"
        assert items[0]["attribution"]["licenseCode"] == "CC-BY-4.0"
        assert items[0]["mediaPath"].startswith("/media/display/")

    def test_unattributed_cover_is_hidden_by_default_and_shown_in_audit_mode(self, api):
        """The default is the set with a credit to HONOUR; audit mode is provenance.

        A CC0 image legally needs no credit, so listing it by default would pad the
        obligation list with entries nobody has to act on — but an operator asking
        "where did our art come from?" still needs to see it.
        """
        cid = _collection(api)
        api("PUT", f"/collections/{cid}/cover-art/poster", {"imageBase64": _b64(png_bytes())})

        assert _credits(api) == []

        audited = _credits(api, attributedOnly="false")
        assert len(audited) == 1
        assert "attribution" not in audited[0]

    def test_one_entry_per_slot_not_per_collection(self, api):
        """Two covers from different sources owe two distinct credits."""
        cid = _collection(api)
        api(
            "PUT",
            f"/collections/{cid}/cover-art/poster",
            {"imageBase64": _b64(png_bytes()), "attribution": _ATTRIBUTION},
        )
        api(
            "PUT",
            f"/collections/{cid}/cover-art/banner",
            {
                "imageBase64": _b64(png_bytes(1600, 900)),
                "attribution": {**_ATTRIBUTION, "creatorName": "B. Photographer"},
            },
        )

        items = _credits(api)

        assert {item["slot"] for item in items} == {"poster", "banner"}
        assert {item["attribution"]["creatorName"] for item in items} == {
            "A. Photographer",
            "B. Photographer",
        }

    def test_excludes_collections_the_caller_cannot_read(self, api):
        """The list rides the owning resource's read permission, nothing weaker.

        Otherwise the credits page becomes an enumeration side channel: a stranger
        could not open the collection but could learn it exists, what it is called,
        and what art it displays.
        """
        cid = _collection(api)
        api(
            "PUT",
            f"/collections/{cid}/cover-art/poster",
            {"imageBase64": _b64(png_bytes()), "attribution": _ATTRIBUTION},
        )

        stranger = _fake_context(user_id="user-stranger")
        assert _credits(api, ctx=stranger) == []
        # ...and the owner still sees it, so the empty list above is the authz
        # filter and not an empty tenant.
        assert len(_credits(api)) == 1

    def test_a_cleared_cover_leaves_the_credits_list(self, api):
        """Reads the same row the card reads, so the two cannot drift apart."""
        cid = _collection(api)
        api(
            "PUT",
            f"/collections/{cid}/cover-art/poster",
            {"imageBase64": _b64(png_bytes()), "attribution": _ATTRIBUTION},
        )
        assert len(_credits(api)) == 1

        api("DELETE", f"/collections/{cid}/cover-art/poster")

        assert _credits(api) == []

    def test_collections_without_cover_art_are_not_listed(self, api):
        """``cover_art`` is present-but-empty on every collection.

        ``attribute_exists`` would therefore match the whole tenant; the filter has
        to test the map's SIZE. This is the test that fails if that regresses.
        """
        _collection(api)

        assert _credits(api, attributedOnly="false") == []

    def test_the_literal_path_is_not_shadowed_by_the_id_matcher(self, api):
        """``/collections/<collection_id>`` must not swallow ``art-credits``.

        ``cover_art`` is imported before ``manage_collections`` in ``handler.py``
        precisely so this literal registers first. Imported the other way round,
        this request looks up a collection whose id is "art-credits" and 404s.
        """
        status, payload = api("GET", "/collections/art-credits")

        assert status == 200, payload
        assert "items" in payload["data"]


class TestAspectContract:
    """``aspect`` is the slot's reserved shape; ``imageAspect`` is the real pixels.

    Reporting only the slot's ratio produced a self-contradictory record: a cover
    stored in ``banner`` came back claiming ``16:9`` beside ``width``/``height`` that
    were 3:4, because this service deliberately does not crop. A consumer trusting
    ``aspect`` for layout would be wrong. Found in post-deploy validation against a
    real environment.
    """

    def test_a_matching_image_reports_the_same_shape_twice(self, api):
        cid = _collection(api)
        status, payload = api(
            "PUT",
            f"/collections/{cid}/cover-art/banner",
            {"imageBase64": _b64(png_bytes(1600, 900))},
        )

        assert status == 200, payload
        cover = payload["data"]["coverArt"]["banner"]
        assert cover["aspect"] == "16:9"
        assert cover["imageAspect"] == "16:9"

    def test_a_mismatched_image_is_reported_honestly(self, api):
        """The slot still frames 16:9, but the record admits the pixels are 3:4."""
        cid = _collection(api)
        status, payload = api(
            "PUT",
            f"/collections/{cid}/cover-art/banner",
            {"imageBase64": _b64(png_bytes(1200, 1600))},
        )

        assert status == 200, payload
        cover = payload["data"]["coverArt"]["banner"]
        assert cover["aspect"] == "16:9", "the slot's reserved shape is unchanged"
        assert cover["imageAspect"] == "3:4", "the stored pixels are stated as they are"
        assert cover["width"] == 1200
        assert cover["height"] == 1600

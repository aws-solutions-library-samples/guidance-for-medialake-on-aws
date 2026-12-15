"""Cover reclamation after the row update, response views, credits and the image URL."""

from __future__ import annotations

import hashlib
import json

import pytest
from domain import cover as cv
from domain.access import Caller
from domain.errors import CollectionNotFoundError, CollectionValidationError
from domain.models import GrantLevel
from infra.cover_adapters import DisplayBucketReclaimer

from shared_utilities.exceptions import NotFoundError

from .cover_support import (
    BUCKET,
    FakeAssets,
    RecordingReclaimer,
    b64,
    cover_service,
    key_of,
    make_bucket,
    png,
)
from .service_support import OTHER, OWNER, grant_to, make

ASSET = cv.CoverRequest(cv.SOURCE_ASSET, asset_id="a1")
STRANGER = Caller("u-stranger", "tenant-1")


def upload(data: bytes, credit: str | None = None) -> cv.CoverRequest:
    return cv.parse_request("upload", image_base64=b64(data), credit=credit)


@pytest.fixture
def s3(dynamodb):
    return make_bucket()


@pytest.fixture
def reclaimer():
    return RecordingReclaimer()


@pytest.fixture
def covers(repo, service, s3, reclaimer):
    return cover_service(repo, service, s3, FakeAssets(), reclaimer)


@pytest.fixture
def col(service):
    return make(service)


class TestReclamation:
    def test_the_replaced_upload_is_tagged_after_the_row_update(self, covers, col, repo, reclaimer):
        first, second = png(300, 300), png(310, 300)
        covers.set_cover(OWNER, col.collection_id, "poster", upload(first), set_by="user:u")
        assert reclaimer.calls == []
        covers.set_cover(OWNER, col.collection_id, "poster", upload(second), set_by="user:u")
        assert reclaimer.reclaimed == [key_of(first, col.collection_id)]
        stored = repo.get(col.collection_id).cover["poster"]["key"]
        assert stored == key_of(second, col.collection_id)

    @pytest.mark.parametrize("replacement", ["asset", "auto"])
    def test_switching_away_from_an_upload_tags_it(self, covers, col, reclaimer, replacement):
        data = png()
        covers.set_cover(OWNER, col.collection_id, "poster", upload(data), set_by="user:u")
        if replacement == "asset":
            covers.set_cover(OWNER, col.collection_id, "poster", ASSET, set_by="user:u")
        else:
            covers.reset_cover(OWNER, col.collection_id, "poster", set_by="user:u")
        assert reclaimer.reclaimed == [key_of(data, col.collection_id)]

    def test_an_upload_another_slot_still_shows_is_not_tagged(self, covers, col, reclaimer):
        data = png()
        covers.set_cover(OWNER, col.collection_id, "poster", upload(data), set_by="user:u")
        covers.set_cover(OWNER, col.collection_id, "banner", upload(data), set_by="user:u")
        covers.reset_cover(OWNER, col.collection_id, "poster", set_by="user:u")
        assert reclaimer.calls == []
        covers.reset_cover(OWNER, col.collection_id, "banner", set_by="user:u")
        assert reclaimer.reclaimed == [key_of(data, col.collection_id)]

    def test_a_failed_row_update_tags_only_the_unreferenced_new_object(
        self, covers, col, repo, reclaimer, monkeypatch
    ):
        old, new = png(300, 300), png(320, 300)
        covers.set_cover(OWNER, col.collection_id, "poster", upload(old), set_by="user:u")

        def boom(*args, **kwargs):
            raise RuntimeError("write failed")

        monkeypatch.setattr(repo, "set_cover_slot", boom)
        with pytest.raises(RuntimeError):
            covers.set_cover(OWNER, col.collection_id, "poster", upload(new), set_by="user:u")
        assert reclaimer.reclaimed == [key_of(new, col.collection_id)]
        assert repo.get(col.collection_id).cover["poster"]["key"] == key_of(old, col.collection_id)

    def test_a_failed_update_of_bytes_the_row_references_tags_nothing(
        self, covers, col, repo, reclaimer, monkeypatch
    ):
        data = png()
        covers.set_cover(OWNER, col.collection_id, "poster", upload(data), set_by="user:u")

        def boom(*args, **kwargs):
            raise RuntimeError("write failed")

        monkeypatch.setattr(repo, "set_cover_slot", boom)
        with pytest.raises(RuntimeError):
            covers.set_cover(OWNER, col.collection_id, "poster", upload(data), set_by="user:u")
        assert reclaimer.calls == []

    def test_a_tagging_failure_does_not_fail_the_request(self, covers, col, repo, reclaimer):
        reclaimer.fail = True
        covers.set_cover(OWNER, col.collection_id, "poster", upload(png()), set_by="user:u")
        covers.set_cover(OWNER, col.collection_id, "poster", ASSET, set_by="user:u")
        assert repo.get(col.collection_id).cover["poster"]["source"] == "asset"

    def test_the_bucket_reclaimer_tags_only_this_tenants_collection_keys(self, s3):
        mine = "tenant/tenant-1/collections/c1/cover/x"
        theirs = "tenant/tenant-2/collections/c1/cover/y"
        for key in (mine, theirs):
            s3.put_object(Bucket=BUCKET, Key=key, Body=b"x")
        DisplayBucketReclaimer(BUCKET).reclaim("tenant-1", [mine, theirs])

        def tags(key):
            return {t["Key"] for t in s3.get_object_tagging(Bucket=BUCKET, Key=key)["TagSet"]}

        assert tags(mine) == {"medialake-superseded"}
        assert tags(theirs) == set()


class TestViews:
    def test_the_view_has_references_and_never_a_storage_key(self, covers, col, repo):
        data = png()
        covers.set_cover(OWNER, col.collection_id, "poster", upload(data, "Credit"), set_by="u")
        covers.set_cover(OWNER, col.collection_id, "banner", ASSET, set_by="user:u")
        view = cv.cover_view(repo.get(col.collection_id))
        assert view["poster"]["source"] == "upload" and view["poster"]["hasImage"] is True
        assert (
            view["poster"]["imagePath"]
            == f"/collections/{col.collection_id}/cover/poster/image-url"
        )
        assert view["banner"]["assetId"] == "a1" and view["banner"]["setBy"] == "user:u"
        assert view["square"] == {"source": "auto", "refs": []}
        text = json.dumps(view)
        assert hashlib.sha256(data).hexdigest() not in text and "tenant/" not in text

    def test_the_auto_slot_lists_the_stored_refs(self, col, repo):
        repo.set_auto_cover(col.collection_id, ["ASSET#a", "ASSET#b"])
        row = repo.get(col.collection_id)
        assert row.version == col.version  # a derived value: no version bump
        assert cv.cover_view(row)["square"]["refs"] == [
            {"refKey": "ASSET#a"},
            {"refKey": "ASSET#b"},
        ]

    def test_auto_cover_on_a_missing_row_writes_nothing(self, repo):
        assert repo.set_auto_cover("missing", ["ASSET#a"]) is False

    def test_credits_are_upload_credits_and_asset_references_only(self, covers, col):
        covers.set_cover(OWNER, col.collection_id, "poster", upload(png(), "Photo: P"), set_by="u")
        proxy = cv.CoverRequest(cv.SOURCE_ASSET, asset_id="a2", representation="proxy")
        covers.set_cover(OWNER, col.collection_id, "banner", proxy, set_by="u")
        covers.set_cover(OWNER, col.collection_id, "square", upload(png(220, 220)), set_by="u")
        assert covers.credits(OWNER, col.collection_id) == [
            {"slot": "poster", "source": "upload", "credit": "Photo: P"},
            {"slot": "banner", "source": "asset", "assetId": "a2", "representation": "proxy"},
        ]

    def test_a_viewer_reads_credits_and_a_stranger_does_not(self, covers, col, repo):
        grant_to(repo, col.collection_id, "u-other", GrantLevel.VIEWER)
        assert covers.credits(OTHER, col.collection_id) == []
        with pytest.raises(CollectionNotFoundError):
            covers.credits(STRANGER, col.collection_id)


class TestImageUrl:
    def test_a_reader_gets_a_presigned_url_for_an_upload(self, covers, col, repo):
        data = png()
        covers.set_cover(OWNER, col.collection_id, "poster", upload(data), set_by="user:u")
        grant_to(repo, col.collection_id, "u-other", GrantLevel.VIEWER)
        url = covers.image_url(OTHER, col.collection_id, "poster")
        assert key_of(data, col.collection_id) in url and "Signature" in url

    def test_the_url_comes_with_the_instant_it_stops_working(self, covers, col):
        covers.set_cover(OWNER, col.collection_id, "poster", upload(png()), set_by="user:u")
        url, expires_at = covers.image_url_with_expiry(OWNER, col.collection_id, "poster")
        assert "Signature" in url
        assert expires_at.endswith("Z") and "T" in expires_at

    def test_a_stranger_is_not_found(self, covers, col):
        covers.set_cover(OWNER, col.collection_id, "poster", upload(png()), set_by="user:u")
        with pytest.raises(CollectionNotFoundError):
            covers.image_url(STRANGER, col.collection_id, "poster")

    @pytest.mark.parametrize("source", ["asset", "auto", "none"])
    def test_a_slot_that_is_not_an_upload_has_no_image(self, covers, col, source):
        if source == "asset":
            covers.set_cover(OWNER, col.collection_id, "poster", ASSET, set_by="user:u")
        elif source == "auto":
            covers.reset_cover(OWNER, col.collection_id, "poster", set_by="user:u")
        with pytest.raises(NotFoundError):
            covers.image_url(OWNER, col.collection_id, "poster")


class TestRequestShape:
    @pytest.mark.parametrize(
        ("source", "extra"),
        [
            ("asset", {"image_base64": "AAAA"}),
            ("upload", {"asset_id": "a1"}),
            ("auto", {"asset_id": "a1"}),
            ("asset", {}),
            ("upload", {}),
            ("url", {}),
        ],
    )
    def test_each_source_takes_only_its_own_fields(self, source, extra):
        with pytest.raises(CollectionValidationError):
            cv.parse_request(source, **extra)

    @pytest.mark.parametrize("asset_id", ["", "../x", "a b", "a/b", "x" * 200])
    def test_an_asset_id_must_be_a_plain_id(self, asset_id):
        with pytest.raises(CollectionValidationError):
            cv.parse_request("asset", asset_id=asset_id)

    def test_a_huge_base64_text_is_refused_before_it_is_decoded(self):
        with pytest.raises(CollectionValidationError) as caught:
            cv.parse_request("upload", image_base64="A" * (cv.MAX_BASE64_CHARS + 1))
        assert caught.value.error_code == "IMAGE_TOO_LARGE"

    def test_a_credit_loses_control_characters_and_has_a_limit(self):
        assert cv.clean_credit("a\x00b\nc") == "abc"
        assert cv.clean_credit("   ") is None
        with pytest.raises(CollectionValidationError):
            cv.clean_credit("x" * 501)

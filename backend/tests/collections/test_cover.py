"""Cover: the three sources, uploads, and authorization before any byte is stored."""

from __future__ import annotations

import pytest
from domain import cover as cv
from domain.access import Caller
from domain.errors import (
    CollectionNotFoundError,
    CollectionStateError,
    CollectionValidationError,
)
from domain.models import GrantLevel

from shared_utilities.exceptions import CircuitBreakerOpenError, ForbiddenError

from .cover_support import (
    BUCKET,
    FakeAssets,
    RecordingReclaimer,
    b64,
    cover_service,
    jpeg,
    key_of,
    make_bucket,
    png,
    stored_keys,
)
from .service_support import OTHER, OWNER, grant_to, make

ASSET = cv.CoverRequest(cv.SOURCE_ASSET, asset_id="a1")


def upload(data: bytes, credit: str | None = None) -> cv.CoverRequest:
    return cv.parse_request("upload", image_base64=b64(data), credit=credit)


@pytest.fixture
def s3(dynamodb):  # moto is active through the dynamodb fixture
    return make_bucket()


@pytest.fixture
def assets():
    return FakeAssets()


@pytest.fixture
def reclaimer():
    return RecordingReclaimer()


@pytest.fixture
def covers(repo, service, s3, assets, reclaimer):
    return cover_service(repo, service, s3, assets, reclaimer)


@pytest.fixture
def col(service):
    return make(service)


class TestAssetAndAuto:
    def test_asset_source_is_recorded_with_the_setter(self, covers, col, repo):
        request = cv.CoverRequest(cv.SOURCE_ASSET, asset_id="a1", representation="poster")
        resolved = covers.set_cover(
            OWNER, col.collection_id, "poster", request, set_by="user:u-owner"
        )
        entry = repo.get(col.collection_id).cover["poster"]
        assert entry["source"] == "asset" and entry["asset_id"] == "a1"
        assert entry["representation"] == "poster"
        assert entry["set_by"] == "user:u-owner" and entry["set_at"].endswith("Z")
        assert resolved.collection.version == col.version + 1

    def test_an_unknown_asset_is_refused_and_nothing_is_written(self, covers, col, repo):
        request = cv.CoverRequest(cv.SOURCE_ASSET, asset_id="nope")
        with pytest.raises(CollectionValidationError) as caught:
            covers.set_cover(OWNER, col.collection_id, "poster", request, set_by="user:x")
        assert caught.value.error_code == "ASSET_NOT_FOUND"
        assert repo.get(col.collection_id).cover == {}

    def test_an_assets_outage_is_not_read_as_not_found(self, covers, col, repo, assets):
        assets.down = True
        with pytest.raises(CircuitBreakerOpenError):
            covers.set_cover(OWNER, col.collection_id, "poster", ASSET, set_by="user:x")
        assert repo.get(col.collection_id).cover == {}

    def test_reset_goes_back_to_auto_and_records_the_setter(self, covers, col, repo):
        covers.set_cover(OWNER, col.collection_id, "banner", ASSET, set_by="user:a")
        covers.reset_cover(OWNER, col.collection_id, "banner", set_by="service:pipe")
        entry = repo.get(col.collection_id).cover["banner"]
        assert entry["source"] == "auto" and entry["set_by"] == "service:pipe"

    def test_slots_are_independent(self, covers, col, repo):
        other = cv.CoverRequest(cv.SOURCE_ASSET, asset_id="a2")
        covers.set_cover(OWNER, col.collection_id, "poster", ASSET, set_by="user:a")
        covers.set_cover(OWNER, col.collection_id, "banner", other, set_by="user:a")
        cover = repo.get(col.collection_id).cover
        assert (cover["poster"]["asset_id"], cover["banner"]["asset_id"]) == ("a1", "a2")

    def test_a_cover_write_does_not_undo_a_concurrent_rename(self, covers, col, repo, service):
        service.update(OWNER, col.collection_id, expected_version=col.version, name="Renamed")
        covers.set_cover(OWNER, col.collection_id, "poster", ASSET, set_by="user:a")
        row = repo.get(col.collection_id)
        assert row.name == "Renamed" and row.cover["poster"]["asset_id"] == "a1"

    def test_a_row_without_a_cover_map_takes_the_whole_map_form(self, covers, col, repo):
        repo._table.update_item(  # noqa: SLF001 - a row written without the map
            Key=repo._core_key(col.collection_id),  # noqa: SLF001
            UpdateExpression="REMOVE cover",
        )
        covers.set_cover(OWNER, col.collection_id, "square", ASSET, set_by="user:a")
        assert repo.get(col.collection_id).cover["square"]["asset_id"] == "a1"

    def test_an_unknown_slot_is_a_400(self, covers, col):
        with pytest.raises(CollectionValidationError):
            covers.set_cover(OWNER, col.collection_id, "hero", ASSET, set_by="user:a")


class TestUpload:
    def test_bytes_are_stored_content_addressed_and_the_row_references_the_key(
        self, covers, col, repo, s3
    ):
        data = png(600, 400)
        request = upload(data, "  Photo: A. Person ")
        covers.set_cover(OWNER, col.collection_id, "poster", request, set_by="user:u")
        key = key_of(data, col.collection_id)
        assert stored_keys(s3) == [key]
        assert s3.head_object(Bucket=BUCKET, Key=key)["ContentType"] == "image/png"
        entry = repo.get(col.collection_id).cover["poster"]
        assert entry["key"] == key and entry["credit"] == "Photo: A. Person"
        assert (entry["width"], entry["height"], entry["content_type"]) == (600, 400, "image/png")

    def test_the_same_bytes_again_write_the_same_object(self, covers, col, s3, reclaimer):
        for _ in range(2):
            covers.set_cover(OWNER, col.collection_id, "poster", upload(png()), set_by="user:u")
        assert len(stored_keys(s3)) == 1
        assert reclaimer.calls == []  # an identical re-upload never tags the live cover

    @pytest.mark.parametrize(
        "data",
        [
            b"GIF89a" + b"\x00" * 64,
            b"<svg xmlns='http://www.w3.org/2000/svg' width='600' height='400'></svg>",
            b"%PDF-1.7 not an image",
            png(199, 400),
            png(400, 199),
            png(4097, 400),
            png(400, 4097),
            b"\x89PNG\r\n\x1a\n" + b"\x00" * 4,
        ],
        ids=["gif", "svg", "pdf", "narrow", "short", "wide", "tall", "truncated"],
    )
    def test_bad_images_are_refused_and_nothing_is_stored(self, covers, col, s3, data):
        with pytest.raises(Exception) as caught:  # noqa: PT011
            covers.set_cover(OWNER, col.collection_id, "poster", upload(data), set_by="user:u")
        assert getattr(caught.value, "status_code", None) == 400
        assert stored_keys(s3) == []

    def test_dimension_bounds_are_inclusive(self, covers, col):
        for size in ((200, 200), (4096, 4096)):
            request = upload(png(*size))
            covers.set_cover(OWNER, col.collection_id, "square", request, set_by="user:u")
        covers.set_cover(OWNER, col.collection_id, "square", upload(jpeg()), set_by="user:u")

    def test_the_type_is_read_from_the_bytes(self, covers, col, repo):
        covers.set_cover(OWNER, col.collection_id, "poster", upload(jpeg()), set_by="user:u")
        assert repo.get(col.collection_id).cover["poster"]["content_type"] == "image/jpeg"

    def test_the_size_limit_is_two_mib(self, covers, col, s3):
        fits = png(pad=cv.MAX_UPLOAD_BYTES - 200)
        covers.set_cover(OWNER, col.collection_id, "poster", upload(fits), set_by="user:u")
        too_big = png(pad=cv.MAX_UPLOAD_BYTES)
        before = stored_keys(s3)
        with pytest.raises(CollectionValidationError) as caught:
            covers.set_cover(OWNER, col.collection_id, "poster", upload(too_big), set_by="user:u")
        assert caught.value.error_code == "IMAGE_TOO_LARGE"
        assert stored_keys(s3) == before

    def test_text_that_is_not_base64_is_refused(self, covers, col):
        bad = cv.CoverRequest(cv.SOURCE_UPLOAD, image_base64="not base64!!")
        with pytest.raises(CollectionValidationError):
            covers.set_cover(OWNER, col.collection_id, "poster", bad, set_by="u")

    def test_exif_is_refused(self, covers, col, s3):
        with pytest.raises(Exception) as caught:  # noqa: PT011
            covers.set_cover(
                OWNER, col.collection_id, "poster", upload(png() + b"Exif\x00\x00"), set_by="u"
            )
        assert caught.value.status_code == 400 and stored_keys(s3) == []


class TestAuthorizeBeforeAnyByte:
    """Defect 5: the old route stored the bytes, tagged the live cover for deletion, and only
    then checked that the caller could edit."""

    @pytest.fixture
    def live(self, covers, col, s3):
        data = png(300, 300)
        covers.set_cover(OWNER, col.collection_id, "poster", upload(data), set_by="user:u")
        return col.collection_id, key_of(data, col.collection_id)

    @pytest.mark.parametrize("level", [None, GrantLevel.VIEWER, GrantLevel.CONTRIBUTOR])
    def test_a_denied_upload_stores_nothing_and_tags_nothing(
        self, covers, repo, s3, reclaimer, live, level
    ):
        collection_id, live_key = live
        if level:
            grant_to(repo, collection_id, "u-other", level)
        before = repo.get(collection_id)
        expected = CollectionNotFoundError if level is None else ForbiddenError
        with pytest.raises(expected):
            covers.set_cover(OTHER, collection_id, "poster", upload(png(500, 500)), set_by="u")
        assert stored_keys(s3) == [live_key]
        assert reclaimer.calls == []
        assert repo.get(collection_id) == before

    def test_a_denied_reset_tags_nothing(self, covers, repo, reclaimer, live):
        collection_id, _ = live
        grant_to(repo, collection_id, "u-other", GrantLevel.VIEWER)
        with pytest.raises(ForbiddenError):
            covers.reset_cover(OTHER, collection_id, "poster", set_by="user:o")
        assert reclaimer.calls == []
        assert repo.get(collection_id).cover["poster"]["source"] == "upload"

    def test_a_denied_asset_set_does_not_ask_assets(self, covers, repo, live, assets):
        collection_id, _ = live
        grant_to(repo, collection_id, "u-other", GrantLevel.VIEWER)
        with pytest.raises(ForbiddenError):
            covers.set_cover(OTHER, collection_id, "banner", ASSET, set_by="user:o")
        assert assets.calls == []

    def test_an_editor_may(self, covers, repo, live, s3):
        collection_id, _ = live
        grant_to(repo, collection_id, "u-other", GrantLevel.EDITOR)
        covers.set_cover(OTHER, collection_id, "banner", upload(png(500, 500)), set_by="user:o")
        assert len(stored_keys(s3)) == 2

    def test_a_deleted_collection_is_refused(self, covers, service, col, s3):
        service.delete(OWNER, col.collection_id)
        with pytest.raises(CollectionStateError) as caught:
            covers.set_cover(OWNER, col.collection_id, "poster", upload(png()), set_by="user:u")
        assert caught.value.error_code == "COLLECTION_DELETED"
        assert stored_keys(s3) == []

    def test_a_caller_of_another_tenant_is_refused(self, covers, col, s3):
        foreign = Caller("u-owner", "tenant-2")
        with pytest.raises(ForbiddenError):
            covers.set_cover(foreign, col.collection_id, "poster", upload(png()), set_by="u")
        assert stored_keys(s3) == []

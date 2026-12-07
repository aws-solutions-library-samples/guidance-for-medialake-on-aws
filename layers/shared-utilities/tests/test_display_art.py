"""Tests for display_art — the presentation-art write path.

Uses moto for S3. The emphasis is on the ingest policy rather than the happy
path: this module is the boundary where a user-supplied image enters a bucket we
serve from the app's own origin, so the tests that matter are the ones asserting
what it REFUSES.

"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws
from shared_utilities import display_art
from shared_utilities.display_art import (
    ALLOWED_FORMATS,
    MAX_BYTES,
    MIN_DIMENSION,
    SLOT_ASPECTS,
    SLOTS,
    SUPERSEDED_TAG_KEY,
    SUPERSEDED_TAG_VALUE,
    clear_superseded,
    copy_art_to_owner,
    display_key,
    mark_superseded,
    media_path,
    read_dimensions,
    sniff_content_type,
    store_art,
    strip_media_prefix,
    validate_art_bytes,
    validate_slot,
)
from shared_utilities.exceptions import ValidationError

BUCKET = "ml2-dev-display-1234567-us-east-1"


@pytest.fixture(autouse=True)
def _reset_s3_client():
    """Reset the module-level S3 client between tests."""
    display_art._s3_client = None
    yield
    display_art._s3_client = None


@pytest.fixture
def s3_bucket():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


# ---------------------------------------------------------------------------
# Image builders — minimal but structurally real headers
# ---------------------------------------------------------------------------


def png_bytes(width: int = 800, height: int = 1200, *, extra: bytes = b"") -> bytes:
    """A PNG whose IHDR carries real dimensions."""
    return (
        b"\x89PNG\r\n\x1a\n"
        + (13).to_bytes(4, "big")
        + b"IHDR"
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
        + b"\x08\x06\x00\x00\x00"
        + extra
        + b"\x00" * 64
    )


def jpeg_bytes(width: int = 800, height: int = 1200, *, extra: bytes = b"") -> bytes:
    """A JPEG with an APP0 segment followed by an SOF0 frame header."""
    app0 = b"\xff\xe0" + (16).to_bytes(2, "big") + b"JFIF\x00" + b"\x00" * 9
    sof0 = (
        b"\xff\xc0"
        + (17).to_bytes(2, "big")
        + b"\x08"
        + height.to_bytes(2, "big")
        + width.to_bytes(2, "big")
        + b"\x03"
        + b"\x00" * 9
    )
    return b"\xff\xd8" + app0 + extra + sof0 + b"\xff\xd9"


def webp_bytes(width: int = 800, height: int = 1200, *, animated: bool = False) -> bytes:
    """A VP8X WebP; canvas dimensions are stored minus one, 24-bit LE."""
    chunk = b"VP8X" + (10).to_bytes(4, "little")
    flags = b"\x02\x00\x00\x00" if animated else b"\x00\x00\x00\x00"
    body = (
        chunk
        + flags
        + (width - 1).to_bytes(3, "little")
        + (height - 1).to_bytes(3, "little")
        + (b"ANIM" + b"\x00" * 8 if animated else b"")
    )
    return b"RIFF" + (len(body) + 4).to_bytes(4, "little") + b"WEBP" + body


def avif_bytes(width: int = 800, height: int = 1200) -> bytes:
    """An AVIF-branded ISO-BMFF container with an ispe box."""
    header = (24).to_bytes(4, "big") + b"ftyp" + b"avif" + b"\x00" * 12
    ispe = b"ispe" + b"\x00" * 4 + width.to_bytes(4, "big") + height.to_bytes(4, "big")
    return header + (len(ispe) + 4).to_bytes(4, "big") + ispe


def svg_bytes() -> bytes:
    """An SVG carrying script — the case the format allowlist exists for."""
    return b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


# ---------------------------------------------------------------------------
# Contract
# ---------------------------------------------------------------------------


class TestSlotContract:
    def test_every_slot_has_an_aspect(self):
        """A slot with no aspect could not be cropped to a consistent shape."""
        assert set(SLOTS) == set(SLOT_ASPECTS)

    def test_validate_slot_rejects_unknown(self):
        with pytest.raises(ValidationError) as exc:
            validate_slot("hero")
        assert "hero" in str(exc.value)
        assert exc.value.field == "slot"

    def test_validate_slot_returns_known(self):
        for slot in SLOTS:
            assert validate_slot(slot) == slot


class TestKeyDerivation:
    def test_key_is_tenant_first_and_slot_scoped(self):
        key = display_key("t1", "entity", "e1", "poster", "abc123", "webp")
        assert key == "tenant/t1/entity/e1/poster/abc123.webp"

    def test_slots_cannot_collide_for_one_owner(self):
        poster = display_key("t1", "entity", "e1", "poster", "same", "webp")
        banner = display_key("t1", "entity", "e1", "banner", "same", "webp")
        assert poster != banner

    def test_media_path_is_the_display_kind(self):
        assert media_path("tenant/t1/entity/e1/poster/a.webp").startswith("/media/display/")

    def test_strip_media_prefix_round_trips(self):
        key = display_key("t1", "entity", "e1", "poster", "abc", "webp")
        assert strip_media_prefix(media_path(key)) == key

    @pytest.mark.parametrize(
        "value",
        [
            "",
            "https://upload.wikimedia.org/portrait.jpg",
            "/media/thumb/tenant/t1/assets/a1/x.jpg",
        ],
    )
    def test_strip_media_prefix_refuses_anything_not_display(self, value):
        """A supersede call must not be steerable at another plane's object.

        The stored field can legitimately hold a /media/thumb path (the older
        asset-thumbnail model) or an external URL, so this is a live case rather
        than a hypothetical one.
        """
        assert strip_media_prefix(value) == ""

    def test_strip_media_prefix_does_not_accept_a_bare_key(self):
        """It is the PATH parser; bare keys go through the supersede helpers.

        Kept strict because it is also the guard that refuses another plane's
        path — see ``_object_key`` for the form-tolerant entry point.
        """
        assert strip_media_prefix("tenant/t1/entity/e1/poster/a.webp") == ""


# ---------------------------------------------------------------------------
# Ingest policy — the security-relevant half
# ---------------------------------------------------------------------------


class TestFormatSniffing:
    @pytest.mark.parametrize(
        ("builder", "expected"),
        [
            (png_bytes, "image/png"),
            (jpeg_bytes, "image/jpeg"),
            (webp_bytes, "image/webp"),
            (avif_bytes, "image/avif"),
        ],
    )
    def test_accepted_formats_are_recognised_from_bytes(self, builder, expected):
        assert sniff_content_type(builder()) == expected

    def test_svg_is_refused(self):
        """SVG is a document that can carry script, served from our own origin."""
        with pytest.raises(ValidationError) as exc:
            sniff_content_type(svg_bytes())
        assert "SVG" in str(exc.value)

    def test_gif_is_refused(self):
        with pytest.raises(ValidationError):
            sniff_content_type(b"GIF89a" + b"\x00" * 32)

    def test_a_lying_content_type_does_not_help(self):
        """The declared type is a claim; only the bytes are evidence.

        This is the difference from the uploads path, which must trust the
        declared MIME because its presigned-PUT signature is computed over it.
        """
        svg_pretending_to_be_png = svg_bytes()
        with pytest.raises(ValidationError):
            validate_art_bytes(svg_pretending_to_be_png)

    def test_every_allowed_format_has_an_extension(self):
        for content_type in ALLOWED_FORMATS:
            assert ALLOWED_FORMATS[content_type]

    def test_svg_is_absent_from_the_allowlist(self):
        assert "image/svg+xml" not in ALLOWED_FORMATS


class TestDimensionReading:
    @pytest.mark.parametrize(
        "builder", [png_bytes, jpeg_bytes, webp_bytes, avif_bytes], ids=lambda f: f.__name__
    )
    def test_dimensions_are_read_from_the_header(self, builder):
        data = builder(640, 960)
        content_type = sniff_content_type(data)
        assert read_dimensions(data, content_type) == (640, 960)

    def test_jpeg_skips_non_frame_markers_in_the_sof_range(self):
        """DHT (0xC4) sits inside 0xC0-0xCF but carries no frame size.

        Treating it as SOF would read table bytes as dimensions and silently
        produce a wrong size, so the walk has to exclude it.
        """
        dht = b"\xff\xc4" + (6).to_bytes(2, "big") + b"\x00" * 4
        data = jpeg_bytes(500, 700, extra=dht)
        assert read_dimensions(data, "image/jpeg") == (500, 700)


class TestMetadataAndAnimation:
    def test_exif_bearing_image_is_refused(self):
        """EXIF means the bytes did not come through our canvas re-encode.

        A phone photo's EXIF carries GPS coordinates, and presentation art is
        visible to every member of the tenant.
        """
        with pytest.raises(ValidationError) as exc:
            validate_art_bytes(jpeg_bytes(extra=b"\xff\xe1" + b"\x00\x08" + b"Exif\x00\x00"))
        assert "EXIF" in str(exc.value)

    def test_xmp_bearing_image_is_refused(self):
        with pytest.raises(ValidationError):
            validate_art_bytes(png_bytes(extra=b"http://ns.adobe.com/xap/1.0/"))

    def test_animated_webp_is_refused(self):
        with pytest.raises(ValidationError) as exc:
            validate_art_bytes(webp_bytes(animated=True))
        assert "animated" in str(exc.value)


class TestSizePolicy:
    def test_empty_body_is_refused(self):
        with pytest.raises(ValidationError):
            validate_art_bytes(b"")

    def test_oversize_body_is_refused_before_anything_is_parsed(self):
        """Size is checked first so a hostile payload bounds the work we do."""
        with pytest.raises(ValidationError) as exc:
            validate_art_bytes(b"\x00" * (MAX_BYTES + 1))
        assert str(MAX_BYTES) in str(exc.value)

    def test_too_small_is_refused(self):
        with pytest.raises(ValidationError) as exc:
            validate_art_bytes(png_bytes(MIN_DIMENSION - 1, MIN_DIMENSION - 1))
        assert str(MIN_DIMENSION) in str(exc.value)

    def test_too_large_dimensions_are_refused(self):
        with pytest.raises(ValidationError):
            validate_art_bytes(png_bytes(5000, 5000))

    def test_valid_art_returns_type_and_dimensions(self):
        assert validate_art_bytes(png_bytes(800, 1200)) == ("image/png", 800, 1200)


class TestIdentifierSegments:
    @pytest.mark.parametrize("bad", ["../other", "a/b", "", "has space", "/leading"])
    def test_owner_id_cannot_forge_a_key_segment(self, s3_bucket, bad):
        """Owner ids arrive from a path parameter.

        The bucket policy stops traversal above the tenant root, but not sideways
        within it — so this is the gate keeping one owner's art out of another's
        prefix.
        """
        with pytest.raises(ValidationError):
            store_art(
                bucket=BUCKET,
                tenant_id="t1",
                owner_type="entity",
                owner_id=bad,
                slot="poster",
                data=png_bytes(),
            )


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


class TestStoreArt:
    def test_stores_at_a_content_addressed_key(self, s3_bucket):
        stored = store_art(
            bucket=BUCKET,
            tenant_id="t1",
            owner_type="entity",
            owner_id="e1",
            slot="poster",
            data=png_bytes(),
        )
        assert stored.key.startswith("tenant/t1/entity/e1/poster/")
        assert stored.key.endswith(".png")
        assert stored.content_hash[:32] in stored.key
        assert stored.media_path == f"/media/display/{stored.key}"
        assert (stored.width, stored.height) == (800, 1200)
        head = s3_bucket.head_object(Bucket=BUCKET, Key=stored.key)
        assert head["ContentType"] == "image/png"
        assert "immutable" in head["CacheControl"]

    def test_content_type_comes_from_the_sniff_not_the_caller(self, s3_bucket):
        """Paired with nosniff at the edge, this fixes how a browser reads it."""
        stored = store_art(
            bucket=BUCKET,
            tenant_id="t1",
            owner_type="entity",
            owner_id="e1",
            slot="poster",
            data=webp_bytes(),
        )
        assert stored.content_type == "image/webp"
        assert s3_bucket.head_object(Bucket=BUCKET, Key=stored.key)["ContentType"] == "image/webp"

    def test_same_bytes_produce_the_same_key(self, s3_bucket):
        """Retrying a request must not scatter duplicate objects."""
        args = dict(
            bucket=BUCKET,
            tenant_id="t1",
            owner_type="entity",
            owner_id="e1",
            slot="poster",
            data=png_bytes(),
        )
        assert store_art(**args).key == store_art(**args).key
        listing = s3_bucket.list_objects_v2(Bucket=BUCKET)
        assert listing["KeyCount"] == 1

    def test_different_bytes_produce_a_different_key(self, s3_bucket):
        """A re-crop must be a new URL, or CloudFront would serve the old image."""
        first = store_art(
            bucket=BUCKET,
            tenant_id="t1",
            owner_type="entity",
            owner_id="e1",
            slot="poster",
            data=png_bytes(800, 1200),
        )
        second = store_art(
            bucket=BUCKET,
            tenant_id="t1",
            owner_type="entity",
            owner_id="e1",
            slot="poster",
            data=png_bytes(801, 1200),
        )
        assert first.key != second.key

    def test_tenants_are_separated_by_prefix(self, s3_bucket):
        a = store_art(
            bucket=BUCKET,
            tenant_id="t1",
            owner_type="entity",
            owner_id="e1",
            slot="poster",
            data=png_bytes(),
        )
        b = store_art(
            bucket=BUCKET,
            tenant_id="t2",
            owner_type="entity",
            owner_id="e1",
            slot="poster",
            data=png_bytes(),
        )
        assert a.key.startswith("tenant/t1/")
        assert b.key.startswith("tenant/t2/")

    def test_nothing_is_stored_when_validation_fails(self, s3_bucket):
        with pytest.raises(ValidationError):
            store_art(
                bucket=BUCKET,
                tenant_id="t1",
                owner_type="entity",
                owner_id="e1",
                slot="poster",
                data=svg_bytes(),
            )
        assert s3_bucket.list_objects_v2(Bucket=BUCKET)["KeyCount"] == 0


class TestCopyToNewOwner:
    """An entity merge moves art to the survivor's prefix."""

    def _store_for(self, owner_id: str) -> object:
        return store_art(
            bucket=BUCKET,
            tenant_id="t1",
            owner_type="entity",
            owner_id=owner_id,
            slot="poster",
            data=png_bytes(),
        )

    def test_copy_lands_under_the_new_owner(self, s3_bucket):
        """The survivor must own the object, not borrow the loser's.

        Erasing the loser deletes everything under its prefix, which would
        otherwise take the survivor's poster with it.
        """
        source = self._store_for("loser")
        copied = copy_art_to_owner(
            bucket=BUCKET,
            source_key=source.key,
            tenant_id="t1",
            owner_type="entity",
            owner_id="winner",
            slot="poster",
            content_hash=source.content_hash,
            content_type=source.content_type,
        )
        assert copied is not None
        assert copied.key.startswith("tenant/t1/entity/winner/poster/")
        assert copied.media_path == f"/media/display/{copied.key}"
        s3_bucket.head_object(Bucket=BUCKET, Key=copied.key)
        # The source survives — the caller decides whether to release it.
        s3_bucket.head_object(Bucket=BUCKET, Key=source.key)

    def test_copy_is_content_addressed_to_the_same_hash(self, s3_bucket):
        """Same art, same object identity across the move.

        A fresh upload of the same image by the survivor would produce this exact
        key, which is what keeps the content-addressing claim true after a merge.
        """
        source = self._store_for("loser")
        copied = copy_art_to_owner(
            bucket=BUCKET,
            source_key=source.key,
            tenant_id="t1",
            owner_type="entity",
            owner_id="winner",
            slot="poster",
            content_hash=source.content_hash,
            content_type=source.content_type,
        )
        direct = self._store_for("winner")
        assert copied is not None
        assert copied.key == direct.key

    def test_the_copy_does_not_inherit_a_superseded_tag(self, s3_bucket):
        """The destination is becoming the LIVE object.

        Inheriting the source's tag would hand the survivor a poster already
        scheduled for deletion — and it would look perfectly fine until the
        lifecycle rule ran.
        """
        source = self._store_for("loser")
        mark_superseded(bucket=BUCKET, key=source.key)
        copied = copy_art_to_owner(
            bucket=BUCKET,
            source_key=source.key,
            tenant_id="t1",
            owner_type="entity",
            owner_id="winner",
            slot="poster",
            content_hash=source.content_hash,
            content_type=source.content_type,
        )
        assert copied is not None
        tagging = s3_bucket.get_object_tagging(Bucket=BUCKET, Key=copied.key)
        assert tagging["TagSet"] == []

    def test_copy_preserves_the_content_type(self, s3_bucket):
        source = store_art(
            bucket=BUCKET,
            tenant_id="t1",
            owner_type="entity",
            owner_id="loser",
            slot="poster",
            data=webp_bytes(),
        )
        copied = copy_art_to_owner(
            bucket=BUCKET,
            source_key=source.key,
            tenant_id="t1",
            owner_type="entity",
            owner_id="winner",
            slot="poster",
            content_hash=source.content_hash,
            content_type=source.content_type,
        )
        assert copied is not None
        head = s3_bucket.head_object(Bucket=BUCKET, Key=copied.key)
        assert head["ContentType"] == "image/webp"
        assert "immutable" in head["CacheControl"]

    def test_missing_source_returns_none_rather_than_raising(self, s3_bucket):
        """The caller leaves the survivor's art alone rather than pointing it at
        an object that is not there — a source can legitimately be gone, having
        been reclaimed after an earlier supersede."""
        assert (
            copy_art_to_owner(
                bucket=BUCKET,
                source_key="tenant/t1/entity/loser/poster/gone.png",
                tenant_id="t1",
                owner_type="entity",
                owner_id="winner",
                slot="poster",
                content_hash="a" * 64,
                content_type="image/png",
            )
            is None
        )

    def test_a_no_op_copy_is_refused(self, s3_bucket):
        """Same owner and same content means the destination IS the source.

        Copying an object onto itself with REPLACE directives is legal but
        pointless, and returning None lets the caller skip the follow-on writes.
        """
        source = self._store_for("winner")
        assert (
            copy_art_to_owner(
                bucket=BUCKET,
                source_key=source.key,
                tenant_id="t1",
                owner_type="entity",
                owner_id="winner",
                slot="poster",
                content_hash=source.content_hash,
                content_type=source.content_type,
            )
            is None
        )

    def test_an_unsupported_content_type_is_refused(self, s3_bucket):
        assert (
            copy_art_to_owner(
                bucket=BUCKET,
                source_key="tenant/t1/entity/loser/poster/x.svg",
                tenant_id="t1",
                owner_type="entity",
                owner_id="winner",
                slot="poster",
                content_hash="a" * 64,
                content_type="image/svg+xml",
            )
            is None
        )


class TestSupersede:
    def _store(self) -> str:
        return store_art(
            bucket=BUCKET,
            tenant_id="t1",
            owner_type="entity",
            owner_id="e1",
            slot="poster",
            data=png_bytes(),
        ).media_path

    def _tags(self, client, key: str) -> dict[str, str]:
        tagging = client.get_object_tagging(Bucket=BUCKET, Key=key)
        return {t["Key"]: t["Value"] for t in tagging["TagSet"]}

    def test_marking_tags_the_object_for_the_lifecycle_rule(self, s3_bucket):
        path = self._store()
        assert mark_superseded(bucket=BUCKET, key=path) is True
        assert self._tags(s3_bucket, strip_media_prefix(path)) == {
            SUPERSEDED_TAG_KEY: SUPERSEDED_TAG_VALUE
        }

    def test_marking_does_not_delete(self, s3_bucket):
        """The retention window is the recovery window — a bad merge is undoable."""
        path = self._store()
        mark_superseded(bucket=BUCKET, key=path)
        s3_bucket.head_object(Bucket=BUCKET, Key=strip_media_prefix(path))

    def test_clearing_untags_a_re_selected_object(self, s3_bucket):
        """Reachable because keys are content-addressed: A, then B, then A again.

        Without clearing, the poster would point at an object already scheduled
        for deletion.
        """
        path = self._store()
        mark_superseded(bucket=BUCKET, key=path)
        assert clear_superseded(bucket=BUCKET, key=path) is True
        assert self._tags(s3_bucket, strip_media_prefix(path)) == {}

    def test_marking_accepts_a_raw_object_key(self, s3_bucket):
        """Provenance rows store the KEY, not the media path.

        Requiring the path made every supersede call from a row a silent no-op:
        the tag was never written, the best-effort call site ignored the ``False``,
        and superseded objects accumulated forever under a lifecycle rule that
        looked correctly configured. Regression test for exactly that.
        """
        path = self._store()
        key = strip_media_prefix(path)
        assert mark_superseded(bucket=BUCKET, key=key) is True
        assert self._tags(s3_bucket, key) == {SUPERSEDED_TAG_KEY: SUPERSEDED_TAG_VALUE}

    def test_clearing_accepts_a_raw_object_key(self, s3_bucket):
        path = self._store()
        key = strip_media_prefix(path)
        mark_superseded(bucket=BUCKET, key=key)
        assert clear_superseded(bucket=BUCKET, key=key) is True
        assert self._tags(s3_bucket, key) == {}

    def test_marking_is_best_effort_on_a_missing_object(self, s3_bucket):
        """A bookkeeping failure must not fail the user's request."""
        missing = "/media/display/tenant/t1/entity/e1/poster/nope.webp"
        assert mark_superseded(bucket=BUCKET, key=missing) is False

    def test_marking_refuses_a_non_display_path(self, s3_bucket):
        assert mark_superseded(bucket=BUCKET, key="/media/thumb/tenant/t1/x.jpg") is False
        assert mark_superseded(bucket=BUCKET, key="https://example.test/x.jpg") is False

    def test_marking_refuses_a_key_outside_the_tenant_root(self, s3_bucket):
        """No display object lives outside ``tenant/``.

        Accepting a bare key means the form check is the only thing stopping an
        arbitrary key from reaching ``put_object_tagging``.
        """
        assert mark_superseded(bucket=BUCKET, key="../../etc/passwd") is False
        assert mark_superseded(bucket=BUCKET, key="some/other/prefix/x.webp") is False


class TestKeyNormalisationRefusesTraversal:
    """``_object_key`` must refuse a traversal in EITHER form it accepts.

    The two accepted forms take different branches, and only the raw-key branch
    used to check the tenant root — so ``/media/display/../x`` normalised to
    ``../x`` and was handed to ``put_object_tagging``. The bucket policy denies the
    resulting write, but a function whose stated job is to refuse unaddressable
    values must not depend on that.
    """

    @pytest.mark.parametrize(
        "value",
        [
            "/media/display/../../etc/passwd",
            "/media/display/..",
            "/media/display/tenant/../other/x.webp",
            "/media/display/",
            "/media/display//tenant/t1/entity/e1/poster/a.webp",
            "tenant/../t2/entity/e1/poster/a.webp",
            "tenant//entity/e1/poster/a.webp",
        ],
    )
    def test_traversal_and_empty_segments_are_refused(self, s3_bucket, value):
        assert mark_superseded(bucket=BUCKET, key=value) is False
        assert clear_superseded(bucket=BUCKET, key=value) is False

    def test_a_well_formed_path_still_works(self, s3_bucket):
        """The guard must not have broken the legitimate path form."""
        stored = store_art(
            bucket=BUCKET,
            tenant_id="t1",
            owner_type="entity",
            owner_id="e1",
            slot="poster",
            data=png_bytes(),
        )
        assert mark_superseded(bucket=BUCKET, key=stored.media_path) is True
        assert clear_superseded(bucket=BUCKET, key=stored.media_path) is True


class TestCopyRefusesMalformedIdentifiers:
    """``copy_art_to_owner`` builds a key, so it validates like ``store_art``.

    Its inputs come off a stored provenance row rather than a request, but a
    key-building primitive that validates on one path and not the other is an
    asymmetry that stops being theoretical as soon as a second caller appears.
    Fails closed (``None``) rather than raising, which is the contract the
    best-effort merge path depends on.
    """

    def _source(self) -> object:
        return store_art(
            bucket=BUCKET,
            tenant_id="t1",
            owner_type="entity",
            owner_id="loser",
            slot="poster",
            data=png_bytes(),
        )

    def _copy(self, source, **overrides) -> object:
        kwargs = {
            "bucket": BUCKET,
            "source_key": source.key,
            "tenant_id": "t1",
            "owner_type": "entity",
            "owner_id": "winner",
            "slot": "poster",
            "content_hash": source.content_hash,
            "content_type": source.content_type,
        }
        kwargs.update(overrides)
        return copy_art_to_owner(**kwargs)

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("owner_id", "../escape"),
            ("owner_id", "with/slash"),
            ("owner_id", ""),
            ("tenant_id", "../t2"),
            ("owner_type", "../entity"),
            ("slot", "../poster"),
            ("slot", "unknown-slot"),
            ("content_hash", ""),
        ],
    )
    def test_a_malformed_identifier_yields_no_copy(self, s3_bucket, field, value):
        source = self._source()
        assert self._copy(source, **{field: value}) is None

    def test_a_source_outside_the_display_layout_is_refused(self, s3_bucket):
        """A source key must itself be a display object.

        Otherwise a bad row could make this read an object in another plane and
        republish it under a display key the media cookie authorises.
        """
        source = self._source()
        for bad in ("tenant/../t1/x.webp", "other/prefix/x.webp", "/media/thumb/tenant/t1/x.jpg"):
            assert self._copy(source, source_key=bad) is None

    def test_the_legitimate_copy_still_works(self, s3_bucket):
        source = self._source()
        copied = self._copy(source)
        assert copied is not None
        assert copied.key.startswith("tenant/t1/entity/winner/poster/")

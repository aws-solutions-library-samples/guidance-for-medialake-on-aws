"""Unit tests for the presign-url node handler (1.1.3).

The behaviours that matter: the resolver owns representation selection, the node
signs the resolver's OBJECT URI rather than forwarding its CloudFront delivery
URL (the whole reason the node exists), an explicit sourceUri wins, the signed
URL never reaches the log, and an unavailable target skips or fails according to
``failOnMissing``.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys

import pytest
from node_middleware import NodeContext, NodeInput
from node_middleware.assets import (
    ResolvedComponent,
    ResolvedSubject,
    SubjectUnresolvedError,
)

# Load under a node-unique module name: every node ships a top-level ``handler``
# module and Python caches that name in sys.modules, so a combined test session
# would otherwise bind this suite to whichever node imported first.
_HANDLER_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "handler.py"))
_MODULE_NAME = "presign_url_handler_1_1_2"
_spec = importlib.util.spec_from_file_location(_MODULE_NAME, _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
h = importlib.util.module_from_spec(_spec)
sys.modules[_MODULE_NAME] = h
_spec.loader.exec_module(h)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


def _subject(
    asset_id: str,
    *,
    representation_id: str,
    uri: str,
    purpose: str = "proxy/viewing",
    version_id: str | None = "ver-3",
    content_hash: str | None = "crc64-abc",
    derived_from: dict | None = None,
) -> ResolvedSubject:
    """A resolved single-file subject on a MANAGED origin.

    The delivery URL is a CloudFront one that only works with the caller's tenant
    media cookie, which is precisely why this node signs the underlying ``uri``
    itself rather than passing the resolver's URL through.
    """
    return ResolvedSubject(
        asset_id=asset_id,
        representation_id=representation_id,
        purpose=purpose,
        purpose_requested=[purpose],
        structure="single_file",
        primary_component_id="comp-1",
        components=[
            ResolvedComponent(
                component_id="comp-1",
                role="primary",
                kind="video",
                uri=uri,
                signed_url=None,
                delivery="cloudfront",
                storage_class="STANDARD",
                storage_status="available",
            )
        ],
        version_id=version_id,
        content_hash=content_hash,
        derived_from=derived_from,
        _signed=True,
    )


def _audio_proxy(asset_id: str = "a-1") -> ResolvedSubject:
    """What the default AUDIO pipeline registers: an MP3 under proxy/viewing."""
    return _subject(
        asset_id,
        representation_id="rep-proxy-audio",
        uri="s3://derived-bucket/tenants/t-1/derived/a-1/proxy.mp3",
    )


def _video_proxy(asset_id: str = "v-1") -> ResolvedSubject:
    """What the default VIDEO pipeline registers: an MP4 under proxy/viewing.

    The same purpose as the audio proxy — which is exactly why one configuration
    serves both media types.
    """
    return _subject(
        asset_id,
        representation_id="rep-proxy-video",
        uri="s3://derived-bucket/tenants/t-1/derived/v-1/proxy.mp4",
    )


class _FakeAssets:
    """Records resolve_subject() calls and answers from an ordered accepts list.

    The real resolver walks ``accepts`` itself and raises when nothing matches, so
    this fake does the same: ``by_purpose`` maps a purpose to the subject it yields,
    and a list with no match raises :class:`SubjectUnresolvedError`. There is no
    "pending" answer any more — every refusal is typed.
    """

    def __init__(
        self,
        resolved: ResolvedSubject | None = None,
        *,
        by_purpose: dict[str, ResolvedSubject] | None = None,
    ) -> None:
        self.calls: list[dict] = []
        self._by_purpose = by_purpose
        self.resolved = resolved if resolved is not None else _audio_proxy()

    @property
    def purposes_tried(self) -> list[str]:
        """Every purpose the node offered, flattened across calls.

        One resolve_subject call carries the whole preference order, so this is now
        normally one call's accepts list rather than one entry per call.
        """
        return [purpose for call in self.calls for purpose in call["accepts"]]

    def resolve_subject(self, asset_id, *, accepts, **kwargs):
        self.calls.append({"asset_id": asset_id, "accepts": list(accepts), **kwargs})
        if self._by_purpose is None:
            return self.resolved
        for purpose in accepts:
            match = self._by_purpose.get(purpose)
            if match is not None:
                return match
        raise SubjectUnresolvedError(
            f"no representation on {asset_id!r} for accepts={list(accepts)!r}",
            asset_id=asset_id,
            accepts=list(accepts),
        )


class _FakeS3:
    """Minimal S3 double capturing presign params."""

    def __init__(self, *, head: dict | None = None, head_error: Exception | None = None) -> None:
        self.presign_calls: list[dict] = []
        self.head_calls: list[dict] = []
        self._head = (
            head
            if head is not None
            else {
                "ContentType": "audio/mpeg",
                "ContentLength": 68781,
            }
        )
        self._head_error = head_error

    def head_object(self, **kwargs):
        self.head_calls.append(kwargs)
        if self._head_error is not None:
            raise self._head_error
        return self._head

    def generate_presigned_url(self, ClientMethod, Params, ExpiresIn):  # noqa: N803 — boto3 kwargs
        self.presign_calls.append(
            {"method": ClientMethod, "params": Params, "expires_in": ExpiresIn}
        )
        return (
            f"https://{Params['Bucket']}.s3.amazonaws.com/{Params['Key']}?X-Amz-Signature=deadbeef"
        )


class _FakeTime:
    @staticmethod
    def now_utc():
        from datetime import UTC, datetime

        return datetime(2026, 7, 26, 12, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _reset_client_cache():
    """Keep the module-level S3 client cache from leaking between tests."""
    h._s3_client = None
    yield
    h._s3_client = None


def _ctx(config: dict, assets: _FakeAssets | None = None, logger=None) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="presign-url",
        instance_id="n_presign01",
        version="1.1.3",
        config=config,
        assets=assets if assets is not None else _FakeAssets(),
        time=_FakeTime(),
        logger=logger or logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )


def _run(config: dict, data: dict, *, s3: _FakeS3 | None = None, assets=None, logger=None):
    fake_s3 = s3 or _FakeS3()
    h._s3_client = fake_s3
    ctx = _ctx(config, assets, logger)
    out = h.handler.__wrapped__(ctx, NodeInput(data=data))
    return out, fake_s3, ctx


# ---------------------------------------------------------------------------
# Resolver path
# ---------------------------------------------------------------------------


def test_signs_the_resolver_object_uri_not_its_cloudfront_url():
    """The node's reason for existing: a managed origin's CloudFront URL is
    useless to an external consumer, so we sign the underlying object."""
    assets = _FakeAssets()
    out, s3, _ = _run(
        {"purpose": "proxy/viewing", "expiresIn": 900}, {"asset_id": "a-1"}, assets=assets
    )

    assert s3.presign_calls[0]["params"]["Bucket"] == "derived-bucket"
    assert s3.presign_calls[0]["params"]["Key"] == "tenants/t-1/derived/a-1/proxy.mp3"
    assert s3.presign_calls[0]["expires_in"] == 900
    # The CloudFront URL is reported for context but is never the returned url.
    assert out.data["resolver_delivery"] == "cloudfront"
    assert "cloudfront" not in out.data["url"]
    assert out.data["url"].startswith("https://derived-bucket.s3.amazonaws.com/")


def test_delegates_representation_selection_to_the_resolver():
    assets = _FakeAssets()
    out, _, _ = _run({"purpose": "proxy/editing"}, {"asset_id": "a-9"}, assets=assets)

    assert assets.calls == [{"asset_id": "a-9", "accepts": ["proxy/editing"]}]
    assert out.data["representation_id"] == "rep-proxy-audio"
    # The purpose the resolver REPORTS, not the one asked for — they differ whenever
    # a later entry in the accepts list is what matched.
    assert out.data["purpose"] == "proxy/viewing"
    assert out.data["source"] == "resolver"


def test_asset_id_falls_back_to_detail_then_flat_payload():
    assets = _FakeAssets()
    _run({"purpose": "proxy/viewing"}, {"detail": {"asset_id": "a-detail"}}, assets=assets)
    assert assets.calls[0]["asset_id"] == "a-detail"

    assets2 = _FakeAssets()
    _run({"purpose": "proxy/viewing"}, {"asset_id": "a-flat"}, assets=assets2)
    assert assets2.calls[0]["asset_id"] == "a-flat"


def test_config_asset_id_wins_over_payload():
    assets = _FakeAssets()
    _run({"assetId": "a-cfg", "purpose": "proxy/viewing"}, {"asset_id": "a-flat"}, assets=assets)
    assert assets.calls[0]["asset_id"] == "a-cfg"


def test_head_populates_content_metadata_and_precedes_signing():
    out, s3, _ = _run({"purpose": "proxy/viewing"}, {"asset_id": "a-1"})

    assert s3.head_calls == [
        {"Bucket": "derived-bucket", "Key": "tenants/t-1/derived/a-1/proxy.mp3"}
    ]
    assert out.data["content_type"] == "audio/mpeg"
    assert out.data["content_length"] == 68781


def test_verify_exists_off_skips_the_head_call():
    _, s3, _ = _run({"purpose": "proxy/viewing", "verifyExists": False}, {"asset_id": "a-1"})
    assert s3.head_calls == []
    assert len(s3.presign_calls) == 1


def test_expires_at_is_derived_from_ctx_time():
    out, _, _ = _run({"purpose": "proxy/viewing", "expiresIn": 3600}, {"asset_id": "a-1"})
    assert out.data["expires_at"] == "2026-07-26T13:00:00+00:00"


def test_response_content_type_is_forwarded_and_reported():
    out, s3, _ = _run(
        {"purpose": "proxy/viewing", "responseContentType": "audio/mpeg"},
        {"asset_id": "a-1"},
    )
    assert s3.presign_calls[0]["params"]["ResponseContentType"] == "audio/mpeg"
    assert out.data["content_type"] == "audio/mpeg"


def test_response_content_type_absent_when_not_configured():
    _, s3, _ = _run({"purpose": "proxy/viewing"}, {"asset_id": "a-1"})
    assert "ResponseContentType" not in s3.presign_calls[0]["params"]


# ---------------------------------------------------------------------------
# sourceUri override
# ---------------------------------------------------------------------------


def test_source_uri_bypasses_the_resolver():
    assets = _FakeAssets()
    out, s3, _ = _run(
        {"sourceUri": "s3://staging/tenants/t-1/tmp/fresh.mp3", "purpose": "proxy/viewing"},
        {"asset_id": "a-1"},
        assets=assets,
    )

    assert assets.calls == []  # never asked
    assert s3.presign_calls[0]["params"]["Bucket"] == "staging"
    assert s3.presign_calls[0]["params"]["Key"] == "tenants/t-1/tmp/fresh.mp3"
    assert out.data["source"] == "sourceUri"
    assert out.data["purpose"] is None
    assert out.data["representation_id"] is None


def test_source_uri_needs_no_asset_id():
    out, _, _ = _run({"sourceUri": "s3://b/k.mp3"}, {})
    assert out.data["url"]


def test_malformed_source_uri_raises():
    with pytest.raises(ValueError, match="expected an s3://bucket/key URI"):
        _run({"sourceUri": "https://example.com/not-s3.mp3"}, {})


# ---------------------------------------------------------------------------
# Expiry clamping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        (30, 60),  # below floor
        (60, 60),
        (3600, 3600),
        (43200, 43200),
        (999999, 43200),  # above ceiling
        ("1800", 1800),  # numeric string from the form
        (None, 3600),  # unparseable → default
        ("nonsense", 3600),
    ],
)
def test_expires_in_is_coerced_and_clamped(requested, expected):
    _, s3, _ = _run({"sourceUri": "s3://b/k", "expiresIn": requested}, {})
    assert s3.presign_calls[0]["expires_in"] == expected


# ---------------------------------------------------------------------------
# Missing / unavailable targets
# ---------------------------------------------------------------------------


def _unresolvable_assets() -> _FakeAssets:
    """A resolver on which nothing matches — which now RAISES rather than
    reporting an indistinguishable "pending"."""
    return _FakeAssets(by_purpose={})


def test_unresolvable_representation_fails_by_default():
    with pytest.raises(ValueError, match="no representation"):
        _run({"purpose": "proxy/viewing"}, {"asset_id": "a-1"}, assets=_unresolvable_assets())


def test_unresolvable_representation_skips_when_fail_on_missing_off():
    out, s3, _ = _run(
        {"purpose": "proxy/viewing", "failOnMissing": False},
        {"asset_id": "a-1"},
        assets=_unresolvable_assets(),
    )
    assert out.status == "skipped"
    assert out.data["url"] is None
    assert out.data["skipped"] is True
    assert "proxy/viewing" in out.data["skipped_reason"]
    assert s3.presign_calls == []


def test_a_resolution_with_no_object_uri_is_never_signed():
    """Nothing signable must not fall through to signing an empty URI."""
    subject = _audio_proxy()
    subject.components = [ResolvedComponent(component_id="comp-1", role="primary", uri=None)]
    with pytest.raises(ValueError, match="expected an s3://bucket/key"):
        _run(
            {"purpose": "proxy/viewing"},
            {"asset_id": "a-1"},
            assets=_FakeAssets(subject),
        )


# ---------------------------------------------------------------------------
# Cross-media: one configuration serves audio AND video
# ---------------------------------------------------------------------------


def test_same_config_signs_an_audio_proxy():
    """Default audio pipeline registers its MP3 under viewing_proxy."""
    assets = _FakeAssets(by_purpose={"proxy/viewing": _audio_proxy()})
    s3 = _FakeS3(head={"ContentType": "audio/mpeg", "ContentLength": 68781})
    out, _, _ = _run(
        {"purpose": "proxy/viewing", "requireMediaKind": "audio_or_video"},
        {"asset_id": "a-1"},
        s3=s3,
        assets=assets,
    )
    assert out.data["key"].endswith("proxy.mp3")
    assert out.data["media_kind"] == "audio"
    assert out.data["representation_id"] == "rep-proxy-audio"


def test_same_config_signs_a_video_proxy_that_carries_audio():
    """Default video pipeline registers its MP4 under the SAME purpose, so the
    identical node configuration serves a video asset with no branching."""
    assets = _FakeAssets(by_purpose={"proxy/viewing": _video_proxy()})
    s3 = _FakeS3(head={"ContentType": "video/mp4", "ContentLength": 10_485_760})
    out, _, _ = _run(
        {"purpose": "proxy/viewing", "requireMediaKind": "audio_or_video"},
        {"asset_id": "v-1"},
        s3=s3,
        assets=assets,
    )
    assert out.data["key"].endswith("proxy.mp4")
    assert out.data["media_kind"] == "video"
    assert out.data["representation_id"] == "rep-proxy-video"


# ---------------------------------------------------------------------------
# Fallback purpose chain
# ---------------------------------------------------------------------------


def test_falls_back_when_the_primary_purpose_has_no_representation():
    """An asset ingested before its proxy pipeline ran still resolves."""
    assets = _FakeAssets(by_purpose={"source/original": _video_proxy()})
    out, _, _ = _run(
        {
            "purpose": "proxy/viewing",
            "fallbackPurposes": ["source/original", "master/mezzanine"],
        },
        {"asset_id": "v-1"},
        assets=assets,
    )
    # ONE call carrying the whole ordered preference list — the resolver walks it,
    # so the node no longer probes purpose by purpose. The order is the CALLER'S:
    # original was listed before mezzanine, so original is tried first.
    assert len(assets.calls) == 1
    assert assets.calls[0]["accepts"] == [
        "proxy/viewing",
        "source/original",
        "master/mezzanine",
    ]
    assert out.data["purpose"] == "proxy/viewing"
    assert out.data["requested_purpose"] == "proxy/viewing"


def test_fallback_order_is_the_callers_order_not_a_private_table():
    """1.0.0 re-sorted fallbacks "most-derived first", so an author who wanted the
    master before the stem silently got the stem. 1.1.0 believes the list."""
    picked = ["source/original", "stem/audio", "master/mezzanine", "proxy/editing"]
    assets = _FakeAssets(by_purpose={})  # nothing resolves — record the full walk
    with pytest.raises(ValueError):
        _run(
            {"purpose": "proxy/viewing", "fallbackPurposes": picked},
            {"asset_id": "a-1"},
            assets=assets,
        )
    assert assets.purposes_tried == ["proxy/viewing", *picked]


def test_master_can_be_preferred_over_the_stem():
    """The case that motivated the change: full-fidelity speech analysis wants the
    master, and only degrades to the stem when there is none."""
    assets = _FakeAssets(
        by_purpose={"stem/audio": _audio_proxy(), "master/mezzanine": _video_proxy()}
    )
    out, _, _ = _run(
        {"purpose": "source/original", "fallbackPurposes": ["master/mezzanine", "stem/audio"]},
        {"asset_id": "a-1"},
        assets=assets,
    )
    assert out.data["representation_id"] == "rep-proxy-video"


def test_primary_purpose_is_never_retried_as_a_fallback():
    assets = _FakeAssets(by_purpose={})
    with pytest.raises(ValueError):
        _run(
            {"purpose": "proxy/viewing", "fallbackPurposes": ["proxy/viewing", "source/original"]},
            {"asset_id": "a-1"},
            assets=assets,
        )
    assert assets.purposes_tried == ["proxy/viewing", "source/original"]


def test_the_whole_preference_order_travels_in_one_request():
    """One round trip, not one per purpose.

    The N-calls-until-one-sticks loop existed because every refusal used to arrive as
    an indistinguishable "pending", so the only way to tell "no proxy" from "proxy in
    Glacier" was to keep asking. The resolver now takes the ordered list and answers
    once, naming what matched.
    """
    assets = _FakeAssets(by_purpose={"proxy/viewing": _audio_proxy()})
    _run(
        {"purpose": "proxy/viewing", "fallbackPurposes": ["source/original"]},
        {"asset_id": "a-1"},
        assets=assets,
    )
    assert len(assets.calls) == 1
    assert assets.calls[0]["accepts"] == ["proxy/viewing", "source/original"]


def test_no_fallbacks_means_the_primary_purpose_exactly():
    # Without declared fallbacks the accepts list is exactly one entry, so a source
    # representation cannot quietly satisfy a proxy request.
    assets = _FakeAssets(by_purpose={"source/original": _audio_proxy()})
    with pytest.raises(ValueError, match="no representation"):
        _run({"purpose": "proxy/viewing"}, {"asset_id": "a-1"}, assets=assets)
    assert assets.calls[0]["accepts"] == ["proxy/viewing"]


def test_unknown_fallback_values_are_kept_in_place_not_moved_last():
    """A tenant-custom purpose is just another entry; its position is the author's."""
    assets = _FakeAssets(by_purpose={})
    with pytest.raises(ValueError):
        _run(
            {"purpose": "proxy/viewing", "fallbackPurposes": ["tenant_custom", "source/original"]},
            {"asset_id": "a-1"},
            assets=assets,
        )
    assert assets.purposes_tried == ["proxy/viewing", "tenant_custom", "source/original"]


def test_blank_and_duplicate_fallbacks_are_dropped():
    assert h._accepts_chain("a", ["", " b ", "a", "b"]) == ["a", "b"]
    assert h._accepts_chain("a", "not-a-list") == ["a"]
    assert h._accepts_chain("a", None) == ["a"]


# ---------------------------------------------------------------------------
# Identity of the resolved copy (1.1.0)
# ---------------------------------------------------------------------------


def test_output_carries_the_resolved_representations_identity():
    """So representation-register can say 'derived from THIS version' and a pinned
    trigger snapshot has something to compare against."""
    subject = _subject(
        "a-1",
        representation_id="rep-src",
        uri="s3://intake/tenants/t-1/a-1/master.mxf",
        purpose="source/original",
        version_id="ver-4",
        content_hash="crc64-src-v4",
        derived_from=None,
    )
    out, _, _ = _run(
        {"purpose": "source/original"}, {"asset_id": "a-1"}, assets=_FakeAssets(subject)
    )
    assert out.data["representation_id"] == "rep-src"
    assert out.data["version_id"] == "ver-4"
    assert "version" not in out.data
    assert out.data["content_hash"] == "crc64-src-v4"
    assert out.data["derived_from"] is None


def test_derived_from_is_normalised_to_snake_case_pointer():
    subject = _subject(
        "a-1",
        representation_id="rep-proxy",
        uri="s3://derived-bucket/tenants/t-1/derived/a-1/proxy.mp4",
        derived_from={"representationId": "rep-src", "assetId": "a-1", "ignored": 1},
    )
    out, _, _ = _run({"purpose": "proxy/viewing"}, {"asset_id": "a-1"}, assets=_FakeAssets(subject))
    assert out.data["derived_from"] == {"representation_id": "rep-src", "asset_id": "a-1"}


def test_identity_is_none_when_the_resolver_predates_the_fields():
    """An older resolver answers without version/hash; the node must not invent them."""
    subject = _subject(
        "a-1",
        representation_id="rep-old",
        uri="s3://derived-bucket/tenants/t-1/derived/a-1/proxy.mp3",
        version_id=None,
        content_hash=None,
    )
    out, _, _ = _run({"purpose": "proxy/viewing"}, {"asset_id": "a-1"}, assets=_FakeAssets(subject))
    assert out.data["version_id"] is None
    assert out.data["content_hash"] is None


def test_source_uri_has_no_identity():
    out, _, _ = _run({"sourceUri": "s3://staging/tmp/fresh.mp3"}, {})
    assert out.data["representation_id"] is None
    assert out.data["version_id"] is None
    assert out.data["content_hash"] is None
    assert out.data["derived_from"] is None


# ---------------------------------------------------------------------------
# Media-kind guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content_type", "expected"),
    [
        ("audio/mpeg", "audio"),
        ("audio/mp4; codecs=mp4a.40.2", "audio"),
        ("video/mp4", "video"),
        ("video/quicktime", "video"),
        ("image/webp", "image"),
        ("text/vtt", "caption"),
        ("application/x-subrip", "caption"),
        ("application/pdf", "document"),
        ("application/octet-stream", "other"),
        (None, "unknown"),
        ("", "unknown"),
        # Broadcast containers registered under application/* — found live: every
        # MXF in the news corpus is stored as application/mxf and was refused.
        ("application/mxf", "video"),
        ("application/x-mxf", "video"),
        ("application/mp4", "video"),
        ("application/ogg", "audio"),
    ],
)
def test_media_kind_classification(content_type, expected):
    assert h._classify_media_kind(content_type) == expected


@pytest.mark.parametrize(
    ("content_type", "key", "expected"),
    [
        # A generic type says nothing; the extension is the only evidence left.
        ("application/octet-stream", "news/programme.mxf", "video"),
        ("binary/octet-stream", "audio/interview.WAV", "audio"),
        (None, "stills/frame.png", "image"),
        ("application/octet-stream", "blob-without-extension", "other"),
        (None, "blob-without-extension", "unknown"),
        # A real Content-Type always wins over the extension.
        ("image/jpeg", "misnamed.mp4", "image"),
        ("video/mp4", "misnamed.jpg", "video"),
    ],
)
def test_media_kind_falls_back_to_the_extension_only_for_generic_types(content_type, key, expected):
    assert h._classify_media_kind(content_type, key) == expected


def test_audio_or_video_guard_admits_an_mxf_programme():
    """The news release gate: an application/mxf master must resolve for the producer."""
    s3 = _FakeS3(head={"ContentType": "application/mxf", "ContentLength": 8_800_000_000})
    out, _, _ = _run(
        {"purpose": "source/original", "requireMediaKind": "audio_or_video"},
        {"asset_id": "a-1"},
        s3=s3,
    )
    assert out.data["url"]
    assert out.data["media_kind"] == "video"


@pytest.mark.parametrize("content_type", ["audio/mpeg", "video/mp4"])
def test_audio_or_video_guard_admits_both(content_type):
    s3 = _FakeS3(head={"ContentType": content_type, "ContentLength": 10})
    out, _, _ = _run(
        {"purpose": "proxy/viewing", "requireMediaKind": "audio_or_video"},
        {"asset_id": "a-1"},
        s3=s3,
    )
    assert out.data["url"]


@pytest.mark.parametrize("content_type", ["image/jpeg", "text/vtt", "application/pdf"])
def test_audio_or_video_guard_rejects_non_essence(content_type):
    """The classic misconfiguration: a purpose that lands on a thumbnail or
    caption must fail here, not inside the consumer."""
    s3 = _FakeS3(head={"ContentType": content_type, "ContentLength": 10})
    with pytest.raises(ValueError, match="requireMediaKind"):
        _run(
            {"purpose": "thumbnail", "requireMediaKind": "audio_or_video"},
            {"asset_id": "a-1"},
            s3=s3,
        )
    assert s3.presign_calls == []


def test_video_only_guard_rejects_audio():
    s3 = _FakeS3(head={"ContentType": "audio/mpeg", "ContentLength": 10})
    with pytest.raises(ValueError, match="requireMediaKind"):
        _run({"purpose": "proxy/viewing", "requireMediaKind": "video"}, {"asset_id": "a-1"}, s3=s3)


def test_media_kind_guard_skips_when_fail_on_missing_off():
    s3 = _FakeS3(head={"ContentType": "image/jpeg", "ContentLength": 10})
    out, _, _ = _run(
        {
            "purpose": "thumbnail",
            "requireMediaKind": "audio_or_video",
            "failOnMissing": False,
        },
        {"asset_id": "a-1"},
        s3=s3,
    )
    assert out.status == "skipped"
    assert out.data["media_kind"] == "image"
    assert s3.presign_calls == []


def test_media_kind_guard_forces_the_existence_check():
    """The guard reads Content-Type off the HEAD, so it must not be silently
    unenforced when the caller also turned verifyExists off."""
    s3 = _FakeS3(head={"ContentType": "image/jpeg", "ContentLength": 10})
    with pytest.raises(ValueError, match="requireMediaKind"):
        _run(
            {
                "purpose": "thumbnail",
                "requireMediaKind": "audio_or_video",
                "verifyExists": False,
            },
            {"asset_id": "a-1"},
            s3=s3,
        )
    assert len(s3.head_calls) == 1


def test_default_guard_is_permissive():
    """Generic node: with requireMediaKind unset nothing is rejected."""
    s3 = _FakeS3(head={"ContentType": "application/octet-stream", "ContentLength": 10})
    out, _, _ = _run({"purpose": "proxy/viewing"}, {"asset_id": "a-1"}, s3=s3)
    assert out.data["url"]
    # A generic Content-Type falls back to the key (…/proxy.mp3 here); the guard
    # is unset so the kind is reported, not enforced.
    assert out.data["media_kind"] == "audio"


def test_missing_object_fails_before_handing_out_a_url():
    s3 = _FakeS3(head_error=RuntimeError("404"))
    with pytest.raises(ValueError, match="not retrievable"):
        _run({"purpose": "proxy/viewing"}, {"asset_id": "a-1"}, s3=s3)
    assert s3.presign_calls == []


def test_missing_object_skips_when_fail_on_missing_off():
    s3 = _FakeS3(head_error=RuntimeError("404"))
    out, _, _ = _run(
        {"purpose": "proxy/viewing", "failOnMissing": False}, {"asset_id": "a-1"}, s3=s3
    )
    assert out.status == "skipped"
    assert out.data["url"] is None
    assert s3.presign_calls == []


def test_missing_asset_id_and_no_source_uri_raises():
    with pytest.raises(ValueError, match="no asset id available"):
        _run({"purpose": "proxy/viewing"}, {})


def test_missing_purpose_without_source_uri_raises():
    with pytest.raises(ValueError, match="'purpose' is required"):
        _run({"assetId": "a-1"}, {})


# ---------------------------------------------------------------------------
# The URL is a credential
# ---------------------------------------------------------------------------


class _CapturingLogger(logging.Logger):
    def __init__(self) -> None:
        super().__init__("capture")
        self.records: list[tuple[str, dict]] = []

    def info(self, msg, *args, **kwargs):  # noqa: D102
        self.records.append((str(msg), kwargs.get("extra") or {}))


def test_signed_url_is_never_logged():
    log = _CapturingLogger()
    out, _, _ = _run({"purpose": "proxy/viewing"}, {"asset_id": "a-1"}, logger=log)

    url = out.data["url"]
    assert url  # sanity: there is something that could have leaked
    for msg, extra in log.records:
        assert url not in msg
        assert "X-Amz-Signature" not in msg
        for value in extra.values():
            assert url != value
            assert "X-Amz-Signature" not in str(value)


def test_signed_url_is_not_placed_in_artifacts():
    """Artifacts are recorded on the node metadata record; a credential must
    stay on the data payload only."""
    out, _, _ = _run({"purpose": "proxy/viewing"}, {"asset_id": "a-1"})
    assert out.artifacts == {}


def test_journal_event_records_bucket_key_and_expiry():
    log = _CapturingLogger()
    _run({"purpose": "proxy/viewing", "expiresIn": 600}, {"asset_id": "a-1"}, logger=log)

    signed = [e for _, e in log.records if e.get("journal_event") == h.JOURNAL_URL_SIGNED]
    assert len(signed) == 1
    assert signed[0]["bucket"] == "derived-bucket"
    assert signed[0]["key"] == "tenants/t-1/derived/a-1/proxy.mp3"
    assert signed[0]["expires_in"] == 600
    assert signed[0]["tenant_id"] == "t-1"


# ---------------------------------------------------------------------------
# Packaging invariants
# ---------------------------------------------------------------------------


def _handler_source() -> str:
    with open(_HANDLER_PATH, encoding="utf-8") as fh:
        return fh.read()


def test_handler_holds_no_provider_sdk_or_credentials():
    """A URL-minting node must not embed provider SDKs or secrets."""
    source = _handler_source()
    for forbidden in ("openai", "fireworks", "requests.post", "api_key", "apiKey"):
        assert forbidden not in source, f"handler must not reference {forbidden!r}"


def test_handler_does_not_import_the_metadata_write_client():
    """Only update-asset-metadata / update-entity-metadata may write metadata."""
    source = _handler_source()
    assert "MetadataWriteClient" not in source
    assert "metadata_write" not in source


# ---------------------------------------------------------------------------
# The declared output IS the emitted output
# ---------------------------------------------------------------------------
#
# 1.1.0 is the first presign-url with an output_schema; before it gate G15 skipped every
# shipped reference into this version. Every return site runs through the real handler.

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    declared_output_paths,
    load_manifest,
)

_MANIFEST = load_manifest(os.path.join(os.path.dirname(__file__), "..", "node-manifest.json"))
_DECLARED = declared_output_paths(_MANIFEST)

#: Every skip branch reports these; the rest of a signing run's fields are not computed.
_SKIP_CORE = {"url", "skipped", "skipped_reason", "asset_id", "purpose", "representation_id"}


class TestTheDeclaredOutputIsTheEmittedOutput:
    def test_a_resolved_derived_proxy(self):
        subject = _subject(
            "a-1",
            representation_id="rep-proxy",
            uri="s3://derived-bucket/tenants/t-1/derived/a-1/proxy.mp4",
            derived_from={"representationId": "rep-src", "assetId": "a-1"},
        )
        out, _, _ = _run(
            {"purpose": "proxy/viewing"}, {"asset_id": "a-1"}, assets=_FakeAssets(subject)
        )
        # skipped_reason is the skip branches' field; a signing run has nothing to explain.
        assert_output_matches_manifest(
            out.data, _MANIFEST, absent_ok=["skipped_reason"], label="resolved"
        )

    def test_an_explicit_source_uri(self):
        out, _, _ = _run({"sourceUri": "s3://staging/tmp/fresh.mp3"}, {})
        assert_output_matches_manifest(
            out.data,
            _MANIFEST,
            # No registered representation, so nothing it was derived from.
            absent_ok=["skipped_reason", "derived_from.representation_id"],
            label="sourceUri",
        )

    @pytest.mark.parametrize(
        ("label", "config", "kwargs"),
        [
            ("unresolvable", {"purpose": "proxy/viewing"}, {"assets": "unresolvable"}),
            ("object missing", {"purpose": "proxy/viewing"}, {"s3": "missing"}),
            (
                "wrong media kind",
                {"purpose": "thumbnail", "requireMediaKind": "audio_or_video"},
                {"s3": "image"},
            ),
        ],
    )
    def test_every_skip_branch(self, label, config, kwargs):
        run_kwargs = {}
        if kwargs.get("assets") == "unresolvable":
            run_kwargs["assets"] = _unresolvable_assets()
        if kwargs.get("s3") == "missing":
            run_kwargs["s3"] = _FakeS3(head_error=RuntimeError("404"))
        if kwargs.get("s3") == "image":
            run_kwargs["s3"] = _FakeS3(head={"ContentType": "image/jpeg", "ContentLength": 10})
        out, _, _ = _run({**config, "failOnMissing": False}, {"asset_id": "a-1"}, **run_kwargs)
        assert out.status == "skipped"
        assert_output_matches_manifest(
            out.data,
            _MANIFEST,
            absent_ok=[p for p in _DECLARED if p not in _SKIP_CORE],
            label=label,
        )
        assert set(out.data) >= _SKIP_CORE, f"[{label}] a skip branch lost its core fields"

    def test_the_fields_shipped_bodies_read_are_declared(self):
        """native-diarization-pipeline 1.4.0 and audio-intelligence read these two."""
        assert {"uri", "representation_id"} <= set(_DECLARED)


class TestPinnedRepresentationGeneration:
    def test_exact_id_and_version_are_forwarded_as_resolver_constraints(self):
        subject = _subject(
            "a-1",
            representation_id="rep-transcript",
            uri="s3://derived/transcript-v4.json",
            purpose="text/transcript",
            version_id="ver-4",
        )
        assets = _FakeAssets(subject)

        out, _, _ = _run(
            {
                "assetId": "a-1",
                "purpose": "text/transcript",
                "representationId": "rep-transcript",
                "representationVersionId": "ver-4",
            },
            {},
            assets=assets,
            s3=_FakeS3(head={"ContentType": "application/json", "ContentLength": 42}),
        )

        assert assets.calls == [
            {
                "asset_id": "a-1",
                "accepts": ["text/transcript"],
                "constraints": {
                    "representationId": "rep-transcript",
                    "representationVersionId": "ver-4",
                },
            }
        ]
        assert out.data["representation_id"] == "rep-transcript"
        assert out.data["version_id"] == "ver-4"

    @pytest.mark.parametrize(
        "config",
        [
            {"purpose": "text/transcript", "representationId": "rep-transcript"},
            {"purpose": "text/transcript", "representationVersionId": "ver-4"},
            {
                "purpose": "text/transcript",
                "representationId": "rep-transcript",
                "representationVersionId": "  ",
            },
        ],
    )
    def test_partial_or_invalid_pin_is_refused(self, config):
        with pytest.raises(ValueError, match="representation"):
            _run(config, {"asset_id": "a-1"})

    def test_resolver_returning_another_generation_is_refused(self):
        assets = _FakeAssets(
            _subject(
                "a-1",
                representation_id="rep-transcript",
                uri="s3://derived/transcript-v5.json",
                purpose="text/transcript",
                version_id="ver-5",
            )
        )

        with pytest.raises(ValueError, match="did not honor"):
            _run(
                {
                    "purpose": "text/transcript",
                    "representationId": "rep-transcript",
                    "representationVersionId": "ver-4",
                },
                {"asset_id": "a-1"},
                assets=assets,
            )

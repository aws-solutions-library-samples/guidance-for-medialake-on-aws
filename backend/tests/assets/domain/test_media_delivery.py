"""Tests for resolver delivery-plane selection (managed→CloudFront, connector→presign)."""

from __future__ import annotations

from domain import media_delivery as md


def _recording_presigner():
    calls: list[tuple[str, str]] = []

    def presign(bucket: str, key: str) -> str:
        calls.append((bucket, key))
        return f"https://s3.example/{bucket}/{key}?sig=presigned"

    return presign, calls


class TestManagedPlane:
    def test_managed_proxy_returns_cloudfront_url(self):
        presign, calls = _recording_presigner()
        loc = {
            "uri": "s3://ml2-dev-derived-x/tenant/t1/assets/a1/representations/rep-1/v1/proxy.mp4",
            "origin": "managed",
        }
        url, delivery = md.delivery_for(
            loc, purpose="proxy/viewing", presigner=presign, media_domain="d123.cloudfront.net"
        )
        assert delivery == md.DELIVERY_CLOUDFRONT
        assert url == (
            "https://d123.cloudfront.net/media/proxy/"
            "tenant/t1/assets/a1/representations/rep-1/v1/proxy.mp4"
        )
        assert calls == []  # managed bytes are never presigned

    def test_managed_thumbnail_uses_thumb_kind(self):
        presign, _ = _recording_presigner()
        loc = {
            "uri": "s3://b/tenant/t1/assets/a1/representations/rep-1/v1/thumbnail.jpg",
            "origin": "managed",
        }
        url, delivery = md.delivery_for(
            loc, purpose="still/thumbnail", presigner=presign, media_domain="d.net"
        )
        assert delivery == md.DELIVERY_CLOUDFRONT
        assert "/media/thumb/" in url

    def test_managed_without_domain_degrades_to_presign(self):
        # Safe degradation: MediaLake owns the Derived bucket, so same-account
        # presign works when no CloudFront domain is configured.
        presign, calls = _recording_presigner()
        loc = {"uri": "s3://b/tenant/t1/x.mp4", "origin": "managed"}
        url, delivery = md.delivery_for(
            loc, purpose="proxy/viewing", presigner=presign, media_domain=""
        )
        assert delivery == md.DELIVERY_PRESIGNED
        assert calls == [("b", "tenant/t1/x.mp4")]


class TestConnectorPlane:
    def test_connector_location_is_presigned(self):
        presign, calls = _recording_presigner()
        loc = {"uri": "s3://customer-bucket/incoming/master.mov", "origin": "connector"}
        url, delivery = md.delivery_for(
            loc, purpose="source/original", presigner=presign, media_domain="d.net"
        )
        assert delivery == md.DELIVERY_PRESIGNED
        assert calls == [("customer-bucket", "incoming/master.mov")]
        assert url.endswith("?sig=presigned")

    def test_missing_origin_defaults_to_presign(self):
        # Back-compat: legacy locations without an origin are connector-presigned.
        presign, calls = _recording_presigner()
        loc = {"uri": "s3://b/k.mp4"}
        _, delivery = md.delivery_for(
            loc, purpose="proxy/viewing", presigner=presign, media_domain="d.net"
        )
        assert delivery == md.DELIVERY_PRESIGNED
        assert calls == [("b", "k.mp4")]


class TestEnvFallback:
    def test_media_domain_read_from_env(self, monkeypatch):
        monkeypatch.setenv(md.MEDIA_DOMAIN_ENV, "env-domain.cloudfront.net")
        presign, _ = _recording_presigner()
        loc = {"uri": "s3://b/tenant/t1/p.mp4", "origin": "managed"}
        url, delivery = md.delivery_for(loc, purpose="proxy/viewing", presigner=presign)
        assert delivery == md.DELIVERY_CLOUDFRONT
        assert url.startswith("https://env-domain.cloudfront.net/media/proxy/")


class TestTheStillPrefixMatchesTheRegistry:
    def test_the_literal_prefix_equals_the_registry_type(self):
        """``media_delivery`` spells the still prefix as a literal on purpose.

        The module is loaded STANDALONE by file path from the media Lambda's test suite,
        which does not carry the Asset Service layer, so a ``domain.purposes`` import
        there fails at load. The duplication is therefore pinned here instead of hoped
        for: if a rename moves the type, this fails rather than a still silently routing
        through the proxy behavior and serving bytes under the wrong cache policy.
        """
        from domain.purposes import PurposeType

        assert f"{PurposeType.STILL.value}/" == md.STILL_PURPOSE_PREFIX

    def test_every_still_subtype_selects_the_thumb_behavior(self):
        from domain.purposes import PurposeType, subtypes_of

        for purpose in subtypes_of(PurposeType.STILL):
            assert md.kind_for_purpose(str(purpose)) == md.KIND_THUMB

    def test_no_other_type_selects_the_thumb_behavior(self):
        from domain.purposes import PurposeType, all_purposes

        for purpose in all_purposes():
            if purpose.type is not PurposeType.STILL:
                assert md.kind_for_purpose(str(purpose)) == md.KIND_PROXY

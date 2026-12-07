"""Tests for the media-delivery constants: S3 key layouts + SSM paths.

Covers the single-source-of-truth key layouts shared by producers (pipeline
nodes, UI/entity services) and the asset resolver, plus the SSM path convention
for the managed media buckets and the CloudFront signing key material.

"""

import fnmatch

from constants import S3, SSMPaths

KL = S3.KeyLayouts


class TestDerivedKeyLayouts:
    """Derived bytes are tenant-first and identity-addressed (version in the path)."""

    def test_representation_prefix_is_tenant_first_and_versioned(self):
        prefix = KL.derived_representation_prefix("t1", "a1", "rep-1", 2)
        assert prefix == "tenant/t1/assets/a1/representations/rep-1/v2/"
        assert prefix.startswith("tenant/t1/")  # tenant-first isolation

    def test_proxy_and_thumbnail_and_frames_live_under_the_version_prefix(self):
        prefix = KL.derived_representation_prefix("t1", "a1", "rep-1", 3)
        assert KL.derived_proxy_key("t1", "a1", "rep-1", 3) == prefix + "proxy.mp4"
        assert KL.derived_thumbnail_key("t1", "a1", "rep-1", 3) == prefix + "thumbnail.jpg"
        assert KL.derived_frames_prefix("t1", "a1", "rep-1", 3) == prefix + "frames/"

    def test_new_version_yields_a_new_key_for_instant_cache_miss(self):
        v1 = KL.derived_proxy_key("t1", "a1", "rep-1", 1)
        v2 = KL.derived_proxy_key("t1", "a1", "rep-1", 2)
        assert v1 != v2  # immutable keys → no CloudFront invalidation needed


class TestDisplayKeyLayout:
    """Display artifacts are tenant-first, slot-scoped and content-addressed."""

    def test_display_key_is_content_addressed(self):
        assert (
            KL.display_key("t1", "collection", "c1", "poster", "abc123", "jpg")
            == "tenant/t1/collection/c1/poster/abc123.jpg"
        )

    def test_leading_dot_on_ext_is_tolerated(self):
        key = KL.display_key("t1", "entity", "p1", "poster", "deadbeef", ".png")
        assert key.endswith("/deadbeef.png")

    def test_slots_do_not_collide_for_one_owner(self):
        """A poster and a banner for the same owner are different objects.

        The slot is a key SEGMENT, so storing a second shape can never overwrite
        the first — which is what lets one entity carry both.
        """
        poster = KL.display_key("t1", "entity", "e1", "poster", "abc", "webp")
        banner = KL.display_key("t1", "entity", "e1", "banner", "abc", "webp")
        assert poster != banner

    def test_new_content_yields_a_new_key_for_instant_cache_miss(self):
        before = KL.display_key("t1", "entity", "e1", "poster", "hash-one", "webp")
        after = KL.display_key("t1", "entity", "e1", "poster", "hash-two", "webp")
        assert before != after  # re-crop → new key → no CloudFront invalidation

    def test_display_key_is_covered_by_the_tenant_cookie_policy(self):
        """The existing tenant cookie authorizes display art with no change.

        The cookie's custom policy wildcards the ``kind`` segment, so adding a
        new kind needs no new signing scope — this asserts that rather than
        leaving it as an assumption.
        """
        domain = "d123.cloudfront.net"
        key = KL.display_key("t1", "entity", "e1", "poster", "abc", "webp")
        url = f"https://{domain}{KL.media_url_path(KL.KIND_DISPLAY, key)}"
        assert fnmatch.fnmatch(url, KL.tenant_cookie_resource(domain, "t1"))
        assert not fnmatch.fnmatch(url, KL.tenant_cookie_resource(domain, "t2"))


class TestMediaUrlAndCookieScope:
    """The CloudFront path + the tenant-scoped cookie policy agree."""

    def test_media_url_path_shape(self):
        key = KL.derived_proxy_key("t1", "a1", "rep-1", 1)
        assert KL.media_url_path(KL.KIND_PROXY, key) == f"/media/proxy/{key}"

    def test_tenant_cookie_policy_covers_that_tenants_objects_only(self):
        domain = "d123.cloudfront.net"
        # A proxy URL for tenant t1
        key = KL.derived_proxy_key("t1", "a1", "rep-1", 1)
        url = f"https://{domain}{KL.media_url_path(KL.KIND_PROXY, key)}"
        # The signed-cookie custom-policy resource for a t1 session...
        t1_policy = KL.tenant_cookie_resource(domain, "t1")
        t2_policy = KL.tenant_cookie_resource(domain, "t2")
        # ...matches t1's object but not when scoped to t2 (cross-tenant blocked).
        assert fnmatch.fnmatch(url, t1_policy)
        assert not fnmatch.fnmatch(url, t2_policy)

    def test_cookie_policy_covers_all_three_kinds(self):
        domain = "d123.cloudfront.net"
        policy = KL.tenant_cookie_resource(domain, "t1")
        for kind in (KL.KIND_PROXY, KL.KIND_THUMB, KL.KIND_DISPLAY):
            key = "tenant/t1/assets/a1/representations/rep-1/v1/x"
            url = f"https://{domain}{KL.media_url_path(kind, key)}"
            assert fnmatch.fnmatch(url, policy)


class TestMediaSSMPaths:
    """Managed media SSM paths follow /{prefix}/{env}/media/... and start with '/'."""

    def test_paths_follow_convention(self):
        rp, env = "ml2", "dev"
        assert SSMPaths.derived_bucket_name(rp, env) == "/ml2/dev/media/derived-bucket-name"
        assert SSMPaths.derived_bucket_arn(rp, env) == "/ml2/dev/media/derived-bucket-arn"
        assert SSMPaths.display_bucket_name(rp, env) == "/ml2/dev/media/display-bucket-name"
        assert SSMPaths.display_bucket_arn(rp, env) == "/ml2/dev/media/display-bucket-arn"
        assert SSMPaths.media_signing_key_pair_id(rp, env) == "/ml2/dev/media/signing-key-pair-id"
        assert (
            SSMPaths.media_signing_key_secret_arn(rp, env)
            == "/ml2/dev/media/signing-key-secret-arn"
        )

    def test_all_paths_start_with_slash(self):
        for fn in (
            SSMPaths.derived_bucket_name,
            SSMPaths.derived_bucket_arn,
            SSMPaths.display_bucket_name,
            SSMPaths.display_bucket_arn,
            SSMPaths.media_signing_key_pair_id,
            SSMPaths.media_signing_key_secret_arn,
        ):
            assert fn("p", "staging").startswith("/")

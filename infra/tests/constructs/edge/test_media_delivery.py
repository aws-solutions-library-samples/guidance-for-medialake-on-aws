"""CDK synthesis tests for the MediaDelivery construct (auto-provisioned keys).

Verifies the managed media plane renders unconditionally: a Lambda-backed custom
resource that provisions the CloudFront signing keypair, a private-key secret, the
/media/proxy/* + /media/thumb/* + /media/tiles/* + /media/display/* behaviors
(with TrustedKeyGroups imported from the CR's key-group id), and the SSM
key-pair-id / secret-arn params.
"""

from __future__ import annotations

import json

from aws_cdk import App, Environment, Stack
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Match, Template

from constructs.edge.media_delivery import MediaDelivery, MediaDeliveryProps


def _synth() -> tuple[Template, MediaDelivery]:
    app = App()
    stack = Stack(
        app, "TestMediaStack", env=Environment(account="123456789012", region="us-east-1")
    )
    bucket = s3.Bucket(stack, "DerivedBucket")
    display_bucket = s3.Bucket(stack, "DisplayBucket")
    media = MediaDelivery(
        stack,
        "MediaDelivery",
        props=MediaDeliveryProps(
            environment="dev",
            resource_prefix="ml2",
            derived_bucket=bucket,
            display_bucket=display_bucket,
        ),
    )
    cloudfront.Distribution(
        stack,
        "Dist",
        default_behavior=cloudfront.BehaviorOptions(
            origin=origins.S3BucketOrigin.with_origin_access_control(bucket),
            cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
        ),
        additional_behaviors=media.media_behaviors,
    )
    return Template.from_stack(stack), media


def _behaviors_by_path(template: Template) -> dict[str, dict]:
    (dist,) = template.find_resources("AWS::CloudFront::Distribution").values()
    behaviors = dist["Properties"]["DistributionConfig"]["CacheBehaviors"]
    return {b["PathPattern"]: b for b in behaviors}


ALL_MEDIA_PATHS = ("/media/proxy/*", "/media/thumb/*", "/media/tiles/*", "/media/display/*")


class TestMediaDelivery:
    def test_media_behaviors_present(self):
        _, media = _synth()
        assert set(media.media_behaviors) == set(ALL_MEDIA_PATHS)

    def test_secret_created_for_private_key(self):
        t, _ = _synth()
        t.resource_count_is("AWS::SecretsManager::Secret", 1)

    def test_the_secret_name_is_the_one_the_signer_reads_by(self):
        """The media signer reads the key by this NAME in parallel with the parameter
        lookup, and its IAM grant is scoped to it — so all three must agree."""
        from constants import CloudFront

        t, _ = _synth()
        (secret,) = t.find_resources("AWS::SecretsManager::Secret").values()
        assert secret["Properties"]["Name"] == CloudFront.media_signing_private_key_secret_name(
            "ml2", "dev"
        )

    def test_custom_resource_and_provider_lambda_present(self):
        t, _ = _synth()
        t.has_resource_properties(
            "AWS::Lambda::Function",
            Match.object_like({"Handler": "handler.handler"}),
        )
        crs = t.find_resources("Custom::MediaSigningKey")
        assert crs, "expected a Custom::MediaSigningKey resource"

    def test_ssm_params_published(self):
        t, _ = _synth()
        params = t.find_resources("AWS::SSM::Parameter")
        names = {p["Properties"]["Name"] for p in params.values()}
        assert "/ml2/dev/media/signing-key-pair-id" in names
        assert "/ml2/dev/media/signing-key-secret-arn" in names

    def test_behaviors_have_trusted_key_groups(self):
        t, _ = _synth()
        patterns = _behaviors_by_path(t)
        for path in ALL_MEDIA_PATHS:
            assert patterns[path].get("TrustedKeyGroups"), f"{path} missing TrustedKeyGroups"

    def test_origin_rewrite_function_strips_media_kind_prefix(self):
        t, _ = _synth()
        (fn,) = t.find_resources("AWS::CloudFront::Function").values()
        code = fn["Properties"]["FunctionCode"]
        assert "parts[1] === 'media'" in code
        assert "parts.slice(3)" in code

    def test_one_rewrite_function_serves_every_kind(self):
        """The rewrite strips /media/{kind}/ positionally, so a new kind reuses it.

        Asserting a single function (rather than one per kind) keeps that property
        honest — if someone adds a second function for display, this fails and
        they have to explain why the positional strip stopped being enough.
        """
        t, _ = _synth()
        assert len(t.find_resources("AWS::CloudFront::Function")) == 1
        patterns = _behaviors_by_path(t)
        for path in ALL_MEDIA_PATHS:
            assert patterns[path].get("FunctionAssociations"), f"{path} missing the rewrite"


class TestDisplayArtBehavior:
    """The display behavior is separate, and hardened because users upload to it."""

    def test_display_uses_its_own_origin(self):
        t, _ = _synth()
        patterns = _behaviors_by_path(t)
        display_origin = patterns["/media/display/*"]["TargetOriginId"]
        derived_origin = patterns["/media/thumb/*"]["TargetOriginId"]
        assert display_origin != derived_origin, (
            "display art must come from the Display bucket, not Derived — "
            "sharing the origin would put curated art one registration away "
            "from becoming a searchable asset"
        )

    def test_display_has_a_response_headers_policy_and_derived_does_not_share_it(self):
        t, _ = _synth()
        patterns = _behaviors_by_path(t)
        display_policy = patterns["/media/display/*"].get("ResponseHeadersPolicyId")
        assert display_policy, "display behavior must carry a response-headers policy"
        assert display_policy != patterns["/media/thumb/*"].get("ResponseHeadersPolicyId")

    def test_display_headers_make_a_direct_navigation_inert(self):
        """CSP sandbox is the mitigation for a user-uploaded file on our origin.

        An <img> never executes an image, but navigating straight to the object
        URL renders it as a document on the SPA's origin. `sandbox` puts that
        document in an opaque origin so it cannot reach app storage even if the
        bytes turn out to be a script-bearing document.
        """
        t, _ = _synth()
        policies = t.find_resources("AWS::CloudFront::ResponseHeadersPolicy")
        configs = [p["Properties"]["ResponseHeadersPolicyConfig"] for p in policies.values()]
        display = [
            c
            for c in configs
            if "sandbox"
            in json.dumps(c.get("SecurityHeadersConfig", {}).get("ContentSecurityPolicy", {}))
        ]
        assert len(display) == 1, "expected exactly one sandboxed response-headers policy"
        security = display[0]["SecurityHeadersConfig"]
        csp = security["ContentSecurityPolicy"]["ContentSecurityPolicy"]
        assert "default-src 'none'" in csp
        assert "sandbox" in csp
        assert security["ContentTypeOptions"]["Override"] is True
        assert security["ReferrerPolicy"]["ReferrerPolicy"] == "no-referrer"
        custom = display[0]["CustomHeadersConfig"]["Items"]
        corp = {h["Header"]: h["Value"] for h in custom}
        assert corp["Cross-Origin-Resource-Policy"] == "same-origin"

    def test_display_does_not_allow_all_origins(self):
        """Tenant art must not be embeddable by other sites.

        The proxy/thumb behaviors use the managed CORS_ALLOW_ALL_ORIGINS policy
        because the player and tile viewer need it; display art does not, and
        CORP same-origin would be pointless alongside it.
        """
        t, _ = _synth()
        policies = t.find_resources("AWS::CloudFront::ResponseHeadersPolicy")
        for p in policies.values():
            config = p["Properties"]["ResponseHeadersPolicyConfig"]
            if "sandbox" not in json.dumps(config.get("SecurityHeadersConfig", {})):
                continue
            assert "CorsConfig" not in config

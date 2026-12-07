"""CloudFront media-delivery plane for the managed buckets (auto-provisioned keys).

Produces the signed ``/media/*`` cache behaviors + the trusted key group for the
managed media plane, and the SSM/Secrets-Manager wiring the media-session signer
needs. The RSA signing keypair is generated **at deploy** inside AWS by a Lambda-
backed custom resource (:mod:`media.workers.signing_key_provisioner`): it registers
the CloudFront public key + key group and writes the private key into a Secrets
Manager secret. The private key never touches local disk or the CFN template.

Integration: this construct does not own the distribution. It exposes
:attr:`media_behaviors` which ``UserInterfaceStack`` merges into the single
distribution's ``additional_behaviors``.

"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from aws_cdk import CustomResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_ssm as ssm

from constants import CloudFront, CloudWatch, SSMPaths
from constants import Lambda as LambdaConstants

from .._cdk import Construct
from ..compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from ..compute.python_lambda import PythonLambdaConstruct


@dataclass(frozen=True)
class MediaDeliveryProps:
    """Properties for :class:`MediaDelivery`.

    Attributes:
        environment: Deployment environment (e.g. ``"dev"``).
        resource_prefix: Resource prefix (e.g. ``"ml2"``).
        derived_bucket: The Derived media bucket (OAC origin for
            ``/media/{proxy,thumb,tiles}/*``).
        display_bucket: The Display bucket holding curated presentation art (OAC
            origin for ``/media/display/*``). A separate origin from
            ``derived_bucket`` because presentation art is not part of the asset
            model and is served under a hardened response-headers policy.
        removal_policy: Removal policy for the private-key secret.
    """

    environment: str
    resource_prefix: str
    derived_bucket: s3.IBucket
    display_bucket: s3.IBucket
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class MediaDelivery(Construct):
    """The CloudFront ``/media/*`` signed-delivery plane for managed media."""

    MEDIA_PROXY_PATH = "/media/proxy/*"
    MEDIA_THUMB_PATH = "/media/thumb/*"
    MEDIA_TILES_PATH = "/media/tiles/*"
    MEDIA_DISPLAY_PATH = "/media/display/*"

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        props: MediaDeliveryProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        prefix, env = props.resource_prefix, props.environment
        region = Stack.of(self).region

        # --- Private-key secret (empty; value set by the provisioner CR) ---
        secret = secretsmanager.Secret(
            self,
            "MediaSigningPrivateKey",
            secret_name=CloudFront.media_signing_private_key_secret_name(prefix, env),
            description="CloudFront media-delivery signing private key (PEM)",
            removal_policy=props.removal_policy,
        )

        # --- Provisioner Lambda (generates keypair, registers CF key + group) ---
        media_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self, domain_name="media", resource_prefix=prefix, environment=env
        )
        # Asset path is resolved from the repo root (this file lives at
        # infra/constructs/edge/media_delivery.py -> four parents up = repo root),
        # mirroring the pattern in domain/platform_template_seeder.py. A bare
        # relative string would resolve against the CDK app CWD, which is brittle.
        handler_path = (
            Path(__file__).parent.parent.parent.parent
            / "backend"
            / "src"
            / "media"
            / "workers"
            / "signing_key_provisioner"
        )
        fn_name = f"{prefix}-{env}-media-signing-key-provisioner"
        log_group = logs.LogGroup(
            self,
            "ProvisionerLogGroup",
            log_group_name=f"/aws/lambda/{fn_name}",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )
        provisioner_fn = lambda_.Function(
            self,
            "ProvisionerFn",
            function_name=fn_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            code=lambda_.Code.from_asset(str(handler_path)),
            layers=[
                media_domain_layer,
                lambda_.LayerVersion.from_layer_version_arn(
                    self,
                    "PowertoolsLayer",
                    LambdaConstants.powertools_layer_arn(region, "arm64"),
                ),
            ],
            timeout=Duration.minutes(2),
            memory_size=256,
            description="Provisions the managed-media CloudFront signing keypair at deploy.",
            log_group=log_group,
        )
        provisioner_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "cloudfront:CreatePublicKey",
                    "cloudfront:DeletePublicKey",
                    "cloudfront:GetPublicKey",
                    "cloudfront:ListPublicKeys",
                    "cloudfront:CreateKeyGroup",
                    "cloudfront:DeleteKeyGroup",
                    "cloudfront:GetKeyGroup",
                    "cloudfront:ListKeyGroups",
                ],
                resources=["*"],  # CloudFront public-key/key-group APIs are not resource-scoped
            )
        )
        secret.grant_write(provisioner_fn)

        provider = CustomResourceProvider(
            self,
            "ProvisionerProvider",
            props=CustomResourceProviderProps(
                handler=provisioner_fn,
                log_group_name=f"/aws/lambda/{fn_name}-provider",
            ),
        )
        cr = CustomResource(
            self,
            "SigningKeyResource",
            service_token=provider.service_token,
            resource_type="Custom::MediaSigningKey",
            properties={
                "SecretArn": secret.secret_arn,
                "PublicKeyName": f"{prefix}-{env}-media-signing",
                "KeyGroupName": f"{prefix}-{env}-media-keygroup",
            },
        )
        cr.node.add_dependency(secret)

        key_pair_id = cr.get_att_string("KeyPairId")
        key_group_id = cr.get_att_string("KeyGroupId")

        # --- CloudFront behaviors (import key group by CR-provided id) ---
        key_group = cloudfront.KeyGroup.from_key_group_id(self, "MediaKeyGroup", key_group_id)

        cache_policy = cloudfront.CachePolicy(
            self,
            "MediaCachePolicy",
            comment="Long-TTL cache for immutable managed media",
            default_ttl=Duration.days(365),
            max_ttl=Duration.days(365),
            min_ttl=Duration.seconds(0),
            enable_accept_encoding_gzip=True,
            enable_accept_encoding_brotli=True,
            query_string_behavior=cloudfront.CacheQueryStringBehavior.none(),
            header_behavior=cloudfront.CacheHeaderBehavior.none(),
            cookie_behavior=cloudfront.CacheCookieBehavior.none(),
        )
        origin_rewrite_function = cloudfront.Function(
            self,
            "MediaOriginRewrite",
            code=cloudfront.FunctionCode.from_inline(
                "function handler(event) {\n"
                "  var request = event.request;\n"
                "  var parts = request.uri.split('/');\n"
                "  // ['', 'media', '{kind}', 'tenant', ...] -> '/tenant/...'\n"
                "  if (parts.length > 3 && parts[1] === 'media') {\n"
                "    request.uri = '/' + parts.slice(3).join('/');\n"
                "  }\n"
                "  return request;\n"
                "}"
            ),
            runtime=cloudfront.FunctionRuntime.JS_2_0,
            comment="Media plane - strip /media/{kind}/ so origin key is tenant-first",
        )
        origin = origins.S3BucketOrigin.with_origin_access_control(props.derived_bucket)
        behavior = cloudfront.BehaviorOptions(
            origin=origin,
            viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
            allowed_methods=cloudfront.AllowedMethods.ALLOW_GET_HEAD,
            cached_methods=cloudfront.CachedMethods.CACHE_GET_HEAD,
            cache_policy=cache_policy,
            response_headers_policy=cloudfront.ResponseHeadersPolicy.CORS_ALLOW_ALL_ORIGINS,
            trusted_key_groups=[key_group],
            compress=True,
            function_associations=[
                cloudfront.FunctionAssociation(
                    function=origin_rewrite_function,
                    event_type=cloudfront.FunctionEventType.VIEWER_REQUEST,
                ),
            ],
        )
        self._media_behaviors = {
            self.MEDIA_PROXY_PATH: behavior,
            self.MEDIA_THUMB_PATH: behavior,
            # DZI tile pyramids (imaging spec A-9): same signed, long-TTL,
            # origin-rewritten plane — OSD's per-tile request volume rules
            # out per-request signing; the tenant cookie policy
            # (/media/*/tenant/{tenantId}/*) already covers this kind.
            self.MEDIA_TILES_PATH: behavior,
            # Curated presentation art. A SEPARATE behavior, not a fourth path on
            # the shared one above: it has a different origin (the Display
            # bucket) and a hardened response-headers policy. The cache policy,
            # key group and origin-rewrite function are reused — the rewrite
            # function strips /media/{kind}/ positionally, so a new kind needs no
            # change there, and the tenant cookie already wildcards the kind
            # segment, so no new signing scope is needed either.
            self.MEDIA_DISPLAY_PATH: cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(props.display_bucket),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                allowed_methods=cloudfront.AllowedMethods.ALLOW_GET_HEAD,
                cached_methods=cloudfront.CachedMethods.CACHE_GET_HEAD,
                cache_policy=cache_policy,
                response_headers_policy=self._create_display_headers_policy(),
                trusted_key_groups=[key_group],
                compress=True,
                function_associations=[
                    cloudfront.FunctionAssociation(
                        function=origin_rewrite_function,
                        event_type=cloudfront.FunctionEventType.VIEWER_REQUEST,
                    ),
                ],
            ),
        }

        # --- SSM wiring the signer reads at runtime ---
        ssm.StringParameter(
            self,
            "MediaKeyPairIdParam",
            parameter_name=SSMPaths.media_signing_key_pair_id(prefix, env),
            string_value=key_pair_id,
            description="CloudFront media-delivery signing Key-Pair-Id (public key id)",
        )
        ssm.StringParameter(
            self,
            "MediaKeySecretArnParam",
            parameter_name=SSMPaths.media_signing_key_secret_arn(prefix, env),
            string_value=secret.secret_arn,
            description="Secrets Manager ARN of the media-delivery signing private key",
        )

    def _create_display_headers_policy(self) -> cloudfront.ResponseHeadersPolicy:
        """Response headers that make a user-supplied image safe on our own origin.

        Presentation art is the only managed media a **user uploads** and we then
        serve back from the same CloudFront domain as the SPA. That matters: an
        ``<img>`` tag never executes an image, but a *direct navigation* to the
        object URL renders it as a document on our origin, and some image formats
        are documents. An SVG is XML that may carry ``<script>``; a crafted
        polyglot can pass a content sniffer. Served same-origin, such a file could
        read the app's storage — stored XSS.

        Uploads reject SVG outright (``shared_utilities.display_art``), but format
        detection is a moving target and should not be the only thing standing
        between a user upload and our origin. So the headers below make the
        navigation case inert regardless of what the bytes turn out to be:

        * ``default-src 'none'`` — nothing the document references may load.
        * ``sandbox`` (no allow-* tokens) — the document gets a unique opaque
          origin, so even executing script cannot reach the app's cookies,
          ``localStorage`` or same-origin APIs. This is the directive doing the
          real work.
        * ``X-Content-Type-Options: nosniff`` — the browser must honour the
          ``Content-Type`` we set from the server-side sniff, not re-interpret the
          body.
        * ``Cross-Origin-Resource-Policy: same-origin`` — other sites cannot
          embed tenant art.
        * ``Referrer-Policy: no-referrer`` — an image request must not leak the
          app URL (which carries entity/collection ids) to any third party.

        Only ``/media/display/*`` gets this. The proxy/thumb/tiles behaviors are
        pipeline-produced and share one permissive-CORS behavior with video
        playback (range requests, the OSD tile viewer); hardening those is a
        separate change with its own regression surface, not a drive-by here.

        ``Content-Disposition: attachment`` is deliberately NOT set: it is the
        other common answer to this problem, but browsers apply it inconsistently
        to image subresources and it risks breaking the rendering this whole
        feature exists to do. The sandbox achieves the same containment without
        touching the ``<img>`` path.
        """
        return cloudfront.ResponseHeadersPolicy(
            self,
            "DisplayArtHeadersPolicy",
            comment="Presentation art - inert on our own origin (sandboxed, nosniff)",
            security_headers_behavior=cloudfront.ResponseSecurityHeadersBehavior(
                content_security_policy=cloudfront.ResponseHeadersContentSecurityPolicy(
                    content_security_policy="default-src 'none'; sandbox",
                    override=True,
                ),
                content_type_options=cloudfront.ResponseHeadersContentTypeOptions(
                    override=True,
                ),
                frame_options=cloudfront.ResponseHeadersFrameOptions(
                    frame_option=cloudfront.HeadersFrameOption.DENY,
                    override=True,
                ),
                referrer_policy=cloudfront.ResponseHeadersReferrerPolicy(
                    referrer_policy=cloudfront.HeadersReferrerPolicy.NO_REFERRER,
                    override=True,
                ),
            ),
            custom_headers_behavior=cloudfront.ResponseCustomHeadersBehavior(
                custom_headers=[
                    cloudfront.ResponseCustomHeader(
                        header="Cross-Origin-Resource-Policy",
                        value="same-origin",
                        override=True,
                    ),
                ],
            ),
        )

    @property
    def media_behaviors(self) -> dict[str, cloudfront.BehaviorOptions]:
        """The ``/media/*`` behaviors to merge into the distribution."""
        return dict(self._media_behaviors)

"""CloudFront distribution construct with security best practices for static website hosting."""

from dataclasses import dataclass
from urllib.parse import urlparse

from aws_cdk import Duration, Stack
from aws_cdk import aws_certificatemanager as acm
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_route53 as route53
from aws_cdk import aws_route53_targets as targets
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_secretsmanager as secretsmanager

from .._cdk import Construct


@dataclass
class CloudFrontDistributionProps:
    """Properties for CloudFrontDistribution construct.

    Attributes:
        origin_bucket: S3 bucket to serve content from
        custom_domain_name: Custom domain name (e.g., app.example.com)
        hosted_zone: Route 53 hosted zone for the custom domain
        certificate: ACM certificate for the custom domain (must be in us-east-1)
        price_class: CloudFront price class (default: PRICE_CLASS_100 - US, Canada, Europe)
        default_root_object: Default root object (default: index.html)
        enable_logging: Enable access logging
        log_bucket: S3 bucket for access logs
        log_prefix: Prefix for log files
        web_acl_id: CLOUDFRONT-scope WAF Web ACL ARN to associate. The ACL itself is
            created in us-east-1 by EdgeStack (CloudFront-scope ACLs exist only there)
            and handed in here; this construct never creates one.
        geo_restriction_locations: List of country codes for geo restriction
        geo_restriction_type: Type of geo restriction (allowlist or denylist)
        custom_error_responses: Custom error response configurations
        additional_behaviors: Additional cache behaviors
        enable_ipv6: Enable IPv6 (default: True)
        http_version: HTTP version to support (default: HTTP2_AND_3)
        comment: Distribution comment/description
        api_gateway_endpoint: API Gateway regional endpoint URL for API routing (optional)
        api_path_pattern: Path pattern for API routing (default: /v1/*)
        x_origin_verify_secret: Secret for X-Origin-Verify header (required if api_gateway_endpoint provided)
    """

    origin_bucket: s3.IBucket
    custom_domain_name: str | None = None
    hosted_zone: route53.IHostedZone | None = None
    certificate: acm.ICertificate | None = None
    price_class: cloudfront.PriceClass = cloudfront.PriceClass.PRICE_CLASS_100
    default_root_object: str = "index.html"
    enable_logging: bool = False
    log_bucket: s3.IBucket | None = None
    log_prefix: str | None = None
    web_acl_id: str | None = None
    geo_restriction_locations: list[str] | None = None
    geo_restriction_type: str = "allowlist"
    custom_error_responses: list[cloudfront.ErrorResponse] | None = None
    additional_behaviors: dict[str, cloudfront.BehaviorOptions] | None = None
    enable_ipv6: bool = True
    http_version: cloudfront.HttpVersion = cloudfront.HttpVersion.HTTP2_AND_3
    comment: str | None = None
    # Static-asset cache policy TTLs (seconds); from infrastructure.cloudfront config.
    static_default_ttl_seconds: int = 86400
    static_min_ttl_seconds: int = 60
    static_max_ttl_seconds: int = 31536000
    # API Gateway integration
    api_gateway_endpoint: str | None = None
    api_path_pattern: str = "/v1/*"
    x_origin_verify_secret: secretsmanager.ISecret | None = None


class CloudFrontDistribution(Construct):
    """CloudFront distribution with security best practices for static website hosting.

    This construct creates a CloudFront distribution with:
    - Origin Access Control (OAC) for secure S3 access
    - TLS 1.2 minimum protocol version
    - Security headers (HSTS, CSP, X-Frame-Options, etc.)
    - Optimized caching for static assets
    - Brotli and Gzip compression
    - Optional API Gateway routing for /v1/* paths

    API Gateway Integration:
        When api_gateway_endpoint is provided, the distribution will route
        requests matching api_path_pattern (default: /v1/*) to API Gateway.
        The X-Origin-Verify header is injected to authenticate requests.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: CloudFrontDistributionProps,
    ) -> None:
        super().__init__(scope, construct_id)

        stack = Stack.of(self)

        web_acl_arn: str | None = props.web_acl_id

        # Create security headers policy
        self._response_headers_policy = self._create_security_headers_policy()

        # Create cache policies
        self._static_cache_policy = self._create_static_assets_cache_policy(props)

        # Create S3 origin with Origin Access Control
        # Note: For SSE-KMS encrypted buckets, the CDK uses a wildcard in the KMS key policy
        # condition to avoid circular dependencies. This is safe because the bucket policy
        # still restricts which distribution can access the bucket.
        s3_origin = origins.S3BucketOrigin.with_origin_access_control(
            props.origin_bucket,
        )

        # Create a CloudFront Function for SPA routing.
        # This rewrites non-file paths to /index.html at the viewer-request level,
        # replacing the custom error response approach which interferes with API responses.
        #
        # The static-asset test is a TRAILING known extension, not "contains a dot".
        # Client-side routes embed the asset's filename — e.g.
        # /assets/Big_Buck_Bunny_4K_60fps.mp4 — so a bare `indexOf('.') > -1` check
        # mistakes every such route for a static file, skips the rewrite, and the
        # request 403s against the S3 origin (OAC buckets return 403 for a missing
        # key). Matching only a real web-asset extension at the END of the path lets
        # those routes fall through to /index.html while still serving genuine
        # bundled assets (/assets/index-abc123.js, favicon.ico, fonts, maps) directly.
        spa_router_function = cloudfront.Function(
            self,
            "SpaRouterFunction",
            code=cloudfront.FunctionCode.from_inline(
                "function handler(event) {\n"
                "  var request = event.request;\n"
                "  var uri = request.uri;\n"
                "  // Serve genuine static assets straight from the origin. The list is\n"
                "  // the web-asset extensions the build actually emits; anything else\n"
                "  // (including SPA routes that happen to contain a dot, like an asset\n"
                "  // filename) is a client-side route and must get index.html.\n"
                "  var STATIC = /\\.(?:js|mjs|css|map|json|txt|xml|ico|png|jpe?g|gif|svg|webp|avif|bmp|woff2?|ttf|otf|eot|wasm|webmanifest|pdf)$/i;\n"
                "  // /.well-known/ documents are files without an extension: the\n"
                "  // RFC 8414 metadata external MCP clients read.\n"
                "  // /downloads/ holds files the build publishes for people to save (the\n"
                "  // Claude plugin ZIP); they are never SPA routes.\n"
                "  if (uri === '/' || STATIC.test(uri) || uri.indexOf('/.well-known/') === 0\n"
                "      || uri.indexOf('/downloads/') === 0) {\n"
                "    return request;\n"
                "  }\n"
                "  request.uri = '/index.html';\n"
                "  return request;\n"
                "}"
            ),
            runtime=cloudfront.FunctionRuntime.JS_2_0,
            comment="SPA router - rewrite non-asset paths to /index.html",
        )

        # Build default behavior with SPA router function
        default_behavior = cloudfront.BehaviorOptions(
            origin=s3_origin,
            response_headers_policy=self._response_headers_policy,
            viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
            allowed_methods=cloudfront.AllowedMethods.ALLOW_GET_HEAD_OPTIONS,
            cached_methods=cloudfront.CachedMethods.CACHE_GET_HEAD_OPTIONS,
            cache_policy=self._static_cache_policy,
            origin_request_policy=cloudfront.OriginRequestPolicy.CORS_S3_ORIGIN,
            compress=True,
            function_associations=[
                cloudfront.FunctionAssociation(
                    function=spa_router_function,
                    event_type=cloudfront.FunctionEventType.VIEWER_REQUEST,
                ),
            ],
        )

        # Build additional behaviors (start with user-provided ones)
        additional_behaviors = dict(props.additional_behaviors or {})

        # Add API Gateway behavior if configured
        if props.api_gateway_endpoint:
            api_behavior = self._create_api_gateway_behavior(props)
            if api_behavior:
                additional_behaviors[props.api_path_pattern] = api_behavior

        # Build distribution properties
        distribution_kwargs: dict = {
            "default_behavior": default_behavior,
            "default_root_object": props.default_root_object,
            "minimum_protocol_version": cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
            "ssl_support_method": cloudfront.SSLMethod.SNI,
            "price_class": props.price_class,
            "enable_ipv6": props.enable_ipv6,
            "http_version": props.http_version,
        }

        # Add comment
        if props.comment:
            distribution_kwargs["comment"] = props.comment
        else:
            distribution_kwargs["comment"] = f"CloudFront distribution for {stack.stack_name}"

        # Add logging configuration
        if props.enable_logging and props.log_bucket:
            distribution_kwargs["enable_logging"] = True
            distribution_kwargs["log_bucket"] = props.log_bucket
            distribution_kwargs["log_file_prefix"] = props.log_prefix or f"{construct_id}/"

        # Add WAF Web ACL
        if web_acl_arn:
            distribution_kwargs["web_acl_id"] = web_acl_arn

        # Add geo restriction
        if props.geo_restriction_locations:
            if props.geo_restriction_type == "allowlist":
                distribution_kwargs["geo_restriction"] = cloudfront.GeoRestriction.allowlist(
                    *props.geo_restriction_locations
                )
            else:
                distribution_kwargs["geo_restriction"] = cloudfront.GeoRestriction.denylist(
                    *props.geo_restriction_locations
                )

        # Add custom error responses
        # When API Gateway is configured, skip error responses entirely — the SPA
        # router CloudFront Function handles client-side routing, and API responses
        # must pass through untouched (no 403→200 conversion).
        if props.custom_error_responses:
            distribution_kwargs["error_responses"] = props.custom_error_responses
        elif not props.api_gateway_endpoint:
            # Only add SPA error handling when there's no API Gateway.
            # With API Gateway, the CloudFront Function handles SPA routing instead.
            distribution_kwargs["error_responses"] = [
                cloudfront.ErrorResponse(
                    http_status=403,
                    response_http_status=200,
                    response_page_path="/index.html",
                    ttl=Duration.minutes(0),
                ),
                cloudfront.ErrorResponse(
                    http_status=404,
                    response_http_status=200,
                    response_page_path="/index.html",
                    ttl=Duration.minutes(0),
                ),
            ]

        # Add additional behaviors (including API Gateway if configured)
        if additional_behaviors:
            distribution_kwargs["additional_behaviors"] = additional_behaviors

        # Add custom domain configuration
        if props.custom_domain_name:
            distribution_kwargs["domain_names"] = [props.custom_domain_name]
            if props.certificate:
                distribution_kwargs["certificate"] = props.certificate

        # Create the distribution
        self._distribution = cloudfront.Distribution(
            self,
            "Distribution",
            **distribution_kwargs,
        )

        # Create Route 53 alias record if hosted zone is provided
        self._route53_record = None
        if props.custom_domain_name and props.hosted_zone:
            self._route53_record = route53.ARecord(
                self,
                "AliasRecord",
                zone=props.hosted_zone,
                record_name=props.custom_domain_name,
                target=route53.RecordTarget.from_alias(
                    targets.CloudFrontTarget(self._distribution)
                ),
            )

        # Store custom domain for URL property
        self._custom_domain_name = props.custom_domain_name

    def _create_api_gateway_behavior(
        self, props: CloudFrontDistributionProps
    ) -> cloudfront.BehaviorOptions | None:
        """Create API Gateway behavior for routing API requests.


        Args:
            props: CloudFront distribution properties

        Returns:
            BehaviorOptions for API Gateway routing, or None if not configured
        """
        if not props.api_gateway_endpoint:
            return None

        # Parse API Gateway endpoint to extract domain
        # Format: https://{api-id}.execute-api.{region}.amazonaws.com/v1
        # Note: The endpoint may be a CloudFormation token (SSM parameter reference)
        # so we need to handle both literal strings and tokens
        from aws_cdk import Fn, Token

        # Check if this is a CloudFormation token (SSM parameter reference)
        if Token.is_unresolved(props.api_gateway_endpoint):
            # Use CloudFormation intrinsic functions to parse the URL at deploy time
            # Split by "/" to get domain: ["https:", "", "domain", "v1"]
            url_parts = Fn.split("/", props.api_gateway_endpoint)
            # Domain is at index 2 (after "https:" and "")
            api_domain = Fn.select(2, url_parts)
        else:
            # Literal string - parse normally
            parsed = urlparse(props.api_gateway_endpoint)
            api_domain = parsed.netloc

        # Don't set origin_path - the API Gateway stage is "v1"
        # CloudFront's /v1/* behavior matches and forwards the full path including /v1
        # API Gateway receives the request at /v1/me/account (stage + resource path)
        # Setting origin_path would cause doubling: /v1 + /v1/me/account = /v1/v1/me/account
        origin_path = ""

        # Build custom headers for origin
        custom_headers: dict[str, str] = {}

        # Add X-Origin-Verify header if secret is provided
        # CloudFront resolves Secrets Manager values at request time
        if props.x_origin_verify_secret:
            # Use dynamic reference to resolve secret at request time
            # Format: {{resolve:secretsmanager:secret-id:SecretString:json-key}}
            secret_value = f"{{{{resolve:secretsmanager:{props.x_origin_verify_secret.secret_arn}:SecretString:headerValue}}}}"
            custom_headers["X-Origin-Verify"] = secret_value

        # Create API Gateway HTTP origin
        api_origin = origins.HttpOrigin(
            api_domain,
            origin_path=origin_path,
            protocol_policy=cloudfront.OriginProtocolPolicy.HTTPS_ONLY,
            custom_headers=custom_headers if custom_headers else None,
            connection_attempts=3,
            connection_timeout=Duration.seconds(10),
            read_timeout=Duration.seconds(30),
        )

        # Create API cache policy (no caching)
        # When caching is disabled (TTL=0), we use minimal cache policy settings
        api_cache_policy = cloudfront.CachePolicy(
            self,
            "ApiCachePolicy",
            cache_policy_name=f"{Stack.of(self).stack_name}-api-no-cache",
            comment="No caching for API requests",
            default_ttl=Duration.seconds(0),
            min_ttl=Duration.seconds(0),
            max_ttl=Duration.seconds(0),
            cookie_behavior=cloudfront.CacheCookieBehavior.none(),
            header_behavior=cloudfront.CacheHeaderBehavior.none(),
            query_string_behavior=cloudfront.CacheQueryStringBehavior.none(),
        )

        # Use managed origin request policy for API Gateway
        # AllViewerExceptHostHeader forwards all headers, cookies, and query strings
        # except the Host header (which API Gateway needs to be the origin domain)
        # Policy ID: b689b0a8-53d0-40ab-baf2-68738e2966ac
        api_origin_request_policy = cloudfront.OriginRequestPolicy.from_origin_request_policy_id(
            self,
            "ApiOriginRequestPolicy",
            "b689b0a8-53d0-40ab-baf2-68738e2966ac",  # AllViewerExceptHostHeader
        )

        # Create API behavior
        return cloudfront.BehaviorOptions(
            origin=api_origin,
            viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
            allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
            cached_methods=cloudfront.CachedMethods.CACHE_GET_HEAD_OPTIONS,
            cache_policy=api_cache_policy,
            origin_request_policy=api_origin_request_policy,
            compress=False,  # Don't compress API responses at CloudFront level
        )

    def _create_security_headers_policy(self) -> cloudfront.ResponseHeadersPolicy:
        """Create a response headers policy with security best practices.

        Note: 'unsafe-inline' for styles is required for many CSS-in-JS solutions.
        Consider using nonces or hashes in a future iteration for stricter CSP.
        'unsafe-eval' has been removed - if needed, use a separate policy.
        """
        return cloudfront.ResponseHeadersPolicy(
            self,
            "SecurityHeadersPolicy",
            security_headers_behavior=cloudfront.ResponseSecurityHeadersBehavior(
                content_security_policy=cloudfront.ResponseHeadersContentSecurityPolicy(
                    content_security_policy=(
                        "default-src 'self'; "
                        # blob: is REQUIRED by the Omakase player's audio
                        # peak-processor AudioWorklet (waveform visualization
                        # + VU meters): the library inlines the worklet module
                        # and loads it via URL.createObjectURL(Blob).
                        # AudioWorklet module loads are governed by worker-src
                        # (falling back to script-src in older engines), so
                        # blob: rides on both directives.
                        "script-src 'self' blob:; "
                        "worker-src 'self' blob:; "
                        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                        "img-src 'self' data: https: blob:; "
                        "font-src 'self' data: https://fonts.gstatic.com; "
                        # data: is REQUIRED by the Omakase player's audio
                        # bootstrap — it primes its Web Audio output pipeline
                        # by loading a bundled silent WAV data-URI. Without it
                        # the audio subsystem never initializes and every
                        # volume/mute control throws "Audio not set up".
                        "media-src 'self' data: https: blob:; "
                        # blob: is REQUIRED by the live-source player's scrub
                        # track: it shifts the hour's filmstrip VTT into player
                        # time and hands Omakase a URL.createObjectURL(Blob),
                        # which Omakase reads with fetch(), a connect-src load.
                        # A blob: URL is minted by this page, so it reaches no
                        # new origin.
                        "connect-src 'self' blob: https://*.amazonaws.com https://*.amazoncognito.com "
                        "https://api.iconify.design https://api.simplesvg.com https://api.unisvg.com wss://*.amazonaws.com; "
                        "frame-ancestors 'none'; "
                        "base-uri 'self'; "
                        "form-action 'self'; "
                        "object-src 'none'; "
                        "upgrade-insecure-requests"
                    ),
                    override=True,
                ),
                strict_transport_security=cloudfront.ResponseHeadersStrictTransportSecurity(
                    access_control_max_age=Duration.seconds(31536000),
                    include_subdomains=True,
                    preload=True,
                    override=True,
                ),
                content_type_options=cloudfront.ResponseHeadersContentTypeOptions(
                    override=True,
                ),
                frame_options=cloudfront.ResponseHeadersFrameOptions(
                    frame_option=cloudfront.HeadersFrameOption.DENY,
                    override=True,
                ),
                xss_protection=cloudfront.ResponseHeadersXSSProtection(
                    protection=True,
                    mode_block=True,
                    override=True,
                ),
                referrer_policy=cloudfront.ResponseHeadersReferrerPolicy(
                    referrer_policy=cloudfront.HeadersReferrerPolicy.STRICT_ORIGIN_WHEN_CROSS_ORIGIN,
                    override=True,
                ),
            ),
            custom_headers_behavior=cloudfront.ResponseCustomHeadersBehavior(
                custom_headers=[
                    cloudfront.ResponseCustomHeader(
                        header="Permissions-Policy",
                        value="camera=(), microphone=(), geolocation=()",
                        override=True,
                    ),
                ]
            ),
        )

    def _create_static_assets_cache_policy(
        self, props: CloudFrontDistributionProps
    ) -> cloudfront.CachePolicy:
        """Create a cache policy optimized for static assets."""
        return cloudfront.CachePolicy(
            self,
            "StaticAssetsCachePolicy",
            comment="Cache policy for static assets with Brotli/Gzip compression",
            default_ttl=Duration.seconds(props.static_default_ttl_seconds),
            min_ttl=Duration.seconds(props.static_min_ttl_seconds),
            max_ttl=Duration.seconds(props.static_max_ttl_seconds),
            cookie_behavior=cloudfront.CacheCookieBehavior.none(),
            header_behavior=cloudfront.CacheHeaderBehavior.none(),
            query_string_behavior=cloudfront.CacheQueryStringBehavior.none(),
            enable_accept_encoding_gzip=True,
            enable_accept_encoding_brotli=True,
        )

    @property
    def distribution(self) -> cloudfront.Distribution:
        """Returns the CloudFront distribution."""
        return self._distribution

    @property
    def distribution_id(self) -> str:
        """Returns the distribution ID."""
        return self._distribution.distribution_id

    @property
    def distribution_domain_name(self) -> str:
        """Returns the distribution domain name."""
        return self._distribution.distribution_domain_name

    @property
    def distribution_arn(self) -> str:
        """Returns the distribution ARN."""
        return self._distribution.distribution_arn

    @property
    def url(self) -> str:
        """Returns the HTTPS URL of the distribution (custom domain if configured)."""
        domain = self._custom_domain_name or self._distribution.distribution_domain_name
        return f"https://{domain}"

    @property
    def domain_name(self) -> str:
        """Returns the domain name (custom domain if configured, otherwise CloudFront domain)."""
        return self._custom_domain_name or self._distribution.distribution_domain_name

    @property
    def route53_record(self) -> route53.ARecord | None:
        """Returns the Route 53 alias record if created."""
        return self._route53_record

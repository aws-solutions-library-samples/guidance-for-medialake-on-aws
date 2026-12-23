"""Shared AWS infrastructure constants (compute, storage, networking, observability).

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aws_cdk import aws_logs as logs

# =============================================================================
# Asset Staging Constants
# =============================================================================


class AssetStaging:
    """Excludes for CDK ``s3_assets.Asset`` staging of repo source bundles.

    Every construct that stages the repository root (or a broad subtree) as a
    CodeBuild source asset MUST use :data:`REPO_EXCLUDES`. The list serves two
    purposes:

    1. **Correctness** — synth-output directories inside the repo must never be
       re-staged. ``medialake-deploy-mcp/cdkout/`` holds staged snapshots of
       this very repository; including it makes every synth copy the previous
       snapshot one level deeper (snapshot-of-snapshot-of-…) until paths exceed
       the OS limit and synth dies with ``ENAMETOOLONG`` (or appears to hang
       while copying millions of files).
    2. **Speed + hash stability** — virtualenvs, agent-skill trees, QA outputs
       and editor state add hundreds of MB and churn the asset hash, forcing
       spurious CodeBuild re-runs on every deploy.

    Build inputs (``backend/``, ``layers/``, ``extensions/``, ``scripts/``,
    buildspecs) are intentionally NOT excluded.
    """

    REPO_EXCLUDES: tuple[str, ...] = (
        # -- VCS / caches ------------------------------------------------------
        ".git",
        ".git/**",
        "__pycache__",
        "**/__pycache__",
        "*.pyc",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".hypothesis",
        "**/.hypothesis",
        ".DS_Store",
        "**/.DS_Store",
        ".python-version",
        # -- virtualenvs (infra/.venv alone is ~600 MB) ------------------------
        ".venv",
        ".venv/**",
        "**/.venv",
        "**/.venv/**",
        # -- node_modules (top-level; frontend fully excluded below) -----------
        "node_modules",
        "node_modules/**",
        # -- synth / deploy outputs (NEVER re-stage these — see class docstring)
        "cdk.out",
        "cdk.out/**",
        "cdk.out.*",
        "cdk-*.out",
        "cdk.context.json",
        "cdkout",
        "cdkout/**",
        "**/cdkout",
        "**/cdkout/**",
        "medialake-deploy-mcp",
        "medialake-deploy-mcp/**",
        # -- frontend (built + deployed separately) ----------------------------
        "frontend/dist",
        "frontend/node_modules",
        # -- agent/editor/QA state (never build inputs) -------------------------
        ".agents",
        ".agents/**",
        ".kiro",
        ".kiro/**",
        ".claude",
        ".claude/**",
        "_bmad",
        "_bmad/**",
        "_bmad-output",
        "_bmad-output/**",
        # The maintainers' workspace record directory. No build reads it, so a
        # record-only commit must not change an asset hash and rerun its builds.
        "aidlc",
        "aidlc/**",
        ".playwright-cli",
        ".playwright-cli/**",
        ".playwright-mcp",
        ".playwright-mcp/**",
        "qa/results",
        "qa/results/**",
        # Validation evidence (screenshots, logs, media fixtures) written by deploy
        # runs. Never a build input — and files being written here WHILE an asset
        # is staged produced a partial source zip (no layers/) that failed every
        # CodeBuild layer build at DOWNLOAD_SOURCE.
        "results",
        "results/**",
        "progress",
        "progress/**",
        # Knowledge-graph output from the `graphify` tool: agent state, never a
        # build input, and large enough to matter — a 237 MB tree was being zipped
        # into every repo-root source asset and shipped to CodeBuild, which is both
        # slow and a plausible cause of source download/extract failures.
        "graphify-out",
        "graphify-out/**",
        "*.egg-info",
        # -- Rust build outputs (multi-language nodes) -------------------------
        # `cargo build` produces a `target/` tree that can reach hundreds of MB;
        # it is a build OUTPUT, never a build input, and the pipeline-node Rust
        # build compiles from source in CodeBuild. Excluded like node_modules so
        # a locally-built node crate never bloats the repo source asset.
        "target",
        "target/**",
        "**/target",
        "**/target/**",
        # -- synth-time atomic-write scratch -----------------------------------
        # `PlatformTemplateSeeder` stages its bundle writes in a SIBLING of the
        # handler asset (`infra/custom_resources/.seed_platform_templates.staging/`)
        # so the handler's own asset never sees a temp name. A repo-root asset is
        # the parent of that sibling, though, so its walk could still list a
        # `*.tmp` a concurrent synth renamed away an instant later — observed in CI
        # as `ENOENT ... .seed_platform_templates.staging/manifest.json.<pid>.tmp`
        # failing a PipelineNodeBuildStack synth. Scratch is never a build input.
        "**/.*.staging",
        "**/.*.staging/**",
    )


# =============================================================================
# CodeBuild Constants
# =============================================================================


class CodeBuild:
    """CodeBuild build-environment constants shared by all build projects."""

    # AWS CLI / SDK retry configuration for CodeBuild environments.
    #
    # Deploys fan out to ~30 parallel CodeBuild builds (shared layers, ~20
    # domain layers, node middleware, connectors, pipeline nodes). Each build
    # finishes with several `aws ssm put-parameter` calls, and the builds all
    # land within the same few seconds — a burst that exceeds SSM Parameter
    # Store's PutParameter rate limit. The CLI default gives up after 2
    # retries, failing the build (and rolling back the whole stack) AFTER the
    # layer was already published.
    #
    # `adaptive` retry mode adds client-side rate limiting on top of
    # exponential backoff, so concurrent builds self-throttle instead of
    # failing. Both env vars are honored by AWS CLI v2 and all AWS SDKs.
    AWS_CLI_RETRY_ENV: dict[str, str] = {
        "AWS_RETRY_MODE": "adaptive",
        "AWS_MAX_ATTEMPTS": "10",
    }

    @staticmethod
    def aws_cli_retry_env_vars() -> dict:
        """AWS CLI retry config as CodeBuild environment variables.

        Merge into every CodeBuild project's ``environment_variables`` whose
        buildspec calls the AWS CLI (see :data:`AWS_CLI_RETRY_ENV`):

            environment_variables={
                ...,
                **CodeBuild.aws_cli_retry_env_vars(),
            }

        Returns:
            Mapping of env var name to ``codebuild.BuildEnvironmentVariable``.
        """
        from aws_cdk import aws_codebuild as codebuild

        return {
            name: codebuild.BuildEnvironmentVariable(value=value)
            for name, value in CodeBuild.AWS_CLI_RETRY_ENV.items()
        }


# =============================================================================
# Lambda Configuration Constants
# =============================================================================


class Lambda:
    """Lambda-related constants.

    Runtime and configuration defaults for Lambda functions.
    """

    # Python runtime - update this when upgrading Python version
    PYTHON_RUNTIME = "python3.13"
    PYTHON_VERSION = "3.13"
    NODE_RUNTIME = "nodejs24.x"
    NODE_RUNTIME_FALLBACK = "nodejs24.x"

    # Default architecture - ARM64 (Graviton) is cost-optimized
    DEFAULT_ARCHITECTURE = "arm64"

    # AWS SDK retry settings for every Lambda function, applied by the
    # ``SdkRetryDefaults`` aspect (constructs/compute/sdk_retry.py). They are the
    # SDKs' own environment settings, honoured by boto3/botocore, the JS SDK v3,
    # the Java SDK v2 and the Rust SDK alike, so one place sets retry behaviour for
    # every client a function creates. A ``botocore.config.Config(retries=...)``
    # passed to a client still wins over them, which is how the latency-bound
    # callers (authorizer, gateway interceptor) keep their tighter budgets.
    #
    # ``standard`` mode: exponential backoff with full jitter, throttling and
    # transient errors retried, base 1 s for throttles, each delay capped at 20 s.
    # The SDK default is 3 attempts, which is what failed bulk pipeline deploys
    # with IAM ``Throttling: Rate exceeded (reached max retries: 2)``.
    SDK_RETRY_MODE = "standard"
    #: Functions that run inside a request (API Gateway's 29 s limit, our 35 s API
    #: profile): 4 attempts, at most 1 + 2 + 4 = 7 s of throttle backoff.
    SDK_MAX_ATTEMPTS_IN_REQUEST = 4
    #: Everything with more time (workers, provisioners, custom resources): 8
    #: attempts, at most 1 + 2 + 4 + 8 + 16 + 20 + 20 = 71 s of throttle backoff.
    SDK_MAX_ATTEMPTS_BACKGROUND = 8
    #: A function whose timeout is at most this many seconds is treated as in-request.
    SDK_IN_REQUEST_TIMEOUT_SECONDS = 60

    @staticmethod
    def sdk_retry_env(timeout_seconds: int | None) -> dict[str, str]:
        """``AWS_RETRY_MODE`` / ``AWS_MAX_ATTEMPTS`` for a function with this timeout.

        ``None`` is Lambda's default timeout (3 s), so it is in-request.
        """
        in_request = (timeout_seconds or 3) <= Lambda.SDK_IN_REQUEST_TIMEOUT_SECONDS
        attempts = (
            Lambda.SDK_MAX_ATTEMPTS_IN_REQUEST if in_request else Lambda.SDK_MAX_ATTEMPTS_BACKGROUND
        )
        return {"AWS_RETRY_MODE": Lambda.SDK_RETRY_MODE, "AWS_MAX_ATTEMPTS": str(attempts)}

    # AWS Powertools managed layer version (Python)
    # Layer ARN: arn:aws:lambda:{region}:017000801446:layer:AWSLambdaPowertoolsPythonV3-python313-{arch}:{version}
    # arm64: version 44, x86_64: version 44 (Powertools 3.41.0).
    # This layer is AWS-owned and is where `cryptography`, `python-dotenv` and
    # `aws-encryption-sdk` come from for every Python function that attaches it, so
    # the version here decides what Inspector reports. Versions 23 (arm64) and 15
    # (x86_64) carried cryptography 45.0.x with Critical/High advisories (fixed in
    # 46.0.7 to 50.0.0), python-dotenv 1.1.x (fixed in 1.2.2) and aws-encryption-sdk
    # 4.0.x (fixed in 4.0.5). Version 44 ships cryptography 50.0.2, python-dotenv
    # 1.2.4 and aws-encryption-sdk 4.0.7. Check the SSM parameter
    # /aws/service/powertools/python/<arch>/python3.13/latest before bumping again.
    POWERTOOLS_LAYER_VERSION_ARM64 = 44
    POWERTOOLS_LAYER_VERSION_X86_64 = 44
    # AWS Powertools public managed layer account (shared by Python and TypeScript)
    POWERTOOLS_LAYER_ACCOUNT = "017000801446"

    # AWS Powertools TypeScript managed layer version
    # Layer ARN: arn:aws:lambda:{region}:094274105915:layer:AWSLambdaPowertoolsTypeScriptV2:{version}
    # arm64: version 52, x86_64: version 52 (Powertools 2.37.0; one build serves both).
    # Version 51 bundled fast-uri 3.1.8, with four advisories fixed in 3.1.9; version 52
    # ships fast-uri 3.1.9 (checked by downloading and scanning the layer).
    # Version 7 (Powertools 2.2.0) bundled fast-xml-parser 4.2.5, uuid 9.0.1 and
    # @smithy/config-resolver 3.0.2, which carry Critical/High advisories; later versions
    # ship none of the three. Check the SSM parameter
    # /aws/service/powertools/typescript/generic/all/latest before bumping again.
    POWERTOOLS_TS_LAYER_ACCOUNT = "094274105915"
    POWERTOOLS_TS_LAYER_VERSION_ARM64 = 52
    POWERTOOLS_TS_LAYER_VERSION_X86_64 = 52

    # Handler conventions
    DEFAULT_HANDLER = "handler.handler"
    NODE_HANDLER = "index.handler"

    # Layer names
    COMMON_LAYER_NAME = "media-lake-common-layer"
    AUTH_LAYER_NAME = "media-lake-auth-layer"

    # Warmer interval (minutes)
    WARMER_INTERVAL_MINUTES = 5

    # Cold start optimization
    class ColdStart:
        """Cold start optimization constants."""

        # SnapStart reduces cold starts by restoring from a pre-initialized snapshot.
        # Supported on Python 3.12+ and Java 11+ runtimes.
        SNAP_START_APPLY_ON = "PublishedVersions"

        # Default provisioned concurrency for API Lambdas (0 = disabled).
        # Set via config: infrastructure.lambda.provisioned_concurrency.categories.api
        DEFAULT_PROVISIONED_CONCURRENCY = 0

        # Alias name used for provisioned concurrency routing
        LIVE_ALIAS_NAME = "live"

    # Memory sizes (MB) - affects CPU allocation
    # 1,769 MB = 1 vCPU, 3,538 MB = 2 vCPUs
    class Memory:
        """Lambda memory size constants."""

        MINIMUM = 128
        API_LIGHT = 256
        API_STANDARD = 512
        ONE_VCPU = 1769  # 1 full vCPU
        BACKGROUND = 1024
        TWO_VCPUS = 3538  # 2 vCPUs for parallel processing
        HEAVY = 4096
        MAXIMUM = 10240

    # Timeout defaults (seconds)
    class Timeout:
        """Lambda timeout constants."""

        API = 35  # API Gateway timeout is 29s, allow buffer
        BACKGROUND = 300  # 5 minutes
        HEAVY = 900  # 15 minutes (maximum)

    # Log levels
    class LogLevel:
        """Lambda log level constants."""

        DEBUG = "DEBUG"
        INFO = "INFO"
        WARNING = "WARNING"
        ERROR = "ERROR"

    @staticmethod
    def powertools_layer_arn(region: str, architecture: str = "arm64") -> str:
        """Get the Powertools Python layer ARN for a region and architecture.

        Args:
            region: AWS region
            architecture: CPU architecture (arm64 or x86_64)

        Returns:
            Full layer ARN
        """
        if architecture == "arm64":
            arch_suffix = "arm64"
            version = Lambda.POWERTOOLS_LAYER_VERSION_ARM64
        else:
            arch_suffix = "x86_64"
            version = Lambda.POWERTOOLS_LAYER_VERSION_X86_64
        return (
            f"arn:aws:lambda:{region}:{Lambda.POWERTOOLS_LAYER_ACCOUNT}:"
            f"layer:AWSLambdaPowertoolsPythonV3-python313-{arch_suffix}:{version}"
        )

    @staticmethod
    def powertools_ts_layer_arn(region: str, architecture: str = "arm64") -> str:
        """Get the Powertools TypeScript layer ARN for a region and architecture.

        Args:
            region: AWS region
            architecture: CPU architecture (arm64 or x86_64)

        Returns:
            Full layer ARN
        """
        if architecture == "arm64":
            version = Lambda.POWERTOOLS_TS_LAYER_VERSION_ARM64
        else:
            version = Lambda.POWERTOOLS_TS_LAYER_VERSION_X86_64
        return (
            f"arn:aws:lambda:{region}:{Lambda.POWERTOOLS_TS_LAYER_ACCOUNT}:"
            f"layer:AWSLambdaPowertoolsTypeScriptV2:{version}"
        )


# =============================================================================
# S3 Constants
# =============================================================================


class S3:
    """S3 related constants."""

    class LogPrefixes:
        """Standard prefixes for different log types in the centralized logs bucket."""

        CLOUDFRONT = "cloudfront/"
        S3_ACCESS = "s3-access/"
        BEDROCK = "bedrock/"
        API_GATEWAY = "api-gateway/"
        LAMBDA = "lambda/"
        WAF = "waf/"
        ALB = "alb/"
        VPC_FLOW = "vpc-flow/"

    # Lifecycle rules
    DEFAULT_EXPIRATION_DAYS = 90
    LOGS_EXPIRATION_DAYS = 365

    # CORS configuration
    DEFAULT_CORS_ALLOWED_ORIGINS = ["*"]
    DEFAULT_CORS_ALLOWED_METHODS = ["GET", "HEAD", "PUT", "POST"]
    DEFAULT_CORS_ALLOWED_HEADERS = ["*"]
    DEFAULT_CORS_MAX_AGE = 3600

    class DisplayArt:
        """Contract for curated presentation art in the Display bucket.

        Presentation art (entity key art, collection cover art) is **not** a
        catalog asset: it is never registered as an Asset/Representation/Location,
        so the asset indexer never sees it and it can never appear in asset
        search. That exclusion is structural, not a filter.

        Because Display keys are content-addressed, replacing a piece of art
        writes a NEW key and leaves the old object behind. Rather than delete it
        immediately (which forecloses undo and makes a bad entity merge
        unrecoverable), the owning service **tags** the superseded object and a
        tag-filtered lifecycle rule expires it after
        ``SUPERSEDED_EXPIRATION_DAYS``. The retention window IS the cleanup
        mechanism — there is no separate sweeper.

        .. warning::
           ``SUPERSEDED_TAG_KEY`` / ``SUPERSEDED_TAG_VALUE`` are duplicated in
           ``shared_utilities.display_art`` because a Lambda layer cannot import
           this synth-time package. A mismatch would be SILENT: writers would tag
           objects the lifecycle rule does not match, and superseded art would
           accumulate forever. The guardrail
           ``backend/tests/guardrails/test_display_art_tag_contract.py`` fails the
           build if the two copies drift.
        """

        #: Object tag marking art that has been replaced and may be reclaimed.
        SUPERSEDED_TAG_KEY = "medialake-superseded"
        SUPERSEDED_TAG_VALUE = "true"

        #: Days a superseded object is retained before the lifecycle rule expires
        #: it. Also the window in which a replaced or merged-away piece of art can
        #: still be recovered.
        SUPERSEDED_EXPIRATION_DAYS = 30

        #: Slots an owner may hold art in, one object per (owner, slot).
        #: ``poster`` is the only slot v1 writes; the others exist so a second
        #: shape can be added without re-keying what is already stored.
        SLOT_POSTER = "poster"
        SLOT_BANNER = "banner"
        SLOT_SQUARE = "square"
        SLOTS = (SLOT_POSTER, SLOT_BANNER, SLOT_SQUARE)

        #: Aspect ratio each slot is cropped to, as ``(width, height)``.
        SLOT_ASPECTS = {
            SLOT_POSTER: (2, 3),
            SLOT_BANNER: (16, 9),
            SLOT_SQUARE: (1, 1),
        }

    class KeyLayouts:
        """Canonical S3 key layouts for the managed media buckets.

        Single source of truth shared by producers (pipeline nodes, UI/entity
        services) and the asset resolver, so keys and the CloudFront ``/media``
        path are derived the same way everywhere.

        All layouts are **tenant-first** (isolation, cost attribution, lifecycle).
        Derived keys are **identity-addressed** (version in the path → instant
        cache miss on a new version). Display keys are **content-addressed**
        (content hash in the name → instant cache miss on a new image).

        The CloudFront URL for an object is ``{media_prefix}/{kind}/{key}`` where
        ``kind`` ∈ {proxy, thumb, display}; the tenant-scoped signed-cookie policy
        matches ``{media_prefix}/*/tenant/{tenantId}/*``.
        """

        MEDIA_PATH_PREFIX = "media"
        KIND_PROXY = "proxy"
        KIND_THUMB = "thumb"
        KIND_TILES = "tiles"
        KIND_DISPLAY = "display"

        @staticmethod
        def derived_representation_prefix(
            tenant_id: str, asset_id: str, representation_id: str, version: int
        ) -> str:
            """Identity-addressed prefix for a derived representation's bytes."""
            return (
                f"tenant/{tenant_id}/assets/{asset_id}"
                f"/representations/{representation_id}/v{version}/"
            )

        @staticmethod
        def derived_proxy_key(
            tenant_id: str,
            asset_id: str,
            representation_id: str,
            version: int,
            filename: str = "proxy.mp4",
        ) -> str:
            """Key for a viewing-proxy object (default: a single faststart MP4)."""
            return (
                S3.KeyLayouts.derived_representation_prefix(
                    tenant_id, asset_id, representation_id, version
                )
                + filename
            )

        @staticmethod
        def derived_thumbnail_key(
            tenant_id: str,
            asset_id: str,
            representation_id: str,
            version: int,
            filename: str = "thumbnail.jpg",
        ) -> str:
            """Key for a thumbnail/poster object."""
            return (
                S3.KeyLayouts.derived_representation_prefix(
                    tenant_id, asset_id, representation_id, version
                )
                + filename
            )

        @staticmethod
        def derived_frames_prefix(
            tenant_id: str, asset_id: str, representation_id: str, version: int
        ) -> str:
            """Prefix for a frame-sequence / sprite component's frames."""
            return (
                S3.KeyLayouts.derived_representation_prefix(
                    tenant_id, asset_id, representation_id, version
                )
                + "frames/"
            )

        @staticmethod
        def display_key(
            tenant_id: str,
            owner_type: str,
            owner_id: str,
            slot: str,
            content_hash: str,
            ext: str,
        ) -> str:
            """Content-addressed key for a piece of curated presentation art.

            ``slot`` names the SHAPE the art was cropped to (see
            ``S3.DisplayArt.SLOTS``) and is a key segment rather than part of the
            filename so one owner can hold a poster and a banner side by side
            without either being able to overwrite the other.

            The content hash as the filename is what makes replacement safe: new
            art is a new key, so CloudFront serves it immediately with no
            invalidation, and the previous object stays addressable for the
            supersede retention window.
            """
            ext = ext.lstrip(".")
            return f"tenant/{tenant_id}/{owner_type}/{owner_id}/{slot}/{content_hash}.{ext}"

        @staticmethod
        def media_url_path(kind: str, key: str) -> str:
            """The CloudFront path for a managed object: ``/media/{kind}/{key}``."""
            return f"/{S3.KeyLayouts.MEDIA_PATH_PREFIX}/{kind}/{key.lstrip('/')}"

        @staticmethod
        def tenant_cookie_resource(domain: str, tenant_id: str) -> str:
            """The signed-cookie custom-policy Resource that scopes a session to one tenant."""
            return f"https://{domain}/{S3.KeyLayouts.MEDIA_PATH_PREFIX}/*/tenant/{tenant_id}/*"


# =============================================================================
# CloudFront Constants
# =============================================================================


class CloudFront:
    """CloudFront related constants."""

    DEFAULT_PRICE_CLASS = "PriceClass_100"  # US, Canada, Europe
    GLOBAL_PRICE_CLASS = "PriceClass_All"  # All regions
    PRICE_CLASS_PATTERN = r"^PriceClass_(100|200|All)$"

    @staticmethod
    def price_class_member(name: str) -> str:
        """CloudFormation price class name -> ``aws_cloudfront.PriceClass`` member name.

        ``PriceClass_100`` -> ``PRICE_CLASS_100``; ``PriceClass_All`` -> ``PRICE_CLASS_ALL``.
        """
        return "PRICE_CLASS_" + name.split("_", 1)[1].upper()

    # Cache behaviors
    DEFAULT_TTL = 86400  # 1 day in seconds
    MIN_TTL = 0
    MAX_TTL = 31536000  # 1 year in seconds

    # How long an OVERWRITTEN (noncurrent) UI asset version is retained.
    #
    # The UI deploy sync deliberately omits ``--delete`` so a session still
    # running the PREVIOUS build can keep lazy-loading its content-hashed chunks
    # instead of failing with "Failed to fetch dynamically imported module".
    # This window bounds the storage cost of versioning; it must comfortably
    # exceed a long-lived browser session.
    UI_ASSET_RETENTION_DAYS = 30

    @staticmethod
    def media_signing_private_key_secret_name(resource_prefix: str, environment: str) -> str:
        """Secrets Manager NAME of the media-delivery signing private key (PEM).

        One definition for the three places that need it: MediaDelivery creates the
        secret under it, the media signer's IAM grant is scoped to it (``<name>-*``, the
        ARN suffix being unknown until creation), and the signer reads the key by it in
        parallel with the parameter lookup that publishes the ARN.
        """
        return f"{resource_prefix}/{environment}/media/signing-private-key"


# =============================================================================
# IAM Constants
# =============================================================================


class IAM:
    """IAM related constants."""

    # Role prefixes
    LAMBDA_ROLE_PREFIX = "LambdaExecutionRole"
    API_ROLE_PREFIX = "ApiGatewayRole"

    # Managed policies
    LAMBDA_BASIC_EXECUTION_POLICY = "service-role/AWSLambdaBasicExecutionRole"
    #: Full ARN, for ``iam:PolicyARN`` conditions on runtime-role creators (the one
    #: managed policy they may attach).
    LAMBDA_BASIC_EXECUTION_POLICY_ARN = f"arn:aws:iam::aws:policy/{LAMBDA_BASIC_EXECUTION_POLICY}"
    LAMBDA_VPC_EXECUTION_POLICY = "service-role/AWSLambdaVPCAccessExecutionRole"

    #: IAM's limit on a managed policy document, in characters with whitespace removed
    #: (IAM quotas). Exceeding it fails the deploy at CreatePolicy.
    MANAGED_POLICY_MAX_CHARS = 6144


# =============================================================================
# API Gateway Constants
# =============================================================================


class ApiGateway:
    """API Gateway related constants."""

    DEFAULT_STAGE_NAME = "v1"

    # Resource paths whose request and response BODIES must never reach API
    # Gateway's execution logs, because they carry credentials: POST /integrations
    # and /integrations/{id}/rotate take the secret itself, and /reveal returns it;
    # POST /me/account/change-password takes the user's current and new password.
    # Data trace (full request/response logging) stays ON for every other route —
    # a deliberate, scoped exception, not a platform-wide change. The execution log
    # group has no retention, so anything logged here would be kept forever.
    #
    # Both `/me` resources are listed: change-password lives under the proxy, and the
    # root `/me` (profile GET/PATCH) returns the user's email, tenant and security
    # facts. A method setting cannot target one route below a proxy resource, so
    # every `/me/*` route loses body tracing with it.
    #
    # ``/downloads`` and the single-asset download route return presigned S3 URLs in
    # the body; with data tracing on, every one would be written to CloudWatch where
    # anyone with log access could replay it until it expires.
    #
    # ``/media`` for the same reason: ``POST /media/access-session`` returns the
    # CloudFront signed cookies, and the native TAMS playback routes
    # (``/media/tams/...``) return segment lists whose ``get_urls`` are presigned
    # store URLs. Data trace cannot redact (the Lambda's own logs and X-Ray go
    # through ``shared_utilities.log_redaction``; this log does not), so it is off.
    NO_DATA_TRACE_RESOURCE_PATHS: tuple[str, ...] = (
        "/integrations",
        "/integrations/{proxy+}",
        "/me",
        "/me/{proxy+}",
        "/downloads",
        "/downloads/{proxy+}",
        "/media",
        "/media/{proxy+}",
    )
    # One method setting per (path, method): API Gateway accepts a `*` method only in
    # the stage-wide `*/*` key, and rejects `/integrations/*` with "not a valid method
    # path" (found on the first deploy). These are the methods those resources define;
    # OPTIONS is CORS preflight and carries no body.
    NO_DATA_TRACE_METHODS: tuple[str, ...] = ("DELETE", "GET", "PATCH", "POST", "PUT")
    # Retention of API-Gateway-Execution-Logs_{restApiId}/v1. Today the group never expires.
    EXECUTION_LOG_RETENTION_DAYS = 90

    # Explicit resources under /me that the Users Lambda serves
    # (UsersServiceStack.IDENTITY_ROUTES_ON_ME). A method setting applies to its own
    # resource only, so the /me/{proxy+} entry above does not cover them: without
    # these, the change-password body (both passwords) would be logged. Only the
    # methods that exist are listed.
    #
    # ``/assets/{proxy+}`` GET and POST: ``GET /assets/{id}``, ``POST
    # /assets/{id}/resolve`` and ``POST /assets/{id}/playback-link`` return signed
    # or presigned media URLs. The other methods return none, and the root
    # ``/assets`` (list, create) keeps its trace.
    #
    # ``/connectors/{proxy+}`` POST: ``POST /connectors/{id}/setup/secret`` answers a
    # NEW setup key in its response body, shown once to the person who asked (design
    # A.10). Data trace would write that key to the execution log group. A method
    # setting cannot target one route below a proxy, so every ``POST`` below
    # ``/connectors/`` loses body logging with it. The other methods return no key, and
    # the root ``/connectors`` (list, create) keeps its trace.
    NO_DATA_TRACE_ROUTE_METHODS: dict[str, tuple[str, ...]] = {
        "/me/account": ("GET",),
        "/me/account/change-password": ("POST",),
        "/me/tenants": ("GET",),
        "/me/active-tenant": ("GET", "PUT"),
        "/me/assistant-context": ("GET",),
        "/assets/{proxy+}": ("GET", "POST"),
        "/connectors/{proxy+}": ("POST",),
    }

    # Public password reset (no authorizer; backend/src/auth/password_reset). The
    # bodies carry an email, a reset code and a new password, so data trace is off,
    # and each route gets its own low stage throttle: account-wide caps that keep a
    # flood (from any number of IPs) from exhausting Cognito's email and
    # account-recovery quotas. The per-IP limit is on the CloudFront ACL
    # (Edge.PASSWORD_RESET_RATE_LIMIT_PER_5MIN).
    PASSWORD_RESET_RESOURCE: str = "password-reset"
    PASSWORD_RESET_ROUTE_THROTTLES: dict[str, tuple[int, int]] = {
        # resource path: (requests per second, burst)
        "/password-reset/request": (5, 10),
        "/password-reset/confirm": (10, 20),
    }

    # Endpoint types
    REGIONAL = "REGIONAL"
    EDGE = "EDGE"
    PRIVATE = "PRIVATE"

    # Authentication types
    COGNITO = "COGNITO_USER_POOLS"
    IAM = "AWS_IAM"
    NONE = "NONE"

    # Custom (REQUEST) authorizer result caching is deliberately disabled.
    #
    # Authentication includes controls that must run on EVERY request: API-key
    # source-IP allowlists, resource scopes, and revocation/rotation state. A
    # cached Allow bypasses all of them — an allowed IP can prime a policy later
    # reused from a disallowed IP, and a revoked key keeps working until the entry
    # expires. Where request metering is enabled (api.rate_limiting_enabled), a
    # cached Allow would also let an unbounded number of calls to one route reuse
    # a single counter increment. Keep this at zero; ApiStack rejects a non-zero
    # override so an environment cannot silently disable those controls.
    AUTHORIZER_RESULT_TTL_SECONDS = 0

    # The custom authorizer memoises each principal's metadata grants inside its
    # own container, keyed on (tenant, principal, teams, role), for this long. It
    # is a user ruling (Errata B, revised): at most 60 s, process memory only,
    # never an external cache. It is not the result cache above: IP allowlists,
    # API-key scopes and rate limiting still run on every request. The authorizer
    # clamps the value to 0-60; 0 turns the memo off.
    AUTHORIZER_GRANTS_MEMO_TTL_SECONDS = 60

    # Pre-warmed containers for the shared custom authorizer.
    #
    # The authorizer sits on the critical path of every request, and its cold start
    # was measured dominating them: on a Platform Observability load it accounted for
    # 3.14s of an 11.04s request (~1.0s container provisioning, ~1.51s init, ~0.47s
    # of authorization work).
    #
    # Five containers is a starting point between cost and burst coverage. The result
    # cache is keyed on method + path, so one page load fans out to ~15 concurrent
    # authorizer calls; five warm containers absorb the first five and the rest
    # cold-start in parallel. Measured history: at 1, one 46ms warm call alongside
    # repeated ``Init Duration: ~1.5s``; at 10, 3 of 15 still cold-started; 16 covered
    # the burst at roughly $43/month at the API profile's 256 MB. Tune it per
    # environment via ``infrastructure.lambda.provisioned_concurrency.categories.authorizer``
    # (or the ``AuthorizerProvisionedConcurrency`` stack parameter) from observed
    # cold starts.
    #
    # This is a latency floor, not a concurrency cap: demand above it spills to
    # on-demand. The authorizer reserves no concurrency by default.
    #
    # It is the default of its own category rather than part of ``api``: the point
    # is warmth for the one function every request needs, not for every API Lambda.
    # Gateway delegated calls reach the authorizer
    # too, one per tool call at up to 200 concurrent runs, so the width is 40
    # (the plan's figure), not 5.
    AUTHORIZER_PROVISIONED_CONCURRENCY = 40

    # Integration (response) timeout for REST API Lambda proxy integrations.
    # AWS allows 50 ms - 29 s for REST API integrations; 29 s is the hard
    # maximum WITHOUT a "Maximum integration timeout in milliseconds" Service
    # Quotas increase, so we pin to 29 s to stay deploy-safe on a default
    # account. API Lambdas run on LambdaProfiles.API (35 s), i.e. intentionally
    # a few seconds LONGER than this gateway timeout, so the function always
    # outlives the gateway: a slow request surfaces as a clean 504 at the edge
    # rather than a mid-flight Lambda kill. Keep any change to this value
    # strictly below the API Lambda profile timeout (LambdaProfiles.API).
    INTEGRATION_TIMEOUT_SECONDS = 29

    # Throttling defaults by environment
    THROTTLING_RATE_LIMIT_DEV = 1000
    THROTTLING_RATE_LIMIT_PROD = 5000
    THROTTLING_BURST_LIMIT_DEV = 2000
    THROTTLING_BURST_LIMIT_PROD = 10000

    # WAF configuration
    WAF_LOG_GROUP_PREFIX = "aws-waf-logs-"
    WAF_LOG_RETENTION_DAYS = 7

    # Access log configuration
    ACCESS_LOG_RETENTION_DAYS = 90

    @staticmethod
    def access_log_group_name(resource_prefix: str) -> str:
        """Return the access log group name using the config prefix.

        Args:
            resource_prefix: Resource prefix from config (e.g., "ml2")

        Returns:
            Log group name, e.g. "/aws/apigateway/ml2-access-logs"
        """
        return f"/aws/apigateway/{resource_prefix}-access-logs"

    # CORS configuration
    DEFAULT_CORS_MAX_AGE_SECONDS = 300
    CORS_ALLOWED_HEADERS = [
        "Content-Type",
        "Authorization",
        "X-Amz-Date",
        "X-Amz-Security-Token",
        "X-Origin-Verify",
        "X-Api-Key",
        # The caller's claim of the active Space; logged when well formed, never decided on.
        "X-Space-Id",
    ]


# =============================================================================
# DynamoDB Constants
# =============================================================================


class DynamoDB:
    """DynamoDB related constants."""

    DEFAULT_BILLING_MODE = "PAY_PER_REQUEST"
    PROVISIONED_BILLING_MODE = "PROVISIONED"

    # Table names
    SETTINGS_TABLE = "settings"
    CONFIG_TABLE = "config"
    ASSETS_TABLE = "assets"
    METADATA_TABLE = "metadata"
    USERS_TABLE = "users"
    TEAMS_TABLE = "teams"
    AGENTS_TABLE = "agents"
    TEMPLATES_TABLE = "templates"
    CONNECTOR_TABLE = "connectors"
    # Uploads service tables (Upload Service v2). Shared constants so the
    # uploads stack (owner) and the api stack (authorizer ALLOWLIST reads by
    # deterministic name) can never drift on the physical name.
    UPLOAD_SESSIONS_TABLE = "upload-sessions"
    UPLOAD_ALIASES_TABLE = "upload-aliases"
    ASSET_SYNC_JOB_TABLE = "asset-sync-job"
    ASSET_SYNC_CHUNK_TABLE = "asset-sync-chunk"
    ASSET_SYNC_ERROR_TABLE = "asset-sync-error"
    API_KEYS_TABLE = "api-keys"  # pragma: allowlist secret
    # Auth-owned projection of other domains' access facts: one version-stamped row per
    # access-controlled resource (PK=RESOURCE#{tenant}#{type}#{id}, SK=ROW). Written only
    # by the projection consumer; the authorizer and the WebSocket subscribe check read it.
    # No TTL: a purged resource keeps a tombstone row so a late, older event cannot bring
    # it back.
    AUTHZ_PROJECTION_TABLE = "authz-projection"
    # Every row of one tenant (hash ``tenant_id``, range ``PK``, keys only). Read only by the
    # Auth tenant-erasure worker. Must equal ``TENANT_INDEX`` in
    # ``backend/src/auth/workers/tenant_erasure/projection_erasure.py``.
    AUTHZ_PROJECTION_TENANT_INDEX = "TenantIndex"
    NOTIFICATIONS_TABLE = (
        "notifications"  # Single-table for notifications, connections, preferences
    )
    MODELS_CATALOG_TABLE = "models-catalog"
    MODELS_INVOCATIONS_TABLE = "models-invocations"
    PROMPTS_TABLE = "prompts"
    PROMPT_EXECUTIONS_TABLE = "prompt-executions"
    SCHEMA_TABLE = "schema"
    # Search-config projection table. Owned by the search
    # stack; one SEARCHCONFIG# projection row per tenant (searchable-field
    # allow-list, facet set + control kinds, sortable list). PK/SK only, no GSIs.
    SEARCH_CONFIG_TABLE = "search-config"
    # Materialized result-set cache. Its OWN table rather than a row family in
    # `search-config`, and the reason is structural: this table has a TTL attribute, and a
    # TTL on the table that also holds the profile read model means a bug that ever wrote
    # `expires_at` onto a SEARCHPROFILE# row would DELETE a tenant's search profile. A
    # separate table makes that unexpressible. The access patterns differ too — a handful of
    # profile rows against one high-churn cache row per distinct query.
    SEARCH_RESULT_SET_TABLE = "search-result-set"
    # Saved matches: the rule documents Collections registers with Search, and the source of
    # truth the percolator index is rebuilt from. Its own table because its stream drives
    # registration; the profile table has none and a stream there would fire on every profile
    # write.
    SEARCH_SAVED_MATCHES_TABLE = "search-saved-matches"
    # What each document last satisfied, so the match worker emits only changes. Its own table:
    # one row per document written (high churn, no stream) against the handful of rows per
    # saved match above, whose stream drives registration.
    SEARCH_SAVED_MATCH_STATE_TABLE = "search-saved-match-state"
    DASHBOARD_TABLE = "dashboard"

    # Central table for Single-Table Design
    CENTRAL_TABLE = "main"

    # Default capacity
    DEFAULT_READ_CAPACITY = 5
    DEFAULT_WRITE_CAPACITY = 5

    # Single-Table Design key conventions
    class Keys:
        """Standard key attribute names for Single-Table Design."""

        PK = "PK"  # Partition key
        SK = "SK"  # Sort key
        GSI1PK = "GSI1PK"
        GSI1SK = "GSI1SK"
        GSI2PK = "GSI2PK"
        GSI2SK = "GSI2SK"
        GSI3PK = "GSI3PK"
        GSI3SK = "GSI3SK"
        TYPE = "Type"  # Entity type attribute

    # Standard GSI names
    class GSINames:
        """Standard GSI names for Single-Table Design."""

        GSI1 = "GSI1"
        GSI2 = "GSI2"
        GSI3 = "GSI3"

    class SSMPaths:
        """SSM parameter paths for DynamoDB tables."""

        @staticmethod
        def table_name(resource_prefix: str, table_name: str, environment: str) -> str:
            """Get SSM path for table name."""
            return f"/{resource_prefix}/{environment}/dynamodb/{table_name}/table-name"

        @staticmethod
        def table_arn(resource_prefix: str, table_name: str, environment: str) -> str:
            """Get SSM path for table ARN."""
            return f"/{resource_prefix}/{environment}/dynamodb/{table_name}/table-arn"

        @staticmethod
        def gsi_names(resource_prefix: str, table_name: str, environment: str) -> str:
            """Get SSM path for GSI names list."""
            return f"/{resource_prefix}/{environment}/dynamodb/{table_name}/gsi-names"


# =============================================================================
# CloudWatch Constants
# =============================================================================


class CloudWatch:
    """CloudWatch related constants."""

    DEFAULT_RETENTION_DAYS = 30
    HIGH_RETENTION_DAYS = 90

    # Retention tiers — used as fallback defaults when config doesn't specify a value.
    # Application logs: Lambda handlers, API Gateway, app-level logs
    DEFAULT_APPLICATION_RETENTION_DAYS = 30
    # Security logs: CloudTrail, WAF, auth, access logs
    DEFAULT_SECURITY_RETENTION_DAYS = 90
    # Infrastructure logs: VPC flow logs, NAT gateway, endpoint logs
    DEFAULT_INFRA_RETENTION_DAYS = 30

    # Specific resource defaults (override via config)
    VPC_FLOW_LOG_RETENTION_DAYS = 30

    # Alarm thresholds
    ERROR_THRESHOLD = 5
    LATENCY_THRESHOLD_MS = 1000

    # Valid CloudWatch Logs retention periods (days).
    # These are the only values accepted by the CloudWatch Logs API.
    VALID_RETENTION_DAYS = (
        1,
        3,
        5,
        7,
        14,
        30,
        60,
        90,
        120,
        150,
        180,
        365,
        400,
        545,
        731,
        1827,
        3653,
    )

    @staticmethod
    def days_to_retention(days: int) -> logs.RetentionDays:
        """Map an integer number of days to the nearest valid CloudWatch RetentionDays enum.

        CloudWatch Logs only accepts specific retention values. This method rounds UP
        to the next valid value. Values above 3653 map to INFINITE (no expiry).

        Args:
            days: Desired retention in days (from config). 0 means infinite.

        Returns:
            The corresponding logs.RetentionDays enum value.
        """
        from aws_cdk import aws_logs as logs

        if days <= 0:
            return logs.RetentionDays.INFINITE

        # Mapping from max days to RetentionDays enum member.
        # Each entry means: if days <= threshold, use this enum value.
        _DAYS_MAP: list[tuple[int, logs.RetentionDays]] = [
            (1, logs.RetentionDays.ONE_DAY),
            (3, logs.RetentionDays.THREE_DAYS),
            (5, logs.RetentionDays.FIVE_DAYS),
            (7, logs.RetentionDays.ONE_WEEK),
            (14, logs.RetentionDays.TWO_WEEKS),
            (30, logs.RetentionDays.ONE_MONTH),
            (60, logs.RetentionDays.TWO_MONTHS),
            (90, logs.RetentionDays.THREE_MONTHS),
            (120, logs.RetentionDays.FOUR_MONTHS),
            (150, logs.RetentionDays.FIVE_MONTHS),
            (180, logs.RetentionDays.SIX_MONTHS),
            (365, logs.RetentionDays.ONE_YEAR),
            (400, logs.RetentionDays.THIRTEEN_MONTHS),
            (545, logs.RetentionDays.EIGHTEEN_MONTHS),
            (731, logs.RetentionDays.TWO_YEARS),
            (1096, logs.RetentionDays.THREE_YEARS),
            (1827, logs.RetentionDays.FIVE_YEARS),
            (2192, logs.RetentionDays.SIX_YEARS),
            (2557, logs.RetentionDays.SEVEN_YEARS),
            (2922, logs.RetentionDays.EIGHT_YEARS),
            (3288, logs.RetentionDays.NINE_YEARS),
            (3653, logs.RetentionDays.TEN_YEARS),
        ]

        # Round up to the next valid retention period
        for threshold, retention in _DAYS_MAP:
            if days <= threshold:
                return retention

        return logs.RetentionDays.INFINITE


# =============================================================================
# VPC Constants
# =============================================================================


class VPC:
    """VPC related constants."""

    CIDR_BLOCK = "10.0.0.0/16"
    PUBLIC_SUBNET_MASK = 24
    PRIVATE_SUBNET_MASK = 22

    # Dedicated PRIVATE_ISOLATED subnets for runtime models (SageMaker async
    # models and model Lambdas). No NAT/IGW route; their only S3 path is the
    # restricted gateway endpoint ModelRuntimeStack attaches to their route tables.
    # CIDR plan in 10.0.0.0/16 (CDK allocates tiers in declaration order):
    #   Public   3 x /24 -> 10.0.0.0  - 10.0.2.255
    #   Private  3 x /22 -> 10.0.4.0  - 10.0.15.255
    #   Model    3 x /24 -> 10.0.16.0 - 10.0.18.255
    # 251 usable addresses per AZ is ample for model ENIs; 10.0.19.0+ stays free.
    MODEL_SUBNET_GROUP_NAME = "ModelIsolated"
    MODEL_SUBNET_MASK = 24
    # Smallest private subnet that may also host runtime models
    # (models_use_private_subnets). A /26 leaves 59 usable addresses per AZ for
    # Lambda, OpenSearch, Neptune, Batch, endpoint and model interfaces together;
    # a model-only subnet may be a /28 (11 usable).
    # infra/custom_resources/network_lookup/checks.py keeps the same value (the
    # lookup Lambda cannot import constants; a test checks they are equal).
    SHARED_SUBNET_SMALLEST_MASK = 26

    # Number of AZs to use
    AZ_COUNT = 3


class VpcEndpoints:
    """Additional interface VPC endpoints Media Lake can create, off by default.

    The standard endpoints (S3, DynamoDB, Secrets Manager, EventBridge, EventBridge V2)
    are listed in ``config.models.network_models.ENDPOINT_SERVICES``. The ones here
    cover every other AWS service a workload in the private subnets calls, so that
    traffic can stay off the NAT gateways. ``network.endpoints`` turns them on, all at
    once (``all``) or one by one.

    Not here on purpose:

    * ``execute-api``: its endpoint serves private APIs only, and with private DNS on
      it stops calls to public APIs from the VPC. Media Lake's shared REST API is a
      public regional API that VPC workloads call. ``network.private_deployment`` creates this
      endpoint itself, with private DNS off, when the API is made private.
    * ``cognito-idp``: its endpoint does not serve a user pool that has a domain, and
      Media Lake's user pool has one.
    """

    #: Config key -> service suffix; the endpoint service is
    #: ``com.amazonaws.<region>.<suffix>``. Must equal
    #: ``custom_resources.network_lookup.checks.EXTRA_ENDPOINT_SERVICE_NAMES`` (a
    #: test checks it): the lookup Lambda cannot import this package.
    EXTRA: dict[str, str] = {
        "sqs": "sqs",
        "kms": "kms",
        "sts": "sts",
        "step_functions": "states",
        "lambda_api": "lambda",
        "bedrock": "bedrock",
        "bedrock_runtime": "bedrock-runtime",
        "bedrock_agent": "bedrock-agent",
        "bedrock_agent_runtime": "bedrock-agent-runtime",
        "bedrock_agentcore": "bedrock-agentcore",
        "bedrock_agentcore_control": "bedrock-agentcore-control",
        "bedrock_agentcore_gateway": "bedrock-agentcore.gateway",
        "athena": "athena",
        "glue": "glue",
        "s3_tables": "s3tables",
        "s3_vectors": "s3vectors",
        "scheduler": "scheduler",
        "ssm": "ssm",
        "location_maps": "geo.maps",
        "location_places": "geo.places",
        "rekognition": "rekognition",
        "cloudwatch_logs": "logs",
        "cloudwatch_metrics": "monitoring",
        "sagemaker_runtime": "sagemaker.runtime",
        "cloudformation": "cloudformation",
        "tagging": "tagging",
        "cost_explorer": "ce",
        "ecr_api": "ecr.api",
        "ecr_docker": "ecr.dkr",
        "ecs": "ecs",
        "ecs_agent": "ecs-agent",
        "ecs_telemetry": "ecs-telemetry",
    }

    #: Deployable Regions (``Regions.DEPLOYABLE``) that do NOT offer the endpoint
    #: service, from ``ec2 describe-vpc-endpoint-services`` in each Region
    #: (2026-12-14). A key that is absent is offered in every deployable Region.
    NOT_OFFERED: dict[str, tuple[str, ...]] = {
        "bedrock_agent": ("us-west-1",),
        "bedrock_agent_runtime": ("us-west-1",),
        "bedrock_agentcore": ("ap-northeast-3",),
        "bedrock_agentcore_control": ("ap-northeast-3",),
        "bedrock_agentcore_gateway": ("ap-northeast-3",),
        "location_maps": ("us-west-1", "eu-west-3", "ap-northeast-2", "ap-northeast-3"),
        "location_places": ("us-west-1", "eu-west-3", "ap-northeast-2", "ap-northeast-3"),
        "rekognition": ("eu-west-3", "eu-north-1", "ap-northeast-3"),
    }

    #: Endpoint services offered in these Regions only (same source and date). Cost
    #: Explorer has one endpoint, ``ce.us-east-1.amazonaws.com``, for every Region.
    ONLY_IN: dict[str, tuple[str, ...]] = {
        "cost_explorer": ("us-east-1",),
    }

    @staticmethod
    def attribute(key: str) -> str:
        """``step_functions`` -> ``StepFunctions``: the construct id stem of an endpoint
        and the attribute of the deploy-time lookup that carries its subnets (the same
        rule as ``checks.endpoint_attribute``)."""
        return "".join(part.capitalize() for part in key.split("_"))

    @classmethod
    def service_name(cls, key: str, region: str) -> str:
        """The endpoint service name of ``key`` in ``region``."""
        return f"com.amazonaws.{region}.{cls.EXTRA[key]}"

    @classmethod
    def offered(cls, key: str, region: str) -> bool:
        """Whether ``region`` offers the endpoint service of ``key``.

        A Region outside ``Regions.DEPLOYABLE``, or an unresolved token
        (environment-agnostic synth), reads as not offered: an endpoint whose service
        does not exist fails the stack, so nothing is created on a guess.
        """
        from constants._regions import Regions

        if region not in Regions.DEPLOYABLE:
            return False
        if key in cls.ONLY_IN:
            return region in cls.ONLY_IN[key]
        return region not in cls.NOT_OFFERED.get(key, ())

    @classmethod
    def split_by_offer(cls, keys: list[str], region: str) -> tuple[list[str], list[str]]:
        """``keys`` as (offered in ``region``, not offered), each in table order."""
        wanted = [k for k in cls.EXTRA if k in keys]
        offered = [k for k in wanted if cls.offered(k, region)]
        return offered, [k for k in wanted if k not in offered]


# =============================================================================
# Environment Variable Names
# =============================================================================


class EnvVars:
    """Environment variable name constants used across lambdas."""

    # JSON-encoded dict of user-configured custom resource tags (config `tags`).
    # Injected into every Lambda by infra/app.py; read at runtime by
    # shared_utilities.custom_tags so provisioners (pipelines, connectors)
    # propagate the tags to the AWS resources they create.
    CUSTOM_RESOURCE_TAGS = "MEDIALAKE_CUSTOM_TAGS"

    CONNECTOR_TABLE_NAME = "CONNECTOR_TABLE_NAME"
    JOB_TABLE_NAME = "JOB_TABLE_NAME"
    CHUNK_TABLE_NAME = "CHUNK_TABLE_NAME"
    ERROR_TABLE_NAME = "ERROR_TABLE_NAME"
    PROCESSOR_QUEUE_URL = "PROCESSOR_QUEUE_URL"
    RESULTS_BUCKET_NAME = "RESULTS_BUCKET_NAME"
    BATCH_OPERATIONS_ROLE_ARN = "BATCH_OPERATIONS_ROLE_ARN"
    STATUS_TOPIC_ARN = "STATUS_TOPIC_ARN"
    PROCESSOR_FUNCTION_ARN = "PROCESSOR_FUNCTION_ARN"

    # Agents Service environment variables
    AGENTS_TABLE_NAME = "AGENTS_TABLE_NAME"

    # Notification system environment variables
    NOTIFICATIONS_TABLE_NAME = "NOTIFICATIONS_TABLE_NAME"
    NOTIFICATION_TTL_DAYS = "NOTIFICATION_TTL_DAYS"
    WEBSOCKET_ENDPOINT = "WEBSOCKET_ENDPOINT"
    WEBSOCKET_API_ID = "WEBSOCKET_API_ID"
    DELIVERY_LAMBDA_ARN = "DELIVERY_LAMBDA_ARN"
    EVENT_BUS_NAME = "EVENT_BUS_NAME"
    CONNECTION_TTL_HOURS = "CONNECTION_TTL_HOURS"

    # Teams service environment variables
    TEAMS_TABLE_NAME = "TEAMS_TABLE_NAME"

    # Me service environment variables.
    # (none — `/me` reads its own table and reaches other domains over the signed API.)

    # Schema service environment variables
    SCHEMA_TABLE_NAME = "SCHEMA_TABLE_NAME"
    # Flag-driven search projection. The search-config table
    # holds one SEARCHCONFIG# row per tenant; the query builder reads it (TTL
    # ≤ 60s in-container cache) and the projection worker rebuilds it. The
    # SCHEMA_TABLE_NAME env var on the worker points at the *schema* table it
    # reads (cross-domain registry read, scoped IAM grant).
    SEARCH_CONFIG_TABLE_NAME = "SEARCH_CONFIG_TABLE_NAME"
    SEARCH_RESULT_SET_TABLE_NAME = "SEARCH_RESULT_SET_TABLE_NAME"
    SEARCH_SAVED_MATCHES_TABLE_NAME = "SEARCH_SAVED_MATCHES_TABLE_NAME"
    SEARCH_SAVED_MATCH_STATE_TABLE_NAME = "SEARCH_SAVED_MATCH_STATE_TABLE_NAME"
    # The saved-match limit per tenant, read by the registration route.
    SEARCH_SAVED_MATCH_TENANT_LIMIT = "SEARCH_SAVED_MATCH_TENANT_LIMIT"
    # The queue that drives saved-match backfill jobs; the API function and the worker send to it.
    SEARCH_SAVED_MATCH_BACKFILL_QUEUE_URL = "SEARCH_SAVED_MATCH_BACKFILL_QUEUE_URL"
    # Per-tenant Bedrock managed Knowledge Base provider (feat/search-marengo-kb).
    # The API and the provisioning worker share the role ARN and bucket names; the
    # supported-Region list lives in constants and is mirrored into the domain layer.
    SEARCH_KB_SERVICE_ROLE_ARN = "SEARCH_KB_SERVICE_ROLE_ARN"
    SEARCH_KB_SUPPLEMENTAL_BUCKET = "SEARCH_KB_SUPPLEMENTAL_BUCKET"
    #: The DERIVED bucket the worker mirrors proxies FROM.
    SEARCH_KB_SOURCE_BUCKET = "SEARCH_KB_SOURCE_BUCKET"
    #: The dedicated bucket the worker mirrors proxies INTO and the KB reads.
    SEARCH_KB_MIRROR_BUCKET = "SEARCH_KB_MIRROR_BUCKET"
    SEARCH_KB_DEPLOYMENT = "SEARCH_KB_DEPLOYMENT"
    SEARCH_KB_PROVISIONER_QUEUE_URL = "SEARCH_KB_PROVISIONER_QUEUE_URL"
    # Dashboard service environment variables
    DASHBOARD_TABLE_NAME = "DASHBOARD_TABLE_NAME"

    # Models service environment variables
    MODELS_CATALOG_TABLE_NAME = "MODELS_CATALOG_TABLE_NAME"
    MODELS_INVOCATIONS_TABLE_NAME = "MODELS_INVOCATIONS_TABLE_NAME"
    # `s3://{runtime-data bucket}/audio-models/audioshake/` on the async job worker:
    # where the AudioShake provider stages region inputs and streams its outputs.
    AUDIOSHAKE_IO_PREFIX = "AUDIOSHAKE_IO_PREFIX"
    # `{prefix}-{env}-models-runtime`: the runtime model table every Models Service
    # consumer reads descriptors from (the runtime model table,
    # `backend/src/models/infra/runtime-descriptors.ts` RUNTIME_TABLE_ENV).
    MODELS_RUNTIME_TABLE_NAME = "MODELS_RUNTIME_TABLE_NAME"

    # Prompts service environment variables
    PROMPTS_TABLE_NAME = "PROMPTS_TABLE_NAME"
    PROMPT_EXECUTIONS_TABLE_NAME = "PROMPT_EXECUTIONS_TABLE_NAME"
    # SCHEMA_SERVICE_ENDPOINT / PIPELINES_SERVICE_ENDPOINT removed — see
    # PLATFORM_API_BASE_URL below.
    # Cost-gate threshold: the maximum number of independent model passes an
    # output contract may request. Deployment-tunable because a pass is a cost
    # multiplier over the whole media, not a formatting detail.
    MAX_PROMPT_PASS_COUNT = "MAX_PROMPT_PASS_COUNT"
    # prompts v3
    PROMPT_EXECUTION_RETENTION_DAYS = "PROMPT_EXECUTION_RETENTION_DAYS"
    PROMPT_USAGE_ROLLUP_DAYS = "PROMPT_USAGE_ROLLUP_DAYS"
    TEMPLATES_SERVICE_PRINCIPAL = "TEMPLATES_SERVICE_PRINCIPAL"

    # Templates service environment variables
    TEMPLATES_TABLE_NAME = "TEMPLATES_TABLE_NAME"
    TEMPLATES_ARTIFACTS_BUCKET = "TEMPLATES_ARTIFACTS_BUCKET"
    TEMPLATES_SEARCH_INDEX = "TEMPLATES_SEARCH_INDEX"
    # AGENTS_SERVICE_ENDPOINT / PROMPTS_SERVICE_ENDPOINT removed — see
    # PLATFORM_API_BASE_URL below.

    # Pipelines service — deploy-worker / node-Lambda environment variables
    # These are the runtime contract names read by the deploy handler and the
    # node middleware clients; do NOT rename them without a coordinated rollout.
    PIPELINES_TABLE = "PIPELINES_TABLE"
    EXECUTIONS_TABLE = "EXECUTIONS_TABLE"
    NODES_TABLE = "NODES_TABLE"
    CONTENT_BUCKET = "CONTENT_BUCKET"
    PERMISSIONS_BOUNDARY_ARN = "PERMISSIONS_BOUNDARY_ARN"
    RUNTIME_DATA_BUCKET = "RUNTIME_DATA_BUCKET"
    NODE_MIDDLEWARE_PYTHON_LAYER_ARN = "NODE_MIDDLEWARE_PYTHON_LAYER_ARN"
    NODE_MIDDLEWARE_JS_LAYER_ARN = "NODE_MIDDLEWARE_JS_LAYER_ARN"
    SHARED_UTILS_LAYER_ARN = "SHARED_UTILS_LAYER_ARN"
    # AWS-managed Lambda Powertools (Python) layer ARN — attached by the deploy
    # worker to every provisioned Python node Lambda + the trigger Lambda.
    POWERTOOLS_LAYER_ARN = "POWERTOOLS_LAYER_ARN"
    # Service URL env vars — REMOVED. Every internal service-to-service call
    # targets the same shared API Gateway on the same stage; only the path
    # differs. The fifteen former names (ASSET_SERVICE_URL,
    # SCHEMA_SERVICE_ENDPOINT, PIPELINES_SERVICE_ENDPOINT, MODELS_SERVICE_URL,
    # NODES_SERVICE_URL, INTEGRATIONS_SERVICE_URL, INDEXES_SERVICE_URL, ...)
    # all carried the identical value and were each resolved separately.
    # Callers now use shared_utilities.service_urls (ServicePaths + service_url)
    # over the single base URL below.
    #
    # NOTE: the pipelines deploy worker still injects the legacy per-service
    # names into runtime-provisioned NODE Lambdas, derived from this one value,
    # because published node versions under extensions/**/<version>/ are
    # immutable artifacts pinned to those names. New node versions use the
    # middleware's service_urls helper instead.
    PLATFORM_API_BASE_URL = "PLATFORM_API_BASE_URL"

    # --- Legacy per-service URL names: NODE-LAMBDA COMPATIBILITY ONLY ---
    # Injected ONLY into runtime-provisioned node Lambdas by the pipelines deploy
    # worker, derived from PLATFORM_API_BASE_URL above. They exist because
    # published node versions under extensions/**/<version>/ are immutable
    # artifacts pinned to these names. Platform services must NEVER read these —
    # use shared_utilities.service_urls. The ``_LEGACY`` suffix on the constant
    # (not the value) makes an accidental new use obvious in review.
    ASSET_SERVICE_URL_LEGACY = "ASSET_SERVICE_URL"
    MODELS_SERVICE_URL_LEGACY = "MODELS_SERVICE_URL"
    INDEXES_SERVICE_URL_LEGACY = "INDEXES_SERVICE_URL"
    NODES_SERVICE_URL_LEGACY = "NODES_SERVICE_URL"
    INTEGRATIONS_SERVICE_URL_LEGACY = "INTEGRATIONS_SERVICE_URL"

    #: Every variable that hands a function the shared REST API's URL. With
    #: ``network.private_deployment`` on, LambdaFactory attaches a function carrying any of
    #: them to the VPC, because a private API answers only through the VPC endpoint.
    #: A new name that carries the URL belongs here. No test catches a name this set
    #: misses: synthesize with ``network.private_deployment`` on and look for a function that
    #: has the API URL and no ``VpcConfig``.
    API_ADDRESS_ENV_KEYS: frozenset[str] = frozenset(
        {
            PLATFORM_API_BASE_URL,
            ASSET_SERVICE_URL_LEGACY,
            MODELS_SERVICE_URL_LEGACY,
            INDEXES_SERVICE_URL_LEGACY,
            NODES_SERVICE_URL_LEGACY,
            INTEGRATIONS_SERVICE_URL_LEGACY,
            "API_BASE_URL",
            "ASSETS_API_URL",
            "ENTITIES_API_URL",
            "MEDIALAKE_API_ENDPOINT",
            "REVIEWS_API_URL",
        }
    )
    # MediaConvert vars injected into node Lambdas that submit transcoding jobs.
    MEDIACONVERT_ENDPOINT_URL = "MEDIACONVERT_ENDPOINT_URL"
    MEDIACONVERT_EXECUTION_ROLE_ARN = "MEDIACONVERT_EXECUTION_ROLE_ARN"
    MEDIACONVERT_QUEUE_ARN = "MEDIACONVERT_QUEUE_ARN"
    # Per-node identity vars set by the provisioner (identity keys always win).
    PIPELINE_ID = "PIPELINE_ID"
    NODE_INSTANCE_ID = "NODE_INSTANCE_ID"
    NODE_TYPE = "NODE_TYPE"
    NODE_ALIAS = "NODE_ALIAS"


class LambdaPublishedVersion:
    """``Custom::LambdaPublishedVersion``: the version a warm Lambda's ``live`` alias serves.

    Replaces ``fn.current_version`` on the provisioned-concurrency path of
    ``BaseLambdaConstruct``. See ``constructs/compute/published_version.py`` for why.
    The handler (``custom_resources/publish_function_version``) is packaged alone and
    inlines the two timing values; keep them in step.
    """

    RESOURCE_TYPE = "Custom::LambdaPublishedVersion"
    #: Suffixed per stack with a digest of the stack path, so each stack's publisher
    #: has a unique physical name.
    HANDLER_FUNCTION_NAME = "version-publisher"
    #: How long the handler waits for a function update to finish before publishing.
    UPDATE_WAIT_SECONDS = 240
    POLL_SECONDS = 3

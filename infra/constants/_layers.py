"""Lambda layer definitions and S3 lifecycle configuration.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

# =============================================================================
# Build placeholders
# =============================================================================


class BuildPlaceholders:
    """Values seeded into SSM before a deploy-time build overwrites them.

    A consumer that reads one of these still holding its seed fails later and far away
    (``CreateFunction`` rejects the layer ARN; the image URI is not pullable). So every
    CodeBuild trigger reads its build's parameters back once the build succeeds and fails
    the deploy when one still starts with a value in :attr:`FORBIDDEN_PREFIXES`.
    """

    #: Seed of every layer ``…/arn`` parameter until the layer build publishes.
    LAYER_ARN = "arn:aws:lambda:REGION:PLACEHOLDER:layer:pending:1"

    #: Prefix of every seeded pipeline image ``image-uri`` parameter
    #: (``IMAGE-NOT-YET-PUBLISHED-BY-BUILD:<image_id>@<version>``).
    IMAGE_URI_PREFIX = "IMAGE-NOT-YET-PUBLISHED-BY-BUILD:"

    #: A parameter whose value starts with one of these was never written by its build.
    FORBIDDEN_PREFIXES: tuple[str, ...] = (LAYER_ARN, IMAGE_URI_PREFIX)


# =============================================================================
# Lifecycle Configuration
# =============================================================================


class LifecycleConfig:
    """Lifecycle policy configuration for S3 buckets.

    All durations are measured in months for consistency.
    Valid range: 1-120 months (1 month to 10 years).
    """

    # Valid range for months
    MIN_MONTHS = 1
    MAX_MONTHS = 120  # 10 years

    # Default values (in months)
    DEFAULT_INFREQUENT_ACCESS_MONTHS = 1  # Move to IA after 1 month
    DEFAULT_GLACIER_MONTHS = 6  # Move to Glacier after 6 months
    DEFAULT_EXPIRATION_MONTHS = 84  # Delete after 7 years (for compliance)

    @classmethod
    def validate_months(cls, months: int, field_name: str) -> int:
        """Validate that months is within acceptable range.

        Args:
            months: Number of months to validate
            field_name: Name of the field for error messages

        Returns:
            Validated months value

        Raises:
            ValueError: If months is outside valid range
        """
        if not isinstance(months, int):
            raise ValueError(f"{field_name} must be an integer, got {type(months).__name__}")
        if months < cls.MIN_MONTHS:
            raise ValueError(
                f"{field_name} must be at least {cls.MIN_MONTHS} month(s), got {months}"
            )
        if months > cls.MAX_MONTHS:
            raise ValueError(
                f"{field_name} must be at most {cls.MAX_MONTHS} months ({cls.MAX_MONTHS // 12} years), got {months}"
            )
        return months

    @classmethod
    def months_to_days(cls, months: int) -> int:
        """Convert months to days (using 30 days per month).

        Args:
            months: Number of months

        Returns:
            Approximate number of days
        """
        return months * 30


# =============================================================================
# Lambda Layers Constants
# =============================================================================


class LambdaLayers:
    """Lambda Layers related constants."""

    # Layer names (without powertools as per user request)
    LAYER_NAMES = [
        "shared-utilities",
        "media-processing",
        "data-access",
        "neptune-client",
        # Node-attachable layers. Built like any other
        # shared layer; what makes them different is that a NODE MANIFEST may name
        # them in its ``layers`` field, so they must also appear in
        # NODE_ATTACHABLE_LAYERS below. A name in one list and not the other is the
        # bug the parity test exists to catch: an allowlisted name with no build
        # resolves to no ARN and attaches nothing, and the node fails at first
        # invocation with an ImportError.
        "imaging-python",
        "ffmpeg-python",
        # Service deps layers: deps-only workspace members a CDK-defined Lambda
        # attaches by name (never a node). Must also appear in SERVICE_DEPS_LAYERS
        # below, which is what LayerBuildStack builds and triggers them from.
        # ``models-runtime`` is PyYAML + jsonschema for the runtime-model driver
        # registry, carried by modelctl-api and deploy_model (ModelRuntimeStack).
        "models-runtime",
    ]

    # Deps-only layers attached to CDK-defined service Lambdas through
    # ``SSMPaths.layer_arn``. Built by ``ServiceDepsLayersConstruct`` with the shared
    # ``build-layer.yml`` path (``uv export --package <name>``). The values are the
    # SSM parameter descriptions and say who carries the layer and why.
    SERVICE_DEPS_LAYERS: dict[str, str] = {
        "models-runtime": (
            "PyYAML + jsonschema for the runtime-model driver registry (modelctl-api, deploy_model)"
        ),
    }

    # Layers a node manifest may declare in its ``layers`` field. A name absent
    # here is a seed-time failure, not a silently dropped layer.
    #
    # The values are descriptions, and they are load-bearing rather than
    # decorative: they are what a node author reads to decide whether a layer
    # already provides a dependency instead of bundling it, and
    # ``scripts/lint-lambda-packaging.py`` reads the PROVIDES sets below for the
    # same purpose mechanically.
    NODE_ATTACHABLE_LAYERS: dict[str, str] = {
        "imaging-python": "pyvips[binary] + numpy — libvips decode/encode and array ops",
        "ffmpeg-python": "imageio-ffmpeg static ffmpeg/ffprobe binaries",
    }

    # Top-level Python distributions each node-attachable layer provides, used by
    # the packaging lint to flag a node bundling something a layer already has.
    # Import names, not PyPI names, because that is what a lint over source can
    # see — ``pyvips[binary]`` installs as ``pyvips``.
    NODE_ATTACHABLE_LAYER_PROVIDES: dict[str, tuple[str, ...]] = {
        "imaging-python": ("pyvips", "numpy"),
        "ffmpeg-python": ("imageio_ffmpeg",),
    }

    #: Lambda's hard ceiling on layers per function. Not configurable; exceeding it
    #: is an ``InvalidParameterValueException`` at CreateFunction.
    MAX_LAYERS_PER_FUNCTION = 5

    #: Layers every Python zip node gets before it declares anything:
    #: ``node-middleware-python``, ``shared-utilities`` and the AWS-managed
    #: Powertools layer. This is why a node may declare at most **two** — and why
    #: ``imaging-python`` deliberately bundles pyvips *and* numpy instead of
    #: splitting them, since two names for one capability would burn the whole
    #: remaining budget for no benefit.
    RESERVED_MIDDLEWARE_LAYERS = 3

    #: The most a node manifest may declare. Derived rather than hardcoded so that
    #: changing either input cannot leave a stale limit behind.
    MAX_NODE_DECLARED_LAYERS = MAX_LAYERS_PER_FUNCTION - RESERVED_MIDDLEWARE_LAYERS

    # Domain layer names — per-domain layers containing domain/ + infra/ source code
    # NOTE: the name after ``domain-`` must match the directory under
    # ``backend/src/`` exactly. DomainLayerBuildConstruct derives the source path
    # with ``removeprefix("domain-")``, and the buildspec skips a missing source
    # directory with a log line rather than failing — so a mismatch publishes an
    # empty layer and only surfaces as an ImportError inside a Lambda. That is why
    # ``domain-platform_ops`` carries an underscore.
    DOMAIN_LAYER_NAMES = [
        "domain-assets",
        "domain-audit",
        "domain-nodes",
        "domain-indexes",
        "domain-connectors",
        "domain-pipelines",
        "domain-permissions",
        "domain-teams",
        "domain-users",
        "domain-tenants",
        "domain-integrations",
        "domain-config",
        "domain-me",
        "domain-agents",
        "domain-entities",
        "domain-prompts",
        "domain-templates",
        "domain-schema",
        "domain-media",
        "domain-search",
        "domain-dashboard",
        "domain-reviews",
        "domain-collections",
        "domain-notifications",
        "domain-platform_ops",
        "domain-webhooks",
    ]

    #: Domains that exist but ship no Python domain layer.
    #:
    #: ``models`` is Node.js. It has the same API surface, queues and DLQs
    #: as any other domain, but no layer — and because the platform console's domain
    #: list was derived from :data:`DOMAIN_LAYER_NAMES` alone, it was invisible on the
    #: health page along with everything it owns, including its async-jobs dead-letter
    #: queue. That absence read as "healthy" because nothing reported on it, which is
    #: precisely the failure the ``unknown`` band exists to prevent.
    #:
    #: Kept separate from the layer list rather than added to it: the layer names drive
    #: an actual build (``DomainLayerBuildConstruct`` derives a source path from each
    #: one), so a Node.js domain listed there would publish an empty Python layer.
    NON_PYTHON_DOMAIN_NAMES = [
        "models",
    ]

    #: Every domain the platform should observe, layer or not.
    #:
    #: The single source of truth for anything that enumerates domains for
    #: OBSERVABILITY rather than for building layers.
    OBSERVABLE_DOMAIN_NAMES = [
        name.removeprefix("domain-") for name in DOMAIN_LAYER_NAMES
    ] + NON_PYTHON_DOMAIN_NAMES

    # All layer names (shared + domain)
    ALL_LAYER_NAMES = LAYER_NAMES + DOMAIN_LAYER_NAMES

    # Supported architectures
    ARCHITECTURES = ["x86_64", "arm64"]

    # Supported Python versions for layer builds
    PYTHON_VERSIONS = ["3.13"]

    # Compatible Python runtimes (for Lambda)
    COMPATIBLE_RUNTIMES = ["python3.13"]

    #: Layers the satellite manager publishes in every satellite region. The
    #: satellite redrive Lambda attaches shared-utilities and nothing else.
    #: backend config.domain.satellite_models.SATELLITE_LAYER_NAMES must match.
    SATELLITE_SYNCED_LAYERS = ("shared-utilities",)

    #: The build variant whose ZIP satellites receive: the redrive Lambda is
    #: Python 3.13 on arm64.
    SATELLITE_LAYER_VARIANT = ("3.13", "arm64")

    @staticmethod
    def latest_s3_key(layer_name: str) -> str:
        """Artifact-bucket key of a satellite-synced layer's newest ZIP.

        The layer build writes it; the satellite manager and the layer-sync
        worker read it.
        """
        return f"layers/{layer_name}/latest.zip"

    # Default configurations
    DEFAULT_BUILD_CACHE_TTL_DAYS = 90
    DEFAULT_BUILD_TIMEOUT_MINUTES = 15  # Lambda compute max

    # Layer size limits (bytes)
    MAX_LAYER_SIZE_BYTES = 250 * 1024 * 1024  # 250MB Lambda limit
    DIRECT_PUBLISH_LIMIT_BYTES = 50 * 1024 * 1024  # 50MB for direct publish

    class CodeBuildImages:
        """CodeBuild Lambda compute image identifiers.

        These images provide Lambda-compatible build environments for
        building Python packages with native dependencies.

        """

        # Python 3.13 images
        PYTHON_3_13_X86_64 = "aws/codebuild/amazonlinux-x86_64-lambda-standard:python3.13"
        PYTHON_3_13_ARM64 = "aws/codebuild/amazonlinux-aarch64-lambda-standard:python3.13"

        @classmethod
        def get_image(cls, python_version: str, architecture: str) -> str:
            """Get CodeBuild image ID for Python version and architecture.

            Args:
                python_version: Python version ("3.13")
                architecture: Target architecture ("x86_64" or "arm64")

            Returns:
                CodeBuild image identifier

            Raises:
                ValueError: If invalid python_version or architecture
            """
            image_map = {
                ("3.13", "x86_64"): cls.PYTHON_3_13_X86_64,
                ("3.13", "arm64"): cls.PYTHON_3_13_ARM64,
            }
            key = (python_version, architecture)
            if key not in image_map:
                raise ValueError(
                    f"Invalid python_version '{python_version}' or architecture '{architecture}'. "
                    f"Valid combinations: {list(image_map.keys())}"
                )
            return image_map[key]

    class SSMPaths:
        """SSM parameter paths for Lambda Layers."""

        @staticmethod
        def table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for layer registry table name."""
            return f"/{resource_prefix}/{environment}/layers/table-name"

        @staticmethod
        def table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for layer registry table ARN."""
            return f"/{resource_prefix}/{environment}/layers/table-arn"

        @staticmethod
        def node_attachable_layers(resource_prefix: str, environment: str) -> str:
            """SSM path for the node-attachable layer allowlist (a StringList).

            The allowlist crosses the domain/infra boundary through SSM rather than
            by import, and that is forced rather than stylistic:
            ``NodeVersionDefinition`` is backend domain code running in a Lambda,
            and ``infra/constants/`` is not deployed with the function — importing
            it would fail at runtime even setting the boundary aside.

            So the domain model validates **shape** (strings, non-empty, no
            duplicates, at most ``MAX_NODE_DECLARED_LAYERS``) and **membership** is
            checked by the seeder, which can reach SSM. Same route layer ARNs
            already take.
            """
            return f"/{resource_prefix}/{environment}/layers/node-attachable"

        @staticmethod
        def layer_arn(
            resource_prefix: str,
            layer_name: str,
            python_version: str,
            architecture: str,
            environment: str,
        ) -> str:
            """Get SSM path for a specific layer ARN.

            Args:
                resource_prefix: Resource prefix from config (e.g., "ml2")
                layer_name: Name of the layer (e.g., "shared-utilities")
                python_version: Python version ("3.13")
                architecture: Target architecture ("x86_64" or "arm64")
                environment: Deployment environment (dev, staging, prod)

            Returns:
                SSM parameter path for the layer ARN
            """
            return f"/{resource_prefix}/{environment}/layers/{layer_name}/python{python_version}/{architecture}/arn"

        @staticmethod
        def layer_version(
            resource_prefix: str,
            layer_name: str,
            python_version: str,
            architecture: str,
            environment: str,
        ) -> str:
            """Get SSM path for a specific layer version number.

            Args:
                resource_prefix: Resource prefix from config (e.g., "ml2")
                layer_name: Name of the layer
                python_version: Python version ("3.13")
                architecture: Target architecture ("x86_64" or "arm64")
                environment: Deployment environment

            Returns:
                SSM parameter path for the layer version
            """
            return f"/{resource_prefix}/{environment}/layers/{layer_name}/python{python_version}/{architecture}/version"

        @staticmethod
        def layer_source_digest(
            resource_prefix: str,
            layer_name: str,
            python_version: str,
            architecture: str,
            environment: str,
        ) -> str:
            """SSM path for the source digest a domain layer was built from.

            Written by the layer build after it publishes; read by every stack that
            uses the layer, whose CloudFormation Rule refuses a stale one.
            """
            return f"/{resource_prefix}/{environment}/layers/{layer_name}/python{python_version}/{architecture}/source-digest"

        @staticmethod
        def layer_built_at(
            resource_prefix: str,
            layer_name: str,
            python_version: str,
            architecture: str,
            environment: str,
        ) -> str:
            """Get SSM path for layer build timestamp.

            Args:
                resource_prefix: Resource prefix from config (e.g., "ml2")
                layer_name: Name of the layer
                python_version: Python version ("3.13")
                architecture: Target architecture ("x86_64" or "arm64")
                environment: Deployment environment

            Returns:
                SSM parameter path for the build timestamp
            """
            return f"/{resource_prefix}/{environment}/layers/{layer_name}/python{python_version}/{architecture}/built-at"

        @staticmethod
        def ssm_path_prefix(
            resource_prefix: str,
            layer_name: str,
            python_version: str,
            architecture: str,
            environment: str,
        ) -> str:
            """Get SSM path prefix for all layer parameters.

            Args:
                resource_prefix: Resource prefix from config (e.g., "ml2")
                layer_name: Name of the layer
                python_version: Python version ("3.13")
                architecture: Target architecture ("x86_64" or "arm64")
                environment: Deployment environment

            Returns:
                SSM parameter path prefix
            """
            return f"/{resource_prefix}/{environment}/layers/{layer_name}/python{python_version}/{architecture}"

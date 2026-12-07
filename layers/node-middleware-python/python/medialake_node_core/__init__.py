"""Runtime-agnostic core of the Media Lake node middleware.

``medialake_node_core`` holds everything a node execution tier needs that
is **not** Lambda-specific: the context / I-O dataclasses, S3 helpers with
prefix enforcement, correlation, contract error classes + classifier,
lineage event publishing, and the service clients. The ``@node_handler``
decorator and the SIGALRM timeout guard remain in the Lambda-tier
``node_middleware`` package, which re-exports this namespace for backward
compatibility.

No module in this package may import ``signal``, parse a Lambda context,
or otherwise assume an executing tier.
"""

from __future__ import annotations

from medialake_node_core.artifact_io import (
    ARTIFACT_SCHEMA_VERSION,
    ArtifactIntegrityError,
    ArtifactManifest,
    ArtifactReader,
    ArtifactReference,
    ArtifactWriter,
    artifact_prefix,
    read_artifact,
    write_artifact,
)
from medialake_node_core.asset_preflight import preflight_resolve_assets
from medialake_node_core.assets import (
    AssetAccessor,
    AssetNotFoundError,
    MetadataValidationError,
    PurposeForbidden,
    ResolvedComponent,
    ResolvedSubject,
    StorageTierRefusedError,
    SubjectAmbiguousError,
    SubjectArchivedError,
    SubjectDeniedError,
    SubjectUnavailableError,
    SubjectUnresolvedError,
)
from medialake_node_core.async_jobs import (
    AsyncJobRegistration,
    DuplicateAsyncJobError,
    MissingTaskTokenError,
    submit_async_job,
)
from medialake_node_core.context import NodeContext, NodeError, NodeInput, NodeOutput
from medialake_node_core.correlation import CORRELATION_HEADER, resolve_correlation_id
from medialake_node_core.credentials import Auth, Credential, CredentialStore
from medialake_node_core.errors import (
    CONTRACT_ERROR_CLASSES,
    NodeContractError,
    NodeCredentialError,
    NodeExecutionError,
    NodePermanentError,
    NodeThrottledError,
    NodeTimeoutError,
    NodeTransientError,
    classify_error,
    raise_for_status,
)
from medialake_node_core.events import (
    EventPublisher,
    NodeRunCompleted,
    NodeRunStarted,
    build_pipeline_identity,
)
from medialake_node_core.external_http import ExternalHttp, FetchRefusedError, TransientFetchError
from medialake_node_core.http_client import ExternalHostRefusedError, HttpClient, ThrottlingError
from medialake_node_core.models import ModelInvocationError, ModelsClient
from medialake_node_core.redaction import CredentialLeakError
from medialake_node_core.s3_helpers import PrefixViolationError, S3Helpers, parse_s3_uri
from medialake_node_core.secrets import (
    SecretResolutionError,
    clear_secret_cache,
    resolve_secrets,
)
from medialake_node_core.time_helpers import TimeHelpers

__all__ = [
    "ARTIFACT_SCHEMA_VERSION",
    "CONTRACT_ERROR_CLASSES",
    "CORRELATION_HEADER",
    "ArtifactIntegrityError",
    "ArtifactManifest",
    "ArtifactReader",
    "ArtifactReference",
    "ArtifactWriter",
    "AssetAccessor",
    "AssetNotFoundError",
    "AsyncJobRegistration",
    "Auth",
    "Credential",
    "CredentialLeakError",
    "CredentialStore",
    "DuplicateAsyncJobError",
    "EventPublisher",
    "ExternalHostRefusedError",
    "ExternalHttp",
    "FetchRefusedError",
    "HttpClient",
    "MetadataValidationError",
    "MissingTaskTokenError",
    "ModelInvocationError",
    "ModelsClient",
    "NodeContext",
    "NodeContractError",
    "NodeCredentialError",
    "NodeError",
    "NodeExecutionError",
    "NodeInput",
    "NodeOutput",
    "NodePermanentError",
    "NodeRunCompleted",
    "NodeRunStarted",
    "NodeThrottledError",
    "NodeTimeoutError",
    "NodeTransientError",
    "PrefixViolationError",
    "PurposeForbidden",
    "ResolvedComponent",
    "ResolvedSubject",
    "S3Helpers",
    "SecretResolutionError",
    "StorageTierRefusedError",
    "SubjectAmbiguousError",
    "SubjectArchivedError",
    "SubjectDeniedError",
    "SubjectUnavailableError",
    "SubjectUnresolvedError",
    "ThrottlingError",
    "TimeHelpers",
    "TransientFetchError",
    "artifact_prefix",
    "build_pipeline_identity",
    "classify_error",
    "clear_secret_cache",
    "parse_s3_uri",
    "preflight_resolve_assets",
    "raise_for_status",
    "read_artifact",
    "resolve_correlation_id",
    "resolve_secrets",
    "submit_async_job",
    "write_artifact",
]

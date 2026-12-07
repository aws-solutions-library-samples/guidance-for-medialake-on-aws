"""Public API for the ``node_middleware`` Lambda layer.

As of the core extraction, the runtime-agnostic core —
context / I-O dataclasses, S3 helpers with prefix enforcement,
correlation, contract error classes, event publishing, and service
clients — lives in the sibling :mod:`medialake_node_core` namespace.
Only the Lambda-tier pieces remain here: the :func:`node_handler`
decorator (SIGALRM timeout guard, Lambda context parsing) and the
task-token async-wait helpers.

This module re-exports the full node execution contract so node handlers
can keep importing everything from a single symbol:

.. code-block:: python

    from node_middleware import (
        AssetAccessor,
        EventPublisher,
        HttpClient,
        NodeContext,
        NodeError,
        NodeInput,
        NodeOutput,
        S3Helpers,
        TimeHelpers,
        clear_secret_cache,
        node_handler,
        resolve_correlation_id,
        resolve_secrets,
    )

Backward compatibility: the historical sub-module paths
(``node_middleware.assets``, ``node_middleware.context``, …) are aliased
onto the :mod:`medialake_node_core` modules below, so existing imports
*and* ``unittest.mock.patch`` targets keep resolving to the same module
objects.
"""

from __future__ import annotations

import sys as _sys

import medialake_node_core.artifact_io as _artifact_io
import medialake_node_core.asset_preflight as _asset_preflight
import medialake_node_core.assets as _assets
import medialake_node_core.context as _context
import medialake_node_core.correlation as _correlation
import medialake_node_core.cues as _cues
import medialake_node_core.errors as _errors
import medialake_node_core.events as _events
import medialake_node_core.faces as _faces
import medialake_node_core.generation_attribution as _generation_attribution
import medialake_node_core.http_client as _http_client
import medialake_node_core.metadata_write as _metadata_write
import medialake_node_core.models as _models
import medialake_node_core.node_manifest as _node_manifest
import medialake_node_core.provenance as _provenance
import medialake_node_core.rep_identity as _rep_identity
import medialake_node_core.rep_reuse as _rep_reuse
import medialake_node_core.s3_helpers as _s3_helpers
import medialake_node_core.secrets as _secrets
import medialake_node_core.shots as _shots
import medialake_node_core.time_helpers as _time_helpers
import medialake_node_core.voices as _voices

# Alias the historical sub-module paths onto the core modules so
# ``from node_middleware.assets import AssetAccessor`` and
# ``patch("node_middleware.s3_helpers.X")`` keep working against the
# single real module object.
_sys.modules[__name__ + ".artifact_io"] = _artifact_io
_sys.modules[__name__ + ".asset_preflight"] = _asset_preflight
_sys.modules[__name__ + ".assets"] = _assets
_sys.modules[__name__ + ".context"] = _context
_sys.modules[__name__ + ".correlation"] = _correlation
_sys.modules[__name__ + ".cues"] = _cues
_sys.modules[__name__ + ".errors"] = _errors
_sys.modules[__name__ + ".events"] = _events
# `faces` is aliased but NOT re-exported symbol-by-symbol: its ~40 names are of
# interest to seven face nodes and to nothing else, and flattening them into the
# package surface would make `from node_middleware import *` mean something quite
# different for one feature. Nodes import `node_middleware.faces` directly.
_sys.modules[__name__ + ".faces"] = _faces
_sys.modules[__name__ + ".generation_attribution"] = _generation_attribution
_sys.modules[__name__ + ".http_client"] = _http_client
_sys.modules[__name__ + ".metadata_write"] = _metadata_write
_sys.modules[__name__ + ".models"] = _models
_sys.modules[__name__ + ".node_manifest"] = _node_manifest
_sys.modules[__name__ + ".provenance"] = _provenance
_sys.modules[__name__ + ".s3_helpers"] = _s3_helpers
_sys.modules[__name__ + ".rep_identity"] = _rep_identity
_sys.modules[__name__ + ".rep_reuse"] = _rep_reuse
_sys.modules[__name__ + ".secrets"] = _secrets
# `shots` is aliased on the same terms as `faces` and `voices`: the
# shot-detection thresholds are of interest to three nodes, and flattening the
# calibrated constants into the package surface would invite a caller to import
# COSDIST_THRESHOLD without the module docstring that says the geometry it was
# measured on is not a tuning knob.
_sys.modules[__name__ + ".shots"] = _shots
_sys.modules[__name__ + ".time_helpers"] = _time_helpers
# `voices` is aliased on the same terms as `faces`: the voice-binding
# rules are of interest to two nodes, not to every importer of the package.
_sys.modules[__name__ + ".voices"] = _voices

from medialake_node_core import (  # noqa: E402
    ARTIFACT_SCHEMA_VERSION,
    CONTRACT_ERROR_CLASSES,
    CORRELATION_HEADER,
    ArtifactIntegrityError,
    ArtifactManifest,
    ArtifactReader,
    ArtifactReference,
    ArtifactWriter,
    AssetAccessor,
    AssetNotFoundError,
    Auth,
    Credential,
    CredentialLeakError,
    CredentialStore,
    EventPublisher,
    ExternalHostRefusedError,
    ExternalHttp,
    FetchRefusedError,
    HttpClient,
    MetadataValidationError,
    ModelInvocationError,
    ModelsClient,
    NodeContext,
    NodeContractError,
    NodeCredentialError,
    NodeError,
    NodeExecutionError,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeRunCompleted,
    NodeRunStarted,
    NodeThrottledError,
    NodeTimeoutError,
    NodeTransientError,
    PrefixViolationError,
    PurposeForbidden,
    ResolvedComponent,
    ResolvedSubject,
    S3Helpers,
    SecretResolutionError,
    SubjectAmbiguousError,
    SubjectArchivedError,
    SubjectDeniedError,
    SubjectUnavailableError,
    SubjectUnresolvedError,
    TimeHelpers,
    TransientFetchError,
    artifact_prefix,
    build_pipeline_identity,
    classify_error,
    clear_secret_cache,
    parse_s3_uri,
    preflight_resolve_assets,
    raise_for_status,
    read_artifact,
    resolve_correlation_id,
    resolve_secrets,
    write_artifact,
)

# Lambda-tier exports (stay in node_middleware).
from node_middleware.async_wait import (  # noqa: E402
    AsyncWaitContext,
    WaitRegistration,
    async_wait_handler,
    register_job_wait,
)
from node_middleware.decorator import configure_node_logging, node_handler  # noqa: E402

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
    "AsyncWaitContext",
    "Auth",
    "Credential",
    "CredentialLeakError",
    "CredentialStore",
    "EventPublisher",
    "ExternalHostRefusedError",
    "ExternalHttp",
    "FetchRefusedError",
    "HttpClient",
    "MetadataValidationError",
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
    "SubjectAmbiguousError",
    "SubjectArchivedError",
    "SubjectDeniedError",
    "SubjectUnavailableError",
    "SubjectUnresolvedError",
    "TimeHelpers",
    "TransientFetchError",
    "WaitRegistration",
    "artifact_prefix",
    "async_wait_handler",
    "build_pipeline_identity",
    "classify_error",
    "clear_secret_cache",
    "configure_node_logging",
    "node_handler",
    "parse_s3_uri",
    "preflight_resolve_assets",
    "raise_for_status",
    "read_artifact",
    "register_job_wait",
    "resolve_correlation_id",
    "resolve_secrets",
    "write_artifact",
]

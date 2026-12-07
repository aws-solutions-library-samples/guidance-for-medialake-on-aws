"""Pydantic request models for the Platform Console API.

Responses in this domain are raw OpenSearch / Neptune payloads wrapped in a
thin envelope and are emitted with ``convert_case=False`` so upstream keys are
preserved verbatim — therefore only request models are defined here.
"""

from typing import Any

from pydantic import Field, field_validator

from shared_utilities.models import BaseRequest

_ALLOWED_OS_METHODS = {"GET", "HEAD", "POST", "PUT", "DELETE", "PATCH"}


class OpenSearchQueryRequest(BaseRequest):
    """A free-form OpenSearch REST request (Dev Tools style)."""

    method: str = Field(..., min_length=3, max_length=7)
    path: str = Field(..., min_length=1, max_length=2000)
    # Body may be a JSON object/array (most APIs) or an NDJSON string
    # (``_msearch``/``_bulk``). ``None`` sends no body.
    body: Any = None

    @field_validator("method")
    @classmethod
    def _normalize_method(cls, v: str) -> str:
        normalized = v.strip().upper()
        if normalized not in _ALLOWED_OS_METHODS:
            raise ValueError(
                f"Unsupported HTTP method '{v}'. Allowed: {sorted(_ALLOWED_OS_METHODS)}"
            )
        return normalized


class NeptuneQueryRequest(BaseRequest):
    """A free-form Neptune openCypher query."""

    query: str = Field(..., min_length=1, max_length=20000)
    parameters: dict[str, Any] | None = None
    # When true (platform admins only) the query is not constrained to the
    # caller's tenant. The query itself decides scope; this flag is an explicit,
    # audited acknowledgement of cross-tenant intent.
    cross_tenant: bool = False


class PresetRunRequest(BaseRequest):
    """Parameters for running a preset diagnostic tool."""

    parameters: dict[str, Any] | None = None


class S3VectorsQueryRequest(BaseRequest):
    """A bounded nearest-neighbour query against one S3 Vector index.

    No bucket field, deliberately: the bucket is the deployment's own, read from the
    environment (which the stack fills from SSM). Accepting one from the caller would
    turn a scoped console into a reader for any vector bucket the role can reach.

    ``key`` and ``vector`` are alternative inputs and at least one is required — the
    service enforces that rather than the model, because the error it raises names
    which one resolved and is more useful than a schema rejection. ``key`` is the
    mode that gets used; nobody types 512 floats into a console.
    """

    index: str = Field(..., min_length=1, max_length=255)
    top_k: int = Field(default=10, ge=1, le=100)
    key: str | None = Field(default=None, max_length=2048)
    vector: list[float] | None = None
    # A metadata filter in S3 Vectors' own filter syntax, passed through verbatim.
    # Untyped for the same reason a replay body is: it is the upstream API's grammar
    # and this console has no basis for re-specifying it.
    filter: dict[str, Any] | None = None


class DiscardRequest(BaseRequest):
    """Discarding one failed message.

    The reason is mandatory with a minimum length, not merely present. Discard
    destroys the last remaining record that a unit of work existed, so an empty or
    one-character reason would satisfy the schema while defeating the audit trail
    that justifies allowing the action at all.
    """

    reason: str = Field(..., min_length=3, max_length=500)


class GroupDiscardRequest(DiscardRequest):
    """Discarding every member of a failure group under one reason.

    ``dry_run`` lives in the body — discard needs a body anyway for the reason —
    but the route *also* honours ``?dryRun=true`` in the query string, because group
    replay can only read it from there (the edge authorizer cannot see a body) and a
    client that learned the query spelling from replay must not have its discard
    preview silently execute.
    """

    dry_run: bool = False


class ModifiedReplayRequest(BaseRequest):
    """Replaying a failed message with a corrected payload.

    ``body`` is deliberately untyped: it is somebody else's message being put back
    on somebody else's queue, and this API has no basis for validating its shape.
    The consumer will validate it, and if the correction was wrong the message
    dead-letters again — which is the right outcome and now leaves a record.

    A string body is sent verbatim (some queues carry NDJSON or plain text); anything
    else is JSON-encoded.
    """

    body: Any

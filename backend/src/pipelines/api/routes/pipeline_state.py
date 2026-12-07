"""GET /pipelines/{pipelineId}/state and GET /pipelines/{pipelineId}/state/document

Read-only inspection of a pipeline's state store (pipeline).
There are no write routes: state is written by the pipeline's own nodes through
``ctx.state`` and by nothing else.

- ``/state`` lists summaries. ``scope`` is ``pipeline``, ``step``, ``execution`` or
  ``trigger``. Without ``group``, the pipeline and step scopes list their GROUPS
  (``limit`` counts groups, never splitting one across pages); with ``group`` they
  list that group's documents. The execution scope lists one execution's
  documents, the trigger scope the pipeline's compound-trigger rows.
- ``/state/document`` returns one document's value. A value over 1 MiB is not
  returned (``truncated: true``). A sensitive document's value is returned only
  when the caller may EDIT the pipeline; otherwise ``redacted: true``.

Addressing comes from the pipeline, never from the caller: the tenant from the
request context, and the shard count and namespace from the DEPLOYED state grant
recorded in the resource manifest (``ns=test`` reads the test namespace, from the
current definition). The cursor is ``encode_cursor`` (base64 JSON, no HMAC): after
decoding, its key must be one of THIS pipeline's partition values for the caller's
tenant and its sort key must start with the requested scope's prefix, so a forged
cursor can only move within rows the caller may already read.
"""

from __future__ import annotations

import json
import os
import re
from decimal import Decimal
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.openapi.params import Query
from domain import state_keys as keys
from domain.resource_manifest import ResourceManifest
from infra.authorization import authorize, is_authorized
from infra.pipeline_state_repository import (
    PipelineStateRepository,
    StateCursorError,
    StateOverflowError,
)
from infra.repositories import PipelineRepository

from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import MediaLakeError, NotFoundError
from shared_utilities.pagination import decode_cursor, encode_cursor

logger = Logger(child=True)
tracer = Tracer()

SCOPES: tuple[str, ...] = (
    keys.SCOPE_PIPELINE,
    keys.SCOPE_STEP,
    keys.SCOPE_EXECUTION,
    keys.SCOPE_TRIGGER,
)
#: ``ns`` query values: the deployed namespace (default) or the test namespace.
NS_DEPLOYED, NS_TEST = "deployed", "test"
MIN_LIMIT, MAX_LIMIT, DEFAULT_LIMIT = 1, 100, 25
#: The document route never returns a value larger than this.
MAX_VALUE_BYTES = 1024 * 1024
#: Trigger rows are ``TS#{trigger_instance_id}#{asset_id}``; their API name is the rest.
_TRIGGER_SK_PREFIX = "TS#"
#: Node instance ids and execution ids never contain ``#``.
_MAX_ID_CHARS = 256

# Error codes. PIPE_-prefixed like every pipelines code, so the frontend attributes them
# to the pipelines service by prefix; they are not in the generated platform catalog.


class StateScopeInvalidError(MediaLakeError):
    """Unknown state scope (400)."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(
            message, error_code="PIPE_STATE_SCOPE_INVALID", status_code=400, field=field
        )


class StateAddressInvalidError(MediaLakeError):
    """A state scope's instance id, execution id, name or namespace is missing or invalid (400)."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(
            message, error_code="PIPE_STATE_ADDRESS_INVALID", status_code=400, field=field
        )


class StateLimitInvalidError(MediaLakeError):
    """State listing limit outside 1-100 (400)."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(
            message, error_code="PIPE_STATE_LIMIT_INVALID", status_code=400, field=field
        )


class StateCursorInvalidError(MediaLakeError):
    """State cursor does not decode or leaves the addressed pipeline and scope (400)."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(
            message, error_code="PIPE_STATE_CURSOR_INVALID", status_code=400, field=field
        )


class StateDocumentNotFoundError(MediaLakeError):
    """State document absent or expired (404)."""

    def __init__(self, name: str) -> None:
        super().__init__(
            f"State document {name!r} not found",
            error_code="PIPE_STATE_DOCUMENT_NOT_FOUND",
            status_code=404,
        )


class StateOverflowUnreadableError(MediaLakeError):
    """State document's overflowed body is missing, corrupt or outside its prefix (503).

    Never reported as "not found": the row exists, its body did not read.
    """

    def __init__(self) -> None:
        super().__init__(
            "The state document's stored body could not be read",
            error_code="PIPE_STATE_OVERFLOW_UNREADABLE",
            status_code=503,
        )


# ---------------------------------------------------------------------------
# Lazy singletons — dependency-injectable for tests
# ---------------------------------------------------------------------------

_pipe_repository: PipelineRepository | None = None
_state_repository: PipelineStateRepository | None = None


def _get_pipe_repository() -> PipelineRepository:
    global _pipe_repository  # noqa: PLW0603
    if _pipe_repository is None:
        _pipe_repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _pipe_repository


def _get_state_repository() -> PipelineStateRepository:
    global _state_repository  # noqa: PLW0603
    if _state_repository is None:
        _state_repository = PipelineStateRepository(
            os.environ.get("TRIGGER_STATE_TABLE", ""),
            bucket=os.environ.get("PIPELINE_DATA_BUCKET", ""),
        )
    return _state_repository


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def _num(value: Any) -> int:
    if isinstance(value, Decimal):
        return int(value)
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _plain(value: Any) -> Any:
    """DynamoDB numbers back to ints/floats, recursively."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _expires_at(item: dict[str, Any]) -> int | None:
    ttl = item.get("ttl")
    return _num(ttl) if ttl is not None else None


def resolve_addressing(pipeline: Any, ns: str) -> tuple[str, int] | None:
    """``(ns, partitions)`` to read, or ``None`` when the pipeline keeps no state.

    The deployed namespace and shard count come from the resource manifest (what
    the deployed role is granted and the deployed nodes write); a pipeline never
    deployed with state falls back to its definition. ``test`` reads ``t{epoch}``
    with the definition's values, as the test path compiles them.
    """
    if ns not in (NS_DEPLOYED, NS_TEST):
        raise StateAddressInvalidError("ns must be 'deployed' or 'test'", field="ns")
    configuration = getattr(pipeline, "configuration", None)
    settings = getattr(configuration, "settings", None) if configuration else None
    defined = getattr(settings, "state", None) if settings else None
    if ns == NS_DEPLOYED:
        manifest = getattr(pipeline, "resource_manifest", None)
        epoch, partitions = (
            ResourceManifest.from_dict(manifest).deployed_state if manifest else (0, 0)
        )
        if epoch > 0 and partitions > 0:
            return keys.namespace(epoch), partitions
    if defined is None:
        return None
    return keys.namespace(defined.epoch, test=ns == NS_TEST), defined.partitions


def _check_limit(limit: int) -> None:
    if not MIN_LIMIT <= limit <= MAX_LIMIT:
        raise StateLimitInvalidError(
            f"limit must be from {MIN_LIMIT} to {MAX_LIMIT}", field="limit"
        )


def _check_id(value: str, field: str) -> None:
    if not value or len(value) > _MAX_ID_CHARS or "#" in value or "/" in value:
        raise StateAddressInvalidError(f"{field} is missing or invalid", field=field)


def check_address(scope: str, instance_id: str, execution_id: str) -> None:
    """400 for an unknown scope or a scope missing its id."""
    if scope not in SCOPES:
        raise StateScopeInvalidError(f"scope must be one of {', '.join(SCOPES)}", field="scope")
    if scope == keys.SCOPE_STEP:
        _check_id(instance_id, "instanceId")
    if scope == keys.SCOPE_EXECUTION:
        _check_id(execution_id, "executionId")


#: An encoded group as the group listing returns it: the sentinel ``_`` of an
#: ungrouped pipeline, a hashed ``~…`` value, or a raw value.
_GK = re.compile(r"^(_|~[a-z2-7]{26}|[A-Za-z0-9._:-]{1,128})$")


def resolve_gk(group: str, gk: str) -> str:
    """The encoded group to address: ``gk`` as listed, else ``group`` (raw) encoded.

    Addressing by ``gk`` is what reaches the sentinel group ``_`` of an ungrouped
    pipeline (its raw value is empty) and a hashed group whose raw value the
    caller only knows from the listing. Empty when neither is given.
    """
    if gk:
        if not _GK.match(gk):
            raise StateAddressInvalidError("gk is not an encoded state group", field="gk")
        return gk
    return keys.encode_group(group) if group else ""


def _decode(token: str) -> dict[str, Any]:
    try:
        decoded = decode_cursor(token)
    except ValueError as exc:
        raise StateCursorInvalidError("cursor does not decode", field="cursor") from exc
    if not isinstance(decoded, dict):
        raise StateCursorInvalidError("cursor does not decode", field="cursor")
    return decoded


def decode_group_cursor(token: str | None, partitions: int) -> dict[str, Any] | None:
    """A ``{shard, after_gk}`` group-list cursor, checked against the pipeline."""
    if not token:
        return None
    decoded = _decode(token)
    shard, after_gk = decoded.get("shard"), decoded.get("after_gk", "")
    if (
        set(decoded) - {"shard", "after_gk"}
        or isinstance(shard, bool)
        or not isinstance(shard, int)
        or not 0 <= shard < partitions
        or not isinstance(after_gk, str)
        or "#" in after_gk
    ):
        raise StateCursorInvalidError(
            "cursor does not belong to this pipeline's state", field="cursor"
        )
    return {"shard": shard, "after_gk": after_gk}


def decode_row_cursor(token: str | None, *, pk: str, sk_prefix: str) -> dict[str, Any] | None:
    """A ``LastEvaluatedKey`` cursor that must stay inside ``(pk, sk_prefix…)``."""
    if not token:
        return None
    decoded = _decode(token)
    if (
        set(decoded) != {"PK", "SK"}
        or decoded.get("PK") != pk
        or not str(decoded.get("SK", "")).startswith(sk_prefix)
    ):
        raise StateCursorInvalidError(
            "cursor does not belong to this pipeline's state", field="cursor"
        )
    return {"PK": decoded["PK"], "SK": decoded["SK"]}


def document_name_of(item: dict[str, Any], sk_prefix: str) -> str:
    if item.get("name"):
        return str(item["name"])
    sk = str(item.get("SK", ""))
    return sk[len(sk_prefix) :] if sk.startswith(sk_prefix) else sk


def summarize(item: dict[str, Any], scope: str, sk_prefix: str) -> dict[str, Any]:
    """The listing shape of one row. Never carries a document's value."""
    if scope == keys.SCOPE_TRIGGER:
        return {
            "name": document_name_of(item, sk_prefix),
            "status": item.get("status"),
            "revision": _num(item.get("revision")),
            "updated_at": item.get("updated_at"),
            "expires_at": _expires_at(item),
        }
    return {
        "name": document_name_of(item, sk_prefix),
        "group": item.get("group"),
        "kind": item.get("kind") or "doc",
        "revision": _num(item.get("revision")),
        "size_bytes": _num(item.get("doc_bytes")),
        "overflow": bool(item.get("overflow_uri")),
        "sensitive": bool(item.get("sensitive")),
        "writer": _plain(item.get("writer") or {}),
        "updated_at": item.get("updated_at"),
        "expires_at": _expires_at(item),
    }


def in_overflow_scope(uri: str, *, bucket: str, tenant_id: str, pipeline_id: str) -> bool:
    """True when ``uri`` is inside this pipeline's own overflow prefix.

    The row is trusted input, but this route must not become a way to read an
    arbitrary object by writing a URI into a row; ``..`` is refused outright.
    """
    if not uri.startswith("s3://"):
        return False
    uri_bucket, _, key = uri[len("s3://") :].partition("/")
    if (bucket and uri_bucket != bucket) or ".." in key:
        return False
    return key.startswith(keys.overflow_prefix(tenant_id, pipeline_id))


def _trigger_value(item: dict[str, Any]) -> dict[str, Any]:
    skip = {"PK", "SK", "open_pk", "open_sk", "tenant_id", "ttl", "revision", "updated_at"}
    return {k: _plain(v) for k, v in item.items() if k not in skip}


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


def _load_pipeline(pipeline_id: str) -> tuple[Any, str]:
    ctx = get_current_context()
    pipeline = _get_pipe_repository().get(ctx.tenant_id, pipeline_id)
    if pipeline is None:
        raise NotFoundError(f"Pipeline {pipeline_id} not found")
    authorize("view", pipeline)
    return pipeline, ctx.tenant_id


def _empty(scope: str) -> Any:
    return json_response(
        data={"state_enabled": False, "scope": scope, "items": [], "next_cursor": None}
    )


def register_pipeline_state_routes(app: APIGatewayRestResolver) -> None:
    """Register the two read-only pipeline state routes."""

    @app.get("/pipelines/<pipelineId>/state")
    @tracer.capture_method
    def list_pipeline_state(
        pipelineId: str,
        scope: str = Query(default=""),
        group: str = Query(default=""),
        gk: str = Query(default=""),
        instanceId: str = Query(default=""),
        executionId: str = Query(default=""),
        ns: str = Query(default=NS_DEPLOYED),
        prefix: str = Query(default=""),
        limit: int = Query(default=DEFAULT_LIMIT),
        cursor: str = Query(default=""),
    ):
        """Summaries of a scope's groups or documents; never a value."""
        check_address(scope, instanceId, executionId)
        _check_limit(limit)
        pipeline, tenant_id = _load_pipeline(pipelineId)
        addressing = resolve_addressing(pipeline, ns)
        if addressing is None and scope == keys.SCOPE_TRIGGER:
            addressing = ("", 1)  # trigger rows exist with or without settings.state
        if addressing is None:
            return _empty(scope)
        namespace, partitions = addressing
        repo = _get_state_repository()

        encoded = resolve_gk(group, gk)
        if scope in (keys.SCOPE_PIPELINE, keys.SCOPE_STEP) and not encoded:
            groups, next_cursor = repo.list_groups(
                tenant_id,
                pipelineId,
                partitions=partitions,
                scope=scope,
                ns=namespace,
                instance_id=instanceId,
                limit=limit,
                cursor=decode_group_cursor(cursor, partitions),
            )
            return json_response(
                data={
                    "state_enabled": True,
                    "scope": scope,
                    "ns": namespace,
                    "partitions": partitions,
                    "groups": [
                        {
                            "group": g.group,
                            "gk": g.gk,
                            "documents": g.documents,
                            "updated_at": g.updated_at,
                        }
                        for g in groups
                    ],
                    "next_cursor": encode_cursor(next_cursor),
                }
            )

        pk, sk_prefix = repo.address(
            tenant_id,
            pipelineId,
            partitions=partitions,
            scope=scope,
            ns=namespace,
            gk=encoded,
            instance_id=instanceId,
            execution_id=executionId,
        )
        start = decode_row_cursor(cursor, pk=pk, sk_prefix=sk_prefix)
        try:
            items, last = repo.list_documents(
                tenant_id,
                pipelineId,
                partitions=partitions,
                scope=scope,
                ns=namespace,
                gk=encoded,
                instance_id=instanceId,
                execution_id=executionId,
                prefix=prefix,
                limit=limit,
                exclusive_start_key=start,
            )
        except StateCursorError as exc:
            raise StateCursorInvalidError(str(exc), field="cursor") from exc
        next_key = {"PK": last["PK"], "SK": last["SK"]} if last else None
        return json_response(
            data={
                "state_enabled": True,
                "scope": scope,
                "ns": namespace,
                "partitions": partitions,
                "group": group or None,
                "gk": encoded or None,
                "items": [summarize(i, scope, sk_prefix) for i in items],
                "next_cursor": encode_cursor(next_key),
            }
        )

    @app.get("/pipelines/<pipelineId>/state/document")
    @tracer.capture_method
    def get_pipeline_state_document(
        pipelineId: str,
        scope: str = Query(default=""),
        name: str = Query(default=""),
        group: str = Query(default=""),
        gk: str = Query(default=""),
        instanceId: str = Query(default=""),
        executionId: str = Query(default=""),
        ns: str = Query(default=NS_DEPLOYED),
    ):
        """One document's value, redacted or truncated as the rules say."""
        check_address(scope, instanceId, executionId)
        if scope == keys.SCOPE_TRIGGER:
            if not name or "/" in name or len(name) > 2 * _MAX_ID_CHARS:
                raise StateAddressInvalidError("name is missing or invalid", field="name")
        elif not keys.DOCUMENT_NAME.match(name or ""):
            raise StateAddressInvalidError("name is missing or invalid", field="name")
        pipeline, tenant_id = _load_pipeline(pipelineId)
        addressing = resolve_addressing(pipeline, ns)
        if addressing is None and scope == keys.SCOPE_TRIGGER:
            addressing = ("", 1)
        if addressing is None:
            raise StateDocumentNotFoundError(name)
        namespace, partitions = addressing
        repo = _get_state_repository()
        item = repo.get_document(
            tenant_id,
            pipelineId,
            partitions=partitions,
            scope=scope,
            ns=namespace,
            name=name,
            gk=resolve_gk(group, gk) or keys.SENTINEL_GROUP,
            instance_id=instanceId,
            execution_id=executionId,
            trigger_sk=f"{_TRIGGER_SK_PREFIX}{name}",
        )
        if item is None:
            raise StateDocumentNotFoundError(name)

        if scope == keys.SCOPE_TRIGGER:
            return json_response(
                data={
                    "name": name,
                    "value": _trigger_value(item),
                    "revision": _num(item.get("revision")),
                    "updated_at": item.get("updated_at"),
                    "expires_at": _expires_at(item),
                    "redacted": False,
                    "truncated": False,
                },
                preserve_keys={"value"},
            )

        size = _num(item.get("doc_bytes"))
        sensitive = bool(item.get("sensitive"))
        body: dict[str, Any] = {
            "name": name,
            "group": item.get("group"),
            "kind": item.get("kind") or "doc",
            "revision": _num(item.get("revision")),
            "size_bytes": size,
            "overflow": bool(item.get("overflow_uri")),
            "sensitive": sensitive,
            "writer": _plain(item.get("writer") or {}),
            "updated_at": item.get("updated_at"),
            "expires_at": _expires_at(item),
            "value": None,
            "redacted": False,
            "truncated": False,
        }
        if sensitive and not is_authorized("edit", pipeline):
            body["redacted"] = True
        elif size > MAX_VALUE_BYTES:
            body["truncated"] = True
        elif item.get("overflow_uri"):
            if not in_overflow_scope(
                str(item["overflow_uri"]),
                bucket=os.environ.get("PIPELINE_DATA_BUCKET", ""),
                tenant_id=tenant_id,
                pipeline_id=pipelineId,
            ):
                logger.error(
                    "State overflow uri outside the pipeline's prefix",
                    extra={"pipeline_id": pipelineId, "scope": scope},
                )
                raise StateOverflowUnreadableError()
            try:
                body["value"] = repo.read_overflow(
                    str(item["overflow_uri"]), str(item.get("doc_sha256") or "")
                )
            except StateOverflowError as exc:
                logger.warning(
                    "State overflow body unreadable",
                    extra={"pipeline_id": pipelineId, "scope": scope, "error": str(exc)},
                )
                raise StateOverflowUnreadableError() from exc
        else:
            body["value"] = json.loads(item.get("doc") or "{}")
        logger.info(
            "State document served",
            extra={
                "pipeline_id": pipelineId,
                "scope": scope,
                "redacted": body["redacted"],
                "truncated": body["truncated"],
            },
        )
        return json_response(data=body, preserve_keys={"value"})

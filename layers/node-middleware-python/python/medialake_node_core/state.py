"""``ctx.state`` — the pipeline state store (spec pipeline-state-live-entities).

A node that declares a manifest ``state`` block keeps documents across runs in the
``pipeline-trigger-state`` table, in its own pipeline's partitions:

* ``ctx.state.pipeline`` — documents shared by the pipeline's steps, by **slot**
  (mapped to a document name at compile time), in the run's group;
* ``ctx.state.step`` — this node instance's private carry, in the run's group;
* ``ctx.state.execution`` — documents shared by the steps of this execution;
* ``ctx.state.trigger`` — a read of the pipeline's compound-trigger rows.

Everything the store needs is compiled into the node's context (``context.state``)
at deploy: the table, the tenant and pipeline ids that are the ONLY source of key
values, the shard count, the namespace, the TTL and size of each enabled scope, the
slots and their access. The run's group comes from ``context.state_group``.

Concurrency is an optimistic revision on every write (``put`` with
``expected_revision``; ``update`` re-reads and re-applies a pure function on
conflict); counters use ``increment``, which never conflicts. Documents over
128 KiB are written to S3 under ``pipeline-state/{t}/{p}/`` and the row points at
them. A state failure never falls back to "absent": it raises.

Keys are built exactly as ``backend/src/pipelines/domain/state_keys.py`` builds them;
``contracts/pipeline-state/key-vectors.json`` pins both, and the JS peer
(``node_middleware/state.ts``).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from medialake_node_core.errors import NodePermanentError

__all__ = [
    "DELETE",
    "NO_CHANGE",
    "StateAccessDenied",
    "StateConflictExhausted",
    "StateDocument",
    "StateGroupRequired",
    "StateKindMismatch",
    "StateNotEnabled",
    "StateRevisionConflict",
    "StateStore",
    "StateTooLarge",
    "StateUnavailable",
    "encode_group",
    "shard_for",
    "state_key",
]

# ---------------------------------------------------------------------------
# Keys — byte-identical to backend/src/pipelines/domain/state_keys.py
# ---------------------------------------------------------------------------

SENTINEL_GROUP = "_"
_RAW_GROUP = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
DOCUMENT_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_COUNTER_FIELD = re.compile(r"^[A-Za-z0-9_]{1,64}$")
INLINE_THRESHOLD_BYTES = 128 * 1024
MAX_UPDATE_ATTEMPTS = 20
MAX_LIST_LIMIT = 100
MAX_RECORDED_WRITES = 20
_AFTER_GROUP = "~"
_HIGH = "\x7f"
_COUNTER_PREFIX = "cnt_"


def encode_group(raw: str) -> str:
    """The encoded group ``gk`` (raw when it is safe, else ``~`` + 26 base32 chars)."""
    if raw == "":
        return SENTINEL_GROUP
    if raw != SENTINEL_GROUP and _RAW_GROUP.fullmatch(raw):
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    return "~" + base64.b32encode(digest).decode("ascii").rstrip("=").lower()[:26]


def shard_for(value: str, partitions: int) -> int:
    return hashlib.sha256(value.encode("utf-8")).digest()[0] % partitions


def _state_pk(tenant_id: str, pipeline_id: str, shard: int) -> str:
    return f"TENANT#{tenant_id}#PIPE#{pipeline_id}#STATE#{shard}"


def _trigger_pk(tenant_id: str, pipeline_id: str) -> str:
    return f"TENANT#{tenant_id}#PIPE#{pipeline_id}#TRIG"


def _doc_prefix(scope: str, ns: str, gk: str, instance_id: str, execution_id: str) -> str:
    if scope == "pipeline":
        return f"PS#{ns}#G#{gk}#N#"
    if scope == "step":
        return f"SS#{ns}#I#{instance_id}#G#{gk}#N#"
    return f"XS#{execution_id}#N#"


def state_key(
    *,
    tenant_id: str,
    pipeline_id: str,
    partitions: int,
    scope: str,
    ns: str,
    gk: str = SENTINEL_GROUP,
    instance_id: str = "",
    execution_id: str = "",
    name: str,
) -> dict[str, str]:
    """``{PK, SK}`` of one document."""
    shard = shard_for(execution_id if scope == "execution" else gk, partitions)
    return {
        "PK": _state_pk(tenant_id, pipeline_id, shard),
        "SK": _doc_prefix(scope, ns, gk, instance_id, execution_id) + name,
    }


def overflow_key(
    tenant_id: str, pipeline_id: str, scope: str, sk: str, revision: int, nonce: str
) -> str:
    h = hashlib.sha256(sk.encode("utf-8")).hexdigest()[:32]
    return f"pipeline-state/{tenant_id}/{pipeline_id}/{scope}/{h}/{int(revision)}-{nonce}.json"


# ---------------------------------------------------------------------------
# Errors (contracts/errors/error-classes.json aliases)
# ---------------------------------------------------------------------------


class StateRevisionConflict(Exception):  # noqa: N818 — contract names (error-classes.json)
    """``put``/``delete`` found another revision. Catch it; escaping, it is retried."""

    def __init__(self, scope: str, name: str, expected: int, found: int | None) -> None:
        super().__init__(
            f"{scope} state document {name!r}: expected revision {expected}, found {found}"
        )
        self.scope, self.name, self.expected, self.found = scope, name, expected, found


class StateConflictExhausted(Exception):  # noqa: N818 — contract names (error-classes.json)
    """``update`` ran out of attempts against concurrent writers (retried as throttled)."""


class StateAccessDenied(Exception):  # noqa: N818 — contract names (error-classes.json)
    """An undeclared scope or slot, a write to a read slot, or a tenant mismatch."""


class StateGroupRequired(Exception):  # noqa: N818 — contract names (error-classes.json)
    """A default-group call on a groupless start of a grouped pipeline."""


class StateNotEnabled(Exception):  # noqa: N818 — contract names (error-classes.json)
    """The pipeline has no ``settings.state`` (or the node declares no state)."""


class StateTooLarge(Exception):  # noqa: N818 — contract names (error-classes.json)
    """The serialized value exceeds the scope's ``maxDocumentBytes``."""


class StateKindMismatch(Exception):  # noqa: N818 — contract names (error-classes.json)
    """``put`` on a counter document, or ``increment`` on a JSON document."""


class StateUnavailable(Exception):  # noqa: N818 — contract names (error-classes.json)
    """DynamoDB throttling or 5xx, S3 5xx, a missing or corrupt overflow body (retried)."""


class _Sentinel:
    def __init__(self, name: str) -> None:
        self._name = name

    def __repr__(self) -> str:
        return self._name


#: Returned by an ``update`` function: leave the document as it is.
NO_CHANGE = _Sentinel("NO_CHANGE")
#: Returned by an ``update`` function: delete the document.
DELETE = _Sentinel("DELETE")


@dataclass
class StateDocument:
    """One document as read or written."""

    name: str
    value: dict[str, Any]
    revision: int
    updated_at: str = ""
    size_bytes: int = 0
    writer: dict[str, Any] = field(default_factory=dict)
    kind: str = "doc"
    expires_at: int = 0


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


_WIRE_TYPES = frozenset({"S", "N", "B", "SS", "NS", "BS", "M", "L", "NULL", "BOOL"})


def _conflict_item(exc: BaseException) -> dict[str, Any]:
    """The row a failed condition returned (``ReturnValuesOnConditionCheckFailure``).

    The resource API deserializes successful responses only; the error's ``Item`` is
    still in the wire format (``{"revision": {"N": "1"}}``), so it is decoded here.
    """
    raw = (getattr(exc, "response", None) or {}).get("Item") or {}
    if not isinstance(raw, dict):
        return {}
    from boto3.dynamodb.types import TypeDeserializer

    deserializer = TypeDeserializer()
    decoded = {
        k: deserializer.deserialize(v)
        if isinstance(v, dict) and len(v) == 1 and next(iter(v)) in _WIRE_TYPES
        else v
        for k, v in raw.items()
    }
    return _plain(decoded)


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str((response.get("Error") or {}).get("Code") or "")
    return ""


_THROTTLE_CODES = frozenset(
    {
        "ProvisionedThroughputExceededException",
        "ThrottlingException",
        "RequestLimitExceeded",
        "TransactionConflictException",
        "InternalServerError",
        "ServiceUnavailable",
        "SlowDown",
        "InternalError",
    }
)
#: The DynamoDB answers that mean the partition or the table refused the request rate
#: (``PipelineStateThrottled``). On-demand tables answer ``ThrottlingException`` when a
#: request would pass their maximum throughput and ``RequestLimitExceeded`` at the
#: account limit, as well as ``ProvisionedThroughputExceededException`` for a hot
#: partition; capacity is measured on all three.
_THROTTLED_METRIC_CODES = frozenset(
    {"ProvisionedThroughputExceededException", "ThrottlingException", "RequestLimitExceeded"}
)
_ACCESS_DENIED_CODES = frozenset({"AccessDenied", "AccessDeniedException"})


def _encode_cursor(value: dict[str, Any] | None) -> str | None:
    if not value:
        return None
    raw = json.dumps(_plain(value), separators=(",", ":"), sort_keys=True)
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def _decode_cursor(cursor: str | None) -> dict[str, Any] | None:
    if not cursor:
        return None
    try:
        value = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
    except (ValueError, TypeError) as exc:
        raise StateAccessDenied("state cursor does not decode") from exc
    if not isinstance(value, dict):
        raise StateAccessDenied("state cursor does not decode")
    return value


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------


class StateStore:
    """``ctx.state``. Clients are created lazily on the first call that needs one."""

    def __init__(
        self,
        block: dict[str, Any] | None,
        *,
        run_group: str = "",
        ctx_tenant_id: str = "",
        execution_id: str = "",
        instance_id: str = "",
        node_id: str = "",
        version: str = "",
        node_run_id: str = "",
        subject_asset_ids: list[str] | None = None,
        trigger_instance_ids: list[str] | None = None,
        logger: Any = None,
        table: Any = None,
        s3_client: Any = None,
    ) -> None:
        self._block = block if isinstance(block, dict) and block else None
        self._run_group = str(run_group or "")
        self._ctx_tenant_id = ctx_tenant_id
        self._execution_id = execution_id
        self._instance_id = instance_id
        self._writer = {
            "node_id": node_id,
            "version": version,
            "instance_id": instance_id,
            "execution_id": execution_id,
            "node_run_id": node_run_id,
        }
        self._nonce = node_run_id or uuid.uuid4().hex
        self._subject_asset_ids = list(subject_asset_ids or [])
        self._trigger_instance_ids = list(trigger_instance_ids or [])
        self._logger = logger
        self._table_override = table
        self._table: Any = table
        self._s3_override = s3_client
        self._s3: Any = s3_client
        #: Writes this run made, reported on NodeRunCompleted (``state_writes``).
        self.writes: list[dict[str, Any]] = []
        self.writes_truncated = False
        #: Counters for the run's EMF metrics (``PipelineState*``).
        self.counters: dict[str, int] = {}
        #: ``SK -> revision`` of rows a read reported absent (see ``StateScope``).
        self._hidden: dict[str, int] = {}

    # -- scopes ------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return self._block is not None

    def pipeline(self, group: str | None = None) -> StateScope:
        """Pipeline-scope documents of the run's group, or of ``group``."""
        self._check("pipeline")
        return StateScope(self, "pipeline", self._group(group))

    def step(self, group: str | None = None) -> StateScope:
        """This node instance's private documents in the run's group, or ``group``."""
        self._check("step")
        return StateScope(self, "step", self._group(group))

    def execution(self) -> StateScope:
        """Documents shared by the steps of this execution (no group)."""
        self._check("execution")
        return StateScope(self, "execution", "")

    def trigger(self) -> TriggerStateReader:
        """A read-only view of the pipeline's compound-trigger rows."""
        block = self._require_block()
        if not block.get("trigger"):
            raise StateAccessDenied("this node does not declare state.trigger")
        return TriggerStateReader(self)

    def pipeline_groups(
        self, limit: int = 100, cursor: str | None = None
    ) -> tuple[list[dict[str, Any]], str | None]:
        """The groups of the pipeline scope, ``limit`` groups per page."""
        self._check("pipeline")
        return self._list_groups(f"PS#{self._block['ns']}#G#", limit, cursor)  # type: ignore[index]

    # -- checks ------------------------------------------------------------

    def _require_block(self) -> dict[str, Any]:
        if self._block is None:
            raise StateNotEnabled(
                "pipeline state is not enabled: the pipeline has no settings.state, or this "
                "node's manifest declares no state block"
            )
        if self._ctx_tenant_id and self._ctx_tenant_id != self._block.get("tenant_id"):
            raise StateAccessDenied(
                "the run's tenant differs from the pipeline's compiled tenant; state is "
                "refused rather than keyed under another tenant"
            )
        return self._block

    def _check(self, scope: str) -> None:
        block = self._require_block()
        if scope == "pipeline":
            if not block.get("slots"):
                raise StateAccessDenied("this node declares no state.pipeline slots")
        elif not block.get(scope):
            raise StateAccessDenied(f"this node does not declare state.{scope}")
        if scope not in (block.get("scopes") or {}):
            raise StateAccessDenied(f"settings.state.scopes does not enable the {scope} scope")

    def _group(self, group: str | None) -> str:
        if group is not None:
            if not isinstance(group, str) or not group:
                raise StateAccessDenied("an explicit state group must be a non-empty string")
            return group
        if self._run_group:
            return self._run_group
        if self._block and self._block.get("grouped"):
            raise StateGroupRequired(
                "this run has no state group (its start origin is groupless); pass group= "
                "to address a group explicitly"
            )
        return ""

    # -- clients -----------------------------------------------------------

    def _dynamo(self) -> Any:
        if self._table is None:
            import boto3

            self._table = boto3.resource("dynamodb").Table(self._block["table"])  # type: ignore[index]
        return self._table

    def _s3c(self) -> Any:
        if self._s3 is None:
            import boto3

            self._s3 = boto3.client("s3")
        return self._s3

    def _call(self, op: Callable[..., Any], **kwargs: Any) -> Any:
        """One AWS call, with its failures mapped onto the state errors."""
        try:
            return op(**kwargs)
        except Exception as exc:
            code = _error_code(exc)
            if code in _THROTTLE_CODES or code.startswith("5"):
                if code in _THROTTLED_METRIC_CODES:
                    self._count("PipelineStateThrottled")
                raise StateUnavailable(f"state store unavailable: {code}") from exc
            if code in _ACCESS_DENIED_CODES:
                raise NodePermanentError(
                    f"the pipeline role lacks a pipeline-state grant ({code}); redeploy the "
                    "pipeline"
                ) from exc
            raise

    def _count(self, metric: str, value: int = 1) -> None:
        self.counters[metric] = self.counters.get(metric, 0) + value

    def _log(self, level: str, message: str, **extra: Any) -> None:
        if self._logger is not None:
            getattr(self._logger, level)(message, extra=extra)

    def _record_write(self, entry: dict[str, Any]) -> None:
        if len(self.writes) >= MAX_RECORDED_WRITES:
            self.writes_truncated = True
            return
        self.writes.append(entry)

    # -- group listing -----------------------------------------------------

    def _list_groups(
        self, prefix: str, limit: int, cursor: str | None
    ) -> tuple[list[dict[str, Any]], str | None]:
        block = self._block or {}
        limit = max(1, min(MAX_LIST_LIMIT, int(limit)))
        partitions = int(block["partitions"])
        position = _decode_cursor(cursor) or {}
        shard = int(position.get("shard", 0))
        after = str(position.get("after_gk", "") or "")
        if not 0 <= shard < partitions or "#" in after:
            raise StateAccessDenied("state cursor names rows outside this scope")
        now = int(time.time())
        groups: list[dict[str, Any]] = []
        while shard < partitions:
            low = f"{prefix}{after}#{_AFTER_GROUP}" if after else prefix
            kwargs: dict[str, Any] = {
                "KeyConditionExpression": "PK = :pk AND SK BETWEEN :lo AND :hi",
                "ExpressionAttributeValues": {
                    ":pk": _state_pk(block["tenant_id"], block["pipeline_id"], shard),
                    ":lo": low,
                    ":hi": f"{prefix}{_HIGH}",
                },
                "ProjectionExpression": "SK, gk, #g, #t",
                "ExpressionAttributeNames": {"#g": "group", "#t": "ttl"},
                "ConsistentRead": True,
            }
            while True:
                resp = self._call(self._dynamo().query, **kwargs)
                self._count("PipelineStateRead")
                for item in resp.get("Items", []):
                    if item.get("ttl") is not None and int(item["ttl"]) <= now:
                        continue
                    gk = str(item.get("gk") or str(item["SK"])[len(prefix) :].split("#", 1)[0])
                    if groups and groups[-1]["gk"] == gk:
                        groups[-1]["documents"] += 1
                        continue
                    if len(groups) == limit:
                        return groups, _encode_cursor(
                            {"shard": shard, "after_gk": groups[-1]["gk"]}
                        )
                    groups.append({"gk": gk, "group": str(item.get("group") or gk), "documents": 1})
                last = resp.get("LastEvaluatedKey")
                if not last:
                    break
                kwargs["ExclusiveStartKey"] = last
            shard += 1
            after = ""
            if len(groups) == limit:
                more = shard < partitions
                return groups, (_encode_cursor({"shard": shard, "after_gk": ""}) if more else None)
        return groups, None


class StateScope:
    """One scope (and group) of the store: get / put / delete / update / increment / list."""

    def __init__(self, store: StateStore, scope: str, group: str) -> None:
        self._store = store
        self._scope = scope
        self._group = group
        self._gk = encode_group(group) if scope != "execution" else ""
        block = store._block or {}
        self._block = block
        self._limits = (block.get("scopes") or {}).get(scope) or {}
        #: Revisions of rows read as absent (expired, or another step schema
        #: version), kept on the store so the next write from any scope handle still
        #: conditions on the row's real revision.
        self._hidden = store._hidden

    # -- addressing --------------------------------------------------------

    def _document_name(self, name: str, *, write: bool) -> tuple[str, bool]:
        """``(document name, sensitive)`` for a slot (pipeline scope) or a name."""
        if self._scope == "pipeline":
            slot = (self._block.get("slots") or {}).get(name)
            if slot is None:
                raise StateAccessDenied(f"this node declares no state.pipeline slot {name!r}")
            if write and slot.get("access") != "read_write":
                raise StateAccessDenied(f"state.pipeline slot {name!r} is read-only for this node")
            return str(slot.get("name") or name), bool(slot.get("sensitive"))
        declared = self._block.get(self._scope) or {}
        if write and declared.get("access") != "read_write":
            raise StateAccessDenied(f"the {self._scope} state scope is read-only for this node")
        if not isinstance(name, str) or not DOCUMENT_NAME.fullmatch(name):
            raise StateAccessDenied(
                f"{name!r} is not a document name (1-64 of a-z, 0-9, '_' and '-')"
            )
        return name, bool(declared.get("sensitive"))

    def _key(self, document: str) -> dict[str, str]:
        b = self._block
        return state_key(
            tenant_id=b["tenant_id"],
            pipeline_id=b["pipeline_id"],
            partitions=int(b["partitions"]),
            scope=self._scope,
            ns=b["ns"],
            gk=self._gk or SENTINEL_GROUP,
            instance_id=self._store._instance_id,
            execution_id=self._store._execution_id,
            name=document,
        )

    def _prefix(self) -> str:
        return _doc_prefix(
            self._scope,
            self._block["ns"],
            self._gk,
            self._store._instance_id,
            self._store._execution_id,
        )

    def _schema_version(self) -> int:
        return int((self._block.get("step") or {}).get("schema_version") or 1)

    # -- reads -------------------------------------------------------------

    def get(self, name: str) -> StateDocument | None:
        """The document, or ``None`` when absent, expired or (step scope) of another format."""
        document, _sensitive = self._document_name(name, write=False)
        return self._get(document, retry_overflow=True)

    def _get_item(self, key: dict[str, str]) -> dict[str, Any] | None:
        resp = self._store._call(self._store._dynamo().get_item, Key=key, ConsistentRead=True)
        self._store._count("PipelineStateRead")
        return resp.get("Item")

    def _get(self, document: str, *, retry_overflow: bool) -> StateDocument | None:
        key = self._key(document)
        item = self._get_item(key)
        if not item:
            self._hidden.pop(self._key(document)["SK"], None)
            return None
        revision = int(item.get("revision") or 0)
        if item.get("ttl") is not None and int(item["ttl"]) <= int(time.time()):
            self._hidden[key["SK"]] = revision  # TTL deletion lags; expired reads as absent
            return None
        if self._scope == "step" and int(item.get("schema_version") or 1) != self._schema_version():
            self._hidden[key["SK"]] = revision
            self._store._log(
                "warning",
                "StateSchemaReset: a step document of another schema version reads as absent",
                document=document,
                found=int(item.get("schema_version") or 1),
                expected=self._schema_version(),
            )
            return None
        self._hidden.pop(self._key(document)["SK"], None)
        kind = str(item.get("kind") or "doc")
        if kind == "counter":
            value = {
                k[len(_COUNTER_PREFIX) :]: _plain(v)
                for k, v in item.items()
                if k.startswith(_COUNTER_PREFIX)
            }
        elif item.get("overflow_uri"):
            value = self._read_overflow(document, item, retry=retry_overflow)
            if value is None:
                return self._get(document, retry_overflow=False)
        else:
            value = json.loads(item.get("doc") or "{}")
        return StateDocument(
            name=document,
            value=value,
            revision=revision,
            updated_at=str(item.get("updated_at") or ""),
            size_bytes=int(item.get("doc_bytes") or 0),
            writer=_plain(item.get("writer") or {}),
            kind=kind,
            expires_at=int(item.get("ttl") or 0),
        )

    def _read_overflow(
        self, document: str, item: dict[str, Any], *, retry: bool
    ) -> dict[str, Any] | None:
        """The overflow body; ``None`` asks the caller to re-read the row once."""
        uri = str(item["overflow_uri"])
        bucket, _, key = uri[len("s3://") :].partition("/")
        try:
            body = self._store._s3c().get_object(Bucket=bucket, Key=key)["Body"].read()
        except Exception as exc:
            code = _error_code(exc)
            if code in ("NoSuchKey", "404", *_ACCESS_DENIED_CODES):
                if retry:
                    # A newer revision replaced the body between our two reads.
                    return None
                if code in _ACCESS_DENIED_CODES:
                    raise NodePermanentError(
                        "the pipeline role cannot read its state overflow prefix; redeploy"
                    ) from exc
                raise StateUnavailable(f"state overflow body for {document!r} is missing") from exc
            if code.startswith("5") or code in _THROTTLE_CODES:
                raise StateUnavailable(f"state overflow read failed: {code}") from exc
            raise
        if hashlib.sha256(body).hexdigest() != str(item.get("doc_sha256") or ""):
            self._store._log("error", "State overflow body fails its checksum", document=document)
            raise StateUnavailable(f"state overflow body for {document!r} fails its checksum")
        value = json.loads(body)
        return value if isinstance(value, dict) else {}

    def list(
        self, prefix: str = "", limit: int = 100, cursor: str | None = None
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Document names, revisions and sizes in this scope and group (names, not slots)."""
        limit = max(1, min(MAX_LIST_LIMIT, int(limit)))
        base = self._prefix()
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {
                ":pk": self._key("x")["PK"],
                ":p": base + prefix,
            },
            "ProjectionExpression": "PK, SK, revision, doc_bytes, updated_at, kind, #t",
            "ExpressionAttributeNames": {"#t": "ttl"},
            "ConsistentRead": True,
            "Limit": limit,
        }
        start = _decode_cursor(cursor)
        if start:
            if start.get("PK") != kwargs["ExpressionAttributeValues"][":pk"] or not str(
                start.get("SK", "")
            ).startswith(base):
                raise StateAccessDenied("state cursor names rows outside this scope")
            kwargs["ExclusiveStartKey"] = start
        resp = self._store._call(self._store._dynamo().query, **kwargs)
        self._store._count("PipelineStateRead")
        now = int(time.time())
        entries = [
            {
                "name": str(i["SK"])[len(base) :],
                "revision": int(i.get("revision") or 0),
                "size_bytes": int(i.get("doc_bytes") or 0),
                "updated_at": str(i.get("updated_at") or ""),
                "kind": str(i.get("kind") or "doc"),
            }
            for i in resp.get("Items", [])
            if i.get("ttl") is None or int(i["ttl"]) > now
        ]
        return entries, _encode_cursor(resp.get("LastEvaluatedKey"))

    # -- writes ------------------------------------------------------------

    def _ttl(self) -> int:
        return int(time.time()) + int(self._limits.get("ttl_days") or 1) * 86_400

    def _base_item(self, document: str, key: dict[str, str], sensitive: bool) -> dict[str, Any]:
        b = self._block
        now = _now_iso()
        item: dict[str, Any] = {
            **key,
            "type": "PIPELINE_STATE",
            "tenant_id": b["tenant_id"],
            "pipeline_id": b["pipeline_id"],
            "scope": self._scope,
            "ns": b["ns"],
            "shard": int(key["PK"].rsplit("#", 1)[-1]),
            "name": document,
            "sensitive": sensitive,
            "writer": dict(self._store._writer),
            "updated_at": now,
            "ttl": self._ttl(),
        }
        if self._scope != "execution":
            item["group"] = self._group
            item["gk"] = self._gk
        if self._scope == "step":
            item["instance_id"] = self._store._instance_id
            item["schema_version"] = self._schema_version()
        if self._scope == "execution":
            item["execution_id"] = self._store._execution_id
        return item

    def put(self, name: str, value: dict[str, Any], *, expected_revision: int) -> StateDocument:
        """Write the whole document at ``expected_revision`` (0 = must not exist)."""
        document, sensitive = self._document_name(name, write=True)
        if not isinstance(value, dict):
            raise TypeError("a state document value must be a JSON object (dict)")
        body = json.dumps(
            value, separators=(",", ":"), sort_keys=True, ensure_ascii=False, default=str
        ).encode("utf-8")
        limit = int(self._limits.get("max_bytes") or 0)
        if limit and len(body) > limit:
            self._store._log(
                "error", "State document too large", document=document, size=len(body), limit=limit
            )
            raise StateTooLarge(f"{document!r} is {len(body)} bytes; the scope allows {limit}")
        key = self._key(document)
        # Writing over a hidden row (expired, or a step row of another schema version)
        # continues its revision, so a reader that saw the old row never sees a reused one.
        base = int(expected_revision) or self._hidden.get(key["SK"], 0)
        new_revision = base + 1
        item = self._base_item(document, key, sensitive)
        item.update(
            {
                "kind": "doc",
                "revision": new_revision,
                "doc_bytes": len(body),
                "doc_sha256": hashlib.sha256(body).hexdigest(),
                "created_at": item["updated_at"],
            }
        )
        overflow_uri = ""
        if len(body) > INLINE_THRESHOLD_BYTES:
            bucket = str(self._block.get("overflow_bucket") or "")
            object_key = overflow_key(
                self._block["tenant_id"],
                self._block["pipeline_id"],
                self._scope,
                key["SK"],
                new_revision,
                self._store._nonce,
            )
            self._store._call(
                self._store._s3c().put_object,
                Bucket=bucket,
                Key=object_key,
                Body=body,
                ContentType="application/json",
                ChecksumSHA256=base64.b64encode(hashlib.sha256(body).digest()).decode("ascii"),
            )
            overflow_uri = f"s3://{bucket}/{object_key}"
            item["overflow_uri"] = overflow_uri
            self._store._count("PipelineStateOverflowWrite")
        else:
            item["doc"] = body.decode("utf-8")
        old = self._conditional_put(document, item, int(expected_revision))
        self._after_write(old, overflow_uri)
        self._store._count("PipelineStateWrite")
        self._store._count("PipelineStateBytesWritten", len(body))
        self._store._record_write(
            {
                "scope": self._scope,
                "name": document,
                "group": self._group,
                "revision": new_revision,
                "size_bytes": len(body),
                "overflow": bool(overflow_uri),
            }
        )
        return StateDocument(
            name=document,
            value=value,
            revision=new_revision,
            updated_at=item["updated_at"],
            size_bytes=len(body),
            writer=dict(self._store._writer),
            expires_at=item["ttl"],
        )

    def _condition(
        self, document: str, expected: int, *, kind_check: bool
    ) -> tuple[str, dict[str, Any]]:
        """The write condition at ``expected`` (0 = must not exist, or a hidden row)."""
        hidden = self._hidden.get(self._key(document)["SK"])
        if expected == 0 and hidden is None:
            return "attribute_not_exists(PK)", {}
        values: dict[str, Any] = {":expected": hidden if expected == 0 else expected}
        if not kind_check:
            return "revision = :expected", values
        values[":doc"] = "doc"
        return "revision = :expected AND (attribute_not_exists(kind) OR kind = :doc)", values

    def _conditional_put(
        self, document: str, item: dict[str, Any], expected: int
    ) -> dict[str, Any] | None:
        """Put; returns the replaced row (``ALL_OLD``) or raises conflict / mismatch."""
        condition, values = self._condition(document, expected, kind_check=True)
        kwargs: dict[str, Any] = {
            "Item": item,
            "ConditionExpression": condition,
            "ReturnValues": "ALL_OLD",
            "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
        }
        if values:
            kwargs["ExpressionAttributeValues"] = values
        try:
            resp = self._store._call(self._store._dynamo().put_item, **kwargs)
        except Exception as exc:
            if _error_code(exc) != "ConditionalCheckFailedException":
                if item.get("overflow_uri"):
                    self._delete_object(str(item["overflow_uri"]))
                raise
            if item.get("overflow_uri"):
                # The loser deletes its own body, so it never overwrites the winner's.
                self._delete_object(str(item["overflow_uri"]))
            found_item = _conflict_item(exc)
            if found_item.get("kind") == "counter":
                raise StateKindMismatch(f"{document!r} is a counter document") from exc
            found = int(found_item["revision"]) if found_item.get("revision") is not None else None
            self._store._count("PipelineStateRevisionConflict")
            self._store._log(
                "info",
                "State revision conflict",
                scope=self._scope,
                document=document,
                expected=expected,
                found=found,
            )
            raise StateRevisionConflict(self._scope, document, expected, found) from exc
        self._hidden.pop(self._key(document)["SK"], None)
        return resp.get("Attributes")

    def _after_write(self, old: dict[str, Any] | None, new_uri: str) -> None:
        """Delete the replaced revision's overflow body (best effort)."""
        previous = str((old or {}).get("overflow_uri") or "")
        if previous and previous != new_uri:
            self._delete_object(previous)

    def _delete_object(self, uri: str) -> None:
        bucket, _, key = uri[len("s3://") :].partition("/")
        try:
            self._store._s3c().delete_object(Bucket=bucket, Key=key)
        except Exception:
            self._store._log("warning", "Could not delete a state overflow body", uri=uri)

    def delete(self, name: str, *, expected_revision: int) -> None:
        """Delete at ``expected_revision``; an absent document with 0 succeeds."""
        document, _sensitive = self._document_name(name, write=True)
        condition, values = self._condition(document, int(expected_revision), kind_check=False)
        kwargs: dict[str, Any] = {
            "Key": self._key(document),
            "ConditionExpression": condition,
            "ReturnValues": "ALL_OLD",
            "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
        }
        if values:
            kwargs["ExpressionAttributeValues"] = values
        try:
            resp = self._store._call(self._store._dynamo().delete_item, **kwargs)
        except Exception as exc:
            if _error_code(exc) != "ConditionalCheckFailedException":
                raise
            found_item = _conflict_item(exc)
            found = int(found_item["revision"]) if found_item.get("revision") is not None else None
            self._store._count("PipelineStateRevisionConflict")
            raise StateRevisionConflict(
                self._scope, document, int(expected_revision), found
            ) from exc
        self._hidden.pop(self._key(document)["SK"], None)
        old = resp.get("Attributes") or {}
        if old.get("overflow_uri"):
            self._delete_object(str(old["overflow_uri"]))
        self._store._count("PipelineStateWrite")
        self._store._record_write(
            {
                "scope": self._scope,
                "name": document,
                "group": self._group,
                "revision": 0,
                "size_bytes": 0,
                "overflow": False,
            }
        )

    def update(
        self,
        name: str,
        fn: Callable[[dict[str, Any] | None], Any],
        *,
        max_attempts: int = 5,
    ) -> StateDocument | None:
        """Read, apply ``fn`` (pure), write at the read revision; re-apply on conflict.

        ``fn`` returns the new value, :data:`NO_CHANGE` or :data:`DELETE`. Returns the
        written document (``None`` after a delete or on an absent ``NO_CHANGE``).
        """
        attempts = max(1, min(MAX_UPDATE_ATTEMPTS, int(max_attempts)))
        for _ in range(attempts):
            current = self.get(name)
            outcome = fn(None if current is None else current.value)
            if outcome is NO_CHANGE:
                return current
            try:
                if outcome is DELETE:
                    if current is not None:
                        self.delete(name, expected_revision=current.revision)
                    return None
                return self.put(
                    name, outcome, expected_revision=0 if current is None else current.revision
                )
            except StateRevisionConflict:
                continue
        self._store._count("PipelineStateConflictExhausted")
        self._store._log(
            "warning", "State update ran out of attempts", document=name, attempts=attempts
        )
        raise StateConflictExhausted(
            f"state document {name!r} kept changing under {attempts} attempts"
        )

    def increment(self, name: str, field_name: str, by: int = 1) -> int:
        """Add ``by`` to a numeric field of a counter document; returns the new value."""
        document, sensitive = self._document_name(name, write=True)
        if not _COUNTER_FIELD.fullmatch(str(field_name)):
            raise StateAccessDenied(f"{field_name!r} is not a counter field name")
        if isinstance(by, bool) or not isinstance(by, int | float):
            raise TypeError("increment 'by' must be a number")
        key = self._key(document)
        base = self._base_item(document, key, sensitive)
        sets = {k: v for k, v in base.items() if k not in ("PK", "SK")}
        names = {f"#a{i}": k for i, k in enumerate(sets)}
        values: dict[str, Any] = {f":a{i}": v for i, v in enumerate(sets.values())}
        set_parts = [f"#a{i} = :a{i}" for i in range(len(sets))]
        names["#kind"] = "kind"
        names["#created"] = "created_at"
        names["#f"] = _COUNTER_PREFIX + str(field_name)
        names["#rev"] = "revision"
        values.update({":counter": "counter", ":by": by, ":one": 1, ":now": base["updated_at"]})
        set_parts += ["#kind = :counter", "#created = if_not_exists(#created, :now)"]
        expression = "SET " + ", ".join(set_parts) + " ADD #f :by, #rev :one"
        try:
            resp = self._store._call(
                self._store._dynamo().update_item,
                Key=key,
                UpdateExpression=expression,
                ConditionExpression="attribute_not_exists(#kind) OR #kind = :counter",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ReturnValues="ALL_NEW",
            )
        except Exception as exc:
            if _error_code(exc) == "ConditionalCheckFailedException":
                raise StateKindMismatch(f"{document!r} is a JSON document, not a counter") from exc
            raise
        attributes = resp.get("Attributes") or {}
        self._store._count("PipelineStateWrite")
        self._store._record_write(
            {
                "scope": self._scope,
                "name": document,
                "group": self._group,
                "revision": int(attributes.get("revision") or 0),
                "size_bytes": 0,
                "overflow": False,
            }
        )
        return _plain(attributes.get(_COUNTER_PREFIX + str(field_name), 0))


class TriggerStateReader:
    """Read-only access to the pipeline's compound-trigger rows (``#TRIG`` partition)."""

    def __init__(self, store: StateStore) -> None:
        self._store = store
        block = store._block or {}
        self._pk = _trigger_pk(block["tenant_id"], block["pipeline_id"])

    def get(
        self, trigger_instance_id: str | None = None, asset_id: str | None = None
    ) -> dict[str, Any] | None:
        """One row; defaults: the pipeline's trigger, the run's subject asset."""
        trigger = trigger_instance_id or next(iter(self._store._trigger_instance_ids), "")
        asset = asset_id or next(iter(self._store._subject_asset_ids), "")
        if not trigger or not asset:
            raise StateAccessDenied("trigger state needs a trigger instance id and an asset id")
        resp = self._store._call(
            self._store._dynamo().get_item,
            Key={"PK": self._pk, "SK": f"TS#{trigger}#{asset}"},
            ConsistentRead=True,
        )
        self._store._count("PipelineStateRead")
        item = resp.get("Item")
        return _plain({k: v for k, v in item.items() if k not in ("PK", "SK")}) if item else None

    def list(
        self, limit: int = 100, cursor: str | None = None
    ) -> tuple[list[dict[str, Any]], str | None]:
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {":pk": self._pk, ":p": "TS#"},
            "ConsistentRead": True,
            "Limit": max(1, min(MAX_LIST_LIMIT, int(limit))),
        }
        start = _decode_cursor(cursor)
        if start:
            if start.get("PK") != self._pk:
                raise StateAccessDenied("state cursor names rows outside this scope")
            kwargs["ExclusiveStartKey"] = start
        resp = self._store._call(self._store._dynamo().query, **kwargs)
        self._store._count("PipelineStateRead")
        rows = [
            _plain({k: v for k, v in item.items() if k not in ("PK", "SK")})
            for item in resp.get("Items", [])
        ]
        return rows, _encode_cursor(resp.get("LastEvaluatedKey"))

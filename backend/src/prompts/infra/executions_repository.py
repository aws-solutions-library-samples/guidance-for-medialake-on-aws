"""Prompt Service executions repository — the high-throughput usage table.

Key patterns:

    Raw execution:   PK=TENANT#{t}#PROMPT#{id}  SK=EXEC#{ts}#{execId}   (TTL 90d)
                     GSI1PK=TENANT#{t}#EXECUTIONS  GSI1SK=TS#{ts}
    Daily rollup:    PK=TENANT#{t}#PROMPT#{id}  SK=USAGE#DAY#{date}     (TTL 400d)
    Tenant rollup:   PK=TENANT#{t}#USAGE        SK=DAY#{date}            (TTL 400d)

Methods take ``tenant_id`` per call so the SQS/Streams workers (which process
arbitrary tenants per record) and the tenant-scoped API path share one adapter.
Rollups exclude ``source == "test"`` executions so ``GET /usage`` is
tokens/latency/counts only and test runs never pollute production stats.

"""

from __future__ import annotations

import base64
import contextlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

_dynamodb = boto3.resource("dynamodb")

RAW_RETENTION_DAYS = 90
_RAW_TTL_DAYS = RAW_RETENTION_DAYS
_ROLLUP_TTL_DAYS = 400


def _epoch_after_days(days: int) -> int:
    return int((datetime.now(UTC) + timedelta(days=days)).timestamp())


class ExecutionsRepository:
    """DynamoDB adapter for the prompt-executions table (records + rollups)."""

    def __init__(self, table_name: str, dynamodb_resource: Any = None) -> None:
        self.table_name = table_name
        self._dynamodb = dynamodb_resource
        self._table = None

    @property
    def table(self) -> Any:
        if self._table is None:
            if self._dynamodb is None:
                self._dynamodb = _dynamodb
            self._table = self._dynamodb.Table(self.table_name)
        return self._table

    @staticmethod
    def _prompt_pk(tenant_id: str, prompt_id: str) -> str:
        return f"TENANT#{tenant_id}#PROMPT#{prompt_id}"

    @staticmethod
    def _tenant_pk(tenant_id: str) -> str:
        return f"TENANT#{tenant_id}#USAGE"

    @staticmethod
    def _encode_cursor(payload: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()

    @staticmethod
    def _decode_cursor(cursor: str) -> dict[str, Any]:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())

    # ----------------------------------------------------------- ingest path
    def put_execution(self, record: dict[str, Any]) -> bool:
        """Idempotently write a raw execution record. Returns False on duplicate."""
        tenant_id = record["tenant_id"]
        prompt_id = record["prompt_id"]
        executed_at = record.get("executed_at") or datetime.now(UTC).isoformat()
        execution_id = record["execution_id"]
        item = {
            "PK": self._prompt_pk(tenant_id, prompt_id),
            "SK": f"EXEC#{executed_at}#{execution_id}",
            "GSI1PK": f"TENANT#{tenant_id}#EXECUTIONS",
            "GSI1SK": f"TS#{executed_at}",
            "ttl": _epoch_after_days(_RAW_TTL_DAYS),
            **_floats_to_decimal(_with_compiled_prompt_as_json(record)),
        }
        try:
            self.table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(SK)",
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            logger.info("Duplicate execution ignored", extra={"execution_id": execution_id})
            return False

    # -------------------------------------------------------- aggregate path
    def apply_rollup(
        self, tenant_id: str, prompt_id: str, day: str, deltas: dict[str, Any]
    ) -> None:
        """Apply atomic ADD deltas to the per-prompt and per-tenant daily rollups."""
        self._apply_one_rollup(
            self._prompt_pk(tenant_id, prompt_id),
            f"USAGE#DAY#{day}",
            tenant_id,
            prompt_id,
            day,
            deltas,
        )
        self._apply_one_rollup(
            self._tenant_pk(tenant_id),
            f"DAY#{day}",
            tenant_id,
            None,
            day,
            deltas,
        )

    def _apply_one_rollup(
        self,
        pk: str,
        sk: str,
        tenant_id: str,
        prompt_id: str | None,
        day: str,
        deltas: dict[str, Any],
    ) -> None:
        key = {"PK": pk, "SK": sk}
        version = str(deltas.get("version", "0"))
        source = str(deltas.get("source", "unknown"))

        # 1. Ensure maps + metadata exist (idempotent).
        init_values: dict[str, Any] = {
            ":empty": {},
            ":day": day,
            ":tid": tenant_id,
            ":ttl": _epoch_after_days(_ROLLUP_TTL_DAYS),
        }
        init_names = {"#date": "date"}
        init_set = (
            "by_version = if_not_exists(by_version, :empty), "
            "by_source = if_not_exists(by_source, :empty), "
            "#date = :day, tenant_id = :tid, #ttl = :ttl"
        )
        init_names["#ttl"] = "ttl"
        if prompt_id is not None:
            init_set += ", prompt_id = :pid"
            init_values[":pid"] = prompt_id
        self.table.update_item(
            Key=key,
            UpdateExpression="SET " + init_set,
            ExpressionAttributeNames=init_names,
            ExpressionAttributeValues=init_values,
        )

        # 2. ADD scalar + map counters atomically.
        self.table.update_item(
            Key=key,
            UpdateExpression=(
                "ADD execution_count :one, success_count :s, failure_count :f, "
                "prompt_tokens :pt, completion_tokens :ct, total_tokens :tt, "
                "latency_ms_sum :lsum, by_version.#v :one, by_source.#src :one"
            ),
            ExpressionAttributeNames={"#v": version, "#src": source},
            ExpressionAttributeValues={
                ":one": 1,
                ":s": int(deltas.get("success", 0)),
                ":f": int(deltas.get("failure", 0)),
                ":pt": int(deltas.get("prompt_tokens", 0)),
                ":ct": int(deltas.get("completion_tokens", 0)),
                ":tt": int(deltas.get("total_tokens", 0)),
                ":lsum": int(deltas.get("latency_ms", 0)),
            },
        )

        # 3. Best-effort max latency.
        new_latency = int(deltas.get("latency_ms", 0))
        with contextlib.suppress(self.table.meta.client.exceptions.ConditionalCheckFailedException):
            self.table.update_item(
                Key=key,
                UpdateExpression="SET latency_ms_max = :l",
                ExpressionAttributeValues={":l": new_latency},
                ConditionExpression="attribute_not_exists(latency_ms_max) OR latency_ms_max < :l",
            )

    # ------------------------------------------------------------- read path
    def get_usage(self, tenant_id: str, prompt_id: str, *, period_days: int = 7) -> dict[str, Any]:
        """Aggregate the daily rollups for a prompt over the trailing period."""
        cutoff = (datetime.now(UTC) - timedelta(days=period_days)).date().isoformat()
        resp = self.table.query(
            KeyConditionExpression="PK = :pk AND SK BETWEEN :lo AND :hi",
            ExpressionAttributeValues={
                ":pk": self._prompt_pk(tenant_id, prompt_id),
                ":lo": f"USAGE#DAY#{cutoff}",
                ":hi": "USAGE#DAY#9999-99-99",
            },
        )
        rollups = resp.get("Items", [])
        return _aggregate_rollups(prompt_id, period_days, rollups)

    def list_executions(
        self,
        tenant_id: str,
        prompt_id: str,
        *,
        page_size: int = 20,
        cursor: str | None = None,
        pipeline_execution_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {
                ":pk": self._prompt_pk(tenant_id, prompt_id),
                ":p": "EXEC#",
            },
            "Limit": page_size,
            "ScanIndexForward": False,
        }
        if pipeline_execution_id:
            # Server-side filter so "which invocation produced this metadata
            # value?" is one call. The reader holds the pipeline execution id (the
            # metadata version records it) but not the invocation id, and a filter
            # keeps the client from paging the whole history to find out.
            kwargs["FilterExpression"] = "pipeline_execution_id = :pe"
            kwargs["ExpressionAttributeValues"][":pe"] = pipeline_execution_id
        if cursor:
            kwargs["ExclusiveStartKey"] = self._decode_cursor(cursor)
        resp = self.table.query(**kwargs)
        items = [_strip_keys(i) for i in resp.get("Items", [])]
        last = resp.get("LastEvaluatedKey")
        next_cursor = self._encode_cursor(last) if last else None
        return items, next_cursor

    def get_execution(
        self, tenant_id: str, prompt_id: str, execution_id: str
    ) -> dict[str, Any] | None:
        """One raw execution record, or None.

        The sort key embeds the timestamp (``EXEC#{ts}#{execId}``) so it cannot be
        rebuilt from the id alone — hence a query on the id suffix rather than a
        get_item. Newest first, because a retried invocation reusing an id should
        resolve to its latest attempt.

        Paginates: DynamoDB applies ``Limit`` before ``FilterExpression``,
        so the old single ``Limit=200`` page could only find an execution with
        fewer than 200 newer siblings — on a busy prompt the provenance panel
        404'd for nearly everything but the latest calls. Pages are bounded by
        ``_GET_EXECUTION_MAX_PAGES`` so a bogus id cannot walk a 90-day history
        unbounded.
        """
        params: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "FilterExpression": "execution_id = :e",
            "ExpressionAttributeValues": {
                ":pk": self._prompt_pk(tenant_id, prompt_id),
                ":p": "EXEC#",
                ":e": execution_id,
            },
            "ScanIndexForward": False,
            "Limit": 200,
        }
        for _ in range(_GET_EXECUTION_MAX_PAGES):
            resp = self.table.query(**params)
            items = resp.get("Items", [])
            if items:
                return _strip_keys(items[0])
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                return None
            params["ExclusiveStartKey"] = last_key
        return None


#: Upper bound on pages ``get_execution`` walks before giving up (200 rows each).
#: Executions carry a 90-day TTL; 50 pages = 10 000 rows covers any realistic prompt.
_GET_EXECUTION_MAX_PAGES = 50


#: The compiled-prompt snapshot is stored as a JSON STRING, not a DynamoDB map. A map keeps
#: no key order, and the snapshot's order is the prompt: a Pegasus segment definition's
#: fields are sent — and written by the model — in sequence, so the "prompt as sent" panel
#: showed a scrambled request. A string also keeps numbers inside a schema numbers.
_COMPILED_PROMPT_JSON = "compiled_prompt_json"


def _with_compiled_prompt_as_json(record: dict[str, Any]) -> dict[str, Any]:
    snapshot = record.get("compiled_prompt")
    if not isinstance(snapshot, dict):
        return record
    out = {k: v for k, v in record.items() if k != "compiled_prompt"}
    out[_COMPILED_PROMPT_JSON] = json.dumps(snapshot, separators=(",", ":"))
    return out


def _floats_to_decimal(value: Any) -> Any:
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, list):
        return [_floats_to_decimal(v) for v in value]
    if isinstance(value, dict):
        return {k: _floats_to_decimal(v) for k, v in value.items()}
    return value


def _strip_keys(item: dict[str, Any]) -> dict[str, Any]:
    from shared_utilities import strip_dynamo_keys

    cleaned = strip_dynamo_keys(item)
    out = {
        k: _decimal_to_number(v)
        for k, v in cleaned.items()
        if k not in ("ttl", _COMPILED_PROMPT_JSON)
    }
    raw = cleaned.get(_COMPILED_PROMPT_JSON)
    if isinstance(raw, str):
        try:
            out["compiled_prompt"] = json.loads(raw)
        except ValueError:
            logger.warning("Unreadable stored compiled prompt", extra={"sk": item.get("SK")})
    return out


def _decimal_to_number(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == int(value) else float(value)
    if isinstance(value, list):
        return [_decimal_to_number(v) for v in value]
    if isinstance(value, dict):
        return {k: _decimal_to_number(v) for k, v in value.items()}
    return value


def _aggregate_rollups(
    prompt_id: str, period_days: int, rollups: list[dict[str, Any]]
) -> dict[str, Any]:
    total_exec = total_succ = total_fail = 0
    prompt_tokens = completion_tokens = total_tokens = latency_sum = 0
    by_version: dict[str, int] = {}
    by_source: dict[str, int] = {}
    daily_trend: list[dict[str, Any]] = []

    for r in rollups:
        r = _decimal_to_number(r)
        exec_count = int(r.get("execution_count", 0))
        total_exec += exec_count
        total_succ += int(r.get("success_count", 0))
        total_fail += int(r.get("failure_count", 0))
        prompt_tokens += int(r.get("prompt_tokens", 0))
        completion_tokens += int(r.get("completion_tokens", 0))
        day_tokens = int(r.get("total_tokens", 0))
        total_tokens += day_tokens
        latency_sum += int(r.get("latency_ms_sum", 0))
        for v, c in (r.get("by_version") or {}).items():
            by_version[v] = by_version.get(v, 0) + int(c)
        for s, c in (r.get("by_source") or {}).items():
            by_source[s] = by_source.get(s, 0) + int(c)
        daily_trend.append(
            {"date": r.get("date"), "executions": exec_count, "total_tokens": day_tokens}
        )

    avg_latency = round(latency_sum / total_exec) if total_exec else 0
    daily_trend.sort(key=lambda d: d.get("date") or "")
    return {
        "prompt_id": prompt_id,
        "period": f"{period_days}d",
        "summary": {
            "total_executions": total_exec,
            "successful_executions": total_succ,
            "failed_executions": total_fail,
            "total_tokens": total_tokens,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "avg_latency_ms": avg_latency,
        },
        "by_version": {v: {"executions": c} for v, c in by_version.items()},
        "by_source": {s: {"executions": c} for s, c in by_source.items()},
        "daily_trend": daily_trend,
    }

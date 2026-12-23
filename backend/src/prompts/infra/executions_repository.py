"""Prompt Service executions repository — the high-throughput usage table.

Key patterns:

    Raw execution:   PK=TENANT#{t}#PROMPT#{id}  SK=EXEC#{ts}#{execId}
                     GSI1PK=TENANT#{t}#EXECUTIONS  GSI1SK=TS#{ts}
    Id pointer:      PK=TENANT#{t}#PROMPT#{id}  SK=EXECID#{execId}  -> {sk}   (point read)
    Per-run pointer: PK=TENANT#{t}#RUN#{pipelineExecutionId}  SK=EXEC#{ts}#{execId}
    Daily rollup:    PK=TENANT#{t}#PROMPT#{id}  SK=USAGE#DAY#{date}
    Tenant rollup:   PK=TENANT#{t}#USAGE        SK=DAY#{date}

Retention comes from the deploy configuration (``COST_RETENTION_DEFAULTS``):
raw records and their S3 payloads keep ``invocations_warm_total_days``
(``PROMPT_EXECUTION_RETENTION_DAYS``) and rollups ``prompt_usage_rollup_days``
(``PROMPT_USAGE_ROLLUP_DAYS``). Payloads above the item budget live in S3 and the
record carries ``payload_ref``; ``get_execution`` resolves it.

Methods take ``tenant_id`` per call so the SQS/Streams workers (which process
arbitrary tenants per record) and the tenant-scoped API path share one adapter.
Rollups exclude ``source == "test"`` executions so ``GET /usage`` is
tokens/latency/counts only and test runs never pollute production stats.

"""

from __future__ import annotations

import base64
import contextlib
import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

_dynamodb = boto3.resource("dynamodb")
_s3 = None


def _retention(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, ""))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


#: Deploy-configured; the defaults mirror ``COST_RETENTION_DEFAULTS`` in ``infra/config``.
RAW_RETENTION_DAYS = _retention("PROMPT_EXECUTION_RETENTION_DAYS", 90)
ROLLUP_RETENTION_DAYS = _retention("PROMPT_USAGE_ROLLUP_DAYS", 400)
_RAW_TTL_DAYS = RAW_RETENTION_DAYS
_ROLLUP_TTL_DAYS = ROLLUP_RETENTION_DAYS
#: The runtime-data bucket (where model and step outputs also live); payloads sit under
#: ``prompts/{tenant}/{prompt}/`` and nowhere else.
PAYLOAD_BUCKET = os.environ.get("RUNTIME_DATA_BUCKET", "")
PAYLOAD_PREFIX = "prompts/"
#: Above this the compiled prompt and variables go to S3 (a DynamoDB item is 400 KB).
PAYLOAD_INLINE_BUDGET = 256 * 1024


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
    def _run_pk(tenant_id: str, pipeline_execution_id: str) -> str:
        return f"TENANT#{tenant_id}#RUN#{pipeline_execution_id}"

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
        """Idempotently write a raw execution record. Returns False on duplicate.

                Also writes the ``EXECID#`` pointer (so a read by id is one ``get_item``) and,
                for a pipeline run, the per-run pointer keyed on ``pipeline_execution_id``
        . A payload above the inline budget is offloaded to S3 first.
        """
        tenant_id = record["tenant_id"]
        prompt_id = record["prompt_id"]
        executed_at = record.get("executed_at") or datetime.now(UTC).isoformat()
        execution_id = record["execution_id"]
        sk = f"EXEC#{executed_at}#{execution_id}"
        record = self._offload_payload(dict(record), tenant_id, prompt_id, execution_id)
        item = {
            "PK": self._prompt_pk(tenant_id, prompt_id),
            "SK": sk,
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
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            logger.info("Duplicate execution ignored", extra={"execution_id": execution_id})
            return False
        pointer = {
            "PK": self._prompt_pk(tenant_id, prompt_id),
            "SK": f"EXECID#{execution_id}",
            "record_sk": sk,
            "ttl": item["ttl"],
        }
        self.table.put_item(Item=pointer)
        run_id = record.get("pipeline_execution_id")
        if run_id:
            self.table.put_item(
                Item={
                    "PK": self._run_pk(tenant_id, str(run_id)),
                    "SK": sk,
                    "prompt_id": prompt_id,
                    "record_sk": sk,
                    "ttl": item["ttl"],
                }
            )
        return True

    def _offload_payload(
        self, record: dict[str, Any], tenant_id: str, prompt_id: str, execution_id: str
    ) -> dict[str, Any]:
        """Move an oversized snapshot to S3, leaving ``payload_ref`` on the record."""
        if record.get("payload_ref"):
            return record
        payload = {
            "compiled_prompt": record.get("compiled_prompt"),
            "variables": record.get("variables"),
        }
        encoded = json.dumps(payload, default=str)
        if len(encoded.encode("utf-8")) <= PAYLOAD_INLINE_BUDGET:
            return record
        if not PAYLOAD_BUCKET:
            logger.warning(
                "Execution payload exceeds the inline budget and no payload bucket is configured; "
                "storing the hash only",
                extra={"execution_id": execution_id},
            )
            record.pop("compiled_prompt", None)
            record.pop("variables", None)
            record["payload_truncated"] = True
            return record
        key = f"{PAYLOAD_PREFIX}{tenant_id}/{prompt_id}/{execution_id}.json"
        _s3_client().put_object(
            Bucket=PAYLOAD_BUCKET,
            Key=key,
            Body=encoded.encode("utf-8"),
            ContentType="application/json",
        )
        record.pop("compiled_prompt", None)
        record.pop("variables", None)
        record["payload_ref"] = f"s3://{PAYLOAD_BUCKET}/{key}"
        return record

    def _resolve_payload(self, record: dict[str, Any]) -> dict[str, Any]:
        ref = record.get("payload_ref")
        if not ref or not str(ref).startswith("s3://"):
            return record
        bucket, _, key = str(ref)[len("s3://") :].partition("/")
        try:
            body = _s3_client().get_object(Bucket=bucket, Key=key)["Body"].read()
            payload = json.loads(body)
        except Exception as exc:  # the record is still useful without its payload
            logger.warning("Execution payload unavailable", extra={"ref": ref, "error": str(exc)})
            record["payload_unavailable"] = True
            return record
        record["compiled_prompt"] = payload.get("compiled_prompt")
        record["variables"] = payload.get("variables")
        return record

    # -------------------------------------------------------- aggregate path
    def apply_rollup(
        self,
        tenant_id: str,
        prompt_id: str,
        day: str,
        deltas: dict[str, Any],
        *,
        execution_id: str | None = None,
    ) -> bool:
        """Apply atomic ADD deltas to the per-prompt and per-tenant daily rollups.

        Idempotent per execution: a ``ROLLUP#`` marker is claimed first with a
        conditional put, so a replayed stream batch re-adds nothing. Returns ``False``
        when the execution was already rolled up.
        """
        if execution_id:
            try:
                self.table.put_item(
                    Item={
                        "PK": self._prompt_pk(tenant_id, prompt_id),
                        "SK": f"ROLLUP#{execution_id}",
                        "ttl": _epoch_after_days(_RAW_TTL_DAYS),
                    },
                    ConditionExpression="attribute_not_exists(SK)",
                )
            except self.table.meta.client.exceptions.ConditionalCheckFailedException:
                logger.info("Rollup already applied", extra={"execution_id": execution_id})
                return False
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
        return True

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
            # The per-run pointer partition: a key read, not a filtered page,
            # so a busy prompt's history never hides a run's executions.
            pointers = self.table.query(
                KeyConditionExpression="PK = :pk AND begins_with(SK, :p)",
                ExpressionAttributeValues={
                    ":pk": self._run_pk(tenant_id, pipeline_execution_id),
                    ":p": "EXEC#",
                },
                ScanIndexForward=False,
                Limit=page_size,
                **({"ExclusiveStartKey": self._decode_cursor(cursor)} if cursor else {}),
            )
            items = []
            for pointer in pointers.get("Items", []):
                if pointer.get("prompt_id") != prompt_id:
                    continue
                got = self.table.get_item(
                    Key={"PK": self._prompt_pk(tenant_id, prompt_id), "SK": pointer["SK"]}
                ).get("Item")
                if got:
                    items.append(_strip_keys(got))
            last = pointers.get("LastEvaluatedKey")
            return items, (self._encode_cursor(last) if last else None)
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

        The sort key embeds the timestamp (``EXEC#{ts}#{execId}``), so the read goes
        through the ``EXECID#`` pointer row: two ``get_item`` calls. Records
        written before the pointer existed fall back to the paginated filter walk.
        A payload offloaded to S3 is resolved onto the record.
        """
        pointer = self.table.get_item(
            Key={"PK": self._prompt_pk(tenant_id, prompt_id), "SK": f"EXECID#{execution_id}"}
        ).get("Item")
        if pointer and pointer.get("record_sk"):
            got = self.table.get_item(
                Key={"PK": self._prompt_pk(tenant_id, prompt_id), "SK": pointer["record_sk"]}
            ).get("Item")
            return self._resolve_payload(_strip_keys(got)) if got else None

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
                return self._resolve_payload(_strip_keys(items[0]))
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                return None
            params["ExclusiveStartKey"] = last_key
        return None


def _s3_client() -> Any:
    global _s3
    if _s3 is None:
        _s3 = boto3.client("s3")
    return _s3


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

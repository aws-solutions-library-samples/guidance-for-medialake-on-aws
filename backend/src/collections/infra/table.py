"""Shared DynamoDB plumbing for the Collections repositories.

* :class:`TenantTable` binds a repository to one table and one tenant.
* :meth:`TenantTable.query_page` is the one paging primitive. It never drops a
  ``LastEvaluatedKey``: a page ends only when it is full, the query is exhausted, or its
  query budget is spent, and in the last case the resume token is still returned. No query in
  this package scans.
* Tokens are opaque and tied to the tenant and the index they came from.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Iterable
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError
from domain.errors import InvalidPageTokenError
from domain.models import get_current_timestamp

from shared_utilities.tenant_keys import tenant_pk

#: Largest page a caller may ask for.
MAX_PAGE_SIZE = 500
#: Upper bound on queries one page may issue while a filter rejects rows.
MAX_QUERIES_PER_PAGE = 10
#: ``BatchGetItem`` accepts at most this many keys.
BATCH_GET_LIMIT = 100
#: ``TransactWriteItems`` accepts at most this many actions.
TRANSACTION_LIMIT = 100

TABLE_KEYS = ("PK", "SK")
#: Key attributes that name a partition, and so carry the tenant prefix.
PARTITION_ATTRS = frozenset({"PK", "parentKey", "ownerKey", "granteeKey", "refLookupKey"})

_CONDITION_FAILED = "ConditionalCheckFailedException"
_TRANSACTION_CANCELED = "TransactionCanceledException"


def to_dynamo(value: Any) -> Any:
    """Make ``value`` storable: floats become ``Decimal``, ``None`` entries are dropped."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: to_dynamo(v) for k, v in value.items() if v is not None}
    if isinstance(value, (list, tuple)):
        return [to_dynamo(v) for v in value]
    return value


def from_dynamo(value: Any) -> Any:
    """Inverse of :func:`to_dynamo` for reads: whole ``Decimal`` values become ``int``."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: from_dynamo(v) for k, v in value.items()}
    if isinstance(value, list):
        return [from_dynamo(v) for v in value]
    return value


def error_code(error: ClientError) -> str:
    return str(error.response.get("Error", {}).get("Code", ""))


def is_condition_failure(error: ClientError) -> bool:
    """A failed condition, from ``PutItem``/``UpdateItem``/``DeleteItem`` or a transaction."""
    return error_code(error) in (_CONDITION_FAILED, _TRANSACTION_CANCELED)


class TenantTable:
    """One table, one tenant."""

    def __init__(
        self,
        table_name: str,
        tenant_id: str,
        *,
        dynamodb: Any = None,
        clock: Callable[[], str] = get_current_timestamp,
    ) -> None:
        self.tenant_id = tenant_id
        self.table_name = table_name
        self._prefix = f"{tenant_pk(tenant_id)}#"
        self._clock = clock
        resource = dynamodb if dynamodb is not None else boto3.resource("dynamodb")
        self._table = resource.Table(table_name)
        self._client = resource.meta.client

    # --- tokens ---

    def encode_token(self, last_key: dict[str, Any]) -> str:
        payload = json.dumps(from_dynamo(last_key), sort_keys=True, separators=(",", ":"))
        return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")

    def decode_token(self, token: str | None, key_attrs: Iterable[str]) -> dict[str, Any] | None:
        """The ``ExclusiveStartKey`` a token stands for.

        Raises:
            InvalidPageTokenError: the token is malformed, does not carry exactly the key
                attributes of this query, or names a partition of another tenant.
        """
        if not token:
            return None
        try:
            padded = token + "=" * (-len(token) % 4)
            decoded = json.loads(base64.urlsafe_b64decode(padded.encode()))
        except (ValueError, UnicodeError) as exc:
            raise InvalidPageTokenError() from exc
        expected = set(key_attrs)
        if not isinstance(decoded, dict) or set(decoded) != expected:
            raise InvalidPageTokenError()
        for name, value in decoded.items():
            if not isinstance(value, str):
                raise InvalidPageTokenError()
            if name in PARTITION_ATTRS and not value.startswith(self._prefix):
                raise InvalidPageTokenError()
        return decoded

    # --- queries ---

    def query_page(
        self,
        *,
        key_condition: Any,
        key_attrs: Iterable[str],
        limit: int,
        token: str | None = None,
        index_name: str | None = None,
        accept: Callable[[dict[str, Any]], bool] | None = None,
        forward: bool = True,
        consistent: bool = False,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Up to ``limit`` accepted rows and the token that resumes after them.

        ``accept`` filters rows in Python after DynamoDB has evaluated them, so the resume key
        always points past every row examined. When a filter rejects most rows the page may
        come back short with a token: callers page until the token is ``None``.
        """
        if limit < 1:
            raise ValueError("limit must be at least 1")
        limit = min(limit, MAX_PAGE_SIZE)
        key_attrs = tuple(key_attrs)
        start = self.decode_token(token, key_attrs)
        rows: list[dict[str, Any]] = []
        last_key = start
        for _ in range(MAX_QUERIES_PER_PAGE):
            kwargs: dict[str, Any] = {
                "KeyConditionExpression": key_condition,
                "Limit": limit - len(rows),
                "ScanIndexForward": forward,
            }
            if index_name:
                kwargs["IndexName"] = index_name
            elif consistent:
                kwargs["ConsistentRead"] = True
            if last_key:
                kwargs["ExclusiveStartKey"] = last_key
            response = self._table.query(**kwargs)
            for row in response["Items"]:
                if accept is None or accept(row):
                    rows.append(from_dynamo(row))
            last_key = response.get("LastEvaluatedKey")
            if last_key is None:
                return rows, None
            if len(rows) >= limit:
                break
        return rows, self.encode_token(last_key)

    def batch_get(
        self, keys: list[dict[str, str]], *, consistent: bool = True
    ) -> list[dict[str, Any]]:
        """Rows for ``keys`` (``PK``/``SK`` dicts), in any order. Retries unprocessed keys."""
        found: list[dict[str, Any]] = []
        for start in range(0, len(keys), BATCH_GET_LIMIT):
            pending = {
                self.table_name: {
                    "Keys": keys[start : start + BATCH_GET_LIMIT],
                    "ConsistentRead": consistent,
                }
            }
            for _ in range(8):
                response = self._client.batch_get_item(RequestItems=pending)
                found.extend(
                    from_dynamo(row) for row in response["Responses"].get(self.table_name, [])
                )
                pending = response.get("UnprocessedKeys") or {}
                if not pending:
                    break
            else:
                raise RuntimeError("batch_get_item left keys unprocessed")
        return found

    def batch_delete(self, keys: list[dict[str, str]]) -> None:
        with self._table.batch_writer() as writer:
            for key in keys:
                writer.delete_item(Key=key)


class Expression:
    """Collects placeholders for one ``UpdateItem`` or condition so no attribute name or value is
    ever spliced into an expression string.

    ``path("grants", "users", gid)`` gives ``#n0.#n1.#n2`` and ``value(x)`` gives ``:v0``.
    """

    def __init__(self) -> None:
        self.names: dict[str, str] = {}
        self.values: dict[str, Any] = {}
        self._sets: list[str] = []
        self._removes: list[str] = []

    def name(self, attribute: str) -> str:
        for placeholder, existing in self.names.items():
            if existing == attribute:
                return placeholder
        placeholder = f"#n{len(self.names)}"
        self.names[placeholder] = attribute
        return placeholder

    def path(self, *attributes: str) -> str:
        return ".".join(self.name(a) for a in attributes)

    def value(self, value: Any) -> str:
        placeholder = f":v{len(self.values)}"
        self.values[placeholder] = to_dynamo(value)
        return placeholder

    def set(self, attributes: tuple[str, ...] | str, value: Any) -> None:
        parts = (attributes,) if isinstance(attributes, str) else attributes
        self._sets.append(f"{self.path(*parts)} = {self.value(value)}")

    def set_expression(self, expression: str) -> None:
        """A computed ``SET`` clause such as ``#n1 = #n1 + :v2`` built from this object's placeholders."""
        self._sets.append(expression)

    def remove(self, *attributes: str) -> None:
        self._removes.append(self.path(*attributes))

    def update_expression(self) -> str:
        clauses = []
        if self._sets:
            clauses.append("SET " + ", ".join(self._sets))
        if self._removes:
            clauses.append("REMOVE " + ", ".join(self._removes))
        return " ".join(clauses)

    def params(self, condition: str | None = None, *, update: bool = True) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if update:
            out["UpdateExpression"] = self.update_expression()
        if condition:
            out["ConditionExpression"] = condition
        if self.names:
            out["ExpressionAttributeNames"] = dict(self.names)
        if self.values:
            out["ExpressionAttributeValues"] = dict(self.values)
        return out


def strip_keys(row: dict[str, Any]) -> dict[str, Any]:
    """A row without its table and index key attributes, ready for ``model_validate``."""
    return {k: v for k, v in row.items() if k not in TABLE_KEYS and not k.endswith("Key")}

"""Copy state ledger: a protocol and a DynamoDB implementation.

One row per copy at ``(pk, sk_prefix + copy_id)``. Claims and part completion are
conditional writes so several Lambda runs can work one file side by side without
copying a part twice.

Row size: DynamoDB rows are capped at 400 KB. A finished part is stored as a compact
binary (8-byte size, 1 flag byte, optional 4-byte CRC32C, ETag: 16 bytes when it is an MD5
hex, else its text), about 35 bytes with its key (39 with the CRC), so 10,000 parts stay
near 350 KB (390 KB with CRCs, under the cap). Flag bit 1: ETag is MD5 hex; bit 2: a CRC
follows the header. A record without bit 2 reads as before. Claims are short-lived
and only exist for parts in flight.
"""

from __future__ import annotations

import re
import struct
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from boto3.dynamodb.types import Binary

RUNNING = "running"
DONE = "done"
FAILED = "failed"

FINALIZE_CLAIM = 0  # claim number for the run that completes the upload

_HEX32 = re.compile(r"^[0-9a-f]{32}$")


@dataclass(frozen=True)
class PartRecord:
    etag: str
    size: int
    crc: int | None = None  # CRC32C of the part's bytes, kept for crc32c sources


@dataclass
class CopyState:
    copy_id: str
    upload_id: str
    part_size: int
    size: int
    version_id: str
    status: str = RUNNING
    reason: str = ""
    errors: int = 0
    parts: dict[int, PartRecord] = field(default_factory=dict)
    claims: dict[int, tuple[str, float]] = field(default_factory=dict)  # n -> (owner, until)


class CopyLedger(Protocol):
    def get(self, copy_id: str) -> CopyState | None: ...

    def init(self, state: CopyState) -> bool:
        """Create the row. False when one already exists (another run won)."""

    def claim(self, copy_id: str, part: int, owner: str, until: float) -> bool:
        """Claim a part (or FINALIZE_CLAIM) until epoch ``until``. False if the part is
        finished, another owner holds a live claim, or the copy is not running."""

    def release(self, copy_id: str, part: int, owner: str) -> None: ...

    def complete_part(self, copy_id: str, part: int, record: PartRecord) -> bool:
        """Record a finished part and drop its claim. False if already recorded."""

    def record_error(self, copy_id: str) -> int:
        """Count one failed run; returns the new total."""

    def finish(self, copy_id: str, status: str, reason: str = "") -> None:
        """Set a terminal status and start the row's TTL."""


_FLAG_MD5_ETAG = 1
_FLAG_CRC = 2  # 4 bytes of CRC32C follow the 9-byte header, before the ETag


def _pack(rec: PartRecord) -> Binary:
    md5 = bool(_HEX32.match(rec.etag))
    flag = (_FLAG_MD5_ETAG if md5 else 0) | (_FLAG_CRC if rec.crc is not None else 0)
    head = struct.pack(">QB", rec.size, flag)
    if rec.crc is not None:
        head += struct.pack(">I", rec.crc)
    return Binary(head + (bytes.fromhex(rec.etag) if md5 else rec.etag.encode()))


def _unpack(raw: Any) -> PartRecord:
    data = bytes(raw.value if isinstance(raw, Binary) else raw)
    size, flag = struct.unpack(">QB", data[:9])
    body = data[9:]
    crc: int | None = None
    if flag & _FLAG_CRC:
        (crc,) = struct.unpack(">I", body[:4])
        body = body[4:]
    return PartRecord(
        etag=body.hex() if flag & _FLAG_MD5_ETAG else body.decode(), size=size, crc=crc
    )


def _cond_fail(exc: Exception) -> bool:
    return getattr(exc, "response", {}).get("Error", {}).get("Code") == (
        "ConditionalCheckFailedException"
    )


class DynamoCopyLedger:
    """``table`` is a boto3 DynamoDB ``Table`` resource (keys ``PK`` and ``SK`` by default)."""

    def __init__(
        self,
        table: Any,
        pk: str,
        sk_prefix: str = "COPY#",
        *,
        ttl_seconds: int = 7 * 24 * 3600,
        ttl_attribute: str = "ttl",
        pk_name: str = "PK",
        sk_name: str = "SK",
        clock: Any = time.time,
    ) -> None:
        self._t = table
        self._pk = pk
        self._prefix = sk_prefix
        self._ttl_seconds = ttl_seconds
        self._ttl_attr = ttl_attribute
        self._pkn = pk_name
        self._skn = sk_name
        self._clock = clock

    def _key(self, copy_id: str) -> dict[str, str]:
        return {self._pkn: self._pk, self._skn: self._prefix + copy_id}

    def get(self, copy_id: str) -> CopyState | None:
        item = self._t.get_item(Key=self._key(copy_id), ConsistentRead=True).get("Item")
        if not item:
            return None
        return CopyState(
            copy_id=copy_id,
            upload_id=item["upload_id"],
            part_size=int(item["part_size"]),
            size=int(item["size"]),
            version_id=item["version_id"],
            status=item["status"],
            reason=item.get("reason", ""),
            errors=int(item.get("errors", 0)),
            parts={int(n): _unpack(v) for n, v in item.get("parts", {}).items()},
            claims={int(n): (c["o"], float(c["u"])) for n, c in item.get("claims", {}).items()},
        )

    def init(self, state: CopyState) -> bool:
        item = {
            **self._key(state.copy_id),
            "upload_id": state.upload_id,
            "part_size": state.part_size,
            "size": state.size,
            "version_id": state.version_id,
            "status": RUNNING,
            "errors": 0,
            "parts": {},
            "claims": {},
        }
        try:
            self._t.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(#pk)",
                ExpressionAttributeNames={"#pk": self._pkn},
            )
        except Exception as exc:
            if _cond_fail(exc):
                return False
            raise
        return True

    def claim(self, copy_id: str, part: int, owner: str, until: float) -> bool:
        try:
            self._t.update_item(
                Key=self._key(copy_id),
                UpdateExpression="SET #c.#n = :c",
                ConditionExpression=(
                    "attribute_exists(#pk) AND #s = :run AND attribute_not_exists(#p.#n) AND "
                    "(attribute_not_exists(#c.#n) OR #c.#n.#u < :now OR #c.#n.#o = :me)"
                ),
                ExpressionAttributeNames={
                    "#pk": self._pkn,
                    "#s": "status",
                    "#p": "parts",
                    "#c": "claims",
                    "#n": str(part),
                    "#u": "u",
                    "#o": "o",
                },
                ExpressionAttributeValues={
                    ":c": {"o": owner, "u": Decimal(str(until))},
                    ":run": RUNNING,
                    ":me": owner,
                    ":now": Decimal(str(self._clock())),
                },
            )
        except Exception as exc:
            if _cond_fail(exc):
                return False
            raise
        return True

    def release(self, copy_id: str, part: int, owner: str) -> None:
        try:
            self._t.update_item(
                Key=self._key(copy_id),
                UpdateExpression="REMOVE #c.#n",
                ConditionExpression="attribute_exists(#c.#n) AND #c.#n.#o = :me",
                ExpressionAttributeNames={"#c": "claims", "#n": str(part), "#o": "o"},
                ExpressionAttributeValues={":me": owner},
            )
        except Exception as exc:
            if not _cond_fail(exc):
                raise

    def complete_part(self, copy_id: str, part: int, record: PartRecord) -> bool:
        try:
            self._t.update_item(
                Key=self._key(copy_id),
                UpdateExpression="SET #p.#n = :v REMOVE #c.#n",
                ConditionExpression=(
                    "attribute_exists(#pk) AND #s = :run AND attribute_not_exists(#p.#n)"
                ),
                ExpressionAttributeNames={
                    "#pk": self._pkn,
                    "#s": "status",
                    "#p": "parts",
                    "#c": "claims",
                    "#n": str(part),
                },
                ExpressionAttributeValues={":v": _pack(record), ":run": RUNNING},
            )
        except Exception as exc:
            if _cond_fail(exc):
                return False
            raise
        return True

    def record_error(self, copy_id: str) -> int:
        out = self._t.update_item(
            Key=self._key(copy_id),
            UpdateExpression="ADD #e :one",
            ExpressionAttributeNames={"#e": "errors"},
            ExpressionAttributeValues={":one": 1},
            ReturnValues="UPDATED_NEW",
        )
        return int(out["Attributes"]["errors"])

    def finish(self, copy_id: str, status: str, reason: str = "") -> None:
        self._t.update_item(
            Key=self._key(copy_id),
            UpdateExpression="SET #s = :s, #r = :r, #t = :t",
            ExpressionAttributeNames={"#s": "status", "#r": "reason", "#t": self._ttl_attr},
            ExpressionAttributeValues={
                ":s": status,
                ":r": reason,
                ":t": int(self._clock()) + self._ttl_seconds,
            },
        )

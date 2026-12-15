"""Agent Fabric — run store adapter.

The run store (``agent-runs/`` in the runtime-data bucket) holds recorded model
calls and large payloads under a run's own tenant and run prefix, so a caller
can never place a body outside the run it belongs to. Keys follow the
Layout:

* model calls: ``agent-runs/{tenant_id}/{run_id}/model-calls/{sequence}/request.json``
  and ``response.json``;
* tool payloads over 64 KB:
  ``agent-runs/{tenant_id}/{run_id}/tool-calls/{toolCallId}/arguments.json`` and
  ``result.json``.

A body of 64 KB or less is returned inline; a larger one is stored and a
``PayloadReference``-shaped mapping (``ref``, ``digest``, ``sizeBytes``,
``truncated``) is returned. A presigned GET lasts 300 s (the
fixed constant). ``RECORD_RUN_CONTENT`` is read **at call time**:
when it is off, a recording write is skipped and a ``recorded: False``
reference is returned.

Before every write the injected **redactor** ``refuse_and_count`` callable runs
(``domain/redactor.py`` owns it; this adapter takes it as a callable and
never imports it). When the redactor refuses, the write does not happen and its
refusal propagates; its count side effect is the redactor's own.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from typing import Any

import boto3

_BUCKET_ENV = "AGENT_RUN_STORE_BUCKET"
_RECORD_RUN_CONTENT_ENV = "RECORD_RUN_CONTENT"

#: A body of this size or less is inline; a larger one is a
#: reference.
MAX_INLINE_BYTES = 64 * 1024

#: A presigned GET lasts exactly five minutes.
PRESIGN_TTL_SECONDS = 300

#: The redactor's refuse-and-count signature: it inspects a body under a tenant
#: and either returns (optionally a transformed body) or raises to refuse.
RefuseAndCount = Callable[..., Any]


def _record_run_content_enabled() -> bool:
    """Read ``RECORD_RUN_CONTENT`` at call time, default on."""
    raw = os.environ.get(_RECORD_RUN_CONTENT_ENV, "true").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _digest(body: bytes) -> str:
    return "sha256:" + hashlib.sha256(body).hexdigest()


class RunStore:
    """S3-backed run store. Keys are derived here, never passed in.

    Args:
        bucket: Run store bucket name. Defaults to ``AGENT_RUN_STORE_BUCKET``.
        refuse_and_count: The redactor's pre-write check (injected).
            Called as ``refuse_and_count(body=..., tenant_id=..., run_id=...)``
            before every recording write; it may raise to refuse. Optional — a
            caller that wires none gets no redaction (the run store never
            imports the redactor).
        s3_client: Injectable for tests.
    """

    def __init__(
        self,
        bucket: str | None = None,
        *,
        refuse_and_count: RefuseAndCount | None = None,
        s3_client: Any = None,
    ) -> None:
        self._bucket = bucket or os.environ.get(_BUCKET_ENV, "")
        self._refuse_and_count = refuse_and_count
        self._s3 = s3_client

    @property
    def s3(self) -> Any:
        if self._s3 is None:
            self._s3 = boto3.client("s3")
        return self._s3

    # -- key layout ---------------------------------------------------

    @staticmethod
    def model_call_key(tenant_id: str, run_id: str, sequence: int | str, part: str) -> str:
        """``agent-runs/{tenant}/{run}/model-calls/{sequence}/{request|response}.json``."""
        _require(
            part in ("request", "response"),
            f"model-call part must be request|response, got {part!r}",
        )
        return f"agent-runs/{tenant_id}/{run_id}/model-calls/{sequence}/{part}.json"

    @staticmethod
    def tool_call_key(tenant_id: str, run_id: str, tool_call_id: str, part: str) -> str:
        """``agent-runs/{tenant}/{run}/tool-calls/{toolCallId}/{arguments|result}.json``."""
        _require(
            part in ("arguments", "result"),
            f"tool-call part must be arguments|result, got {part!r}",
        )
        return f"agent-runs/{tenant_id}/{run_id}/tool-calls/{tool_call_id}/{part}.json"

    @staticmethod
    def payload_key(tenant_id: str, run_id: str, name: str) -> str:
        """A generic large-payload key under the run's own prefix."""
        return f"agent-runs/{tenant_id}/{run_id}/payloads/{name}"

    # -- writes -------------------------------------------------------------

    def classify(self, body: bytes) -> str:
        """``inline`` for <= 64 KB, else ``reference``."""
        return "inline" if len(body) <= MAX_INLINE_BYTES else "reference"

    def store_model_call(
        self, *, tenant_id: str, run_id: str, sequence: int | str, part: str, body: bytes
    ) -> dict[str, Any]:
        """Record one model-call body, honouring RECORD_RUN_CONTENT."""
        key = self.model_call_key(tenant_id, run_id, sequence, part)
        return self._record(tenant_id=tenant_id, run_id=run_id, key=key, body=body)

    def store_tool_payload(
        self, *, tenant_id: str, run_id: str, tool_call_id: str, part: str, body: bytes
    ) -> dict[str, Any]:
        """Store a tool argument/result body over 64 KB as a reference."""
        key = self.tool_call_key(tenant_id, run_id, tool_call_id, part)
        return self._put_reference(tenant_id=tenant_id, run_id=run_id, key=key, body=body)

    def put_body(self, *, tenant_id: str, run_id: str, body: bytes) -> dict[str, Any]:
        """SessionService's RunStore port: inline up to 64 KB, else a reference.

        Returns a PayloadReference-shaped mapping with ``ref`` (location under the
        run's own tenant/run), ``digest``, ``sizeBytes`` and ``truncated``.
        """
        if len(body) <= MAX_INLINE_BYTES:
            return {
                "ref": None,
                "digest": _digest(body),
                "sizeBytes": len(body),
                "truncated": False,
                "inline": True,
            }
        key = self.payload_key(tenant_id, run_id, f"{_digest(body)[7:23]}.json")
        return self._put_reference(tenant_id=tenant_id, run_id=run_id, key=key, body=body)

    def _record(self, *, tenant_id: str, run_id: str, key: str, body: bytes) -> dict[str, Any]:
        """A recording write: skipped when RECORD_RUN_CONTENT is off."""
        if not _record_run_content_enabled():
            return {"ref": None, "recorded": False, "sizeBytes": len(body), "digest": _digest(body)}
        reference = self._put_reference(tenant_id=tenant_id, run_id=run_id, key=key, body=body)
        reference["recorded"] = True
        return reference

    def _put_reference(
        self, *, tenant_id: str, run_id: str, key: str, body: bytes
    ) -> dict[str, Any]:
        # The redactor's refuse-and-count check runs before every write. It may
        # transform the body or raise to refuse; its count is its own concern.
        if self._refuse_and_count is not None:
            checked = self._refuse_and_count(body=body, tenant_id=tenant_id, run_id=run_id)
            if isinstance(checked, (bytes, bytearray)):
                body = bytes(checked)
        self.s3.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
        )
        return {
            "ref": key,
            "digest": _digest(body),
            "sizeBytes": len(body),
            "truncated": False,
        }

    # -- reads --------------------------------------------------------------

    def get_body(self, ref: str) -> bytes:
        """Read a stored body back by its reference key."""
        resp = self.s3.get_object(Bucket=self._bucket, Key=ref)
        return resp["Body"].read()

    def presign_get(self, ref: str, *, ttl_seconds: int = PRESIGN_TTL_SECONDS) -> str:
        """A presigned GET for a stored body; lifetime fixed at 300 s."""
        return self.s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": self._bucket, "Key": ref},
            ExpiresIn=ttl_seconds,
        )

    @staticmethod
    def encode_json(payload: Any) -> bytes:
        return json.dumps(payload, separators=(",", ":"), sort_keys=True, default=str).encode(
            "utf-8"
        )


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)

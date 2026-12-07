"""The ``deploy_model`` hand-off adapter for ``modelctl-api``.

The API never drives a driver: once a mutation's transaction commits it hands the
internal command (``workers/deploy_model/events.py::DeployCommand``) to the worker with
an **asynchronous** ``lambda:Invoke`` (``InvocationType=Event``), so the client gets its
``202`` without waiting for SageMaker. Both functions belong to the runtime-model domain
(one ``ModelRuntimeStack``), so this is an intra-domain hand-off, not cross-domain
communication. The reconcile schedule resumes any Deployment whose hand-off was lost
(every status the API writes carries a deadline), and an exact replay of the mutation
re-sends the command (the worker's commands are idempotent).

The worker's function name arrives in ``MODELCTL_DEPLOY_MODEL_FUNCTION_NAME``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

__all__ = [
    "DEPLOY_MODEL_FUNCTION_ENV",
    "LambdaLocationQuotas",
    "LambdaWorkerInvoker",
    "WorkerInvokeError",
]

DEPLOY_MODEL_FUNCTION_ENV = "MODELCTL_DEPLOY_MODEL_FUNCTION_NAME"


class WorkerInvokeError(RuntimeError):
    """Lambda did not accept the asynchronous invocation."""


class LambdaWorkerInvoker:
    """``lambda:Invoke`` with ``InvocationType=Event``; the client is created lazily."""

    def __init__(self, function_name: str, client: Any = None) -> None:
        self._function_name = function_name
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3  # noqa: PLC0415 — lazily, so importing this module opens no client

            self._client = boto3.client("lambda")
        return self._client

    def invoke(self, command: Mapping[str, Any]) -> None:
        if not self._function_name:
            raise WorkerInvokeError(f"{DEPLOY_MODEL_FUNCTION_ENV} is not set")
        response = self.client.invoke(
            FunctionName=self._function_name,
            InvocationType="Event",
            Payload=json.dumps(dict(command), separators=(",", ":")).encode("utf-8"),
        )
        status = response.get("StatusCode")
        if status != 202:
            raise WorkerInvokeError(f"deploy_model async invoke returned {status}")


class LambdaLocationQuotas:
    """Asks the location worker synchronously; any failure is ``None`` (unknown, not refused)."""

    def __init__(self, function_name: str, client: Any = None) -> None:
        self._name = function_name
        self._client = client
        self._cache: dict[tuple[str, tuple[str, ...]], list[dict[str, Any]] | None] = {}

    def check(self, location_id: str, instance_types: list[str]) -> list[dict[str, Any]] | None:
        key = (location_id, tuple(sorted(instance_types)))
        if key in self._cache:
            return self._cache[key]
        out: list[dict[str, Any]] | None = None
        try:
            import json  # noqa: PLC0415

            import boto3  # noqa: PLC0415
            from botocore.config import Config  # noqa: PLC0415

            client = self._client or boto3.client(
                "lambda", config=Config(read_timeout=20, retries={"max_attempts": 1})
            )
            resp = client.invoke(
                FunctionName=self._name,
                Payload=json.dumps(
                    {
                        "action": "quota-check",
                        "locationId": location_id,
                        "instanceTypes": instance_types,
                    }
                ).encode(),
            )
            body = json.loads(resp["Payload"].read() or b"{}")
            quotas = body.get("quotas") if isinstance(body, dict) else None
            out = list(quotas) if isinstance(quotas, list) else None
        except Exception:  # noqa: BLE001 - unknown, never a refusal
            out = None
        # Only answers are kept, so a transient failure is retried by the next preview.
        if out is not None:
            self._cache[key] = out
        return out

"""The deploy worker's drivers for Deployments outside home.

The deploy worker cannot assume a location role; only the home location worker can.
So each remote driver call is a synchronous invoke of ``{prefix}-{env}-modelctl-locations``
with ``{"action": "driver", "locationId", "request"}``, which runs it in the location's agent.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import boto3
from botocore.config import Config as BotoConfig

from ..drivers.base import Location, RuntimeDriver
from ..drivers.remote import RemoteDriver, RemoteDriverError

__all__ = ["LocationWorkerDrivers"]


class LocationWorkerDrivers:
    """``RemoteDrivers`` over the home location worker. One instance per invocation."""

    def __init__(
        self, *, function_name: str, prefix: str, environment: str, client: Any = None
    ) -> None:
        self._function = function_name
        self._prefix, self._environment = prefix, environment
        # A driver call may take the agent's whole 300 s; never retry it blindly.
        self._client = client or boto3.client(
            "lambda", config=BotoConfig(read_timeout=320, retries={"max_attempts": 1})
        )
        self._locations: dict[str, Location] = {}
        self._accounts: dict[str, str] = {}

    def _invoke(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        out = self._client.invoke(
            FunctionName=self._function,
            InvocationType="RequestResponse",
            Payload=json.dumps(payload).encode("utf-8"),
        )
        body = json.loads(out["Payload"].read() or b"{}")
        if out.get("FunctionError"):
            raise RemoteDriverError(f"location worker failed: {str(body)[:500]}")
        return body

    def location(self, location_id: str) -> Location:
        if location_id not in self._locations:
            out = self._invoke({"action": "describe-location", "locationId": location_id})
            if "error" in out:
                raise RemoteDriverError(f"{location_id}: {out['error']}")
            self._accounts[location_id] = str(out["account"])
            self._locations[location_id] = Location(
                location_id=location_id,
                region=str(out["region"]),
                resource_prefix=self._prefix,
                environment=self._environment,
            )
        return self._locations[location_id]

    def account(self, location_id: str) -> str:
        self.location(location_id)
        return self._accounts[location_id]

    def replicate(self, location_id: str, installation_id: str, version: str, profile: str) -> None:
        out = self._invoke(
            {
                "action": "replicate",
                "locationId": location_id,
                "installationId": installation_id,
                "version": version,
                "profile": profile,
            }
        )
        if "error" in out and "status" not in out:
            raise RemoteDriverError(f"{location_id}: {out['error']}")

    def delete_replica(
        self, location_id: str, bundle_prefix: str, image_digests: list[str]
    ) -> dict[str, Any]:
        """The location agent deletes one replica; ``{"empty": bool, ...}`` or ``{"error"}``."""
        return self._invoke(
            {
                "action": "delete-replica",
                "locationId": location_id,
                "bundlePrefix": bundle_prefix,
                "imageDigests": list(image_digests),
            }
        )

    def driver(self, location_id: str, local: RuntimeDriver, driver_version: str) -> RuntimeDriver:
        return RemoteDriver(
            local=local,
            driver_version=driver_version,
            location=self.location(location_id),
            call=lambda request: self._invoke(
                {"action": "driver", "locationId": location_id, "request": request}
            ),
            gateway=self.gateway(location_id),
        )

    def gateway(self, location_id: str) -> dict[str, str]:
        region = self.location(location_id).region
        name = f"{self._prefix}-{self._environment}-modelctl-gateway"
        return {
            "functionArn": f"arn:aws:lambda:{region}:{self._accounts[location_id]}:function:{name}",
            "region": region,
            "transport": "lambda-invoke",
        }

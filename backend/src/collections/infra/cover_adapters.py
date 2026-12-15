"""Cover adapters: the Display bucket, the Assets resolve route.

* :class:`DisplayBucketImages` checks and stores upload covers. The image policy (magic bytes,
  2 MiB, 200 to 4096 px per side, no EXIF/XMP, no animation, no SVG) is the shared presentation
  art policy, so Collections and Entities cannot drift apart.
* :class:`DisplayBucketReclaimer` tags replaced or removed uploads for the bucket's lifecycle
  rule (``medialake-superseded``). It tags only keys under this tenant's collection prefix.
* :class:`AssetsResolveClient` asks Assets whether an asset exists, over the signed
  ``POST /assets/resolve`` route (capability ``assets:read``, source service
  ``collections-service``). An outage raises; it never reads as "does not exist".
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Sequence
from typing import Any

from aws_lambda_powertools import Logger
from domain.ports import ImageInfo

from shared_utilities.exceptions import CircuitBreakerOpenError
from shared_utilities.service_urls import ServicePaths, service_url

logger = Logger(child=True)

#: Registry key of this service's identity (``api_stack._seed_service_registry``).
SOURCE_SERVICE = "collections-service"
#: Long enough for a browser to load a cover that scrolls into view after the URL was issued.
PRESIGN_SECONDS = 300
_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def cover_prefix(tenant_id: str, collection_id: str) -> str:
    """The key prefix of one collection's upload covers."""
    for value in (tenant_id, collection_id):
        if not _SAFE_SEGMENT.match(value):
            raise ValueError("identifier is not a safe key segment")
    return f"tenant/{tenant_id}/collections/{collection_id}/cover/"


class DisplayBucketImages:
    """Upload covers in the Display bucket, content-addressed by sha256."""

    presign_seconds = PRESIGN_SECONDS

    def __init__(self, bucket: str, client: Any = None) -> None:
        self._bucket = bucket
        self._client = client

    @property
    def _s3(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("s3")
        return self._client

    def inspect(self, data: bytes) -> ImageInfo:
        from shared_utilities.display_art import validate_art_bytes

        content_type, width, height = validate_art_bytes(data)
        return ImageInfo(
            content_type=content_type,
            width=width,
            height=height,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
        )

    def put(self, tenant_id: str, collection_id: str, data: bytes, info: ImageInfo) -> str:
        key = f"{cover_prefix(tenant_id, collection_id)}{info.sha256}"
        self._s3.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=data,
            ContentType=info.content_type,
            CacheControl="private, max-age=31536000, immutable",
        )
        return key

    def presign(self, key: str) -> str:
        return self._s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": self._bucket, "Key": key},
            ExpiresIn=PRESIGN_SECONDS,
        )


class DisplayBucketReclaimer:
    """Tags cover objects for reclamation. Best effort per key."""

    def __init__(self, bucket: str) -> None:
        self._bucket = bucket

    def reclaim(self, tenant_id: str, keys: Sequence[str]) -> None:
        from shared_utilities.display_art import mark_superseded

        if not self._bucket:
            logger.warning("No display bucket is configured; cover uploads are not tagged")
            return
        prefix = f"tenant/{tenant_id}/collections/"
        for key in keys:
            if not key.startswith(prefix):
                logger.warning("Refusing to reclaim a key outside the tenant's collections")
                continue
            mark_superseded(bucket=self._bucket, key=key)


class AssetsResolveClient:
    """``AssetChecker`` over the signed Assets resolve route."""

    def __init__(self, timeout: float = 5.0) -> None:
        self._timeout = timeout

    def exists(self, tenant_id: str, asset_id: str) -> bool:
        url = service_url(ServicePaths.ASSETS, "/resolve")
        body = json.dumps({"refs": [{"kind": "asset", "assetId": asset_id}]}).encode()
        payload = self._post(url, body, tenant_id)
        results = (payload.get("data") or {}).get("results")
        if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict):
            logger.error("Assets resolve answered an unexpected shape")
            raise CircuitBreakerOpenError("assets")
        decision = results[0].get("decision")
        if decision == "resolved":
            return True
        if decision in ("no_match", "invalid", "denied"):
            return False  # denied reads as absent: the caller learns nothing of other tenants
        logger.error("Assets resolve gave no decision", extra={"decision": str(decision)})
        raise CircuitBreakerOpenError("assets")

    def _post(self, url: str, body: bytes, tenant_id: str) -> dict[str, Any]:
        from botocore.awsrequest import AWSRequest
        from botocore.session import Session as BotocoreSession

        from shared_utilities.service_signing import sign_platform_request

        headers = {
            "Content-Type": "application/json",
            "X-Tenant-ID": tenant_id,
            "X-Source-Service": SOURCE_SERVICE,
        }
        try:
            request = AWSRequest(method="POST", url=url, data=body, headers=headers)
            credentials = BotocoreSession().get_credentials()
            if credentials is None:
                raise CircuitBreakerOpenError("assets")
            sign_platform_request(
                request,
                credentials=credentials.get_frozen_credentials(),
                region=os.environ.get("AWS_REGION", "us-east-1"),
            )
            call = urllib.request.Request(  # noqa: S310 - https URL from validated config
                url, data=body, headers=dict(request.headers), method="POST"
            )
            with urllib.request.urlopen(call, timeout=self._timeout) as response:  # noqa: S310  # nosec B310
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as error:
            logger.warning("Assets resolve refused", extra={"status_code": error.code})
            raise CircuitBreakerOpenError("assets") from error
        except CircuitBreakerOpenError:
            raise
        except Exception as error:  # noqa: BLE001
            logger.warning("Assets service unreachable", extra={"error": type(error).__name__})
            raise CircuitBreakerOpenError("assets") from error

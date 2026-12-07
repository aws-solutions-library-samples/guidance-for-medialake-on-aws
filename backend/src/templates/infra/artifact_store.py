"""S3 artifact store — immutable published manifests, bodies, and metadata.

Templates artifacts live in the shared platform artifacts bucket under the
``templates/`` prefix, mirroring the ``extensions/templates/`` source layout::

    templates/packages/<package_id>/releases/<version>/manifest/published-manifest.json
                                                       /metadata/dependency-graph.json
                                                       /metadata/checksums.json
    templates/resources/<id>/releases/<version>/manifest/published-manifest.json
                                                /body.<ext>
                                                /metadata/checksums.json
    templates/internal/<tenant_id>/<template_id>/versions/<version>/body.json

Published artifacts are immutable: :meth:`put_immutable` refuses to overwrite an
existing key (raises ``TEMPLATE-010``). SHA-256 checksums are computed and
verified for body snapshots.

"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.errors import ImmutableArtifactError

logger = Logger(child=True)

# Module-level singleton — reused across warm invocations.
_s3 = boto3.client("s3")

_NOT_FOUND_CODES = {"404", "NoSuchKey", "NotFound"}


def sha256_hex(data: bytes) -> str:
    """Return the lowercase hex SHA-256 digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


class S3ArtifactStore:
    """Read/write immutable template artifacts under the shared bucket's prefix."""

    def __init__(self, bucket_name: str, prefix: str = "templates/", s3_client: Any = None) -> None:
        self.bucket_name = bucket_name
        self.prefix = prefix if prefix.endswith("/") else prefix + "/"
        self._s3 = s3_client

    @property
    def client(self) -> Any:
        if self._s3 is None:
            self._s3 = _s3
        return self._s3

    # -- key builders ------------------------------------------------------

    def package_manifest_key(self, package_id: str, version: str, fmt: str = "json") -> str:
        return f"{self.prefix}packages/{package_id}/releases/{version}/manifest/published-manifest.{fmt}"

    def package_dependency_graph_key(self, package_id: str, version: str) -> str:
        return (
            f"{self.prefix}packages/{package_id}/releases/{version}/metadata/dependency-graph.json"
        )

    def package_checksums_key(self, package_id: str, version: str) -> str:
        return f"{self.prefix}packages/{package_id}/releases/{version}/metadata/checksums.json"

    def resource_manifest_key(self, standalone_resource_id: str, version: str) -> str:
        return f"{self.prefix}resources/{standalone_resource_id}/releases/{version}/manifest/published-manifest.json"

    def resource_body_key(
        self, standalone_resource_id: str, version: str, ext: str = "yaml"
    ) -> str:
        return f"{self.prefix}resources/{standalone_resource_id}/releases/{version}/body.{ext}"

    def resource_checksums_key(self, standalone_resource_id: str, version: str) -> str:
        return f"{self.prefix}resources/{standalone_resource_id}/releases/{version}/metadata/checksums.json"

    def internal_body_key(self, tenant_id: str, template_id: str, version: str) -> str:
        return f"{self.prefix}internal/{tenant_id}/{template_id}/versions/{version}/body.json"

    # -- low-level put/get -------------------------------------------------

    def _exists(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket_name, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in _NOT_FOUND_CODES:
                return False
            raise
        return True

    def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        immutable: bool = False,
    ) -> str:
        """Write bytes to ``key``. If ``immutable``, refuse to overwrite (TEMPLATE-010)."""
        if immutable and self._exists(key):
            raise ImmutableArtifactError(f"artifact already exists and is immutable: {key}")
        self.client.put_object(
            Bucket=self.bucket_name, Key=key, Body=data, ContentType=content_type
        )
        return key

    def put_json(self, key: str, obj: Any, *, immutable: bool = False) -> str:
        """Write a JSON object (stable key order) to ``key``."""
        data = json.dumps(obj, sort_keys=True, default=str).encode("utf-8")
        return self.put_bytes(key, data, content_type="application/json", immutable=immutable)

    def get_bytes(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket_name, Key=key)["Body"].read()

    def get_json(self, key: str) -> Any:
        return json.loads(self.get_bytes(key).decode("utf-8"))

    # -- high-level helpers ------------------------------------------------

    def write_resource_body(
        self,
        standalone_resource_id: str,
        version: str,
        body: bytes,
        *,
        content_type: str = "application/yaml",
        ext: str = "yaml",
    ) -> tuple[str, str]:
        """Write an immutable resource body snapshot; return ``(s3_key, sha256_hex)``."""
        key = self.resource_body_key(standalone_resource_id, version, ext)
        checksum = sha256_hex(body)
        self.put_bytes(key, body, content_type=content_type, immutable=True)
        return key, checksum

    def verify_checksum(self, data: bytes, expected_sha256: str) -> None:
        """Raise ``ValueError`` if ``data``'s SHA-256 does not match ``expected_sha256``."""
        actual = sha256_hex(data)
        if actual != expected_sha256:
            raise ValueError(f"checksum mismatch: expected {expected_sha256}, got {actual}")

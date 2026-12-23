"""Fetch the external deploy config from S3, fail closed, and say exactly what was read.

Used by ``scripts/resolve-deploy-config.py`` before the CDK app runs. The client
is passed in so tests can stub it and so the caller picks the credentials.

Every failure raises :class:`ConfigurationError`: a pointer that is set but
cannot be honoured stops the deploy, it never falls back to the local file.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from config.errors import ConfigurationError

#: The largest external deploy config accepted. ``deploy-config.example.yaml``,
#: every comment included, is about 25 KiB.
MAX_EXTERNAL_CONFIG_BYTES = 256 * 1024

#: File the resolver writes next to the effective deploy config, and that the CDK
#: app publishes to SSM (``SSMPaths.external_config``).
STAMP_FILENAME = "deploy-config.external.json"

_S3_URI = re.compile(r"^s3://(?P<bucket>[a-z0-9][a-z0-9.\-]{1,61}[a-z0-9])/(?P<key>.+)$")
_ACCOUNT = re.compile(r"^\d{12}$")


@dataclass(frozen=True)
class ExternalConfigProvenance:
    """Which S3 object was applied. No content, only identity."""

    bucket: str
    key: str
    version_id: str | None
    etag: str | None
    sha256: str
    size_bytes: int

    @property
    def uri(self) -> str:
        return f"s3://{self.bucket}/{self.key}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """``s3://bucket/key`` -> ``(bucket, key)``."""
    match = _S3_URI.match((uri or "").strip())
    if not match:
        raise ConfigurationError(
            f"not an s3://bucket/key URI: {uri!r}",
            field_path="external_config.uri",
            expected="s3://<bucket>/<key>",
        )
    return match["bucket"], match["key"]


def _code(error: Exception) -> str:
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code", "")) or type(error).__name__
    return type(error).__name__


def parse_external_config(payload: bytes, source: str) -> dict[str, Any]:
    """YAML (or JSON, a YAML subset) -> mapping, with ``yaml.safe_load`` only."""
    try:
        data = yaml.safe_load(payload.decode("utf-8"))
    except UnicodeDecodeError as e:
        raise ConfigurationError(f"{source} is not UTF-8 text", field_path=source) from e
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        raise ConfigurationError(f"{source} is not valid YAML{where}", field_path=source) from e
    if not isinstance(data, dict):
        raise ConfigurationError(
            f"{source} must hold a mapping (a deploy-config.yaml document)",
            field_path=source,
        )
    return data


def fetch_external_config(
    s3_client: Any,
    uri: str,
    *,
    version_id: str | None = None,
    expected_bucket_owner: str | None = None,
    max_bytes: int = MAX_EXTERNAL_CONFIG_BYTES,
) -> tuple[dict[str, Any], ExternalConfigProvenance]:
    """Read and parse the external deploy config.

    Args:
        s3_client: A boto3 S3 client.
        uri: ``s3://bucket/key``.
        version_id: Pin one object version. Without it the current version is read
            and its id is recorded.
        expected_bucket_owner: 12-digit account the bucket must belong to.
        max_bytes: Refuse larger objects.
    """
    bucket, key = parse_s3_uri(uri)
    if expected_bucket_owner is not None and not _ACCOUNT.match(expected_bucket_owner):
        raise ConfigurationError(
            f"expected bucket owner must be a 12-digit account id: {expected_bucket_owner!r}",
            field_path="external_config.expected_bucket_owner",
        )
    args: dict[str, Any] = {"Bucket": bucket, "Key": key}
    if version_id:
        args["VersionId"] = version_id
    if expected_bucket_owner:
        args["ExpectedBucketOwner"] = expected_bucket_owner

    try:
        response = s3_client.get_object(**args)
    except Exception as e:
        code = _code(e)
        raise ConfigurationError(
            f"could not read external deploy config {uri}: {code}",
            field_path=uri,
            suggestion=(
                "The object must exist (at that version, if pinned), the deploy "
                "credentials must allow s3:GetObject (and s3:GetObjectVersion), and the "
                "bucket must belong to the expected account"
            ),
        ) from e

    length = response.get("ContentLength")
    if isinstance(length, int) and length > max_bytes:
        raise ConfigurationError(
            f"external deploy config {uri} is {length} bytes; the limit is {max_bytes}",
            field_path=uri,
        )
    body = response["Body"].read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ConfigurationError(
            f"external deploy config {uri} is larger than {max_bytes} bytes", field_path=uri
        )

    data = parse_external_config(body, uri)
    etag = response.get("ETag")
    provenance = ExternalConfigProvenance(
        bucket=bucket,
        key=key,
        version_id=response.get("VersionId") or version_id,
        etag=etag.strip('"') if isinstance(etag, str) else None,
        sha256=hashlib.sha256(body).hexdigest(),
        size_bytes=len(body),
    )
    return data, provenance


def stamp_json(
    provenance: ExternalConfigProvenance,
    changed: list[str],
    pruned: list[str],
    effective_sha256: str | None = None,
) -> str:
    """The stamp file: object identity plus the key paths the overlay changed.

    ``effective_sha256`` is the hash of the effective deploy config written next to
    it; :func:`applied_external_config` only trusts the stamp while that file is
    unchanged, so a stale stamp never claims an overlay the deploy did not use.
    """
    return json.dumps(
        {
            **provenance.to_dict(),
            "uri": provenance.uri,
            "changed": changed,
            "pruned": pruned,
            "effective_sha256": effective_sha256,
        },
        indent=2,
        sort_keys=True,
    )


#: Recorded when no external deploy config was applied.
NO_EXTERNAL_CONFIG = "none"


def applied_external_config(deploy_config: Path) -> str:
    """One-line identity of the external config applied to ``deploy_config``.

    ``s3://bucket/key@<version> sha256:<12 hex>``, or :data:`NO_EXTERNAL_CONFIG`
    when there is no stamp next to the file, the stamp is unreadable, or the file
    changed after the stamp was written (a stale stamp).
    """
    stamp_path = deploy_config.parent / STAMP_FILENAME
    try:
        stamp = json.loads(stamp_path.read_text(encoding="utf-8"))
        current = hashlib.sha256(deploy_config.read_bytes()).hexdigest()
    except (OSError, ValueError):
        return NO_EXTERNAL_CONFIG
    if not isinstance(stamp, dict) or stamp.get("effective_sha256") != current:
        return NO_EXTERNAL_CONFIG
    version = stamp.get("version_id") or "unversioned"
    return f"{stamp.get('uri')}@{version} sha256:{str(stamp.get('sha256', ''))[:12]}"

"""S3 read/write helpers used by the node middleware.

All writes performed through :class:`S3Helpers` are required to land under
the execution-scoped prefix::

    executions/{tenant_id}/{pipeline_id}/{execution_id}/

The helper enforces this invariant in software so a
buggy handler cannot escape its tenant boundary even on an S3 bucket
whose policy would permit it.

Additional behaviours:

* Every write stamps the current ``correlation_id`` into the S3 object's
  user-metadata under the :data:`CORRELATION_METADATA_KEY` key.
* Transient ``BotoCoreError`` failures are retried once before surfacing
  to the caller.
* Path builders for the six well-known per-node files live on the class
  so handlers never compose S3 keys by hand.

Behaviour:

* Write path for ``output.json`` / ``metadata.json`` / artifacts.
* Execution-prefix enforcement on every write.
* Correlation id stamped onto every object written.
"""

from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import urlparse

from botocore.exceptions import BotoCoreError

from medialake_node_core import redaction
from medialake_node_core.correlation import CORRELATION_HEADER

__all__ = [
    "CORRELATION_METADATA_KEY",
    "EPHEMERAL_TAG_KEY",
    "EPHEMERAL_TAG_VALUE",
    "PENDING_TAG_KEY",
    "PENDING_TAG_VALUE",
    "RETENTION_EPHEMERAL",
    "RETENTION_PERMANENT",
    "PrefixViolationError",
    "S3Helpers",
    "clear_pending_tag",
    "is_missing_object",
    "parse_s3_uri",
]

#: ``ClientError`` codes that mean "the object is not there" — and nothing else.
_MISSING_OBJECT_CODES = frozenset({"NoSuchKey", "404", "NotFound"})


def is_missing_object(exc: BaseException) -> bool:
    """True when ``exc`` says the object does not exist, and only then.

    The middleware reads several documents that may legitimately be absent (a
    downstream node's own ``input.json``, an upstream that wrote nothing). Treating
    EVERY read failure as "absent" turned AccessDenied, throttling and a wrong
    prefix into an empty input, and the node then succeeded having processed
    nothing. Everything this function rejects must be raised and classified.

    ``FileNotFoundError`` / ``KeyError`` are accepted for in-memory test doubles;
    botocore never raises either for a missing object.
    """
    if isinstance(exc, FileNotFoundError | KeyError):
        return True
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error")
        if isinstance(error, dict) and str(error.get("Code") or "") in _MISSING_OBJECT_CODES:
            return True
    return False


#: S3 user-metadata header key used to stamp the correlation id.
#: Lower-cased because S3 stores metadata keys case-insensitively but
#: returns them lower-cased.
CORRELATION_METADATA_KEY = CORRELATION_HEADER.lower()

#: Object tag on a managed copy that has been PUBLISHED but not yet REGISTERED as a
#: representation. Set by :meth:`S3Helpers.copy_to_managed`, cleared by
#: :func:`clear_pending_tag` once the Asset Service has accepted the registration,
#: and the Derived bucket's lifecycle expires anything still carrying it after
#: seven days. That is the whole orphan sweeper: a run that publishes and then dies
#: before registering leaves bytes nothing references, and without the tag nothing
#: would ever delete them (finding 21). Mirrored by
#: ``infra/constructs/data/derived_bucket.py::DerivedBucket.PENDING_TAG_KEY``.
PENDING_TAG_KEY = "medialake:pending"
PENDING_TAG_VALUE = "true"

#: Object tag on a managed copy that is short-lived by design (person-faces): the
#: live ``faces`` frames and the live face crops. The Derived bucket's
#: ``ExpireEphemeralFrames`` rule deletes anything carrying it 7 days after creation,
#: whether or not it was registered. Clearing the pending tag keeps this one
#: (:func:`clear_pending_tag` removes only :data:`PENDING_TAG_KEY`), so the pending rule
#: never deletes such an object early and the ephemeral rule always does. Mirrored by
#: ``infra/constructs/data/derived_bucket.py::DerivedBucket.EPHEMERAL_TAG_KEY``.
EPHEMERAL_TAG_KEY = "medialake:retention"
EPHEMERAL_TAG_VALUE = "ephemeral"
#: ``retention`` values of the publish helpers.
RETENTION_PERMANENT = "permanent"
RETENTION_EPHEMERAL = "ephemeral"
_RETENTIONS = (RETENTION_PERMANENT, RETENTION_EPHEMERAL)


def _publish_tagging(retention: str | None) -> str:
    """The ``Tagging`` header of a managed copy: pending, plus the ephemeral tag if asked."""
    value = RETENTION_PERMANENT if retention is None else retention
    if value not in _RETENTIONS:
        raise ValueError(f"retention must be one of {list(_RETENTIONS)}; got {retention!r}")
    tags = f"{PENDING_TAG_KEY}={PENDING_TAG_VALUE}"
    if value == RETENTION_EPHEMERAL:
        tags += f"&{EPHEMERAL_TAG_KEY}={EPHEMERAL_TAG_VALUE}"
    return tags


def clear_pending_tag(client: Any, uri: str) -> bool:
    """Remove :data:`PENDING_TAG_KEY` from a managed object, keeping its other tags.

    Called after a successful representation registration. Returns ``True`` when
    the tag was present and removed, ``False`` when there was nothing to clear.
    Any S3 error propagates — the caller decides whether registration bookkeeping
    is allowed to fail the step (it should not; see ``AssetAccessor``).
    """
    bucket, key = parse_s3_uri(uri)
    current = client.get_object_tagging(Bucket=bucket, Key=key).get("TagSet") or []
    remaining = [t for t in current if t.get("Key") != PENDING_TAG_KEY]
    if len(remaining) == len(current):
        return False
    if remaining:
        client.put_object_tagging(Bucket=bucket, Key=key, Tagging={"TagSet": remaining})
    else:
        client.delete_object_tagging(Bucket=bucket, Key=key)
    return True


class PrefixViolationError(ValueError):
    """Raised when an S3 write is attempted outside the execution prefix.

    Attributes:
        bucket: The bucket the write was attempted against.
        key: The offending S3 key.
        expected_prefix: The execution-scoped prefix the key should have
            started with.
    """

    def __init__(self, *, bucket: str, key: str, expected_prefix: str) -> None:
        self.bucket = bucket
        self.key = key
        self.expected_prefix = expected_prefix
        super().__init__(
            f"S3 write outside execution prefix: s3://{bucket}/{key} "
            f"(expected prefix '{expected_prefix}')",
        )


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """Split an ``s3://bucket/key`` URI into ``(bucket, key)``.

    Args:
        uri: The URI to parse.

    Returns:
        A ``(bucket, key)`` tuple.  The key has any leading slashes
        stripped.

    Raises:
        ValueError: If ``uri`` does not start with ``s3://`` or has no
            bucket component.
    """
    parsed = urlparse(uri)
    if parsed.scheme != "s3":
        msg = f"Not an s3:// URI: {uri!r}"
        raise ValueError(msg)
    bucket = parsed.netloc
    if not bucket:
        msg = f"S3 URI missing bucket: {uri!r}"
        raise ValueError(msg)
    key = parsed.path.lstrip("/")
    return bucket, key


class S3Helpers:
    """Injectable S3 read/write helper used by :class:`NodeContext`.

    All writes carry the execution-scoped prefix enforcement and the
    correlation-id metadata stamp described in the module docstring.

    Args:
        bucket: Pipeline data bucket.
        tenant_id: Tenant owning the execution.
        pipeline_id: Pipeline owning the execution.
        execution_id: Current execution id.
        correlation_id: Correlation id stamped onto every object.
        s3_client: Optional ``boto3`` S3 client used for tests.  When
            not supplied, a lazy client is created on first use.
        execution_prefix: Optional authoritative execution prefix handed
            down through the SFN ``context`` block. When provided it is
            used verbatim for every key built by this helper. When absent
            the prefix is derived from ``tenant_id``/``pipeline_id``/
            ``execution_id`` — but note the ASL may carry a display name
            (e.g. the state-machine name) in ``pipeline_id``, so the
            derived form can disagree with the prefix the trigger worker
            seeded objects under. Prefer passing the explicit prefix.
    """

    #: How many retries are attempted on transient ``BotoCoreError``
    #: failures (1 retry = 2 total attempts).
    _MAX_RETRIES: int = 1

    def __init__(
        self,
        *,
        bucket: str,
        tenant_id: str,
        pipeline_id: str,
        execution_id: str,
        correlation_id: str,
        s3_client: Any = None,
        execution_prefix: str | None = None,
    ) -> None:
        self.bucket = bucket
        self.tenant_id = tenant_id
        self.pipeline_id = pipeline_id
        self.execution_id = execution_id
        self.correlation_id = correlation_id
        self._s3_client = s3_client
        # Normalise to a single trailing slash when provided.
        self._execution_prefix = f"{execution_prefix.rstrip('/')}/" if execution_prefix else None
        #: Staged artifacts recorded by the publish helpers, in
        #: ``{name, role, s3_uri, content_type, size_bytes}`` shape. The
        #: middleware merges these into the run's artifact records at persist
        #: time, so published essence appears on the step row (and in step
        #: evidence) without the ``discover=true`` prefix sweep.
        self.published_artifacts: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # Lazy client
    # ------------------------------------------------------------------

    @property
    def client(self) -> Any:
        """Return the injected S3 client or a lazy ``boto3`` client."""
        if self._s3_client is None:
            import boto3

            self._s3_client = boto3.client("s3")
        return self._s3_client

    # ------------------------------------------------------------------
    # Path builders
    # ------------------------------------------------------------------

    @property
    def execution_prefix(self) -> str:
        """The execution-scoped S3 key prefix (no leading slash, trailing ``/``).

        The explicit prefix from the SFN context wins; the derived form is a
        fallback for callers constructed without one (older tests / tools).
        """
        if self._execution_prefix:
            return self._execution_prefix
        return f"executions/{self.tenant_id}/{self.pipeline_id}/{self.execution_id}/"

    def _execution_uri(self, suffix: str) -> str:
        """Build an ``s3://`` URI rooted at the execution prefix."""
        return f"s3://{self.bucket}/{self.execution_prefix}{suffix}"

    def node_input_uri(self, instance_id: str) -> str:
        """Return the canonical ``input.json`` URI for a node instance."""
        return self._execution_uri(f"nodes/{instance_id}/input.json")

    def node_output_uri(self, instance_id: str) -> str:
        """Return the canonical ``output.json`` URI for a node instance."""
        return self._execution_uri(f"nodes/{instance_id}/output.json")

    def node_metadata_uri(self, instance_id: str) -> str:
        """Return the canonical ``metadata.json`` URI for a node instance."""
        return self._execution_uri(f"nodes/{instance_id}/metadata.json")

    def node_error_uri(self, instance_id: str) -> str:
        """Return the canonical ``error.json`` URI for a node instance."""
        return self._execution_uri(f"nodes/{instance_id}/error.json")

    def node_resolved_config_uri(self, instance_id: str) -> str:
        """Return the canonical ``resolved-config.json`` URI for a node instance.

        The fully-substituted config the handler ran with, secrets in reference
        form. Distinct from the authored template stored on the pipeline.
        """
        return self._execution_uri(f"nodes/{instance_id}/resolved-config.json")

    def node_calls_uri(self, instance_id: str) -> str:
        """Return the canonical ``calls.json`` URI for a node instance.

        The outbound calls the handler made — model invocations, HTTP, AWS SDK —
        each with its request and response, redacted (see ``call_recorder``).
        """
        return self._execution_uri(f"nodes/{instance_id}/calls.json")

    def node_artifact_uri(self, instance_id: str, name: str) -> str:
        """Return the canonical artifact URI for a named file under a node."""
        return self._execution_uri(f"nodes/{instance_id}/artifacts/{name}")

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def get_json(self, uri: str) -> dict[str, Any]:
        """Fetch ``uri`` from S3 and decode it as JSON.

        Args:
            uri: ``s3://`` URI to read.

        Returns:
            The decoded JSON payload.

        Raises:
            ValueError: If the URI is malformed.
        """
        bucket, key = parse_s3_uri(uri)
        resp = self.client.get_object(Bucket=bucket, Key=key)
        body = resp["Body"].read()
        if isinstance(body, bytes):
            body = body.decode("utf-8")
        return json.loads(body)

    def get_run_json(self, uri: str, *, max_bytes: int) -> Any:
        """Read a JSON document THIS run wrote, by URI, with a size cap.

        For a list handed from step to step by reference (HTTP Request's
        ``items_uri``): the URI comes from config or an upstream output, so it is
        confined to this execution's prefix — a step cannot read another run's or
        another tenant's objects by naming them. Raises ``PrefixViolationError``
        outside the prefix and ``ValueError`` over ``max_bytes`` or for non-JSON.
        """
        bucket, key = parse_s3_uri(uri)
        self._enforce_prefix(bucket, key)
        resp = self.client.get_object(Bucket=bucket, Key=key)
        length = int(resp.get("ContentLength") or 0)
        if length > max_bytes:
            raise ValueError(f"{uri} is {length} bytes, over the {max_bytes}-byte limit")
        body = resp["Body"].read(max_bytes + 1)
        if len(body) > max_bytes:
            raise ValueError(f"{uri} is over the {max_bytes}-byte limit")
        try:
            return json.loads(body)
        except ValueError as exc:
            raise ValueError(f"{uri} is not JSON") from exc

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def put_json(self, uri: str, data: dict[str, Any]) -> None:
        """Write ``data`` as JSON to ``uri`` under the execution prefix.

        Args:
            uri: Destination ``s3://`` URI.  Must start with the
                execution prefix.
            data: JSON-serialisable payload.

        Raises:
            PrefixViolationError: If the key does not start with the
                execution prefix.
        """
        body = json.dumps(data, default=str).encode("utf-8")
        self.put_bytes(uri, body, "application/json")

    def put_bytes(self, uri: str, body: bytes, content_type: str) -> None:
        """Write raw bytes to ``uri`` under the execution prefix.

        Args:
            uri: Destination ``s3://`` URI.  Must start with the
                execution prefix.
            body: Raw bytes to upload.
            content_type: MIME type set on the S3 object.

        Raises:
            PrefixViolationError: If the key does not start with the
                execution prefix.
        """
        bucket, key = parse_s3_uri(uri)
        self._enforce_prefix(bucket, key)
        # A node that put one of its own API keys into what it writes has a bug;
        # the write is refused rather than scrubbed (see redaction module doc).
        redaction.assert_no_secret(body, where=uri)
        metadata = {CORRELATION_METADATA_KEY: self.correlation_id}

        last_error: BaseException | None = None
        for attempt in range(self._MAX_RETRIES + 1):
            try:
                self.client.put_object(
                    Bucket=bucket,
                    Key=key,
                    Body=body,
                    ContentType=content_type,
                    Metadata=metadata,
                )
                return
            except BotoCoreError as exc:
                last_error = exc
                if attempt >= self._MAX_RETRIES:
                    raise
        # Defensive fallback — the loop either returned or re-raised.
        if last_error is not None:  # pragma: no cover - unreachable
            raise last_error

    # ------------------------------------------------------------------
    # Publishing managed essence — stage in the step folder, then copy
    # ------------------------------------------------------------------

    def publish_managed_bytes(
        self,
        *,
        instance_id: str,
        name: str,
        body: bytes,
        content_type: str,
        destination_uri: str,
        retention: str | None = None,
    ) -> str:
        """Stage bytes in this step's folder, then copy them to ``destination_uri``.

        **This is the only sanctioned way for a node to publish managed
        essence.** Every byte a node produces lands in its own step folder
        first, and the managed (Derived) copy is made from there.

        Why staging rather than writing straight to the Derived location:

        * **The evidence has to outlive the run.** A proxy written only to its
          Derived representation path is outside the execution prefix, so the
          step-evidence scope guard cannot list or presign it and the step
          inspector shows nothing for the step that produced it. Staging is
          what makes "show me what this step produced" answerable after the
          execution has finished.
        * **It costs nothing durable.** The pipeline-data bucket expires every
          object after 90 days, so the staged copy self-cleans while the
          Derived copy remains canonical and permanent.
        * **It keeps the prefix invariant real.** The staged write goes through
          :meth:`put_bytes` and is prefix-enforced; the Derived write
          is a server-side ``CopyObject`` from that verified object rather than
          an unbounded ``PutObject`` a node could aim anywhere. Nodes no longer
          need to reach for :attr:`client` to publish, which is how the
          invariant was being bypassed in practice.

        This **supersedes** the write-allowlist extension ("resolved
        decision #7" — write managed bytes directly to the registered prefix,
        no copy). That mechanism was never implemented: no allowlist exists
        here, so essence nodes bypassed the guard entirely via
        ``ctx.s3.client.put_object``. The copy is cheap and buys inspectable
        evidence, so the copy wins.

        Args:
            instance_id: This node's instance id — the step folder to stage in.
            name: Artifact filename, e.g. ``"proxy.mp3"``.
            body: The bytes to publish.
            content_type: MIME type set on BOTH copies.
            destination_uri: The managed ``s3://`` URI (the representation
                location a ``representation-register`` node will record).
            retention: ``permanent`` (default) or ``ephemeral``; see
                :meth:`copy_to_managed`.

        Returns:
            ``destination_uri``, for convenience when building the component.

        Raises:
            PrefixViolationError: If the staged key escapes the execution
                prefix.
            ValueError: If ``destination_uri`` is malformed.
        """
        _publish_tagging(retention)  # refuse an unknown retention before any write
        staged_uri = self.node_artifact_uri(instance_id, name)
        self.put_bytes(staged_uri, body, content_type)
        self.copy_to_managed(
            staged_uri=staged_uri,
            destination_uri=destination_uri,
            content_type=content_type,
            retention=retention,
        )
        self.published_artifacts.append(
            {
                "name": name,
                "role": "artifact",
                "s3_uri": staged_uri,
                "content_type": content_type,
                "size_bytes": len(body),
            }
        )
        return destination_uri

    def publish_managed_file(
        self,
        *,
        instance_id: str,
        name: str,
        path: str,
        content_type: str,
        destination_uri: str,
        retention: str | None = None,
    ) -> str:
        """Stage a local file in this step's folder, then copy to ``destination_uri``.

        The streaming sibling of :meth:`publish_managed_bytes`, for producers
        whose output lives on disk (an ffmpeg transcode, a rendered document).
        ``upload_file`` streams from disk in parts, so a multi-hour stem never
        has to fit in memory — the reason audio-proxy 1.1.0 stopped reading
        its MP3 into a ``bytes`` at all.

        Same rule, same guarantees as :meth:`publish_managed_bytes`: the
        staged write is prefix-enforced, the managed copy is a
        server-side ``CopyObject`` from that verified object, and the staged
        copy is what keeps the output inspectable in step evidence after the
        run (it expires with the pipeline-data bucket's 90-day lifecycle).

        Args:
            instance_id: This node's instance id — the step folder to stage in.
            name: Artifact filename, e.g. ``"proxy.mp3"``.
            path: Local filesystem path of the produced file.
            content_type: MIME type set on BOTH copies.
            destination_uri: The managed ``s3://`` URI.
            retention: ``permanent`` (default) or ``ephemeral``; see
                :meth:`copy_to_managed`.

        Returns:
            ``destination_uri``, for convenience when building the component.

        Raises:
            PrefixViolationError: If the staged key escapes the execution
                prefix.
            ValueError: If ``destination_uri`` is malformed.
        """
        _publish_tagging(retention)  # refuse an unknown retention before any write
        staged_uri = self.node_artifact_uri(instance_id, name)
        staged_bucket, staged_key = parse_s3_uri(staged_uri)
        self._enforce_prefix(staged_bucket, staged_key)
        self.client.upload_file(
            path,
            staged_bucket,
            staged_key,
            ExtraArgs={
                "ContentType": content_type,
                "Metadata": {CORRELATION_METADATA_KEY: self.correlation_id},
            },
        )
        self.copy_to_managed(
            staged_uri=staged_uri,
            destination_uri=destination_uri,
            content_type=content_type,
            retention=retention,
        )
        self.published_artifacts.append(
            {
                "name": name,
                "role": "artifact",
                "s3_uri": staged_uri,
                "content_type": content_type,
                "size_bytes": os.path.getsize(path),
            }
        )
        return destination_uri

    def copy_to_managed(
        self,
        *,
        staged_uri: str,
        destination_uri: str,
        content_type: str | None = None,
        retention: str | None = None,
    ) -> str:
        """Server-side copy a staged object to its managed destination.

        Split out from :meth:`publish_managed_bytes` for producers whose bytes
        are already staged — a subprocess that wrote straight to the step
        folder, or a prefix of thousands of frames copied one entry at a time.

        The source MUST be inside the execution prefix: a copy is only
        trustworthy as a publish step if what it copies was itself written
        under the invariant.

        Note: ``CopyObject`` handles objects up to 5 GB in a single call —
        ample for proxies and stems (an hour of 128 kbps MP3 is ~58 MB). A
        producer of larger essence would need a multipart copy here.

        ``retention`` (person-faces): ``permanent`` (the default, the behaviour
        before the option existed) tags the copy pending only; ``ephemeral`` also tags it
        ``medialake:retention=ephemeral``, which the Derived bucket's
        ``ExpireEphemeralFrames`` rule deletes after 7 days whether or not a registration
        cleared the pending tag. Any other value raises ``ValueError`` before any write.
        """
        tagging = _publish_tagging(retention)
        src_bucket, src_key = parse_s3_uri(staged_uri)
        self._enforce_prefix(src_bucket, src_key)
        dst_bucket, dst_key = parse_s3_uri(destination_uri)

        extra: dict[str, Any] = {
            "Metadata": {CORRELATION_METADATA_KEY: self.correlation_id},
            "MetadataDirective": "REPLACE",
            # Published, not yet registered. The registration clears it; the
            # bucket lifecycle deletes whatever still carries it after 7 days.
            "Tagging": tagging,
            "TaggingDirective": "REPLACE",
        }
        if content_type:
            extra["ContentType"] = content_type

        self.client.copy_object(
            Bucket=dst_bucket,
            Key=dst_key,
            CopySource={"Bucket": src_bucket, "Key": src_key},
            **extra,
        )
        return destination_uri

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _enforce_prefix(self, bucket: str, key: str) -> None:
        """Guard: raise unless ``key`` lives under the execution prefix."""
        expected = self.execution_prefix
        if bucket != self.bucket or not key.startswith(expected):
            raise PrefixViolationError(
                bucket=bucket,
                key=key,
                expected_prefix=f"s3://{self.bucket}/{expected}",
            )

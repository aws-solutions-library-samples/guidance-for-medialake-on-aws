"""Run artifact contract — bulk node output by reference, not by value.

Step Functions task payloads cap at **256 KiB**. A two-hour broadcast produces
7,327 face detections. So a node that hands its results to the next node through
Step Functions state does not work on real media, and the failure is not graceful:
the execution dies with ``States.DataLimitExceeded`` at whatever asset first
crosses the line. This module is the alternative — every bulk-producing node writes
an immutable, versioned artifact and emits only a reference:

.. code-block:: text

    s3://{pipeline_bucket}/tenants/{tenant_id}/runs/{run_id}/artifacts/{stage}/
      manifest.json          # schema_version, producer, part list, sha256/part,
                             # per-part item counts, total_items, created_at
      part-00000.jsonl.gz    # <= MAX_ITEMS_PER_PART items or MAX_PART_BYTES
      part-00001.jsonl.gz

.. code-block:: json

    {"artifact": {"uri": "s3://.../artifacts/track/manifest.json",
                  "schema_version": 1, "total_items": 7327,
                  "parts": 3, "sha256": "..."}}

is the *entire* inter-node payload.

**Why a shared helper rather than a convention.** Five rules have to hold together
or the contract provides nothing, and each is easy to get subtly wrong once per
node:

1. **Immutable.** A retried attempt writes under its own attempt id and repoints
   the reference. Nothing is ever overwritten, so a reader holding a reference
   cannot have the ground move under it mid-read.
2. **Run-scoped and deterministic keys.** Cleanup is one prefix delete, erasure can
   enumerate a person's evidence by walking the run prefix, and a re-run cannot
   collide with a prior run's parts.
3. **Checksums verified on read.** A truncated artifact must never become a
   truncated lane — which is what a missing part would silently produce, since the
   consumer would write however many rows it managed to read and commit them as a
   complete version.
4. **Its own retention clock.** ``RUN_ARTIFACT_TTL_DAYS`` from run completion, not
   the bucket's 90-day lifecycle. The prefix holds face crops; an unbounded
   lifetime there is a privacy liability, not a storage bill.
5. **Tenant-prefix enforcement**, in software, so a bug cannot write one tenant's
   artifacts into another's prefix even where the bucket policy would allow it.

**The prefix is deliberately NOT the execution prefix.** ``S3Helpers`` enforces
``executions/{tenant}/{pipeline}/{execution}/``; artifacts live under
``tenants/{tenant}/runs/{run}/``. Two reasons, both structural: the retention clock
above belongs to the artifact rather than to the execution payload, and erasure
enumerates by RUN — a person's evidence spans the runs that saw them, not the
executions of one pipeline.

"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from medialake_node_core.s3_helpers import parse_s3_uri

__all__ = [
    "ARTIFACT_SCHEMA_VERSION",
    "MAX_ITEMS_PER_PART",
    "MAX_PART_BYTES",
    "STAGES",
    "ArtifactIntegrityError",
    "ArtifactManifest",
    "ArtifactReader",
    "ArtifactReference",
    "ArtifactWriter",
    "artifact_prefix",
    "read_artifact",
    "write_artifact",
]

#: Manifest schema version. Bumped only for a breaking manifest shape change; a
#: reader refuses a version it does not know rather than guessing at the fields,
#: because a partially understood manifest is how a truncated read happens.
ARTIFACT_SCHEMA_VERSION = 1

#: Part-size bounds. Two independent caps because either alone leaves a
#: pathological case: 10,000 tiny rows is a small file, and 10,000 rows each
#: carrying a 4 KB crop reference list is not.
MAX_ITEMS_PER_PART = 10_000
MAX_PART_BYTES = 32 * 1024 * 1024

#: Artifact stages. A closed set: the stage is part of the S3 key, so a
#: typo would write an artifact nothing looks for — a silently empty next stage
#: rather than an error.
STAGES: frozenset[str] = frozenset(
    {
        "frames",
        "detect",
        "track",
        "cluster",
        "appearance",
        "candidate",
        "identity-overlay",
        "segments",
        # The shot lane. `shot-plan` is the coarse-frame plan `shot-embed`'s map
        # iterates; `shot-embed` is one chunk's vectors; `shot-centroids` is the per-shot
        # mean that `store-embeddings` writes to the 384-dim index. `shot-detect`'s LANE
        # rows go to `segments` with every other lane, because a lane is a lane.
        "shot-plan",
        "shot-embed",
        "shot-centroids",
        "shot-detect",
        # The speech-diarization lane. Every one of these is a payload whose SIZE IS A
        # PROPERTY OF THE CONTENT rather than of any node's configuration, which is what
        # makes an artifact the only correct transport for it: a Step Functions payload
        # caps at 256 KB, and measured on a 65 s two-speaker clip the inline forms were
        # already 1284 B/s (`voiceprints`) and 1322 B/s (`voice-vectors`) — a ceiling of
        # about 3.2 MINUTES of audio, reached long before any model's own limit.
        #
        # `words` is the aligner's word timings; `voiceprints` is one 256-float speaker
        # embedding per sentence; `voice-vectors` is the same embeddings shaped for the
        # vector index, which `store-embeddings` already reads from an artifact.
        #
        # `asr-words` is the ASR's own `{word, probability}` rows, which `align-words` joins
        # onto the timings it gets from the aligner. It is here for the same size reason and
        # for a correctness one: the document used to publish the aligner's CTC posterior
        # under `probability`, and m2cv6 publishes WHISPER's — measured 0.2130 median against
        # its 0.9930 on the same audio.
        "words",
        "asr-words",
        "voiceprints",
        "voice-vectors",
    }
)

_STAGE_PATTERN = re.compile(r"^[a-z][a-z0-9-]*[a-z0-9]$")
_PART_NAME = "part-{index:05d}.jsonl.gz"
_MANIFEST_NAME = "manifest.json"


class ArtifactIntegrityError(RuntimeError):
    """An artifact could not be read as the manifest describes it.

    Raised — never absorbed into a partial result — for a checksum mismatch, a
    missing part, an item-count disagreement, or an unknown schema version. Each
    of those means the bytes on S3 are not what the producer wrote, and the only
    safe response is to fail the consuming step: a consumer that carried on would
    publish a truncated lane version and commit it as complete.
    """


def artifact_prefix(tenant_id: str, run_id: str, stage: str, *, attempt: str = "") -> str:
    """Build the S3 key prefix for one artifact stage.

    Args:
        tenant_id: Owning tenant — the first path component, so tenant isolation
            is a prefix property rather than a filter.
        run_id: The producing run (``node_run_id``). Run-scoped rather than
            execution-scoped so erasure can enumerate by run and cleanup is one
            prefix delete.
        stage: One of :data:`STAGES`.
        attempt: Optional retry-attempt discriminator. A retried attempt writes
            under its own sub-prefix and the reference is repointed, so an
            artifact is never overwritten in place — a reader holding the old
            reference still reads consistent bytes.

    Returns:
        The prefix, with a trailing slash and no leading slash.

    Raises:
        ValueError: on an empty tenant/run, or a stage outside :data:`STAGES`.
    """
    if not tenant_id or not tenant_id.strip():
        raise ValueError("artifact prefix requires a tenant_id")
    if not run_id or not run_id.strip():
        raise ValueError("artifact prefix requires a run_id")
    _validate_stage(stage)
    for label, value in (("tenant_id", tenant_id), ("run_id", run_id), ("attempt", attempt)):
        if "/" in value:
            raise ValueError(f"{label} must not contain '/': {value!r}")
    suffix = f"{attempt.strip()}/" if attempt and attempt.strip() else ""
    return f"tenants/{tenant_id}/runs/{run_id}/artifacts/{stage}/{suffix}"


def _validate_stage(stage: str) -> None:
    if stage not in STAGES:
        # A closed set rather than a pattern: an unknown stage writes an artifact
        # nothing reads, which surfaces as an empty next stage rather than an
        # error — the most expensive shape of typo.
        raise ValueError(
            f"unknown artifact stage {stage!r}; expected one of {sorted(STAGES)}. "
            "Add the stage to STAGES if a new one is genuinely needed — the stage "
            "is part of the S3 key, so an unrecognised value writes an artifact "
            "no consumer looks for."
        )
    if not _STAGE_PATTERN.match(stage):  # pragma: no cover - STAGES is curated
        raise ValueError(f"stage {stage!r} is not a valid path segment")


@dataclass(frozen=True)
class ArtifactReference:
    """The inter-node payload — a pointer plus enough to validate it.

    ``total_items`` and ``parts`` ride the reference, not just the manifest, so a
    consumer can size its work (chunk count, Map fan-out) without a preliminary S3
    read, and so a state-machine choice can branch on "zero items" without one.
    """

    uri: str
    schema_version: int = ARTIFACT_SCHEMA_VERSION
    total_items: int = 0
    parts: int = 0
    sha256: str = ""

    def to_payload(self) -> dict[str, Any]:
        """Render as the ``{"artifact": {...}}`` block a node emits."""
        return {
            "artifact": {
                "uri": self.uri,
                "schema_version": self.schema_version,
                "total_items": self.total_items,
                "parts": self.parts,
                "sha256": self.sha256,
            }
        }

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> ArtifactReference:
        """Parse a reference from a node payload, accepting it bare or wrapped.

        Both shapes appear legitimately: a node emits ``{"artifact": {...}}``, and
        a Map iteration's result list carries the inner blocks directly.
        """
        block = payload.get("artifact") if "artifact" in payload else payload
        if not isinstance(block, dict):
            raise ValueError(f"artifact reference must be an object, got {type(block).__name__}")
        uri = str(block.get("uri") or "")
        if not uri:
            raise ValueError("artifact reference carries no 'uri'")
        return cls(
            uri=uri,
            schema_version=int(block.get("schema_version") or ARTIFACT_SCHEMA_VERSION),
            total_items=int(block.get("total_items") or 0),
            parts=int(block.get("parts") or 0),
            sha256=str(block.get("sha256") or ""),
        )


@dataclass(frozen=True)
class ArtifactManifest:
    """The manifest object — what is on S3 beside the parts.

    ``producer`` and ``model_versions`` are provenance rather than mechanism, and
    they are on the manifest rather than in a log because the question "which
    model version produced these detections" is asked of the artifact months later,
    by someone who does not have the run's logs.
    """

    schema_version: int
    stage: str
    run_id: str
    tenant_id: str
    producer: dict[str, Any]
    parts: list[dict[str, Any]]
    total_items: int
    created_at: str
    model_versions: dict[str, str] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        """Render the manifest for storage."""
        body: dict[str, Any] = {
            "schema_version": self.schema_version,
            "stage": self.stage,
            "run_id": self.run_id,
            "tenant_id": self.tenant_id,
            "producer": self.producer,
            "parts": self.parts,
            "total_items": self.total_items,
            "created_at": self.created_at,
        }
        if self.model_versions:
            body["model_versions"] = self.model_versions
        body.update(self.extra)
        return body

    @classmethod
    def from_json(cls, body: dict[str, Any]) -> ArtifactManifest:
        """Parse a stored manifest, refusing a schema version we do not know.

        Refusing rather than best-effort-parsing is the point: a future manifest
        may move or reinterpret a field, and a reader that guessed would compute a
        wrong part list — which is a truncated read, the failure this module
        exists to prevent.
        """
        version = int(body.get("schema_version") or 0)
        if version != ARTIFACT_SCHEMA_VERSION:
            raise ArtifactIntegrityError(
                f"artifact manifest schema_version {version} is not supported "
                f"(this reader understands {ARTIFACT_SCHEMA_VERSION}). Refusing to "
                "guess at the part list rather than risk a truncated read."
            )
        known = {
            "schema_version",
            "stage",
            "run_id",
            "tenant_id",
            "producer",
            "parts",
            "total_items",
            "created_at",
            "model_versions",
        }
        return cls(
            schema_version=version,
            stage=str(body.get("stage") or ""),
            run_id=str(body.get("run_id") or ""),
            tenant_id=str(body.get("tenant_id") or ""),
            producer=dict(body.get("producer") or {}),
            parts=list(body.get("parts") or []),
            total_items=int(body.get("total_items") or 0),
            created_at=str(body.get("created_at") or ""),
            model_versions=dict(body.get("model_versions") or {}),
            extra={key: value for key, value in body.items() if key not in known},
        )


class ArtifactWriter:
    """Stream items into gzipped JSONL parts and publish a manifest.

    Streaming rather than building a list: the whole reason for the contract is
    that the item set does not fit in memory-cheap places, and a writer that
    accumulated everything before flushing would reintroduce the ceiling one layer
    down.
    """

    def __init__(
        self,
        s3_client: Any,
        *,
        bucket: str,
        tenant_id: str,
        run_id: str,
        stage: str,
        producer: dict[str, Any],
        attempt: str = "",
        model_versions: dict[str, str] | None = None,
        max_items_per_part: int = MAX_ITEMS_PER_PART,
        max_part_bytes: int = MAX_PART_BYTES,
    ) -> None:
        if not bucket:
            raise ValueError("ArtifactWriter requires a bucket")
        if max_items_per_part < 1:
            raise ValueError("max_items_per_part must be >= 1")
        if max_part_bytes < 1:
            raise ValueError("max_part_bytes must be >= 1")
        self._s3 = s3_client
        self._bucket = bucket
        self._prefix = artifact_prefix(tenant_id, run_id, stage, attempt=attempt)
        self._tenant_id = tenant_id
        self._run_id = run_id
        self._stage = stage
        self._producer = dict(producer)
        self._model_versions = dict(model_versions or {})
        self._max_items = max_items_per_part
        self._max_bytes = max_part_bytes

    @property
    def prefix(self) -> str:
        """The artifact prefix these parts land under."""
        return self._prefix

    def write(self, items: Iterable[dict[str, Any]]) -> ArtifactReference:
        """Write ``items`` as parts + manifest and return the reference.

        An EMPTY item set writes a real artifact with zero parts, rather than
        returning nothing. That distinction carries information the consumer
        needs: "this stage ran and found nothing" is a different fact from "this
        stage did not run", and collapsing them would make a failed producer look
        like an asset with no faces in it.
        """
        parts: list[dict[str, Any]] = []
        for index, (payload, count) in enumerate(self._batched(items)):
            digest = hashlib.sha256(payload).hexdigest()
            name = _PART_NAME.format(index=index)
            self._s3.put_object(
                Bucket=self._bucket,
                Key=f"{self._prefix}{name}",
                Body=payload,
                ContentType="application/x-jsonlines",
                ContentEncoding="gzip",
            )
            parts.append({"name": name, "items": count, "sha256": digest, "bytes": len(payload)})

        manifest = ArtifactManifest(
            schema_version=ARTIFACT_SCHEMA_VERSION,
            stage=self._stage,
            run_id=self._run_id,
            tenant_id=self._tenant_id,
            producer=self._producer,
            parts=parts,
            total_items=sum(part["items"] for part in parts),
            created_at=datetime.now(UTC).isoformat(),
            model_versions=self._model_versions,
        )
        manifest_body = json.dumps(manifest.to_json(), sort_keys=True).encode("utf-8")
        manifest_key = f"{self._prefix}{_MANIFEST_NAME}"
        # The manifest is written LAST, and that ordering is the atomicity story:
        # until it exists there is nothing for a consumer to resolve, so a writer
        # that dies mid-way leaves orphaned parts (reaped by the sweeper) rather
        # than a manifest promising parts that were never written.
        self._s3.put_object(
            Bucket=self._bucket,
            Key=manifest_key,
            Body=manifest_body,
            ContentType="application/json",
        )
        return ArtifactReference(
            uri=f"s3://{self._bucket}/{manifest_key}",
            schema_version=ARTIFACT_SCHEMA_VERSION,
            total_items=manifest.total_items,
            parts=len(parts),
            sha256=hashlib.sha256(manifest_body).hexdigest(),
        )

    def _batched(self, items: Iterable[dict[str, Any]]) -> Iterator[tuple[bytes, int]]:
        """Yield ``(gzipped_part_bytes, item_count)`` respecting both caps.

        The byte cap is measured on the UNCOMPRESSED buffer. Compressing to check
        would mean compressing twice, and the cap exists to bound the consumer's
        memory when it decompresses — which is the uncompressed size, not the
        stored one.
        """
        buffer: list[bytes] = []
        buffered_bytes = 0
        for item in items:
            line = json.dumps(item, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
            if buffer and (
                len(buffer) >= self._max_items or buffered_bytes + len(line) > self._max_bytes
            ):
                yield gzip.compress(b"".join(buffer)), len(buffer)
                buffer = []
                buffered_bytes = 0
            buffer.append(line)
            buffered_bytes += len(line)
        if buffer:
            yield gzip.compress(b"".join(buffer)), len(buffer)


class ArtifactReader:
    """Resolve a reference, verify integrity, and stream the items back."""

    def __init__(self, s3_client: Any) -> None:
        self._s3 = s3_client

    def manifest(self, reference: ArtifactReference | str) -> ArtifactManifest:
        """Fetch and parse the manifest a reference points at."""
        uri = reference if isinstance(reference, str) else reference.uri
        bucket, key = parse_s3_uri(uri)
        if not key.endswith(_MANIFEST_NAME):
            raise ValueError(
                f"artifact reference must point at {_MANIFEST_NAME}, got {uri!r}. A "
                "reference to a part would read one slice and look complete."
            )
        body = self._s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        if isinstance(reference, ArtifactReference) and reference.sha256:
            actual = hashlib.sha256(body).hexdigest()
            if actual != reference.sha256:
                raise ArtifactIntegrityError(
                    f"artifact manifest checksum mismatch at {uri}: reference says "
                    f"{reference.sha256}, bytes hash to {actual}"
                )
        return ArtifactManifest.from_json(json.loads(body))

    def items(self, reference: ArtifactReference | str) -> Iterator[dict[str, Any]]:
        """Stream every item, verifying each part's checksum as it is read.

        Verification happens per part and BEFORE that part's items are yielded, so
        a consumer never processes rows from a part that fails — a lane assembled
        from half a corrupt part would commit as a complete version.

        The total is checked after the last part, because a part list that is
        individually valid can still be incomplete: a manifest written from a
        crashed producer's partial state would have consistent checksums for the
        parts it did write.
        """
        uri = reference if isinstance(reference, str) else reference.uri
        bucket, key = parse_s3_uri(uri)
        prefix = key[: -len(_MANIFEST_NAME)]
        manifest = self.manifest(reference)

        seen = 0
        for part in manifest.parts:
            name = str(part.get("name") or "")
            if not name:
                raise ArtifactIntegrityError(
                    f"artifact manifest at {uri} lists a part with no name"
                )
            raw = self._get_part(bucket, f"{prefix}{name}", uri=uri)
            expected_digest = str(part.get("sha256") or "")
            actual_digest = hashlib.sha256(raw).hexdigest()
            if expected_digest and actual_digest != expected_digest:
                raise ArtifactIntegrityError(
                    f"artifact part {name} checksum mismatch at {uri}: manifest says "
                    f"{expected_digest}, bytes hash to {actual_digest}. Refusing to "
                    "yield rows from a part that is not what the producer wrote."
                )
            decoded = gzip.decompress(raw).decode("utf-8")
            count = 0
            for line in decoded.splitlines():
                if not line.strip():
                    continue
                yield json.loads(line)
                count += 1
            expected_items = int(part.get("items") or 0)
            if expected_items and count != expected_items:
                raise ArtifactIntegrityError(
                    f"artifact part {name} at {uri} holds {count} items, manifest says "
                    f"{expected_items}"
                )
            seen += count

        if seen != manifest.total_items:
            raise ArtifactIntegrityError(
                f"artifact at {uri} yielded {seen} items, manifest total_items is "
                f"{manifest.total_items} — the part list is incomplete"
            )

    def _get_part(self, bucket: str, key: str, *, uri: str) -> bytes:
        try:
            return self._s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        except Exception as exc:  # every failure here is the same fault: unreadable
            raise ArtifactIntegrityError(
                f"artifact part s3://{bucket}/{key} referenced by {uri} could not be "
                f"read ({exc}). A missing part would become a truncated lane."
            ) from exc


def write_artifact(
    s3_client: Any,
    *,
    bucket: str,
    tenant_id: str,
    run_id: str,
    stage: str,
    items: Iterable[dict[str, Any]],
    producer: dict[str, Any],
    attempt: str = "",
    model_versions: dict[str, str] | None = None,
) -> ArtifactReference:
    """Write one artifact stage and return its reference. Convenience wrapper."""
    return ArtifactWriter(
        s3_client,
        bucket=bucket,
        tenant_id=tenant_id,
        run_id=run_id,
        stage=stage,
        producer=producer,
        attempt=attempt,
        model_versions=model_versions,
    ).write(items)


def read_artifact(
    s3_client: Any, reference: ArtifactReference | str | dict[str, Any]
) -> Iterator[dict[str, Any]]:
    """Stream a referenced artifact's items with full integrity verification."""
    if isinstance(reference, dict):
        reference = ArtifactReference.from_payload(reference)
    return ArtifactReader(s3_client).items(reference)

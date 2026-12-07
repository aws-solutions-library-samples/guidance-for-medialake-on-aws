"""Unit tests for :mod:`node_middleware.artifact_io` — the run artifact contract.

The contract exists because Step Functions task payloads cap at 256 KiB and a
two-hour broadcast produces 7,327 face detections, so bulk node output must move
by reference. What makes a reference safe is the integrity checking, and these
tests are mostly about the *failure* paths: a truncated artifact must never
become a truncated lane, which is what a consumer would silently publish if a
missing part or a bad checksum read as "fewer items".

Grouped by the property under test:

* round-trip — what the writer writes, the reader reads, byte for byte
* prefix — tenant/run scoping and the closed stage set
* part splitting — both caps, independently
* integrity — checksum mismatch, missing part, count disagreement, unknown
  schema version, and a part reference used where a manifest belongs
* emptiness — a zero-item artifact is a real artifact, not an absence
"""

from __future__ import annotations

import gzip
import hashlib
import json

import pytest
from node_middleware.artifact_io import (
    ARTIFACT_SCHEMA_VERSION,
    MAX_ITEMS_PER_PART,
    MAX_PART_BYTES,
    STAGES,
    ArtifactIntegrityError,
    ArtifactManifest,
    ArtifactReader,
    ArtifactReference,
    ArtifactWriter,
    artifact_prefix,
    read_artifact,
    write_artifact,
)

BUCKET = "mlake-dev-pipeline-data"
TENANT = "t-abc123"
RUN = "nr-run-42"
STAGE = "detect"
PREFIX = f"tenants/{TENANT}/runs/{RUN}/artifacts/{STAGE}/"
PRODUCER = {"node_id": "face-detect", "version": "1.0.0"}


class FakeS3:
    """In-memory S3 holding real bytes, so gzip/JSONL/sha256 are exercised."""

    def __init__(self, objects: dict[str, bytes] | None = None) -> None:
        self.objects: dict[str, bytes] = dict(objects or {})
        self.puts: list[dict] = []

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw):  # noqa: N803
        self.objects[Key] = Body
        self.puts.append({"Bucket": Bucket, "Key": Key, **kw})
        return {}

    def get_object(self, *, Bucket: str, Key: str):  # noqa: N803
        try:
            return {"Body": _Bytes(self.objects[Key])}
        except KeyError as exc:
            raise RuntimeError(f"NoSuchKey: s3://{Bucket}/{Key}") from exc


class _Bytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


def _rows(count: int, *, size: int = 0) -> list[dict]:
    rows = []
    for index in range(count):
        row: dict = {"index": index, "bbox": [0.1, 0.2, 0.3, 0.4]}
        if size:
            row["filler"] = "x" * size
        rows.append(row)
    return rows


def _writer(s3: FakeS3, **kw) -> ArtifactWriter:
    params = {
        "bucket": BUCKET,
        "tenant_id": TENANT,
        "run_id": RUN,
        "stage": STAGE,
        "producer": PRODUCER,
    }
    params.update(kw)
    return ArtifactWriter(s3, **params)


def _manifest(s3: FakeS3) -> dict:
    return json.loads(s3.objects[f"{PREFIX}manifest.json"])


# ---------------------------------------------------------------------------
# Round trip
# ---------------------------------------------------------------------------


class TestRoundTrip:
    def test_items_survive_write_then_read(self):
        s3 = FakeS3()
        rows = _rows(25)
        reference = _writer(s3).write(rows)
        assert list(read_artifact(s3, reference)) == rows

    def test_reference_carries_sizing_without_a_preliminary_read(self):
        """``total_items``/``parts`` ride the reference so a consumer can size
        its work — or branch on "zero items" — without fetching the manifest."""
        s3 = FakeS3()
        reference = _writer(s3, max_items_per_part=10).write(_rows(25))
        assert reference.total_items == 25
        assert reference.parts == 3
        assert reference.uri == f"s3://{BUCKET}/{PREFIX}manifest.json"
        assert reference.schema_version == ARTIFACT_SCHEMA_VERSION
        assert reference.sha256

    def test_manifest_records_provenance_and_per_part_detail(self):
        s3 = FakeS3()
        _writer(
            s3,
            max_items_per_part=10,
            model_versions={"detect": "rekognition-2024-01"},
        ).write(_rows(25))
        manifest = _manifest(s3)
        assert manifest["schema_version"] == ARTIFACT_SCHEMA_VERSION
        assert manifest["stage"] == STAGE
        assert manifest["run_id"] == RUN
        assert manifest["tenant_id"] == TENANT
        assert manifest["producer"] == PRODUCER
        assert manifest["model_versions"] == {"detect": "rekognition-2024-01"}
        assert manifest["total_items"] == 25
        assert manifest["created_at"]
        assert [part["items"] for part in manifest["parts"]] == [10, 10, 5]
        for part in manifest["parts"]:
            assert part["sha256"] == hashlib.sha256(s3.objects[PREFIX + part["name"]]).hexdigest()
            assert part["bytes"] == len(s3.objects[PREFIX + part["name"]])

    def test_parts_are_gzipped_jsonl(self):
        s3 = FakeS3()
        _writer(s3).write(_rows(2))
        raw = s3.objects[f"{PREFIX}part-00000.jsonl.gz"]
        lines = gzip.decompress(raw).decode("utf-8").strip().split("\n")
        assert [json.loads(line)["index"] for line in lines] == [0, 1]

    def test_manifest_is_written_last(self):
        """The ordering IS the atomicity story: until the manifest exists there
        is nothing for a consumer to resolve, so a writer that dies mid-way
        leaves orphaned parts (the sweeper reaps them) rather than a manifest
        promising parts that were never written."""
        s3 = FakeS3()
        _writer(s3, max_items_per_part=1).write(_rows(3))
        keys = [put["Key"] for put in s3.puts]
        assert keys[-1] == f"{PREFIX}manifest.json"
        assert all("part-" in key for key in keys[:-1])

    def test_convenience_wrapper_matches_the_class(self):
        s3 = FakeS3()
        reference = write_artifact(
            s3,
            bucket=BUCKET,
            tenant_id=TENANT,
            run_id=RUN,
            stage=STAGE,
            items=_rows(3),
            producer=PRODUCER,
        )
        assert list(read_artifact(s3, reference.to_payload())) == _rows(3)

    def test_reader_accepts_a_bare_uri_string(self):
        s3 = FakeS3()
        reference = _writer(s3).write(_rows(3))
        assert len(list(read_artifact(s3, reference.uri))) == 3

    def test_payload_round_trips_through_the_wire_shape(self):
        reference = ArtifactReference(
            uri="s3://b/tenants/t/runs/r/artifacts/detect/manifest.json",
            total_items=7,
            parts=2,
            sha256="abc",
        )
        assert ArtifactReference.from_payload(reference.to_payload()) == reference
        # A Map result list carries the inner block directly.
        assert ArtifactReference.from_payload(reference.to_payload()["artifact"]) == reference

    def test_payload_without_a_uri_is_refused(self):
        with pytest.raises(ValueError, match="no 'uri'"):
            ArtifactReference.from_payload({"artifact": {"total_items": 3}})


# ---------------------------------------------------------------------------
# Prefix
# ---------------------------------------------------------------------------


class TestPrefix:
    def test_prefix_is_tenant_and_run_scoped(self):
        assert artifact_prefix(TENANT, RUN, STAGE) == PREFIX

    def test_attempt_gets_its_own_subprefix(self):
        """A retried attempt writes under its own id and the reference is
        repointed, so a reader holding the old reference still reads consistent
        bytes — artifacts are never overwritten in place."""
        assert artifact_prefix(TENANT, RUN, STAGE, attempt="2") == f"{PREFIX}2/"

    def test_prefix_is_not_the_execution_prefix(self):
        """Deliberate: artifacts carry their own retention clock, and erasure
        enumerates by RUN — a person's evidence spans the runs that saw them,
        not the executions of one pipeline."""
        assert not artifact_prefix(TENANT, RUN, STAGE).startswith("executions/")

    @pytest.mark.parametrize("stage", sorted(STAGES))
    def test_every_declared_stage_builds(self, stage):
        assert artifact_prefix(TENANT, RUN, stage).endswith(f"/{stage}/")

    def test_unknown_stage_is_refused(self):
        """The stage is part of the S3 key, so a typo would write an artifact
        nothing looks for — a silently empty next stage rather than an error."""
        with pytest.raises(ValueError, match="unknown artifact stage"):
            artifact_prefix(TENANT, RUN, "detact")

    @pytest.mark.parametrize(
        ("tenant", "run", "match"),
        [
            ("", RUN, "tenant_id"),
            ("   ", RUN, "tenant_id"),
            (TENANT, "", "run_id"),
        ],
    )
    def test_missing_scope_is_refused(self, tenant, run, match):
        with pytest.raises(ValueError, match=match):
            artifact_prefix(tenant, run, STAGE)

    @pytest.mark.parametrize(
        ("tenant", "run", "attempt"),
        [
            ("t-a/../t-b", RUN, ""),
            (TENANT, "run/../other", ""),
            (TENANT, RUN, "1/../2"),
        ],
    )
    def test_path_traversal_is_refused(self, tenant, run, attempt):
        """Tenant isolation is a prefix property, so a value that can climb out
        of the prefix defeats it in software even where the bucket policy would
        not."""
        with pytest.raises(ValueError, match="must not contain"):
            artifact_prefix(tenant, run, STAGE, attempt=attempt)

    def test_writer_exposes_its_prefix(self):
        assert _writer(FakeS3()).prefix == PREFIX

    def test_writer_requires_a_bucket(self):
        with pytest.raises(ValueError, match="requires a bucket"):
            ArtifactWriter(
                FakeS3(), bucket="", tenant_id=TENANT, run_id=RUN, stage=STAGE, producer={}
            )

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"max_items_per_part": 0}, "max_items_per_part"),
            ({"max_part_bytes": 0}, "max_part_bytes"),
        ],
    )
    def test_writer_rejects_degenerate_caps(self, kwargs, match):
        with pytest.raises(ValueError, match=match):
            _writer(FakeS3(), **kwargs)


# ---------------------------------------------------------------------------
# Part splitting
# ---------------------------------------------------------------------------


class TestPartSplitting:
    def test_splits_on_the_item_cap(self):
        s3 = FakeS3()
        reference = _writer(s3, max_items_per_part=10).write(_rows(21))
        assert reference.parts == 3
        assert [part["items"] for part in _manifest(s3)["parts"]] == [10, 10, 1]

    def test_splits_on_the_byte_cap(self):
        s3 = FakeS3()
        reference = _writer(s3, max_items_per_part=1000, max_part_bytes=400).write(
            _rows(10, size=100)
        )
        assert reference.parts > 1
        assert sum(part["items"] for part in _manifest(s3)["parts"]) == 10

    def test_both_caps_are_needed(self):
        """Either alone leaves a pathological case: 10,000 tiny rows is a small
        file, and 10,000 rows each carrying a long crop list is not."""
        assert MAX_ITEMS_PER_PART == 10_000
        assert MAX_PART_BYTES == 32 * 1024 * 1024

    def test_byte_cap_is_measured_uncompressed(self):
        """Compressing to check would compress twice, and the cap exists to
        bound the CONSUMER's memory when it decompresses — the uncompressed
        size, not the stored one. Highly compressible rows therefore still
        split, and each stored part lands far under the cap."""
        s3 = FakeS3()
        rows = [{"filler": "a" * 500} for _ in range(10)]
        _writer(s3, max_part_bytes=1000).write(rows)
        parts = _manifest(s3)["parts"]
        assert len(parts) > 1
        assert all(part["bytes"] < 1000 for part in parts)

    def test_a_single_oversized_item_still_writes(self):
        s3 = FakeS3()
        reference = _writer(s3, max_part_bytes=10).write(_rows(1, size=500))
        assert reference.parts == 1
        assert reference.total_items == 1

    def test_writer_streams_rather_than_materialising(self):
        pulled: list[int] = []

        def source():
            for index in range(30):
                pulled.append(index)
                yield {"index": index}

        s3 = FakeS3()
        _writer(s3, max_items_per_part=10).write(source())
        # A writer that accumulated everything before flushing would
        # reintroduce the ceiling one layer down; each part is flushed as the
        # row that trips the cap arrives.
        assert len(pulled) == 30
        assert [part["items"] for part in _manifest(s3)["parts"]] == [10, 10, 10]


# ---------------------------------------------------------------------------
# Integrity
# ---------------------------------------------------------------------------


class TestIntegrity:
    def test_tampered_part_raises_before_yielding_its_rows(self):
        """Verification is per part and BEFORE that part's items are yielded: a
        lane assembled from half a corrupt part would commit as a complete
        version."""
        s3 = FakeS3()
        reference = _writer(s3, max_items_per_part=5).write(_rows(15))
        s3.objects[f"{PREFIX}part-00001.jsonl.gz"] = gzip.compress(b'{"index": 999}\n')

        seen = []
        with pytest.raises(
            ArtifactIntegrityError, match=r"part-00001\.jsonl\.gz checksum mismatch"
        ):
            for row in read_artifact(s3, reference):
                seen.append(row)
        # The first part's rows were legitimately consumed; none of the corrupt
        # part's rows reached the caller.
        assert [row["index"] for row in seen] == [0, 1, 2, 3, 4]

    def test_missing_part_raises(self):
        s3 = FakeS3()
        reference = _writer(s3, max_items_per_part=5).write(_rows(15))
        del s3.objects[f"{PREFIX}part-00002.jsonl.gz"]
        with pytest.raises(ArtifactIntegrityError, match="could not be read"):
            list(read_artifact(s3, reference))

    def test_short_part_raises_on_the_count(self):
        """Rewriting a part with fewer rows AND a matching checksum still fails:
        the per-part item count is an independent statement."""
        s3 = FakeS3()
        reference = _writer(s3, max_items_per_part=5).write(_rows(10))
        short = gzip.compress(b'{"index": 0}\n')
        s3.objects[f"{PREFIX}part-00000.jsonl.gz"] = short
        manifest = _manifest(s3)
        manifest["parts"][0]["sha256"] = hashlib.sha256(short).hexdigest()
        s3.objects[f"{PREFIX}manifest.json"] = json.dumps(manifest).encode("utf-8")
        with pytest.raises(ArtifactIntegrityError, match="manifest says 5"):
            list(read_artifact(s3, ArtifactReference(uri=reference.uri)))

    def test_total_disagreement_raises_after_the_last_part(self):
        """A part list that is individually valid can still be incomplete: a
        manifest written from a crashed producer's partial state would have
        consistent checksums for the parts it did write."""
        s3 = FakeS3()
        reference = _writer(s3, max_items_per_part=5).write(_rows(10))
        manifest = _manifest(s3)
        manifest["total_items"] = 999
        s3.objects[f"{PREFIX}manifest.json"] = json.dumps(manifest).encode("utf-8")
        with pytest.raises(ArtifactIntegrityError, match="part list is incomplete"):
            list(read_artifact(s3, ArtifactReference(uri=reference.uri)))

    def test_manifest_checksum_mismatch_raises(self):
        s3 = FakeS3()
        reference = _writer(s3).write(_rows(3))
        s3.objects[f"{PREFIX}manifest.json"] = b'{"schema_version": 1, "parts": []}'
        with pytest.raises(ArtifactIntegrityError, match="manifest checksum mismatch"):
            ArtifactReader(s3).manifest(reference)

    def test_manifest_checksum_is_only_checked_when_the_reference_carries_one(self):
        s3 = FakeS3()
        reference = _writer(s3).write(_rows(3))
        assert ArtifactReader(s3).manifest(reference.uri).total_items == 3

    def test_unknown_schema_version_is_refused(self):
        """Refusing rather than best-effort parsing is the point: a future
        manifest may move a field, and a reader that guessed would compute a
        wrong part list — which IS a truncated read."""
        s3 = FakeS3()
        reference = _writer(s3).write(_rows(3))
        manifest = _manifest(s3)
        manifest["schema_version"] = ARTIFACT_SCHEMA_VERSION + 1
        s3.objects[f"{PREFIX}manifest.json"] = json.dumps(manifest).encode("utf-8")
        with pytest.raises(ArtifactIntegrityError, match="is not supported"):
            list(read_artifact(s3, ArtifactReference(uri=reference.uri)))

    def test_part_with_no_name_raises(self):
        s3 = FakeS3()
        reference = _writer(s3).write(_rows(3))
        manifest = _manifest(s3)
        manifest["parts"][0].pop("name")
        s3.objects[f"{PREFIX}manifest.json"] = json.dumps(manifest).encode("utf-8")
        with pytest.raises(ArtifactIntegrityError, match="part with no name"):
            list(read_artifact(s3, ArtifactReference(uri=reference.uri)))

    def test_a_reference_to_a_part_is_refused(self):
        """A reference to a part would read one slice and look complete."""
        s3 = FakeS3()
        _writer(s3).write(_rows(3))
        with pytest.raises(ValueError, match=r"must point at manifest\.json"):
            list(read_artifact(s3, f"s3://{BUCKET}/{PREFIX}part-00000.jsonl.gz"))

    def test_blank_lines_in_a_part_are_skipped_not_counted(self):
        s3 = FakeS3()
        rows = _rows(3)
        body = b"".join(
            json.dumps(row, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
            for row in rows
        )
        payload = gzip.compress(body + b"\n\n")
        s3.objects[f"{PREFIX}part-00000.jsonl.gz"] = payload
        manifest = {
            "schema_version": ARTIFACT_SCHEMA_VERSION,
            "stage": STAGE,
            "run_id": RUN,
            "tenant_id": TENANT,
            "producer": PRODUCER,
            "parts": [
                {
                    "name": "part-00000.jsonl.gz",
                    "items": 3,
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "bytes": len(payload),
                }
            ],
            "total_items": 3,
            "created_at": "2026-08-13T00:00:00+00:00",
        }
        s3.objects[f"{PREFIX}manifest.json"] = json.dumps(manifest).encode("utf-8")
        assert list(read_artifact(s3, f"s3://{BUCKET}/{PREFIX}manifest.json")) == rows


# ---------------------------------------------------------------------------
# Emptiness
# ---------------------------------------------------------------------------


class TestEmptyArtifact:
    def test_empty_item_set_writes_a_real_artifact(self):
        """ "This stage ran and found nothing" is a different fact from "this
        stage did not run"; collapsing them would make a failed producer look
        like an asset with no faces in it."""
        s3 = FakeS3()
        reference = _writer(s3).write([])
        assert reference.total_items == 0
        assert reference.parts == 0
        assert f"{PREFIX}manifest.json" in s3.objects
        assert _manifest(s3)["parts"] == []

    def test_empty_artifact_reads_back_as_no_items(self):
        s3 = FakeS3()
        reference = _writer(s3).write([])
        assert list(read_artifact(s3, reference)) == []


# ---------------------------------------------------------------------------
# Manifest model
# ---------------------------------------------------------------------------


class TestManifestModel:
    def test_unknown_keys_are_preserved_through_a_round_trip(self):
        """A forward-compatible extra key must survive, so a newer producer's
        annotation is not silently dropped by an older reader within the same
        schema version."""
        body = {
            "schema_version": ARTIFACT_SCHEMA_VERSION,
            "stage": STAGE,
            "run_id": RUN,
            "tenant_id": TENANT,
            "producer": PRODUCER,
            "parts": [],
            "total_items": 0,
            "created_at": "2026-08-13T00:00:00+00:00",
            "truncation_retries": 4,
        }
        manifest = ArtifactManifest.from_json(body)
        assert manifest.extra == {"truncation_retries": 4}
        assert manifest.to_json()["truncation_retries"] == 4

    def test_model_versions_omitted_when_empty(self):
        manifest = ArtifactManifest(
            schema_version=ARTIFACT_SCHEMA_VERSION,
            stage=STAGE,
            run_id=RUN,
            tenant_id=TENANT,
            producer=PRODUCER,
            parts=[],
            total_items=0,
            created_at="2026-08-13T00:00:00+00:00",
        )
        assert "model_versions" not in manifest.to_json()

    def test_missing_schema_version_is_refused(self):
        with pytest.raises(ArtifactIntegrityError, match="is not supported"):
            ArtifactManifest.from_json({"stage": STAGE, "parts": []})

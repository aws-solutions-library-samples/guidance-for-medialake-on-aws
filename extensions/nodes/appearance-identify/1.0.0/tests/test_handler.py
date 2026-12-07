"""Tests for ``appearance-identify``.

This node is the join that was missing: without it ``personId`` on
``appearances.people`` is never populated, which is the whole point of the lane. So the
tests are about the rules whose reversal produces a lane that is quietly wrong rather than
a run that fails:

* **A human binding always wins**, whatever order the overlays arrive in. In the
  review-gated pipeline a machine overlay and a reviewer's overlay can both name the same
  cluster, and which is listed second is an accident of wiring.
* **An unbound cluster keeps NO ``personId`` key** — absent, not null. That is the schema's
  rule, and a null would have to be special-cased by every consumer of the lane.
* **An overlay row naming no person binds nothing.** That is what ``reject_not_person``
  produces, and binding it would put a person onto a poster.
* **An empty overlay set is a legitimate outcome, not an error.** An asset whose faces all
  appeared once resolves nobody, and the lane is still worth writing.
* **A map chunk with a missing output RAISES**, because skipping it would publish a lane in
  which a whole group of people is silently unnamed.
* **The input artifact is not mutated**, so a re-run reads the same evidence.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import NAME_SOURCE_RANK, handler, merge_overlay_rows

BUCKET = "mlake-dev-pipeline-data"
RUN_PREFIX = "tenants/t-1/runs/nr-1/artifacts"


class FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        if Key not in self.objects:
            raise RuntimeError(f"NoSuchKey: {Key}")
        return {"Body": _Bytes(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict:  # noqa: N803
        self.objects[Key] = Body
        return {}


class _Bytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


@dataclass
class FakeS3Helpers:
    client: Any = None
    documents: dict = field(default_factory=dict)

    def get_json(self, uri: str) -> Any:
        if uri not in self.documents:
            raise RuntimeError(f"no document at {uri}")
        return self.documents[uri]


@dataclass
class FakeNodeContext:
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    tenant_id: str = "t-1"
    node_id: str = "appearance-identify"
    instance_id: str = "n_identify"
    version: str = "1.0.0"
    node_run_id: str = "nr-1"
    config: dict = field(default_factory=dict)
    s3: Any = None
    http: Any = None
    logger: Any = None
    data_bucket: str = BUCKET


@dataclass
class FakeNodeInput:
    data: dict = field(default_factory=dict)


def _write_artifact(client: FakeS3Client, stage: str, rows: list[dict], *, sub: str = "") -> dict:
    prefix = f"{RUN_PREFIX}/{stage}/{sub}"
    parts = []
    if rows:
        payload = gzip.compress(
            b"".join(
                json.dumps(row, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
                for row in rows
            )
        )
        client.objects[f"{prefix}part-00000.jsonl.gz"] = payload
        parts.append(
            {
                "name": "part-00000.jsonl.gz",
                "items": len(rows),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "bytes": len(payload),
            }
        )
    manifest = {
        "schema_version": 1,
        "stage": stage,
        "run_id": "nr-1",
        "tenant_id": "t-1",
        "producer": {},
        "parts": parts,
        "total_items": len(rows),
        "created_at": "2026-08-14T00:00:00+00:00",
    }
    body = json.dumps(manifest, sort_keys=True).encode("utf-8")
    client.objects[f"{prefix}manifest.json"] = body
    return {
        "uri": f"s3://{BUCKET}/{prefix}manifest.json",
        "schema_version": 1,
        "total_items": len(rows),
        "parts": len(parts),
        "sha256": hashlib.sha256(body).hexdigest(),
    }


def _appearance(cluster_id: str = "cl-0000", **payload_extra) -> dict:
    payload = {
        "clusterId": cluster_id,
        "trackCount": 3,
        "screenTimeMs": 12000,
        "recurring": True,
        "nameSource": "none",
    }
    payload.update(payload_extra)
    return {
        "timeRange": {
            "start_time": {"value": 1.0, "rate": 1.0},
            "duration": {"value": 4.0, "rate": 1.0},
        },
        "payload": payload,
    }


def _overlay(cluster_id: str, person_id: str, name_source: str = "collection_match") -> dict:
    return {
        "cluster_id": cluster_id,
        "person_id": person_id,
        "name_source": name_source,
        "action": "linked",
    }


def _run(appearances: list[dict], overlays: list[dict] | None = None, **config: Any):
    client = FakeS3Client()
    appearances_ref = _write_artifact(client, "appearance", appearances)
    merged: dict[str, Any] = {"appearancesArtifact": appearances_ref, "assetId": "asset-1"}
    if overlays is not None:
        merged["identityOverlay"] = _write_artifact(client, "identity-overlay", overlays)
    merged.update(config)
    ctx = FakeNodeContext(
        config=merged, s3=FakeS3Helpers(client=client), logger=MagicMock()
    )
    return handler.__wrapped__(ctx, FakeNodeInput()), client


def _lane_rows(client: FakeS3Client) -> list[dict]:
    for key, body in client.objects.items():
        if "/segments/" in key and key.endswith(".jsonl.gz"):
            raw = gzip.decompress(body).decode()
            return [json.loads(line) for line in raw.splitlines() if line.strip()]
    return []


class TestTheJoin:
    def test_a_bound_cluster_gains_its_person_id(self):
        result, client = _run([_appearance("cl-0000")], [_overlay("cl-0000", "e-jane")])

        rows = _lane_rows(client)
        assert rows[0]["payload"]["personId"] == "e-jane"
        assert rows[0]["payload"]["nameSource"] == "collection_match"
        assert result.data["identified_count"] == 1
        assert result.data["unidentified_count"] == 0

    def test_the_lane_namespace_is_reported(self):
        result, _ = _run([_appearance()], [_overlay("cl-0000", "e-1")])
        # update-asset-metadata writes into this namespace; reporting it keeps the template
        # from having to repeat a string the node already knows.
        assert result.data["segments_namespace"] == "appearances.people"

    def test_an_unbound_cluster_keeps_no_person_id_key_at_all(self):
        result, client = _run([_appearance("cl-0000")], [_overlay("cl-9999", "e-1")])

        payload = _lane_rows(client)[0]["payload"]
        # Absent, not null: the schema treats the field as absent-or-a-real-id, and a null
        # would have to be special-cased by every consumer that reads the lane.
        assert "personId" not in payload
        assert payload["nameSource"] == "none"
        assert result.data["identified_count"] == 0
        assert result.data["unidentified_count"] == 1

    def test_the_time_range_is_carried_through_untouched(self):
        _, client = _run([_appearance()], [_overlay("cl-0000", "e-1")])
        # This node binds an identity; it does not re-time anything.
        assert _lane_rows(client)[0]["timeRange"]["duration"]["value"] == 4.0

    def test_a_celebrity_vote_survives_beside_the_binding(self):
        _, client = _run(
            [
                _appearance(
                    "cl-0000",
                    nameSource="celebrity_vote",
                    label="Jane Doe",
                    celebrityVote={"name": "Jane Doe", "score": 96.0},
                )
            ],
            [_overlay("cl-0000", "e-jane", "human")],
        )
        payload = _lane_rows(client)[0]["payload"]
        # nameSource is overwritten because the BINDING is the stronger statement, but the
        # vote itself is evidence and is not destroyed.
        assert payload["nameSource"] == "human"
        assert payload["celebrityVote"]["name"] == "Jane Doe"
        assert payload["label"] == "Jane Doe"

    def test_the_input_artifact_is_not_mutated(self):
        client = FakeS3Client()
        appearances = [_appearance("cl-0000")]
        appearances_ref = _write_artifact(client, "appearance", appearances)
        overlay_ref = _write_artifact(client, "identity-overlay", [_overlay("cl-0000", "e-1")])
        ctx = FakeNodeContext(
            config={
                "appearancesArtifact": appearances_ref,
                "identityOverlay": overlay_ref,
                "assetId": "asset-1",
            },
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
        )
        handler.__wrapped__(ctx, FakeNodeInput())
        # The appearance artifact is also the evidence a later re-run reads; editing it in
        # place would make the join non-repeatable.
        assert "personId" not in appearances[0]["payload"]

    def test_every_row_is_carried_even_when_nobody_is_identified(self):
        result, client = _run([_appearance("cl-0000"), _appearance("cl-0001")], [])
        # An asset whose faces all appeared once resolves nobody, and the appearances are
        # still worth publishing.
        assert result.data["row_count"] == 2
        assert result.data["identified_count"] == 0
        assert len(_lane_rows(client)) == 2

    def test_no_overlay_wiring_at_all_is_not_an_error(self):
        # Refusing here would make "nobody was identified" indistinguishable from a broken
        # wire, and the lane is useful either way.
        result, _ = _run([_appearance()])
        assert result.data["identified_count"] == 0
        assert result.data["row_count"] == 1


class TestPrecedence:
    """Provenance rank, not arrival order — the property that keeps automation from
    overwriting a reviewer."""

    def test_a_human_binding_beats_a_machine_one_whichever_comes_first(self):
        machine_first = merge_overlay_rows(
            [
                _overlay("cl-0000", "e-machine", "collection_match"),
                _overlay("cl-0000", "e-human", "human"),
            ]
        )
        human_first = merge_overlay_rows(
            [
                _overlay("cl-0000", "e-human", "human"),
                _overlay("cl-0000", "e-machine", "collection_match"),
            ]
        )
        assert machine_first["cl-0000"]["person_id"] == "e-human"
        assert human_first["cl-0000"]["person_id"] == "e-human"

    def test_a_collection_match_beats_a_bare_recurrence_mint(self):
        """Matching a curated identity is a stronger claim than "this face recurred, so I
        minted somebody"."""
        merged = merge_overlay_rows(
            [
                _overlay("cl-0000", "e-minted", "machine_recurrence"),
                _overlay("cl-0000", "e-matched", "collection_match"),
            ]
        )
        assert merged["cl-0000"]["person_id"] == "e-matched"

    def test_the_rank_order_follows_how_well_measured_each_claim_is(self):
        """A human first; then a calibrated vector match; then a transcript name (real, but
        on an extractor's own uncalibrated confidence); then a celebrity-vote name (an
        external model's guess with no curated identity behind it); then a bare recurrence
        mint, which carries no name at all."""
        assert (
            NAME_SOURCE_RANK["human"]
            > NAME_SOURCE_RANK["collection_match"]
            > NAME_SOURCE_RANK["transcript_inference"]
            > NAME_SOURCE_RANK["celebrity_vote"]
            > NAME_SOURCE_RANK["machine_recurrence"]
        )

    def test_a_celebrity_named_mint_beats_a_bare_recurrence_mint(self):
        """face-resolve names a minted identity from the celebrity vote; an unranked source
        would score 0 and lose to the nameless placeholder."""
        merged = merge_overlay_rows(
            [
                _overlay("cl-0000", "e-celebrity", "celebrity_vote"),
                _overlay("cl-0000", "e-minted", "machine_recurrence"),
            ]
        )
        assert merged["cl-0000"]["person_id"] == "e-celebrity"

    def test_a_face_match_beats_a_transcript_name_for_the_same_group(self):
        """Both are machine claims about the same person; the vector one is measured."""
        merged = merge_overlay_rows(
            [
                _overlay("cl-0000", "e-voice", "transcript_inference"),
                _overlay("cl-0000", "e-face", "collection_match"),
            ]
        )
        assert merged["cl-0000"]["person_id"] == "e-face"

    def test_an_unranked_provenance_loses_to_a_named_one(self):
        merged = merge_overlay_rows(
            [
                _overlay("cl-0000", "e-vague", ""),
                _overlay("cl-0000", "e-named", "machine_recurrence"),
            ]
        )
        assert merged["cl-0000"]["person_id"] == "e-named"

    def test_a_tie_keeps_the_first_row(self):
        """Two equal-authority overlays naming one cluster with different people is an
        upstream contradiction; picking the later one would hide it behind whichever
        artifact happened to be listed last."""
        merged = merge_overlay_rows(
            [
                _overlay("cl-0000", "e-first", "human"),
                _overlay("cl-0000", "e-second", "human"),
            ]
        )
        assert merged["cl-0000"]["person_id"] == "e-first"

    def test_an_overlay_row_naming_no_person_binds_nothing(self):
        # This is what `reject_not_person` produces. Binding it would put a person onto a
        # poster.
        assert merge_overlay_rows([{"cluster_id": "cl-0000", "person_id": ""}]) == {}
        assert merge_overlay_rows([{"cluster_id": "cl-0000"}]) == {}

    def test_a_row_naming_no_cluster_binds_nothing(self):
        assert merge_overlay_rows([{"person_id": "e-1"}]) == {}

    def test_the_human_binding_reaches_the_lane_row(self):
        _, client = _run(
            [_appearance("cl-0000")],
            [
                _overlay("cl-0000", "e-machine", "collection_match"),
                _overlay("cl-0000", "e-human", "human"),
            ],
        )
        payload = _lane_rows(client)[0]["payload"]
        assert payload["personId"] == "e-human"
        assert payload["nameSource"] == "human"


class TestFanOut:
    """The unattended pipeline resolves under map-items, so the overlays arrive as N
    per-chunk artifacts reachable only through the map manifest — the same route face-track
    uses for face-detect's outputs, and for the same reason: map-items keeps per-chunk
    outputs out of its own output."""

    def _fanned(self, chunk_overlays: list[list[dict]], *, drop_output: bool = False):
        client = FakeS3Client()
        appearances_ref = _write_artifact(
            client, "appearance", [_appearance("cl-0000"), _appearance("cl-0001")]
        )
        documents: dict[str, Any] = {}
        chunks = []
        for index, overlays in enumerate(chunk_overlays):
            overlay_ref = _write_artifact(
                client, "identity-overlay", overlays, sub=f"c{index}/"
            )
            output_uri = f"s3://{BUCKET}/map/out-{index}.json"
            if not drop_output:
                documents[output_uri] = {"data": {"resolutions": overlay_ref}}
            chunks.append({"index": index, "output_uri": output_uri})
        manifest_uri = f"s3://{BUCKET}/map/manifest.json"
        documents[manifest_uri] = {"chunks": chunks}
        ctx = FakeNodeContext(
            config={
                "appearancesArtifact": appearances_ref,
                "mapManifestUri": manifest_uri,
                "assetId": "asset-1",
            },
            s3=FakeS3Helpers(client=client, documents=documents),
            logger=MagicMock(),
        )
        return handler.__wrapped__(ctx, FakeNodeInput()), client

    def test_overlays_from_every_chunk_are_folded_together(self):
        result, client = self._fanned(
            [[_overlay("cl-0000", "e-a")], [_overlay("cl-0001", "e-b")]]
        )
        people = {row["payload"].get("personId") for row in _lane_rows(client)}
        assert people == {"e-a", "e-b"}
        assert result.data["identified_count"] == 2

    def test_a_missing_chunk_output_raises(self):
        # Skipping it would publish a lane in which a whole group of people is silently
        # unnamed, which is the failure this node exists to prevent rather than cause.
        with pytest.raises(ValueError, match="silently unnamed"):
            self._fanned([[_overlay("cl-0000", "e-a")]], drop_output=True)

    def test_a_manifest_with_no_chunks_is_a_wiring_fault(self):
        client = FakeS3Client()
        appearances_ref = _write_artifact(client, "appearance", [_appearance()])
        manifest_uri = f"s3://{BUCKET}/map/manifest.json"
        ctx = FakeNodeContext(
            config={
                "appearancesArtifact": appearances_ref,
                "mapManifestUri": manifest_uri,
                "assetId": "asset-1",
            },
            s3=FakeS3Helpers(client=client, documents={manifest_uri: {"chunks": []}}),
            logger=MagicMock(),
        )
        # Distinct from "nobody was identified": no chunks means the map never ran.
        with pytest.raises(ValueError, match="broken wire"):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_a_chunk_that_resolved_nobody_contributes_nothing_and_does_not_fail(self):
        result, _ = self._fanned([[_overlay("cl-0000", "e-a")], []])
        assert result.data["identified_count"] == 1


class TestInputResolution:
    def test_a_missing_appearances_artifact_is_refused(self):
        client = FakeS3Client()
        ctx = FakeNodeContext(
            config={"assetId": "asset-1"}, s3=FakeS3Helpers(client=client), logger=MagicMock()
        )
        with pytest.raises(ValueError, match="appearances artifact"):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_a_missing_asset_id_is_refused(self):
        client = FakeS3Client()
        appearances_ref = _write_artifact(client, "appearance", [_appearance()])
        ctx = FakeNodeContext(
            config={"appearancesArtifact": appearances_ref},
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
        )
        with pytest.raises(ValueError, match="missing asset_id"):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_an_explicit_overlay_list_is_honoured(self):
        client = FakeS3Client()
        appearances_ref = _write_artifact(client, "appearance", [_appearance("cl-0000")])
        first = _write_artifact(
            client, "identity-overlay", [_overlay("cl-0000", "e-a", "machine_recurrence")], sub="a/"
        )
        second = _write_artifact(
            client, "identity-overlay", [_overlay("cl-0000", "e-b", "human")], sub="b/"
        )
        ctx = FakeNodeContext(
            config={
                "appearancesArtifact": appearances_ref,
                "overlayArtifacts": [first, second],
                "assetId": "asset-1",
            },
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
        )
        handler.__wrapped__(ctx, FakeNodeInput())
        # Rank decides, not list position.
        assert _lane_rows(client)[0]["payload"]["personId"] == "e-b"

    def test_the_upstream_resolutions_output_is_picked_up(self):
        client = FakeS3Client()
        appearances_ref = _write_artifact(client, "appearance", [_appearance("cl-0000")])
        overlay_ref = _write_artifact(client, "identity-overlay", [_overlay("cl-0000", "e-1")])
        ctx = FakeNodeContext(
            config={"appearancesArtifact": appearances_ref},
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
        )
        # identity-apply's output shape, which is the review-gated wiring.
        handler.__wrapped__(
            ctx,
            FakeNodeInput(data={"asset_id": "asset-1", "resolutions": overlay_ref}),
        )
        assert _lane_rows(client)[0]["payload"]["personId"] == "e-1"


class TestTheSpeakerTurnLane:
    """The same join, on the other identity lane.

    ``audio.speaker-turns`` rows carry ``speaker`` — a provider label like ``speaker_0`` —
    where the face lane carries ``clusterId``. Both are run-local grouping keys an overlay
    maps to a canonical identity, so ``joinKey`` selects the field and there is ONE
    implementation of the fold and of the provenance-rank rule rather than one per modality.
    """

    def _turn(self, speaker: str = "speaker_0") -> dict:
        return {
            "timeRange": {
                "start_time": {"value": 1.0, "rate": 1.0},
                "duration": {"value": 4.0, "rate": 1.0},
            },
            "payload": {"speaker": speaker, "nameSource": "none"},
        }

    def test_a_speaker_turn_gains_its_person_id(self):
        result, client = _run(
            [self._turn("speaker_0")],
            [_overlay("speaker_0", "e-sarah", "transcript_inference")],
            joinKey="speaker",
            segmentsNamespace="audio.speaker-turns",
        )
        payload = _lane_rows(client)[0]["payload"]
        assert payload["personId"] == "e-sarah"
        assert payload["nameSource"] == "transcript_inference"
        # The provider label is NOT replaced — it is what an interval join against the
        # transcript lane still compares on.
        assert payload["speaker"] == "speaker_0"
        assert result.data["segments_namespace"] == "audio.speaker-turns"

    def test_an_unbound_speaker_keeps_no_person_id(self):
        _, client = _run(
            [self._turn("speaker_1")],
            [_overlay("speaker_0", "e-sarah", "transcript_inference")],
            joinKey="speaker",
            segmentsNamespace="audio.speaker-turns",
        )
        assert "personId" not in _lane_rows(client)[0]["payload"]

    def test_the_default_join_key_is_still_the_face_lane(self):
        """A pipeline that does not say gets the face behaviour, so nothing that already
        works has to be edited."""
        _, client = _run([_appearance("cl-0000")], [_overlay("cl-0000", "e-1")])
        assert _lane_rows(client)[0]["payload"]["personId"] == "e-1"

    def test_a_reviewer_still_outranks_a_transcript_name(self):
        _, client = _run(
            [self._turn("speaker_0")],
            [
                _overlay("speaker_0", "e-machine", "transcript_inference"),
                _overlay("speaker_0", "e-human", "human"),
            ],
            joinKey="speaker",
            segmentsNamespace="audio.speaker-turns",
        )
        assert _lane_rows(client)[0]["payload"]["personId"] == "e-human"

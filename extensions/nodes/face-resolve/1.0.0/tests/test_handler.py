"""Tests for ``face-resolve``.

This node creates and names people, so every test here is about a rule whose reversal
produces a wrong durable fact rather than an error:

* **Match before minting.** An accepted match reuses the existing identity and mints
  nothing — that is what keeps one person from becoming one identity per asset.
* **Only a recurring cluster mints.** A face seen once is not an identity; minting on one
  appearance is how a library accumulates tens of thousands of unlinked drafts.
* **The mint key is derived from the evidence and stable across retries**, so a chunk that
  dies after minting 12 of 20 converges instead of creating 12 duplicates.
* **``machine_named`` is the ceiling.** This node never asks for ``human_confirmed``.
* **Face attachment is skipped, not refused, when enrollment is off** — the identity still
  exists and is still named.
* **The deploy gates dominate**, and this node refuses to run at all rather than quietly
  resolving nothing.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import POLICY_REF, VERIFICATION_MACHINE_NAMED, handler
from node_middleware.faces import (
    MIN_APPEARANCES,
    NAME_VOTE_MIN_DATAPOINTS,
    ROUTE_ACCEPT,
    celebrity_mint_key,
    mint_key,
)

BUCKET = "mlake-dev-pipeline-data"
RUN_PREFIX = "tenants/t-1/runs/nr-1/artifacts"


class FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.puts: list[str] = []

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        if Key not in self.objects:
            raise RuntimeError(f"NoSuchKey: {Key}")
        return {"Body": _Bytes(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict:  # noqa: N803
        self.objects[Key] = Body
        self.puts.append(Key)
        return {}


class _Bytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


@dataclass
class FakeResponse:
    status_code: int = 200
    body: dict = field(default_factory=dict)

    def json(self) -> dict:
        return self.body


#: A status slot that answers the Entity Service's 422 for an unusable crop.
CROP = "crop"


def _crop_unusable() -> FakeResponse:
    return FakeResponse(
        422,
        {
            "error": {
                "code": "FACE_CROP_UNUSABLE",
                "message": "a second face occupies the crop [FACE_CROP_UNUSABLE]",
            }
        },
    )


class FakeHttp:
    """Answers each governed route and records the calls in order.

    ``POST /entities/faces/resolve`` answers ``minted`` (enrolled as ``face-abc``) by
    default; ``resolve_action="reused"`` makes it report that a concurrent run already
    enrolled this person, and ``resolve_statuses`` queues statuses (503 = the tenant's
    mint lease was busy, ``CROP`` = that crop is unusable) before the normal answer.
    ``attach_statuses`` does the same for ``POST /entities/{id}/faces``.
    """

    def __init__(
        self,
        *,
        attach_status: int = 201,
        attach_statuses: list[int | str] | None = None,
        mint_entity_id: str = "entity-new",
        resolve_action: str = "minted",
        resolve_statuses: list[int | str] | None = None,
        resolve_face_attached: bool = True,
        resolve_attach_error_code: str = "FACE_CROP_UNUSABLE",
    ) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.attach_status = attach_status
        self.attach_statuses = list(attach_statuses or [])
        self.mint_entity_id = mint_entity_id
        self.resolve_action = resolve_action
        self.resolve_statuses = list(resolve_statuses or [])
        self.resolve_face_attached = resolve_face_attached
        self.resolve_attach_error_code = resolve_attach_error_code

    def post(self, url: str, json: dict | None = None, **_kw: Any) -> FakeResponse:  # noqa: A002
        self.calls.append((url, json or {}))
        if url.endswith("/entities/faces/resolve"):
            status = self.resolve_statuses.pop(0) if self.resolve_statuses else 200
            if status == CROP:
                return _crop_unusable()
            if status == 409:
                return FakeResponse(
                    409, {"error": {"code": "FACES_NOT_PERSISTENT", "message": "faces off"}}
                )
            if status == 503:
                return FakeResponse(
                    503,
                    {"error": {"code": "FACE_MINT_BUSY", "message": "busy [FACE_MINT_BUSY]"}},
                )
            if status >= 300:
                return FakeResponse(status, {"error": {"code": "OTHER", "message": "nope"}})
            if self.resolve_action == "reused":
                return FakeResponse(
                    200,
                    {
                        "data": {
                            "entityId": "entity-concurrent",
                            "action": "reused",
                            "similarity": 99.4,
                            "matchedFaceId": "face-concurrent",
                        }
                    },
                )
            attached = self.resolve_face_attached
            return FakeResponse(
                200,
                {
                    "data": {
                        "entityId": self.mint_entity_id,
                        "action": "minted",
                        "faceId": "face-abc" if attached else "",
                        "faceAttached": attached,
                        "attachError": "" if attached else "the enrollment was refused",
                        "attachErrorCode": "" if attached else self.resolve_attach_error_code,
                    }
                },
            )
        if url.endswith("/entities"):
            return FakeResponse(201, {"data": {"entityId": self.mint_entity_id}})
        if url.endswith("/promote") or url.endswith("/verify"):
            return FakeResponse(200, {"data": {"entityId": "e"}})
        if url.endswith("/faces"):
            status = self.attach_statuses.pop(0) if self.attach_statuses else self.attach_status
            if status == CROP:
                return _crop_unusable()
            if status == 409:
                return FakeResponse(
                    409, {"error": {"code": "FACES_OFF", "message": "faces off [FACES_OFF]"}}
                )
            return FakeResponse(status, {"data": {"faceId": "face-abc"}})
        raise AssertionError(f"unexpected call {url}")

    def paths(self) -> list[str]:
        return [url.rsplit("/v1", 1)[-1] for url, _ in self.calls]

    def body_for(self, suffix: str) -> dict:
        for url, body in self.calls:
            if url.endswith(suffix):
                return body
        raise AssertionError(f"no call ending {suffix}")

    def bodies_for(self, suffix: str) -> list[dict]:
        return [body for url, body in self.calls if url.endswith(suffix)]

    def mint_body(self) -> dict:
        """The entity this run asked to mint — via ``POST /entities`` or inside the
        serialized ``POST /entities/faces/resolve`` — so key and name assertions hold
        whichever path the mint took."""
        for url, body in self.calls:
            if url.endswith("/entities"):
                return body
            if url.endswith("/entities/faces/resolve"):
                return body["mint"]
        raise AssertionError("no mint call")

    def mint_bodies(self) -> list[dict]:
        bodies: list[dict] = []
        for url, body in self.calls:
            if url.endswith("/entities"):
                bodies.append(body)
            elif url.endswith("/entities/faces/resolve"):
                bodies.append(body["mint"])
        return bodies

    def mint_count(self) -> int:
        return len(self.mint_bodies())


@dataclass
class FakeS3Helpers:
    client: Any = None


@dataclass
class FakeNodeContext:
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    tenant_id: str = "t-1"
    node_id: str = "face-resolve"
    instance_id: str = "n_face_resolve"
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
        "created_at": "2026-08-13T00:00:00+00:00",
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


def _candidate(
    cluster_id: str = "cl-0000",
    *,
    tracks: int = MIN_APPEARANCES,
    match: dict | None = None,
    published: bool = True,
    celebrity: dict | None = None,
    crops: int = 1,
) -> dict:
    frames: list[dict[str, Any]] = []
    for ordinal in range(crops):
        frame: dict[str, Any] = {
            "frame_index": ordinal + 1,
            "box": {"Left": 0.1, "Top": 0.1, "Width": 0.2, "Height": 0.2},
            "quality_rank": ordinal + 1,
            "track_id": "t0",
        }
        if published:
            frame["published_key"] = f"tenants/t-1/faces/{cluster_id}/crop-{ordinal}.jpg"
            frame["frame_time_ms"] = 4200 + ordinal
        frames.append(frame)
    return {
        "run_id": "nr-1",
        "cluster_id": cluster_id,
        "asset_id": "asset-1",
        "track_count": tracks,
        "total_screen_time_ms": 12000,
        "recurring": tracks >= MIN_APPEARANCES,
        "best_frames": frames,
        "celebrity_vote": celebrity,
        "collection_matches": [match] if match else [],
    }


def _vote(
    name: str,
    *,
    score: float = 100.0,
    celebrity_id: str = "",
    datapoints: int = NAME_VOTE_MIN_DATAPOINTS,
    instant: bool = True,
) -> dict:
    """A celebrity vote, shaped as `face-name` writes it.

    Defaults to a CORROBORATED vote, because that is the only kind this node acts on.
    `face-name` writes the block whenever its own vote decided, and its instant path lets a
    SINGLE frame decide — so the block's presence is not sufficient here. `celebrityId` is
    1.1.0+ and the template pins 1.0.0, hence the default of no id.
    """
    return {
        "name": name,
        "score": score,
        "datapoints": datapoints,
        "instant": instant,
        **({"celebrityId": celebrity_id} if celebrity_id else {}),
    }


def _accepted_match(entity_id: str = "entity-existing", similarity: float = 99.5) -> dict:
    return {
        "entity_id": entity_id,
        "similarity": similarity,
        "matched_face_id": f"face-{entity_id}",
        "face_model_version": "7.0",
        "route": ROUTE_ACCEPT,
        "accepted": True,
    }


def _run(
    candidates: list[dict],
    *,
    http=None,
    progress: list[dict] | None = None,
    logger: Any = None,
    **config: Any,
):
    client = FakeS3Client()
    candidates_ref = _write_artifact(client, "candidate", candidates)
    merged: dict[str, Any] = {
        "assetId": "asset-1",
        "candidatesArtifact": candidates_ref,
        "reviewMode": "confidence",
    }
    if progress is not None:
        merged["progressArtifact"] = _write_artifact(
            client, "identity-overlay", progress, sub="prev/"
        )
    merged.update(config)
    client_http = http or FakeHttp()
    ctx = FakeNodeContext(
        config=merged,
        s3=FakeS3Helpers(client=client),
        http=client_http,
        logger=logger or MagicMock(),
    )
    return handler.__wrapped__(ctx, FakeNodeInput()), client, client_http


def _resolution_rows(client: FakeS3Client) -> list[dict[str, Any]]:
    manifest_key = next(
        key for key in client.puts if key.endswith("manifest.json") and "/identity-overlay/" in key
    )
    manifest = json.loads(client.objects[manifest_key])
    prefix = manifest_key[: -len("manifest.json")]
    rows: list[dict[str, Any]] = []
    for part in manifest["parts"]:
        decoded = gzip.decompress(client.objects[prefix + part["name"]]).decode("utf-8")
        rows.extend(json.loads(line) for line in decoded.splitlines() if line.strip())
    return rows


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_SERVICE_URL", "https://api.test")
    monkeypatch.setenv("FACES_UNATTENDED_IDENTITIES", "true")
    monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "true")


class TestMatchBeforeMint:
    def test_an_accepted_match_reuses_the_identity_and_mints_nothing(self):
        """This is what keeps one person from becoming one identity per asset."""
        result, client, http = _run([_candidate(match=_accepted_match())])
        assert result.data["reused_count"] == 1
        assert result.data["minted_count"] == 0
        assert http.mint_count() == 0
        assert _resolution_rows(client)[0]["person_id"] == "entity-existing"

    def test_no_match_mints_a_new_identity(self):
        result, client, http = _run([_candidate()])
        assert result.data["minted_count"] == 1
        assert "/entities/faces/resolve" in http.paths()
        assert _resolution_rows(client)[0]["action"] == "minted"

    def test_the_routing_decision_is_not_recomputed(self):
        """Recomputing would mean two places deciding whether a match is safe to act on,
        with a negative constraint consulted in only one of them. A match face-suggest
        left as evidence is not reused here, however high its similarity."""
        evidence_match = {
            **_accepted_match(similarity=99.9),
            "route": "evidence",
            "accepted": False,
        }
        result, _client, _http = _run([_candidate(match=evidence_match)])
        assert result.data["reused_count"] == 0
        assert result.data["minted_count"] == 1


class TestRecurrenceGate:
    def test_a_non_recurring_cluster_mints_nothing(self):
        """A face seen once is not an identity; minting on one appearance is how a library
        accumulates tens of thousands of unlinked drafts."""
        result, _client, http = _run([_candidate(tracks=MIN_APPEARANCES - 1)])
        assert result.data["minted_count"] == 0
        assert result.data["skipped_count"] == 1
        assert http.calls == []

    def test_a_non_recurring_cluster_with_an_accepted_match_still_resolves(self):
        """Recurrence gates MINTING, not reuse: a confident match to an existing identity
        is evidence about a person who already exists."""
        result, _client, _http = _run([_candidate(tracks=1, match=_accepted_match())])
        assert result.data["reused_count"] == 1


class TestIdempotency:
    def test_the_mint_carries_the_evidence_derived_key(self):
        _result, _client, http = _run([_candidate("cl-0007")])
        body = http.mint_body()
        assert body["mintKey"] == mint_key("t-1", "asset-1", "nr-1", "cl-0007")

    def test_the_key_is_stable_across_two_runs_of_the_same_chunk(self):
        _first, _c1, http_a = _run([_candidate("cl-0002")])
        _second, _c2, http_b = _run([_candidate("cl-0002")])
        assert http_a.mint_body()["mintKey"] == http_b.mint_body()["mintKey"]

    def test_both_mint_paths_send_the_same_entity(self):
        """A retry that takes the other path — enrollment toggled, a crop published
        late — must still converge on the identity the first attempt minted."""
        _r1, _c1, serialized = _run([_candidate("cl-0002")])
        _r2, _c2, plain = _run([_candidate("cl-0002", published=False)])
        assert serialized.mint_body() == plain.mint_body()

    def test_a_progress_artifact_skips_already_resolved_clusters(self):
        """A chunk that dies after minting 12 of 20 is the NORMAL case. The routes converge
        anyway, but skipping the work keeps the retry inside its own budget."""
        result, _client, http = _run(
            [_candidate("cl-0000"), _candidate("cl-0001")],
            progress=[{"cluster_id": "cl-0000", "person_id": "entity-x"}],
        )
        assert result.data["skipped_count"] == 1
        assert result.data["minted_count"] == 1
        assert http.mint_count() == 1

    def test_a_retry_overlay_carries_the_rows_already_resolved(self):
        """The retry's overlay replaces the earlier one for the chunk, so it keeps A."""
        _result, client, _http = _run(
            [_candidate("cl-0000"), _candidate("cl-0001")],
            progress=[{"cluster_id": "cl-0000", "person_id": "entity-x"}],
        )
        rows = {r["cluster_id"]: r for r in _resolution_rows(client)}
        assert set(rows) == {"cl-0000", "cl-0001"}
        assert rows["cl-0000"]["person_id"] == "entity-x"

    def test_an_unreadable_progress_artifact_is_not_fatal(self):
        """Losing progress means redoing idempotent work, which is slower but correct.
        Failing would turn a recoverable retry into a dead chunk."""
        result, _client, _http = _run(
            [_candidate()],
            progressArtifact={
                "uri": "s3://nope/tenants/t/runs/r/artifacts/identity-overlay/manifest.json"
            },
        )
        assert result.data["minted_count"] == 1

    def test_a_mint_that_returns_no_entity_id_raises(self):
        http = FakeHttp(mint_entity_id="")
        with pytest.raises(RuntimeError, match="no entity id"):
            _run([_candidate()], http=http)


class TestCallOrder:
    def test_the_steps_happen_in_order(self):
        """Resolve (search-else-mint-and-enroll) first, then classify. The enrollment
        happened inside the resolve, so there is no separate attach."""
        _result, _client, http = _run([_candidate()])
        assert http.paths() == [
            "/entities/faces/resolve",
            "/entities/entity-new/promote",
            "/entities/entity-new/verify",
        ]

    def test_without_enrollment_the_four_step_order_is_unchanged(self, monkeypatch):
        """Nothing is ever matchable with enrollment off, so there is nothing to
        re-check and the plain mint stays."""
        monkeypatch.delenv("FACES_ENROLLMENT_ENABLED", raising=False)
        _result, _client, http = _run([_candidate()])
        assert http.paths() == [
            "/entities",
            "/entities/entity-new/promote",
            "/entities/entity-new/verify",
        ]

    def test_a_reused_identity_skips_the_mint_but_still_classifies_and_attaches(self):
        _result, _client, http = _run([_candidate(match=_accepted_match())])
        assert http.paths() == [
            "/entities/entity-existing/promote",
            "/entities/entity-existing/verify",
            "/entities/entity-existing/faces",
        ]


class TestAuthorizationAndCeiling:
    def test_every_write_carries_the_policy_ref_and_run_id(self):
        """Every unattended action must be traceable to the run that took it."""
        _result, _client, http = _run([_candidate()])
        for suffix in ("/faces/resolve", "/promote", "/verify"):
            authorization = http.body_for(suffix)["authorization"]
            assert authorization == {"policyRef": POLICY_REF, "runId": "nr-1"}

    def test_a_reused_identitys_attachment_carries_it_too(self):
        _result, _client, http = _run([_candidate(match=_accepted_match())])
        assert http.body_for("/faces")["authorization"] == {
            "policyRef": POLICY_REF,
            "runId": "nr-1",
        }

    def test_verification_tops_out_at_machine_named(self):
        """human_confirmed is unreachable without a human — the route enforces it, and
        this node never even asks."""
        _result, _client, http = _run([_candidate()])
        assert http.body_for("/verify")["verificationState"] == VERIFICATION_MACHINE_NAMED

    def test_the_minted_identity_is_an_unknown_recurring_identity(self):
        _result, _client, http = _run([_candidate()])
        assert http.mint_body()["identityKind"] == "unknown_recurring_identity"
        assert http.body_for("/promote")["identityKind"] == "unknown_recurring_identity"

    def test_the_mint_asserts_no_process_fields(self):
        """lifecycleState and verificationState are service-derived and the route refuses
        them; asking would be a 422 on every mint."""
        body = _run([_candidate()])[2].mint_body()
        assert "lifecycleState" not in body
        assert "verificationState" not in body


class TestFaceAttachment:
    def test_the_route_is_given_the_crop_not_a_vector(self):
        """No pipeline role holds IndexFaces on a tenant collection; the route produces
        the vector."""
        _result, _client, http = _run([_candidate()])
        body = http.body_for("/entities/faces/resolve")
        assert body["cropKey"].startswith("tenants/t-1/faces/")
        assert body["sourceAssetId"] == "asset-1"
        assert body["frameTimeMs"] == 4200

    def test_a_reused_identity_is_given_the_crop_too(self):
        _result, _client, http = _run([_candidate(match=_accepted_match())])
        body = http.body_for("/faces")
        assert body["cropKey"].startswith("tenants/t-1/faces/")
        assert body["frameTimeMs"] == 4200

    def test_attachment_is_skipped_when_enrollment_is_off(self, monkeypatch):
        """Skipped, not refused: the identity still exists and is still named, it simply
        has no stored vector and will not be matched by a future run."""
        monkeypatch.delenv("FACES_ENROLLMENT_ENABLED", raising=False)
        result, client, http = _run([_candidate()])
        assert result.data["enrollment_enabled"] is False
        assert result.data["attached_count"] == 0
        assert "/entities/entity-new/faces" not in http.paths()
        assert "/entities/faces/resolve" not in http.paths()
        # The identity was still minted and named.
        assert result.data["minted_count"] == 1
        assert _resolution_rows(client)[0]["face_id"] == ""

    def test_an_unpublished_crop_is_skipped_rather_than_read_from_the_run_prefix(self):
        """A vector must outlive its source image, and the execution prefix is on a
        90-day clock while the vector is not."""
        result, _client, http = _run([_candidate(published=False)])
        assert result.data["attached_count"] == 0
        assert "/entities/entity-new/faces" not in http.paths()
        assert "/entities/faces/resolve" not in http.paths()
        assert result.data["minted_count"] == 1

    def test_a_failed_attachment_does_not_fail_the_chunk(self):
        """The identity has been minted and named; failing would leave that work to be
        repeated for no gain. The resolve route reports an unenrollable crop rather than
        failing, and no second attach is attempted."""
        http = FakeHttp(resolve_face_attached=False)
        result, client, _http = _run([_candidate()], http=http)
        assert result.data["minted_count"] == 1
        assert result.data["attached_count"] == 0
        assert "/entities/entity-new/faces" not in http.paths()
        assert _resolution_rows(client)[0]["face_id"] == ""

    def test_a_failed_attachment_to_a_reused_identity_does_not_fail_the_chunk(self):
        http = FakeHttp(attach_status=422)
        result, client, _http = _run([_candidate(match=_accepted_match())], http=http)
        assert result.data["reused_count"] == 1
        assert result.data["attached_count"] == 0
        assert _resolution_rows(client)[0]["face_id"] == ""


class TestDeploymentGates:
    def test_review_required_refuses_to_run(self, monkeypatch):
        """Failing loudly beats the same bug's other shape — a node that quietly resolves
        nothing and looks like it worked."""
        with pytest.raises(RuntimeError, match="review_mode is 'required'"):
            _run([_candidate()], reviewMode="required")

    def test_a_review_gated_deployment_refuses_to_run(self, monkeypatch):
        monkeypatch.delenv("FACES_UNATTENDED_IDENTITIES", raising=False)
        with pytest.raises(RuntimeError, match="unattended identities"):
            _run([_candidate()])

    def test_a_missing_entities_url_refuses_to_run(self, monkeypatch):
        monkeypatch.delenv("ENTITIES_SERVICE_URL", raising=False)
        monkeypatch.delenv("ASSET_SERVICE_URL", raising=False)
        with pytest.raises(RuntimeError, match="ENTITIES_SERVICE_URL"):
            _run([_candidate()])

    def test_a_failed_governed_write_raises(self):
        """A silently failed mint or transition would leave the lane referring to an
        identity that does not exist."""
        http = FakeHttp()
        http.post = MagicMock(return_value=FakeResponse(500, {"error": "boom"}))
        with pytest.raises(RuntimeError, match="could not"):
            _run([_candidate()], http=http)


class TestChunking:
    def test_only_the_named_clusters_are_processed(self):
        """The chunk boundary fixes the per-invocation budget regardless of how crowded
        the asset is, and it is also the retry boundary."""
        result, _client, http = _run(
            [_candidate("cl-0000"), _candidate("cl-0001"), _candidate("cl-0002")],
            clusterIds="cl-0001",
        )
        assert result.data["resolved_count"] == 1
        assert http.mint_count() == 1

    def test_concurrent_chunks_write_under_distinct_prefixes(self):
        """Two Map iterations writing this stage under the same run would otherwise
        overwrite each other's manifest."""
        first, _c1, _h1 = _run([_candidate("cl-0000")], clusterIds="cl-0000")
        second, _c2, _h2 = _run([_candidate("cl-0001")], clusterIds="cl-0001")
        assert first.data["resolutions"]["uri"] != second.data["resolutions"]["uri"]

    def test_an_empty_chunk_still_writes_a_real_artifact(self):
        result, _client, _http = _run([_candidate("cl-0000")], clusterIds="cl-9999")
        assert result.data["resolved_count"] == 0
        assert result.data["resolutions"]["total_items"] == 0


class TestTheChunkDescriptorIsUnwrappedFromTheMapDocument:
    """A ``map-items`` chunk nests ``face-suggest``'s descriptor inside ``items``.

    Read as-is the chunk document carries no ``asset_id`` and no ``cluster_ids``, so every
    chunk would resolve EVERY cluster in the artifact: the fan-out would multiply the work
    by the chunk count instead of dividing it, and each invocation would blow the same
    35-second budget it was chunked to fit inside.
    """

    def _run_with_data(self, candidates: list[dict], data_builder, **config: Any):
        client = FakeS3Client()
        candidates_ref = _write_artifact(client, "candidate", candidates)
        merged: dict[str, Any] = {"reviewMode": "confidence"}
        merged.update(config)
        http = FakeHttp()
        ctx = FakeNodeContext(
            config=merged,
            s3=FakeS3Helpers(client=client),
            http=http,
            logger=MagicMock(),
        )
        return (
            handler.__wrapped__(ctx, FakeNodeInput(data=data_builder(candidates_ref))),
            client,
            http,
        )

    @staticmethod
    def _chunk(cluster_ids: list[str], *, index: int = 0):
        def build(candidates_ref: dict) -> dict:
            return {
                "map_run_id": "mr-1",
                "chunk_index": index,
                "chunk_id": f"ck-{index}",
                "chunk_key": f"chunk-{index}",
                "item_range": [index, index],
                "items": [
                    {
                        "chunk_index": index,
                        "asset_id": "asset-1",
                        "cluster_ids": cluster_ids,
                        "candidates": candidates_ref,
                    }
                ],
            }

        return build

    def test_a_chunk_resolves_only_its_own_clusters(self):
        candidates = [_candidate(f"cl-{index:04d}") for index in range(4)]
        result, client, _ = self._run_with_data(candidates, self._chunk(["cl-0001", "cl-0002"]))

        assert result.data["asset_id"] == "asset-1"
        assert result.data["resolved_count"] == 2
        assert {row["cluster_id"] for row in _resolution_rows(client)} == {
            "cl-0001",
            "cl-0002",
        }

    def test_two_chunks_together_cover_every_cluster_exactly_once(self):
        """The property the fan-out exists for: dividing the work, not duplicating it."""
        candidates = [_candidate(f"cl-{index:04d}") for index in range(4)]
        first, first_client, _ = self._run_with_data(
            candidates, self._chunk(["cl-0000", "cl-0001"], index=0)
        )
        second, second_client, _ = self._run_with_data(
            candidates, self._chunk(["cl-0002", "cl-0003"], index=1)
        )

        resolved = {row["cluster_id"] for row in _resolution_rows(first_client)} | {
            row["cluster_id"] for row in _resolution_rows(second_client)
        }
        assert resolved == {"cl-0000", "cl-0001", "cl-0002", "cl-0003"}
        assert first.data["resolved_count"] == second.data["resolved_count"] == 2

    def test_the_two_chunks_write_separate_artifacts(self):
        """Concurrent Map iterations writing the same stage under the same run would
        overwrite each other's manifest, and the result would reference one chunk's parts
        several times."""
        candidates = [_candidate(f"cl-{index:04d}") for index in range(4)]
        first, _, _ = self._run_with_data(candidates, self._chunk(["cl-0000", "cl-0001"], index=0))
        second, _, _ = self._run_with_data(candidates, self._chunk(["cl-0002", "cl-0003"], index=1))
        assert first.data["resolutions"]["uri"] != second.data["resolutions"]["uri"]

    def test_a_descriptor_supplied_directly_still_works(self):
        """The un-mapped single-invocation case, for a small asset or a manual run."""
        candidates = [_candidate("cl-0000")]
        result, _, _ = self._run_with_data(
            candidates,
            lambda ref: {
                "asset_id": "asset-1",
                "cluster_ids": ["cl-0000"],
                "candidates": ref,
            },
        )
        assert result.data["resolved_count"] == 1

    def test_a_chunk_of_two_descriptors_is_refused(self):
        """Handling the first and dropping the second would leave the other descriptor's
        clusters unresolved while the run reported success."""
        candidates = [_candidate("cl-0000")]
        with pytest.raises(ValueError) as excinfo:
            self._run_with_data(
                candidates,
                lambda ref: {
                    "items": [
                        {"asset_id": "a", "cluster_ids": [], "candidates": ref},
                        {"asset_id": "a", "cluster_ids": [], "candidates": ref},
                    ]
                },
            )
        assert "chunk_size: 1" in str(excinfo.value)

    def test_an_empty_chunk_is_refused(self):
        candidates = [_candidate("cl-0000")]
        with pytest.raises(ValueError, match="carries 0 resolve descriptors"):
            self._run_with_data(candidates, lambda _ref: {"items": []})

    def test_a_chunk_item_that_is_not_an_object_is_refused(self):
        candidates = [_candidate("cl-0000")]
        with pytest.raises(ValueError, match="must be a resolve descriptor object"):
            self._run_with_data(candidates, lambda _ref: {"items": ["cl-0000"]})


class TestFaceIndexTarget:
    """The explicit target rides on the enrollment, and only
    for identities THIS chunk minted — which, with enrollment on, is the resolve body."""

    def test_a_minted_identity_carries_the_configured_face_index(self):
        _result, _client, http = _run([_candidate(published=True)], faceIndex="newsroom")
        assert http.body_for("/entities/faces/resolve")["faceIndex"] == "newsroom"

    def test_a_reused_identity_carries_it_too(self):
        """An identity that already has a home keeps it — the route's sticky rung answers
        before it reads the target. The target decides only for an identity with no
        stored face yet: without it, a match against an ORPHANED vector reused an
        identity with no home, and its first face landed in the tenant default."""
        _result, _client, http = _run(
            [_candidate(match=_accepted_match(), published=True)], faceIndex="newsroom"
        )
        assert http.body_for("/faces")["faceIndex"] == "newsroom"

    def test_an_identity_found_by_the_recheck_carries_it_too(self):
        _result, _client, http = _run(
            [_candidate(published=True)],
            http=FakeHttp(resolve_action="reused"),
            faceIndex="newsroom",
        )
        assert http.body_for("/entities/entity-concurrent/faces")["faceIndex"] == "newsroom"

    def test_no_setting_means_no_field(self):
        """Absent, not empty-string: the route treats an absent field as "you decide"
        and an empty string would have to be special-cased there."""
        _result, _client, http = _run([_candidate(published=True)])
        assert "faceIndex" not in http.body_for("/entities/faces/resolve")

    def test_an_unusable_target_is_a_swallowed_attach_failure_not_a_fallback(self):
        """The route reports a mistyped or erased target as an unenrolled mint. This node
        keeps its contract — the identity is minted and named, it simply has no vector —
        and does NOT retry without the target, or with another crop: neither would fix a
        target, and dropping it would be the silent fallback the route exists to prevent."""
        http = FakeHttp(
            resolve_face_attached=False, resolve_attach_error_code="UNPROCESSABLE_ENTITY"
        )
        result, client, http = _run(
            [_candidate(published=True, crops=3)], http=http, faceIndex="typo"
        )
        assert result.data["minted_count"] == 1
        assert result.data["attached_count"] == 0
        assert http.paths().count("/entities/faces/resolve") == 1
        assert not any(p.endswith("/faces") for p in http.paths())
        assert _resolution_rows(client)[0]["face_id"] == ""


class TestCelebrityNaming:
    """The name `face-name` already decided on has to reach the identity.

    It did not. `face-name` recognised people and wrote `label` + `nameSource:
    celebrity_vote` into the appearance lane, `face-suggest` carried the vote onto the
    candidate record, and `_mint` then ignored it and hardcoded a placeholder — so
    `celebrity_vote` was unreachable as an identity's name source even though
    `FacesConfig.celebrity_naming_enabled` documents it as the thing it controls. Measured
    on two news assets: 17 of 24 identities had a name available and none carried it.
    """

    def test_a_named_cluster_is_minted_under_the_persons_name(self):
        _result, _client, http = _run([_candidate(celebrity=_vote("Kamala Harris"))])
        assert http.mint_body()["name"] == "Kamala Harris"

    def test_an_unnamed_cluster_keeps_the_placeholder(self):
        """The placeholder is not the bug — a draft nobody has identified should not claim
        a name. The bug was a name that EXISTS not displacing it."""
        _result, _client, http = _run([_candidate("cl-0007")])
        assert http.mint_body()["name"] == "Unknown person (asset-1 / cl-0007)"

    def test_a_named_identity_is_still_a_machine_named_draft(self):
        """Naming it does not promote it. `_classify` caps verification at `machine_named`
        and the route refuses `human_confirmed` from a `policyRef`, so a celebrity name is
        a machine's answer awaiting review rather than a catalogued fact."""
        _result, _client, http = _run([_candidate(celebrity=_vote("Cornel West"))])
        assert http.body_for("/verify")["verificationState"] == "machine_named"

    def test_the_name_source_records_the_celebrity_vote(self):
        _result, client, _http = _run([_candidate(celebrity=_vote("Cornel West"))])
        assert _resolution_rows(client)[0]["name_source"] == "celebrity_vote"

    def test_an_unnamed_mint_is_still_attributed_to_recurrence(self):
        _result, client, _http = _run([_candidate()])
        assert _resolution_rows(client)[0]["name_source"] == "machine_recurrence"

    def test_a_reused_identity_is_attributed_to_the_collection_not_the_vote(self):
        """A match means an identity already existed; whatever named it then is the answer,
        so the vote on this appearance does not overwrite the attribution."""
        _result, client, _http = _run(
            [_candidate(match=_accepted_match(), celebrity=_vote("Cornel West"))]
        )
        assert _resolution_rows(client)[0]["name_source"] == "collection_match"

    def test_a_corroborated_vote_names_the_identity_whatever_its_score(self):
        """Corroboration is the bar, not the score. A vote counted on enough frames is acted
        on at 98% exactly as at 100%; `face-name` already refused anything under its own
        `min_score`."""
        _result, _client, http = _run([_candidate(celebrity=_vote("Jasmine Guy", score=98.13))])
        assert http.mint_body()["name"] == "Jasmine Guy"


class TestSingleFrameVotesAreRefused:
    """One frame must not name a person — the defect this gate exists for.

    `vote_celebrity_name` has two accept paths, and its own docstring says the plurality one
    exists because `min_datapoints` "is what stops one lucky frame naming somebody". Its
    INSTANT path bypasses that at a score of 95.0, and every vote observed live took the
    instant path with half resting on a single frame. Found in production data: one frame
    scored 99.998% and named a 453-second, 13-track cluster as a public figure it was not.

    That is tolerable for an advisory lane label and not for an identity's name — and the
    stakes are higher than a wrong label, because the name is also the MINT KEY, so a false
    positive converges two different people onto one entity.
    """

    def test_a_single_frame_vote_does_not_name_the_identity(self):
        _result, _client, http = _run(
            [_candidate("cl-0023", celebrity=_vote("Kamala Harris", datapoints=1))]
        )
        assert http.mint_body()["name"] == "Unknown person (asset-1 / cl-0023)"

    def test_a_single_frame_vote_does_not_converge_identities(self):
        """The dangerous half. Two clusters that a weak vote calls the same person must stay
        two identities, because the vote is not evidence enough to merge them."""
        vote = _vote("Kamala Harris", datapoints=1)
        _result, _client, http = _run(
            [_candidate("cl-0003", celebrity=vote), _candidate("cl-0023", celebrity=vote)]
        )
        keys = {body["mintKey"] for body in http.mint_bodies()}
        assert keys == {
            mint_key("t-1", "asset-1", "nr-1", "cl-0003"),
            mint_key("t-1", "asset-1", "nr-1", "cl-0023"),
        }

    def test_a_weak_vote_is_attributed_to_recurrence_not_the_vote(self):
        _result, client, _http = _run([_candidate(celebrity=_vote("X", datapoints=1))])
        assert _resolution_rows(client)[0]["name_source"] == "machine_recurrence"

    @pytest.mark.parametrize("datapoints", [1, NAME_VOTE_MIN_DATAPOINTS - 1])
    def test_anything_under_the_bar_is_refused(self, datapoints):
        _result, _client, http = _run(
            [_candidate("cl-0001", celebrity=_vote("X", datapoints=datapoints))]
        )
        assert http.mint_body()["name"].startswith("Unknown person")

    def test_an_instant_vote_with_enough_agreement_is_accepted(self):
        """The gate reads corroboration, NOT the instant flag: a high score that many frames
        also agree on is the strongest signal available, and refusing it would leave a
        plainly recognisable person unnamed."""
        _result, _client, http = _run(
            [_candidate(celebrity=_vote("Cornel West", datapoints=11, instant=True))]
        )
        assert http.mint_body()["name"] == "Cornel West"


class TestCelebrityConvergence:
    """One person, one identity — the defect that made this worth fixing.

    Clustering splits a person across scenes, and on an asset's FIRST run the collection is
    empty so match-before-mint cannot help: every cluster falls through to mint. Nine
    clusters of one person at 100% became nine identities.
    """

    def test_every_cluster_of_one_person_shares_one_mint_key(self):
        vote = _vote("Kamala Harris")
        _result, _client, http = _run(
            [_candidate(f"cl-{i:04d}", celebrity=vote) for i in (3, 12, 23, 26, 34)]
        )
        keys = {body["mintKey"] for body in http.mint_bodies()}
        assert keys == {celebrity_mint_key("t-1", name="Kamala Harris")}

    def test_two_different_people_keep_two_identities(self):
        _result, _client, http = _run(
            [
                _candidate("cl-0003", celebrity=_vote("Cornel West")),
                _candidate("cl-0013", celebrity=_vote("Jasmine Guy")),
            ]
        )
        keys = {body["mintKey"] for body in http.mint_bodies()}
        assert len(keys) == 2

    def test_an_unnamed_cluster_still_keys_on_the_cluster(self):
        """Two unnamed clusters might be two people, so they must NOT converge — which is
        why the cluster key stays for everything the naming node left unnamed."""
        _result, _client, http = _run([_candidate("cl-0011"), _candidate("cl-0022")])
        keys = {body["mintKey"] for body in http.mint_bodies()}
        assert keys == {
            mint_key("t-1", "asset-1", "nr-1", "cl-0011"),
            mint_key("t-1", "asset-1", "nr-1", "cl-0022"),
        }

    def test_the_provider_id_keys_the_identity_when_present(self):
        _result, _client, http = _run(
            [_candidate(celebrity=_vote("Kamala Harris", celebrity_id="2Qr8Xd"))]
        )
        assert http.mint_body()["mintKey"] == celebrity_mint_key(
            "t-1", celebrity_id="2Qr8Xd", name="Kamala Harris"
        )


class TestTheMintRechecksUnderTheLease:
    """Two runs at once must not mint one person twice.

    face-suggest searches the indexes at the start of a run; this node mints minutes later.
    Two concurrent runs over two assets that share somebody the tenant has never seen both
    searched before either enrolled them, and both minted. With enrollment on, the mint now
    goes through ``POST /entities/faces/resolve``, which re-searches, mints and enrolls under
    a per-tenant lease — so the second run finds the face the first just stored.
    """

    def test_an_unmatched_cluster_is_resolved_not_minted_blind(self):
        _result, _client, http = _run([_candidate("cl-0004")])
        body = http.body_for("/entities/faces/resolve")
        assert body["mint"]["mintKey"] == mint_key("t-1", "asset-1", "nr-1", "cl-0004")
        assert body["acceptSimilarity"] == 99.0
        assert body["authorization"] == {"policyRef": POLICY_REF, "runId": "nr-1"}
        assert body["cropKey"] == "tenants/t-1/faces/cl-0004/crop-0.jpg"
        # Neither the blind mint nor a second enrollment.
        assert "/entities" not in http.paths()
        assert not any(p.endswith("/faces") for p in http.paths())

    def test_a_person_a_concurrent_run_enrolled_is_reused(self):
        """The duplicate this closes: the re-check finds the other run's identity."""
        http = FakeHttp(resolve_action="reused")
        result, client, http = _run([_candidate()], http=http)
        assert result.data["reused_count"] == 1
        assert result.data["minted_count"] == 0
        row = _resolution_rows(client)[0]
        assert row["person_id"] == "entity-concurrent"
        assert row["action"] == "reused"
        assert row["name_source"] == "collection_match"
        assert row["similarity"] == 99.4
        assert row["matched_face_id"] == "face-concurrent"

    def test_a_reused_identity_is_classified_and_given_this_appearance(self):
        """Reuse still records THIS appearance's vector, exactly as a face-suggest match
        does — the resolve wrote nothing when it answered reused."""
        http = FakeHttp(resolve_action="reused")
        _result, client, http = _run([_candidate()], http=http)
        assert http.paths() == [
            "/entities/faces/resolve",
            "/entities/entity-concurrent/promote",
            "/entities/entity-concurrent/verify",
            "/entities/entity-concurrent/faces",
        ]
        assert _resolution_rows(client)[0]["face_id"] == "face-abc"

    def test_the_journal_says_the_recheck_found_it(self):
        """``via_recheck`` is how a live run proves the race happened and was caught."""
        log = MagicMock()
        _run([_candidate()], http=FakeHttp(resolve_action="reused"), logger=log)
        journal = [
            call.kwargs["extra"]
            for call in log.info.call_args_list
            if call.args and call.args[0] == "FACE_RESOLVE_IDENTITY_RESOLVED"
        ]
        assert [entry["via_recheck"] for entry in journal] == [True]

    def test_a_face_suggest_match_is_not_a_recheck(self):
        log = MagicMock()
        _run([_candidate(match=_accepted_match())], logger=log)
        journal = [
            call.kwargs["extra"]
            for call in log.info.call_args_list
            if call.args and call.args[0] == "FACE_RESOLVE_IDENTITY_RESOLVED"
        ]
        assert [entry["via_recheck"] for entry in journal] == [False]

    def test_a_busy_lease_is_retried_with_backoff(self, monkeypatch):
        """503 FACE_MINT_BUSY means nothing was written, so asking again is right."""
        import handler as handler_module

        slept: list[float] = []
        monkeypatch.setattr(handler_module, "_sleep", slept.append)
        http = FakeHttp(resolve_statuses=[503, 503])
        result, _client, http = _run([_candidate()], http=http)
        assert http.paths().count("/entities/faces/resolve") == 3
        assert slept == [1.0, 2.0]
        assert result.data["minted_count"] == 1

    def test_a_lease_that_stays_busy_fails_the_chunk(self, monkeypatch):
        """Failing is the safe answer: minting blind would reopen the race. The chunk's
        retry, or the next run, resolves it."""
        import handler as handler_module

        slept: list[float] = []
        monkeypatch.setattr(handler_module, "_sleep", slept.append)
        http = FakeHttp(resolve_statuses=[503] * 5)
        with pytest.raises(RuntimeError, match="could not"):
            _run([_candidate()], http=http)
        assert http.paths().count("/entities/faces/resolve") == 5
        assert slept == [1.0, 2.0, 4.0, 8.0]
        assert "/entities" not in http.paths()

    def test_any_other_failure_is_not_retried(self, monkeypatch):
        import handler as handler_module

        monkeypatch.setattr(handler_module, "_sleep", lambda _s: None)
        http = FakeHttp(resolve_statuses=[500])
        with pytest.raises(RuntimeError, match="could not"):
            _run([_candidate()], http=http)
        assert http.paths().count("/entities/faces/resolve") == 1

    def test_a_503_that_is_not_the_lease_is_not_retried(self, monkeypatch):
        import handler as handler_module

        monkeypatch.setattr(handler_module, "_sleep", lambda _s: None)
        http = FakeHttp()
        http.post = MagicMock(return_value=FakeResponse(503, {"message": "Service Unavailable"}))
        with pytest.raises(RuntimeError, match="could not"):
            _run([_candidate()], http=http)
        assert http.post.call_count == 1

    def test_the_accept_bar_follows_identity_auto_accept(self):
        _result, _client, http = _run([_candidate()], identityAutoAccept=99.5)
        assert http.body_for("/entities/faces/resolve")["acceptSimilarity"] == 99.5

    def test_an_accept_bar_under_the_floor_is_refused(self):
        """Pipeline deploy refuses it too; converging on a 90% match is how two different
        people become one identity."""
        with pytest.raises(ValueError, match="floor"):
            _run([_candidate()], identityAutoAccept=90)


def _crop_keys(http: FakeHttp, suffix: str) -> list[str]:
    return [body["cropKey"] for body in http.bodies_for(suffix)]


class TestEveryCropIsTried:
    """One unusable crop (no face, or a second face in frame) used to mean no vector, and
    an identity with no vector is invisible to the next run's search — so the next run
    minted this person again. The Entity Service refuses such a crop with 422
    ``FACE_CROP_UNUSABLE`` having written NOTHING, so the node offers the next one."""

    def test_the_resolve_moves_on_to_the_next_crop(self):
        http = FakeHttp(resolve_statuses=[CROP])
        result, client, http = _run([_candidate(crops=3)], http=http)
        assert _crop_keys(http, "/entities/faces/resolve") == [
            "tenants/t-1/faces/cl-0000/crop-0.jpg",
            "tenants/t-1/faces/cl-0000/crop-1.jpg",
        ]
        assert result.data["minted_count"] == 1
        assert _resolution_rows(client)[0]["face_id"] == "face-abc"
        assert "/entities" not in http.paths()

    def test_the_same_mint_key_rides_on_every_attempt(self):
        """A refused attempt wrote nothing, but the key must still be the same one — a
        retried chunk that picks a different crop has to converge."""
        http = FakeHttp(resolve_statuses=[CROP])
        _run([_candidate(crops=2)], http=http)
        keys = {body["mint"]["mintKey"] for body in http.bodies_for("/entities/faces/resolve")}
        assert len(keys) == 1

    def test_when_no_crop_is_usable_the_identity_is_still_minted(self):
        """Nothing could be searched or enrolled, so a plain mint is all that is left —
        the same outcome as a cluster with no published crop. Failing the chunk would
        leave the person unnamed for no gain."""
        http = FakeHttp(resolve_statuses=[CROP, CROP, CROP])
        result, client, http = _run([_candidate(crops=3)], http=http)
        assert http.paths().count("/entities/faces/resolve") == 3
        assert http.paths().count("/entities") == 1
        assert not any(p.endswith("/faces") for p in http.paths())
        assert result.data["minted_count"] == 1
        assert _resolution_rows(client)[0]["face_id"] == ""

    def test_a_backstop_refusal_after_the_mint_attaches_a_later_crop(self):
        """Minted, but the crop failed the post-index check: another crop may enrol."""
        http = FakeHttp(resolve_face_attached=False, resolve_attach_error_code="FACE_CROP_UNUSABLE")
        result, client, http = _run([_candidate(crops=3)], http=http)
        assert _crop_keys(http, "/entities/entity-new/faces") == [
            "tenants/t-1/faces/cl-0000/crop-1.jpg"
        ]
        assert result.data["attached_count"] == 1
        assert _resolution_rows(client)[0]["face_id"] == "face-abc"

    def test_a_reused_identity_is_given_the_first_crop_that_enrols(self):
        http = FakeHttp(attach_statuses=[CROP, CROP, 201])
        result, _client, http = _run([_candidate(match=_accepted_match(), crops=3)], http=http)
        assert _crop_keys(http, "/entities/entity-existing/faces") == [
            f"tenants/t-1/faces/cl-0000/crop-{n}.jpg" for n in range(3)
        ]
        assert result.data["attached_count"] == 1

    def test_a_reuse_found_by_the_recheck_starts_from_the_crop_that_searched(self):
        """The crops the resolve refused are not offered to the attach again."""
        http = FakeHttp(resolve_action="reused", resolve_statuses=[CROP])
        _run([_candidate(crops=3)], http=http)
        assert _crop_keys(http, "/entities/entity-concurrent/faces") == [
            "tenants/t-1/faces/cl-0000/crop-1.jpg"
        ]

    def test_a_failure_that_is_not_the_crops_fault_stops_the_attempts(self):
        """An unusable target, a home mismatch, a 5xx: every crop would fail the same way."""
        for status in (422, 500):
            http = FakeHttp(attach_statuses=[status])
            result, _client, http = _run([_candidate(match=_accepted_match(), crops=3)], http=http)
            assert len(http.bodies_for("/faces")) == 1, status
            assert result.data["attached_count"] == 0

    def test_every_crop_unusable_on_attach_leaves_no_vector_and_no_failure(self):
        http = FakeHttp(attach_statuses=[CROP, CROP])
        result, client, http = _run([_candidate(match=_accepted_match(), crops=2)], http=http)
        assert len(http.bodies_for("/faces")) == 2
        assert result.data["reused_count"] == 1
        assert _resolution_rows(client)[0]["face_id"] == ""


class TestCoResolvedIds:
    """1.2.0 (person-faces D-4): the route is told who else this run resolved to."""

    def test_the_other_clusters_top_matches_are_sent(self):
        candidates = [
            _candidate("cl-0000"),
            _candidate("cl-0001", match=_accepted_match("entity-b")),
            _candidate("cl-0002", match={**_accepted_match("entity-c"), "suppressed": True}),
        ]
        _result, _client, http = _run(candidates)
        body = http.body_for("/entities/faces/resolve")
        assert body["coResolvedEntityIds"] == ["entity-b"]

    def test_a_suppressed_accepted_match_is_not_reused(self):
        match = {**_accepted_match("entity-c"), "suppressed": True}
        result, client, _http = _run([_candidate("cl-0000", match=match)])
        rows = _resolution_rows(client)
        assert result.data["reused_count"] == 0
        assert all(r["person_id"] != "entity-c" for r in rows)

    def test_a_lone_cluster_sends_an_empty_list(self):
        _result, _client, http = _run([_candidate()])
        assert http.body_for("/entities/faces/resolve")["coResolvedEntityIds"] == []


class TestFaceSwitch:
    def test_a_face_mode_refusal_is_a_skip(self):
        """1.2.0 (U1): the tenant's face switch below persistent answers 409."""
        result, client, _http = _run(
            [_candidate("cl-0000"), _candidate("cl-0001")],
            http=FakeHttp(resolve_statuses=[409]),
        )
        assert result.data["skipped"] == "faces_not_persistent"
        assert result.data["minted_count"] == 0
        assert _resolution_rows(client) == []

    def test_an_attach_refusal_keeps_the_resolved_identity(self):
        """The identity was already reused and classified; only the face is refused."""
        result, client, _http = _run(
            [_candidate("cl-0000", match=_accepted_match()), _candidate("cl-0001")],
            http=FakeHttp(attach_statuses=[409]),
        )
        rows = _resolution_rows(client)
        assert [r["cluster_id"] for r in rows] == ["cl-0000"]
        assert rows[0]["person_id"] == "entity-existing"
        assert rows[0]["face_id"] == ""
        assert "_attach_refused" not in rows[0]
        assert result.data["skipped"] == "faces_not_persistent"

    def test_a_refusal_keeps_the_rows_a_retry_carried(self):
        _result, client, _http = _run(
            [_candidate("cl-0000"), _candidate("cl-0001")],
            http=FakeHttp(resolve_statuses=[409]),
            progress=[{"cluster_id": "cl-0001", "person_id": "entity-b"}],
        )
        assert [r["cluster_id"] for r in _resolution_rows(client)] == ["cl-0001"]

    def test_a_message_that_only_mentions_a_face_code_is_not_a_refusal(self):
        import handler as handler_module

        response = FakeResponse(409, {"code": "CONFLICT", "message": "not FACES_OFF"})
        handler_module._raise_if_face_mode_refused(response)  # does not raise

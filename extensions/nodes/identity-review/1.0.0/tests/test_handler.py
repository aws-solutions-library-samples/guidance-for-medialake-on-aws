"""Tests for ``identity-review``.

This node opens the review a person will answer, so the tests are about what that person
gets to see and what they cannot be asked:

* **One cluster per invocation.** A review asks about one identity and the node holds one
  task token; a chunk with two clusters could only open one review and would silently
  abandon the other person.
* **The payload is a COPY.** Occurrences, votes and matches are copied at creation time so
  the review survives the run's artifacts expiring — a reviewer opening a queue item three
  weeks later must still see the faces.
* **Evidence is quality-ranked and the cap trims the tail.** Trimming the head would drop
  exactly the frontal, well-lit frames the ranking exists to surface, and asking somebody
  to identify a person from a profile shot is how a review gets the wrong answer.
* **Suppressed matches are carried and marked, never omitted**, so a reviewer can see that
  a constraint fired instead of recreating a pairing somebody already rejected.
* **A suppressed or evidence-band match is never prefilled.** Prefilling a rejected pairing
  asks for the same rejection again, and eventually somebody clicks through.
* **A duplicate with a matching token is an idempotent re-drive**, not a second review.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import PURPOSE_IDENTITY_NAMING, build_naming_payload, handler
from medialake_node_core.errors import NodeContractError, NodePermanentError, NodeTransientError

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
class FakeResponse:
    status_code: int = 201
    body: dict = field(default_factory=dict)

    def json(self) -> dict:
        return self.body


#: What the deploy worker actually injects: an API Gateway ORIGIN with NO stage
#: segment (`ASSET_SERVICE_URL = https://{id}.execute-api.{region}.amazonaws.com`).
#: These tests used to bake "/v1" into it, which is precisely why the node shipping
#: without the stage passed every one of them and then answered 403 on a test deployment.
ORIGIN = "https://k1l2m3n4o5.execute-api.us-east-1.amazonaws.com"


class FakeHttp:
    def __init__(self, *, response: FakeResponse | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.response = response or FakeResponse(201, {"data": {"reviewId": "rev-1"}})

    def post(self, url: str, json: dict | None = None, **_kw: Any) -> FakeResponse:  # noqa: A002
        self.calls.append((url, json or {}))
        return self.response

    def body(self) -> dict:
        assert self.calls, "no review was created"
        return self.calls[0][1]


@dataclass
class FakeS3Helpers:
    client: Any = None


@dataclass
class FakeNodeContext:
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    tenant_id: str = "t-1"
    node_id: str = "identity-review"
    instance_id: str = "n_identity_review"
    version: str = "1.0.0"
    node_run_id: str = "nr-1"
    config: dict = field(default_factory=dict)
    s3: Any = None
    http: Any = None
    logger: Any = None
    data_bucket: str = BUCKET
    task_token: str = "token-abc"
    time: Any = None


@dataclass
class FakeNodeInput:
    data: dict = field(default_factory=dict)


def _write_artifact(client: FakeS3Client, rows: list[dict]) -> dict:
    prefix = f"{RUN_PREFIX}/candidate/"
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
        "stage": "candidate",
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


def _frame(rank: int, *, track: str = "t0", published: bool = True, ms: int = 1000) -> dict:
    frame = {
        "frame_index": rank,
        "track_id": track,
        "quality_rank": rank,
        "box": {"Left": 0.1, "Top": 0.2, "Width": 0.3, "Height": 0.4},
        "frame_time_ms": ms,
        "time_start_ms": ms,
        "time_end_ms": ms + 4000,
    }
    if published:
        frame["published_key"] = f"tenants/t-1/faces/cl-0000/crop-{rank}.jpg"
    return frame


def _candidate(
    cluster_id: str = "cl-0000",
    *,
    frames: list[dict] | None = None,
    matches: list[dict] | None = None,
    vote: dict | None = None,
    tracks: int = 3,
) -> dict:
    return {
        "run_id": "nr-1",
        "cluster_id": cluster_id,
        "asset_id": "asset-1",
        "track_count": tracks,
        "total_screen_time_ms": 12000,
        "recurring": tracks >= 3,
        "best_frames": frames if frames is not None else [_frame(1)],
        "celebrity_vote": vote,
        "collection_matches": matches or [],
    }


def _match(entity_id: str, similarity: float, *, route: str = "review", **extra) -> dict:
    match = {
        "entity_id": entity_id,
        "entity_name": f"Name {entity_id}",
        "similarity": similarity,
        "face_model_version": "7.0",
        "matched_face_id": f"face-{entity_id}",
        "route": route,
        "accepted": route == "accept",
    }
    match.update(extra)
    return match


def _run(candidates: list[dict], *, http=None, task_token="token-abc", **config: Any):
    client = FakeS3Client()
    reference = _write_artifact(client, candidates)
    merged = {"reviewType": "identity", "candidatesArtifact": reference}
    merged.update(config)
    ctx = FakeNodeContext(
        config=merged,
        s3=FakeS3Helpers(client=client),
        http=http or FakeHttp(),
        logger=MagicMock(),
        task_token=task_token,
    )
    data = {"items": [{"asset_id": "asset-1", "cluster_id": "cl-0000", "candidates": reference}]}
    return handler.__wrapped__(ctx, FakeNodeInput(data=data)), ctx


class TestReviewCreation:
    def test_it_opens_a_typed_naming_review(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        http = FakeHttp()
        result, _ = _run([_candidate()], http=http)

        assert result.data["review_id"] == "rev-1"
        body = http.body()
        # The purpose is what unlocks the typed payload and the identity decision form. A
        # generic review here would give the reviewer approve/reject and no way to say who
        # the person is.
        assert body["purpose"] == PURPOSE_IDENTITY_NAMING
        assert body["identityNaming"]["candidateRef"]["clusterId"] == "cl-0000"
        assert body["typeId"] == "identity"

    def test_the_task_token_is_the_workflows_resume_handle(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        http = FakeHttp()
        _run([_candidate()], http=http)
        assert http.body()["stepToken"] == "token-abc"

    def test_tenant_identity_is_never_in_the_body(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        http = FakeHttp()
        _run([_candidate()], http=http)
        # It rides the signed header. A forged tenant in the body would be a tenant
        # boundary decided by request content.
        assert "tenantId" not in http.body()
        assert "tenant_id" not in http.body()

    def test_a_wait_gate_without_a_token_is_refused(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        with pytest.raises(ValueError, match="task token"):
            _run([_candidate()], task_token="")

    def test_it_refuses_to_run_where_reviews_are_switched_off(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        # Opening reviews nobody intended, in a deployment that resolves everything
        # unattended, is the failure this catches.
        with pytest.raises(ValueError, match="review_mode is 'off'"):
            _run([_candidate()], reviewMode="off")

    def test_with_no_review_configuration_it_opens_an_identity_review_for_the_queue(
        self, monkeypatch
    ):
        """The built-in identity type, no queue and nobody named, so the review
        waits unassigned in the Identity queue (the type's default)."""
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        client = FakeS3Client()
        reference = _write_artifact(client, [_candidate()])
        http = FakeHttp()
        ctx = FakeNodeContext(
            config={"candidatesArtifact": reference},
            s3=FakeS3Helpers(client=client),
            http=http,
            logger=MagicMock(),
            task_token="token-abc",
        )
        data = {"items": [{"asset_id": "a", "cluster_id": "cl-0000", "candidates": reference}]}
        handler.__wrapped__(ctx, FakeNodeInput(data=data))
        body = http.body()
        assert body["typeId"] == "identity"
        assert not {"queueId", "assignees", "assignmentType", "teamId"} & body.keys()

    def test_a_queue_and_reviewers_can_be_named(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        http = FakeHttp()
        _run([_candidate()], http=http, queueId="faces", assignees=["u1"])
        assert (http.body()["queueId"], http.body()["assignees"]) == ("faces", ["u1"])

    def test_a_team_left_in_a_1_0_0_config_is_not_sent(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        http = FakeHttp()
        _run([_candidate()], http=http, assignmentType="team", teamId="faces")
        assert "teamId" not in http.body() and "assignmentType" not in http.body()

    def test_a_chunk_with_two_descriptors_is_refused(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        client = FakeS3Client()
        reference = _write_artifact(client, [_candidate()])
        ctx = FakeNodeContext(
            config={"reviewType": "identity", "candidatesArtifact": reference},
            s3=FakeS3Helpers(client=client),
            http=FakeHttp(),
            logger=MagicMock(),
        )
        data = {
            "items": [
                {"asset_id": "a", "cluster_id": "cl-0000"},
                {"asset_id": "a", "cluster_id": "cl-0001"},
            ]
        }
        # One task token per invocation, so the second person would never be asked about
        # while the run reported success.
        with pytest.raises(ValueError, match="chunk_size: 1"):
            handler.__wrapped__(ctx, FakeNodeInput(data=data))

    def test_a_cluster_missing_from_the_artifact_is_a_wiring_fault(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        with pytest.raises(ValueError, match="not in the candidate artifact"):
            _run([_candidate("cl-9999")])

    def test_a_duplicate_with_a_matching_token_is_an_idempotent_redrive(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        http = FakeHttp(
            response=FakeResponse(
                409,
                {
                    "error": {
                        "code": "DUPLICATE_REVIEW",
                        "details": {"stepTokens": ["token-abc"], "reviewIds": ["rev-existing"]},
                    }
                },
            )
        )
        result, _ = _run([_candidate()], http=http)
        # The re-driven task must not create a second review for the same person.
        assert result.data["review_id"] == "rev-existing"

    def test_a_duplicate_with_a_different_token_is_a_hard_failure(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        http = FakeHttp(
            response=FakeResponse(
                409,
                {
                    "error": {
                        "code": "DUPLICATE_REVIEW",
                        "details": {"stepTokens": ["someone-else"], "reviewIds": ["rev-x"]},
                    }
                },
            )
        )
        with pytest.raises(NodePermanentError, match="genuine duplicate"):
            _run([_candidate()], http=http)

    def test_a_success_without_a_review_id_is_refused(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        http = FakeHttp(response=FakeResponse(201, {"data": {}}))
        with pytest.raises(NodeContractError, match="without a reviewId"):
            _run([_candidate()], http=http)

    def test_an_unconfigured_service_url_is_refused(self, monkeypatch):
        from medialake_node_core import service_urls

        for name in ("REVIEW_SERVICE_URL", "PLATFORM_API_BASE_URL", "ASSET_SERVICE_URL"):
            monkeypatch.delenv(name, raising=False)
        service_urls.reset_cache()
        with pytest.raises(RuntimeError, match="PLATFORM_API_BASE_URL"):
            _run([_candidate()])

    def test_an_outage_is_retried(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        http = FakeHttp(response=FakeResponse(503, {"error": {"message": "down"}}))
        with pytest.raises(NodeTransientError):
            _run([_candidate()], http=http)


class TestNamingPayload:
    """The payload is built pure, so its shape is asserted without a fake API."""

    def _payload(self, candidate: dict, **kwargs) -> dict:
        return build_naming_payload(
            candidate,
            asset_id="asset-1",
            run_id="nr-1",
            artifact_uri="s3://b/m.json",
            **kwargs,
        )

    def test_the_candidate_ref_is_provenance_not_a_dependency(self):
        payload = self._payload(_candidate())
        ref = payload["candidateRef"]
        assert ref == {
            "runId": "nr-1",
            "clusterId": "cl-0000",
            "artifactUri": "s3://b/m.json",
        }

    def test_occurrences_are_quality_ranked(self):
        payload = self._payload(_candidate(frames=[_frame(3), _frame(1), _frame(2)]))
        # Rank 1 is the frontal, well-lit frame the quality ranking put first.
        assert [row["qualityRank"] for row in payload["subjectOccurrences"]] == [1, 2, 3]

    def test_the_cap_trims_the_low_quality_tail(self):
        payload = self._payload(
            _candidate(frames=[_frame(rank) for rank in (5, 1, 4, 2, 3)]),
            max_occurrences=2,
        )
        # Trimming the head would drop exactly the frames the ranking exists to surface.
        assert [row["qualityRank"] for row in payload["subjectOccurrences"]] == [1, 2]

    def test_an_occurrence_carries_its_anchor_and_its_region(self):
        payload = self._payload(_candidate())
        occurrence = payload["subjectOccurrences"][0]
        # A TIME_RANGE to seek to plus a REGION+frameTimeMs to draw — which is how the
        # workspace shows the evidence without a new player or overlay engine.
        assert occurrence["timeStartMs"] == 1000
        assert occurrence["timeEndMs"] == 5000
        assert occurrence["frameTimeMs"] == 1000
        assert occurrence["region"]["Left"] == 0.1

    def test_crops_are_derived_bucket_keys(self):
        payload = self._payload(_candidate())
        # An execution-prefix key expires with the run and would leave the review with an
        # empty gallery.
        assert payload["subjectOccurrences"][0]["cropKeys"] == [
            "tenants/t-1/faces/cl-0000/crop-1.jpg"
        ]

    def test_an_unpublished_frame_carries_no_crop_rather_than_a_dead_key(self):
        payload = self._payload(_candidate(frames=[_frame(1, published=False)]))
        assert "cropKeys" not in payload["subjectOccurrences"][0]

    def test_matches_are_ranked_best_first_with_suppressed_last(self):
        payload = self._payload(
            _candidate(
                matches=[
                    _match("e-low", 86.0),
                    _match("e-supp", 99.0, suppressed=True, suppression_reason="kept distinct"),
                    _match("e-high", 94.0),
                ]
            )
        )
        assert [row["entityId"] for row in payload["rankedMatches"]] == [
            "e-high",
            "e-low",
            "e-supp",
        ]

    def test_a_suppressed_match_is_marked_not_omitted(self):
        payload = self._payload(
            _candidate(matches=[_match("e-supp", 99.0, suppressed=True, suppression_reason="x")])
        )
        # A reviewer who cannot see why an obvious match is missing will plausibly
        # recreate a pairing somebody already rejected.
        row = payload["rankedMatches"][0]
        assert row["suppressed"] is True
        assert row["suppressionReason"] == "x"

    def test_a_match_always_carries_the_model_that_produced_its_score(self):
        payload = self._payload(_candidate(matches=[_match("e-1", 91.0)]))
        # A similarity is meaningless without it, and an audit needs the specific
        # vector that matched.
        assert payload["rankedMatches"][0]["faceModelVersion"] == "7.0"
        assert payload["rankedMatches"][0]["matchedFaceId"] == "face-e-1"

    def test_at_most_five_matches_are_carried(self):
        payload = self._payload(_candidate(matches=[_match(f"e-{i}", 90.0 - i) for i in range(9)]))
        assert len(payload["rankedMatches"]) == 5

    def test_a_collection_match_prefills_over_a_celebrity_vote(self):
        payload = self._payload(
            _candidate(
                matches=[_match("e-1", 94.0)],
                vote={"name": "Jane Doe", "score": 97.0, "datapoints": 14},
            )
        )
        # Matching an identity the tenant already curated links rather than creating a
        # second record for somebody already catalogued.
        assert payload["prefill"]["source"] == "collection_match"
        assert payload["prefill"]["entityId"] == "e-1"

    def test_a_celebrity_vote_prefills_when_there_is_no_live_match(self):
        payload = self._payload(
            _candidate(vote={"name": "Jane Doe", "score": 97.0, "datapoints": 14})
        )
        assert payload["prefill"] == {
            "source": "celebrity_vote",
            "name": "Jane Doe",
            "identityKind": "human_person",
            "confidence": 97.0,
        }

    def test_a_weak_celebrity_vote_does_not_prefill(self):
        payload = self._payload(
            _candidate(vote={"name": "Maybe Jane", "score": 60.0, "datapoints": 3})
        )
        assert "prefill" not in payload
        # But it is still SHOWN, because it is evidence a reviewer may weigh.
        assert payload["celebrityVote"]["name"] == "Maybe Jane"

    def test_a_suppressed_match_never_prefills(self):
        payload = self._payload(_candidate(matches=[_match("e-supp", 99.0, suppressed=True)]))
        # Prefilling a rejected pairing asks for the same rejection again, and eventually
        # somebody clicks through.
        assert "prefill" not in payload

    def test_an_evidence_band_match_never_prefills(self):
        payload = self._payload(_candidate(matches=[_match("e-weak", 70.0, route="evidence")]))
        # Below the review floor a match is information, not an answer. Prefilling
        # one puts a name the run does not believe into the form the reviewer confirms.
        assert "prefill" not in payload
        assert payload["rankedMatches"][0]["entityId"] == "e-weak"

    def test_a_cluster_with_no_evidence_still_builds_a_valid_payload(self):
        payload = self._payload(_candidate(frames=[]))
        assert payload["subjectOccurrences"] == []
        assert payload["rankedMatches"] == []


class TestClusterSelection:
    """This node cannot be fanned out, and that is a platform constraint.

    ``map-items`` refuses a processor whose ``execution_pattern`` is not ``lambda`` —
    "task token / approval / agent / nested-workflow processors are excluded" — and this
    node is ``human_approval`` by necessity, because suspending the execution on a task
    token until a person answers IS the feature.

    So a run reviews one cluster, taken from the head of ``face-suggest``'s plan. Per
    cluster fan-out needs a task-token-capable Map or an event-driven applier: a platform
    change, not a template one.
    """

    def _direct(self, data: dict, *, http=None):
        client = FakeS3Client()
        reference = _write_artifact(client, [_candidate("cl-0000"), _candidate("cl-0001")])
        ctx = FakeNodeContext(
            config={"reviewType": "identity", "candidatesArtifact": reference},
            s3=FakeS3Helpers(client=client),
            http=http or FakeHttp(),
            logger=MagicMock(),
        )
        return handler.__wrapped__(ctx, FakeNodeInput(data={**data, "asset_id": "asset-1"}))

    def test_it_takes_the_first_cluster_from_the_plan(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        http = FakeHttp()
        result = self._direct(
            {
                "review_chunks": [
                    {"cluster_id": "cl-0001", "asset_id": "asset-1"},
                    {"cluster_id": "cl-0000", "asset_id": "asset-1"},
                ]
            },
            http=http,
        )
        # The plan's order decides, so the choice is reproducible rather than arbitrary.
        assert result.data["cluster_id"] == "cl-0001"
        assert http.body()["identityNaming"]["candidateRef"]["clusterId"] == "cl-0001"

    def test_an_explicit_cluster_id_wins(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        client = FakeS3Client()
        reference = _write_artifact(client, [_candidate("cl-0000"), _candidate("cl-0001")])
        ctx = FakeNodeContext(
            config={
                "reviewType": "identity",
                "candidatesArtifact": reference,
                "clusterId": "cl-0001",
            },
            s3=FakeS3Helpers(client=client),
            http=FakeHttp(),
            logger=MagicMock(),
        )
        result = handler.__wrapped__(ctx, FakeNodeInput(data={"asset_id": "asset-1"}))
        assert result.data["cluster_id"] == "cl-0001"

    def test_an_empty_plan_says_to_branch_rather_than_review(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        # Nobody needed a person's decision. Opening a review about nothing would put an
        # unanswerable item in a queue.
        with pytest.raises(ValueError, match="branch on rather than review"):
            self._direct({"review_chunks": []})


class TestTheReviewsUrlCarriesTheStage:
    """``REVIEW_SERVICE_URL`` is an API Gateway ORIGIN; the node must append ``/v1``.

    The deployment serves one REST API from the ``v1`` stage, and every other node spells
    that out (``{entities_url}/v1/entities/…``). ``identity-review`` posted to
    ``{origin}/reviews``.

    A missing stage does not read as a routing mistake. API Gateway treats ``/reviews`` as
    an unknown stage and answers **403**, so the node reported "could not create the review
    (HTTP 403)" and the plausible readings were an IAM denial or a missing capability.
    Neither was true — the authorizer never ran, the Reviews Lambda was never invoked, and
    ``reviews:create`` was in the pipeline-node service ceiling all along. On a test deployment
    that failed all 32 candidate reviews and took the whole execution down with it.

    These tests set the env var to a BARE origin, which is what the deploy worker injects.
    The suite previously set it to ``https://api.test/v1`` — the stage baked into the
    fixture — so the node under test never had to append anything.
    """

    def test_the_post_goes_to_the_v1_stage(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        http = FakeHttp()
        _run([_candidate()], http=http)
        url = http.calls[0][0]
        assert url == f"{ORIGIN}/v1/reviews"

    def test_the_stage_is_not_omitted(self, monkeypatch):
        """The exact 403: `{origin}/reviews` is an unknown stage, not an unknown route."""
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN)
        http = FakeHttp()
        _run([_candidate()], http=http)
        assert http.calls[0][0] != f"{ORIGIN}/reviews"

    def test_a_trailing_slash_on_the_origin_does_not_double_up(self, monkeypatch):
        monkeypatch.setenv("REVIEW_SERVICE_URL", ORIGIN + "/")
        http = FakeHttp()
        _run([_candidate()], http=http)
        assert http.calls[0][0] == f"{ORIGIN}/v1/reviews"

    def test_it_falls_back_to_the_asset_service_origin(self, monkeypatch):
        """`ASSET_SERVICE_URL` is the one the deploy worker always sets, and the shared
        REST API serves every domain — so the fallback is the normal path, not a corner."""
        monkeypatch.delenv("REVIEW_SERVICE_URL", raising=False)
        monkeypatch.setenv("ASSET_SERVICE_URL", ORIGIN)
        http = FakeHttp()
        _run([_candidate()], http=http)
        assert http.calls[0][0] == f"{ORIGIN}/v1/reviews"

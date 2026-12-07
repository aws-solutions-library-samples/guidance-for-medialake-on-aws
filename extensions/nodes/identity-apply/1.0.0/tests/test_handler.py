"""Tests for ``identity-apply`` .

This node makes a reviewer's decision true, so every test is about a rule whose reversal
produces a wrong durable fact rather than an error:

* **``human_confirmed`` is what a reviewed decision claims**, and it is the one
  verification state an unattended run can never reach. Asking for anything less would
  discard the only thing a human adds.
* **Every write carries the review as its authorization.** Without it the routes cannot
  tell a human decision from a policy one — which is the distinction the whole audit trail
  turns on.
* **"Not a person" writes NO overlay row.** A poster or a reflection must not put a
  personId onto the appearances lane.
* **A ``defer`` cannot arrive here** — a deferral sends no callback at all — so it fails
  rather than being treated as a rejection, which would close a review nobody answered.
* **The mint key is derived from the REVIEW**, so a re-driven callback converges on the
  same person instead of creating a second one with the same name.
* **A merge points the overlay at the SURVIVOR.** Naming the absorbed id would leave lane
  rows referring to an identity default browse and search exclude.
* **The overlay is shaped exactly like ``face-resolve``'s**, which is what lets one
  ``update-asset-metadata`` step write the lane for both the reviewed and unattended paths.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import VERIFICATION_HUMAN_CONFIRMED, handler
from node_middleware.faces import mint_key

BUCKET = "mlake-dev-pipeline-data"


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
    status_code: int = 200
    body: dict = field(default_factory=dict)

    def json(self) -> dict:
        return self.body


class FakeHttp:
    def __init__(self, *, attach_status: int = 201, mint_entity_id: str = "entity-new") -> None:
        self.calls: list[tuple[str, dict]] = []
        self.attach_status = attach_status
        self.mint_entity_id = mint_entity_id

    def post(self, url: str, json: dict | None = None, **_kw: Any) -> FakeResponse:  # noqa: A002
        self.calls.append((url, json or {}))
        if url.endswith("/entities"):
            return FakeResponse(201, {"data": {"entityId": self.mint_entity_id}})
        if url.endswith("/promote") or url.endswith("/verify") or url.endswith("/merge"):
            return FakeResponse(200, {"data": {"entityId": "e"}})
        if url.endswith("/faces"):
            return FakeResponse(self.attach_status, {"data": {"faceId": "face-abc"}})
        raise AssertionError(f"unexpected call {url}")

    def paths(self) -> list[str]:
        return [url.rsplit("/v1", 1)[-1] for url, _ in self.calls]

    def body_for(self, suffix: str) -> dict:
        for url, body in self.calls:
            if url.endswith(suffix):
                return body
        raise AssertionError(f"no call ending {suffix}")


@dataclass
class FakeS3Helpers:
    client: Any = None


@dataclass
class FakeNodeContext:
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    tenant_id: str = "t-1"
    node_id: str = "identity-apply"
    instance_id: str = "n_identity_apply"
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


@pytest.fixture(autouse=True)
def _entities_url(monkeypatch):
    monkeypatch.setenv("ENTITIES_SERVICE_URL", "https://api.test")
    monkeypatch.delenv("FACES_ENROLLMENT_ENABLED", raising=False)


def _run(decision: dict, *, http=None, data_extra: dict | None = None, **config: Any):
    client = FakeS3Client()
    ctx = FakeNodeContext(
        config=config,
        s3=FakeS3Helpers(client=client),
        http=http or FakeHttp(),
        logger=MagicMock(),
    )
    data = {
        "asset_id": "asset-1",
        "review_id": "rev-1",
        "identityDecision": decision,
        "decision": "approve",
    }
    data.update(data_extra or {})
    return handler.__wrapped__(ctx, FakeNodeInput(data=data)), client, ctx


def _overlay(client: FakeS3Client) -> list[dict]:
    """Read back the identity-overlay artifact this node wrote."""
    for key, body in client.objects.items():
        if key.endswith(".jsonl.gz"):
            raw = gzip.decompress(body).decode()
            return [json.loads(line) for line in raw.splitlines() if line.strip()]
    return []


def _naming(**overrides) -> dict:
    decision = {
        "kind": "name",
        "target": {"entityId": "e-existing"},
        "candidateRef": {"clusterId": "cl-0000", "runId": "nr-1"},
    }
    decision.update(overrides)
    return decision


class TestNameAnExistingIdentity:
    def test_it_links_without_minting(self):
        http = FakeHttp()
        result, client, _ = _run(_naming(), http=http)

        # Linking, not creating: the reviewer chose somebody already catalogued, and
        # minting a second record for them is the duplicate a canonical id exists to avoid.
        assert "/entities" not in http.paths()
        assert result.data["action"] == "linked"
        assert result.data["person_id"] == "e-existing"
        assert _overlay(client)[0]["person_id"] == "e-existing"

    def test_a_reviewed_decision_claims_human_confirmed(self):
        http = FakeHttp()
        _run(_naming(), http=http)

        # The one verification state an unattended run can never reach. Asking for less
        # would discard the only thing a human adds.
        assert http.body_for("/verify")["verificationState"] == VERIFICATION_HUMAN_CONFIRMED
        assert http.body_for("/verify")["authorization"] == {"reviewId": "rev-1"}

    def test_the_overlay_records_that_a_human_named_this(self):
        _, client, _ = _run(_naming())
        row = _overlay(client)[0]
        # The LANE's closed vocabulary, not one of this node's own: the overlay exists to
        # feed the lane, whose enum would reject an invented value.
        assert row["name_source"] == "human"
        assert row["verification_state"] == VERIFICATION_HUMAN_CONFIRMED
        assert row["review_id"] == "rev-1"

    def test_it_does_not_promote_an_identity_that_already_exists(self):
        http = FakeHttp()
        _run(_naming(), http=http)
        # Promotion sets the identity kind on a newly minted draft. An existing identity
        # already has one, and re-asserting it would let a review silently reclassify
        # somebody the reviewer only meant to link to.
        assert "/promote" not in [path for path in http.paths()]


class TestMintAndNameANewIdentity:
    def test_it_mints_promotes_and_verifies(self):
        http = FakeHttp()
        result, _, _ = _run(
            _naming(target={"name": "Jane Doe", "identityKind": "human_person"}),
            http=http,
        )

        assert result.data["action"] == "minted"
        assert result.data["person_id"] == "entity-new"
        paths = http.paths()
        assert paths.index("/entities") < paths.index("/entities/entity-new/promote")
        assert paths.index("/entities/entity-new/promote") < paths.index(
            "/entities/entity-new/verify"
        )

    def test_the_mint_key_is_derived_from_the_review(self):
        http = FakeHttp()
        _run(_naming(target={"name": "Jane Doe"}), http=http)

        # Keyed on the review rather than the run: the durable fact is "this review created
        # this identity", so a re-driven callback converges instead of creating a second
        # person with the same name.
        assert http.body_for("/entities")["mintKey"] == mint_key(
            "t-1", "asset-1", "rev-1", "cl-0000"
        )

    def test_the_reviewers_name_is_the_one_sent_to_the_route(self):
        """The whole point of the node, and nothing asserted it: the suite checked the
        mintKey, the identityKind, the call ORDER and the overlay row, so a body with the
        name under the wrong KEY passed all 49 tests and failed on a test deployment with
        `could not mint an identity (HTTP 400): name: Field required`."""
        http = FakeHttp()
        _run(
            _naming(target={"name": "Jane Doe", "identityKind": "human_person"}),
            http=http,
        )

        body = http.body_for("/entities")
        assert body["name"] == "Jane Doe"
        assert body["entityTypeId"] == "person"
        # The route's contract is camelCase JSON; a snake_case key is silently ignored
        # and the required field is then missing.
        assert "entity_name" not in body

    def test_the_reviewers_identity_kind_is_carried(self):
        http = FakeHttp()
        _run(
            _naming(
                target={
                    "name": "Sherlock Holmes",
                    "identityKind": "fictional_character",
                }
            ),
            http=http,
        )
        assert http.body_for("/entities")["identityKind"] == "fictional_character"
        assert http.body_for("/entities/entity-new/promote")["identityKind"] == (
            "fictional_character"
        )

    def test_a_name_decision_with_neither_target_form_is_refused(self):
        # The API enforces exactly-one-of, so a callback with neither is malformed rather
        # than a decision to interpret.
        with pytest.raises(ValueError, match="exactly-one-of"):
            _run(_naming(target={}))

    def test_a_refused_mint_fails_the_step(self):
        class Failing(FakeHttp):
            def post(self, url, json=None, **kw):  # noqa: A002
                if url.endswith("/entities"):
                    self.calls.append((url, json or {}))
                    return FakeResponse(403, {"error": {"message": "nope"}})
                return super().post(url, json, **kw)

        # A silently failed write leaves the lane naming an identity that does not exist.
        with pytest.raises(RuntimeError, match="mint an identity"):
            _run(_naming(target={"name": "Jane"}), http=Failing())


class TestMerge:
    def test_it_merges_and_points_the_overlay_at_the_survivor(self):
        http = FakeHttp()
        result, client, _ = _run(
            {
                "kind": "merge_into",
                "mergeTargetEntityId": "e-survivor",
                "sourceEntityId": "e-absorbed",
                "candidateRef": {"clusterId": "cl-0000"},
            },
            http=http,
        )

        assert http.body_for("/merge")["targetEntityId"] == "e-survivor"
        assert http.body_for("/merge")["authorization"] == {"reviewId": "rev-1"}
        # Naming the absorbed id would leave lane rows pointing at an identity default
        # browse and search exclude — present in the data, invisible in the product.
        assert result.data["person_id"] == "e-survivor"
        assert _overlay(client)[0]["person_id"] == "e-survivor"

    def test_a_merge_with_no_target_is_refused(self):
        with pytest.raises(ValueError, match="no target identity"):
            _run({"kind": "merge_into", "candidateRef": {"clusterId": "cl-0000"}})

    def test_a_naming_review_may_conclude_in_a_merge(self):
        """Refusing this would force a reviewer to name a duplicate and then propose a
        merge separately."""
        result, _, _ = _run(
            {
                "kind": "merge_into",
                "mergeTargetEntityId": "e-survivor",
                "candidateRef": {"clusterId": "cl-0000"},
            }
        )
        assert result.data["action"] == "merged"


class TestRejectAndDefer:
    def test_not_a_person_writes_no_overlay_row(self):
        http = FakeHttp()
        result, client, _ = _run(
            {"kind": "reject_not_person", "candidateRef": {"clusterId": "cl-0000"}},
            http=http,
        )

        # A poster, a reflection, a face on a screen in shot. The lane must gain no
        # personId, and no identity is created for it.
        assert result.data["action"] == "none"
        assert result.data["person_id"] == ""
        assert _overlay(client) == []
        assert http.calls == []

    def test_it_still_emits_an_artifact_so_the_lane_write_is_wireable(self):
        _, client, _ = _run({"kind": "reject_not_person", "candidateRef": {"clusterId": "cl-0000"}})
        # An absent artifact would make the downstream write fail on a broken reference
        # rather than write nothing, which is the correct outcome here.
        assert any(key.endswith("manifest.json") for key in client.objects)

    def test_a_deferral_cannot_arrive_here(self):
        # A deferral is non-terminal and sends no callback, so this node is unreachable for
        # it. Treating it as a rejection would close a review nobody answered.
        with pytest.raises(ValueError, match="non-terminal and sends"):
            _run({"kind": "defer", "defer": {"reason": "later"}})

    def test_an_unknown_kind_fails_rather_than_being_guessed_at(self):
        with pytest.raises(ValueError, match="cannot apply decision kind"):
            _run({"kind": "teleport", "candidateRef": {"clusterId": "cl-0000"}})


class TestEnrolment:
    def test_no_face_is_attached_when_enrollment_is_off(self):
        http = FakeHttp()
        result, _, _ = _run(_naming(), http=http, cropKey="tenants/t-1/faces/x.jpg")
        assert "/entities/e-existing/faces" not in http.paths()
        assert result.data["attached"] is False

    def test_a_face_is_attached_through_the_route_when_enabled(self, monkeypatch):
        monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "true")
        http = FakeHttp()
        result, client, _ = _run(_naming(), http=http, cropKey="tenants/t-1/faces/x.jpg")

        # The route performs IndexFaces, not this node — no pipeline role holds that grant.
        body = http.body_for("/faces")
        assert body["cropKey"] == "tenants/t-1/faces/x.jpg"
        assert body["authorization"] == {"reviewId": "rev-1"}
        assert result.data["attached"] is True
        assert _overlay(client)[0]["face_id"] == "face-abc"

    def test_no_crop_means_no_vector_rather_than_a_failure(self, monkeypatch):
        monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "true")
        http = FakeHttp()
        result, _, _ = _run(_naming(), http=http)
        # An identity with no vector is a real documented state — the same one every
        # deployment with enrollment off is always in.
        assert "/entities/e-existing/faces" not in http.paths()
        assert result.data["person_id"] == "e-existing"

    def test_a_failed_attachment_is_swallowed(self, monkeypatch):
        monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "true")
        http = FakeHttp(attach_status=500)
        result, _, _ = _run(_naming(), http=http, cropKey="tenants/t-1/faces/x.jpg")
        # The identity is named by a human; failing the step would discard that to retry a
        # vector.
        assert result.data["person_id"] == "e-existing"
        assert result.data["attached"] is False


class TestInputResolution:
    def test_a_missing_decision_is_refused(self):
        client = FakeS3Client()
        ctx = FakeNodeContext(
            config={},
            s3=FakeS3Helpers(client=client),
            http=FakeHttp(),
            logger=MagicMock(),
        )
        with pytest.raises(ValueError, match="no identityDecision"):
            handler.__wrapped__(
                ctx,
                FakeNodeInput(data={"asset_id": "a", "review_id": "r", "decision": "approve"}),
            )

    def test_a_missing_review_id_is_refused(self):
        client = FakeS3Client()
        ctx = FakeNodeContext(
            config={},
            s3=FakeS3Helpers(client=client),
            http=FakeHttp(),
            logger=MagicMock(),
        )
        # Without it the routes cannot tell a human decision from a policy one.
        with pytest.raises(ValueError, match="missing review_id"):
            handler.__wrapped__(
                ctx,
                FakeNodeInput(data={"asset_id": "a", "identityDecision": _naming()}),
            )

    def test_a_missing_cluster_id_is_refused(self):
        with pytest.raises(ValueError, match="missing cluster_id"):
            _run({"kind": "name", "target": {"entityId": "e-1"}})

    def test_a_map_chunk_of_one_is_unwrapped(self):
        client = FakeS3Client()
        http = FakeHttp()
        ctx = FakeNodeContext(
            config={}, s3=FakeS3Helpers(client=client), http=http, logger=MagicMock()
        )
        result = handler.__wrapped__(
            ctx,
            FakeNodeInput(
                data={
                    "items": [
                        {
                            "asset_id": "asset-1",
                            "review_id": "rev-1",
                            "identityDecision": _naming(),
                        }
                    ]
                }
            ),
        )
        assert result.data["person_id"] == "e-existing"

    def test_a_map_chunk_of_two_is_refused(self):
        client = FakeS3Client()
        ctx = FakeNodeContext(
            config={},
            s3=FakeS3Helpers(client=client),
            http=FakeHttp(),
            logger=MagicMock(),
        )
        with pytest.raises(ValueError, match="chunk_size: 1"):
            handler.__wrapped__(
                ctx,
                FakeNodeInput(
                    data={
                        "items": [
                            {
                                "asset_id": "a",
                                "review_id": "r",
                                "identityDecision": _naming(),
                            },
                            {
                                "asset_id": "a",
                                "review_id": "r",
                                "identityDecision": _naming(),
                            },
                        ]
                    }
                ),
            )

    def test_snake_case_decision_keys_are_accepted(self):
        """The callback serialises the domain model, which is snake_case."""
        result, _, _ = _run(
            {
                "kind": "name",
                "target": {"entity_id": "e-snake"},
                "candidate_ref": {"cluster_id": "cl-0000"},
            }
        )
        assert result.data["person_id"] == "e-snake"

    def test_two_reviewed_clusters_do_not_overwrite_each_others_artifact(self):
        """The attempt is the cluster, so concurrent Map iterations writing this stage stay
        separate. Without it the lane would gain one personId instead of two."""
        _, client_a, _ = _run(_naming())
        _, client_b, _ = _run(_naming(candidateRef={"clusterId": "cl-0001", "runId": "nr-1"}))
        keys_a = {key for key in client_a.objects if key.endswith("manifest.json")}
        keys_b = {key for key in client_b.objects if key.endswith("manifest.json")}
        assert keys_a != keys_b
        assert any("cl-0000" in key for key in keys_a)
        assert any("cl-0001" in key for key in keys_b)


# ---------------------------------------------------------------------------
# Fan-out mode: apply every decision a mapped review produced
# ---------------------------------------------------------------------------
#
# The blocking review is what needs fanning out — one iteration per candidate, each waiting
# on its own human. `map-items` takes ONE processor, and a second Map cannot iterate the
# first's results (`concat` writes the combined list to S3 and returns only a count), so this
# node folds the reduce manifest instead. That is the established idiom: `appearance-identify`
# and `shot-detect` both fold a manifest.


@dataclass
class FakeS3WithDocuments:
    """`ctx.s3` for the fold path, which reads JSON documents by URI as well as bytes."""

    client: Any = None
    documents: dict = field(default_factory=dict)

    def get_json(self, uri: str) -> Any:
        if uri not in self.documents:
            raise RuntimeError(f"no document at {uri}")
        return self.documents[uri]


def _chunk_document(decision: dict | None, *, cluster_id: str, review_id: str) -> dict:
    """A node output document as `map-items` stores one per iteration.

    `identity-review`'s own return carries only the review id — the DECISION arrives on the
    task-token callback, which Step Functions makes the step's result. So the decision is on
    `data`, which is what this shape reproduces.
    """
    data: dict[str, Any] = {
        "asset_id": "asset-1",
        "review_id": review_id,
        "cluster_id": cluster_id,
    }
    if decision is not None:
        data["identityDecision"] = decision
    return {"data": data, "source_instance_id": "n_identity_review"}


def _run_fold(chunk_specs: list[dict | None], *, http=None, **config: Any):
    """Run the fold over N chunks, each carrying a decision (or None for a deferral)."""
    client = FakeS3Client()
    documents: dict[str, Any] = {}
    chunks = []
    for index, decision in enumerate(chunk_specs):
        uri = f"s3://{BUCKET}/map/out-{index}.json"
        documents[uri] = _chunk_document(
            decision, cluster_id=f"cl-{index:04d}", review_id=f"rev-{index}"
        )
        chunks.append({"index": index, "output_uri": uri})
    manifest_uri = f"s3://{BUCKET}/map/manifest.json"
    documents[manifest_uri] = {"chunks": chunks}

    merged = {"mapManifestUri": manifest_uri, "assetId": "asset-1"}
    merged.update(config)
    ctx = FakeNodeContext(
        config=merged,
        s3=FakeS3WithDocuments(client=client, documents=documents),
        http=http or FakeHttp(),
        logger=MagicMock(),
    )
    return handler.__wrapped__(ctx, FakeNodeInput(data={})), client, ctx


class TestItAppliesEveryFannedOutDecision:
    def test_all_decisions_are_applied_into_one_artifact(self):
        """The point of the fan-out: one run names every candidate, not one."""
        out, client, _ctx = _run_fold([_naming(), _naming(), _naming()])
        assert out.data["review_count"] == 3
        rows = _overlay(client)
        assert len(rows) == 3

    def test_each_row_carries_its_own_cluster(self):
        """If the cluster came from config instead of the chunk, one reviewer's answer
        would be applied to every candidate."""
        out, client, _ctx = _run_fold([_naming(), _naming()])
        clusters = {row["cluster_id"] for row in _overlay(client)}
        assert clusters == {"cl-0000", "cl-0001"}
        assert out.data["overlay_row_count"] == 2

    def test_a_deferred_chunk_is_skipped_not_fatal(self):
        """A deferral is a real non-terminal outcome. Failing the run over one
        deferral would discard every other reviewer's decision."""
        out, client, _ctx = _run_fold([_naming(), None, _naming()])
        assert out.data["review_count"] == 2
        assert out.data["skipped_count"] == 1
        assert len(_overlay(client)) == 2

    def test_a_run_where_every_reviewer_deferred_still_succeeds(self):
        out, client, _ctx = _run_fold([None, None])
        assert out.data["review_count"] == 0
        assert out.data["skipped_count"] == 2
        assert _overlay(client) == []

    def test_an_empty_manifest_is_refused_as_a_broken_wire(self):
        """No chunks means the fan-out produced nothing, which is not the same as an asset
        in which nobody was reviewed."""
        client = FakeS3Client()
        manifest_uri = f"s3://{BUCKET}/map/manifest.json"
        ctx = FakeNodeContext(
            config={"mapManifestUri": manifest_uri, "assetId": "asset-1"},
            s3=FakeS3WithDocuments(client=client, documents={manifest_uri: {"chunks": []}}),
            http=FakeHttp(),
            logger=MagicMock(),
        )
        with pytest.raises(ValueError, match="no chunks"):
            handler.__wrapped__(ctx, FakeNodeInput(data={}))

    def test_a_chunk_with_no_output_uri_is_refused(self):
        """Skipping it would silently drop that reviewer's decision."""
        client = FakeS3Client()
        manifest_uri = f"s3://{BUCKET}/map/manifest.json"
        ctx = FakeNodeContext(
            config={"mapManifestUri": manifest_uri, "assetId": "asset-1"},
            s3=FakeS3WithDocuments(
                client=client, documents={manifest_uri: {"chunks": [{"index": 0}]}}
            ),
            http=FakeHttp(),
            logger=MagicMock(),
        )
        with pytest.raises(ValueError, match="names no output"):
            handler.__wrapped__(ctx, FakeNodeInput(data={}))

    def test_a_chunk_without_a_data_envelope_is_refused(self):
        client = FakeS3Client()
        manifest_uri = f"s3://{BUCKET}/map/manifest.json"
        output_uri = f"s3://{BUCKET}/map/out-0.json"
        ctx = FakeNodeContext(
            config={"mapManifestUri": manifest_uri, "assetId": "asset-1"},
            s3=FakeS3WithDocuments(
                client=client,
                documents={
                    manifest_uri: {"chunks": [{"index": 0, "output_uri": output_uri}]},
                    output_uri: {"identityDecision": _naming()},
                },
            ),
            http=FakeHttp(),
            logger=MagicMock(),
        )
        with pytest.raises(ValueError, match="no 'data' envelope"):
            handler.__wrapped__(ctx, FakeNodeInput(data={}))

    def test_chunks_are_applied_in_index_order(self):
        """map-items makes no ordering promise, and an overlay whose rows arrive in arrival
        order would make a tie-break depend on which reviewer answered first."""
        out, client, _ctx = _run_fold([_naming(), _naming(), _naming()])
        clusters = [row["cluster_id"] for row in _overlay(client)]
        assert clusters == sorted(clusters)
        assert out.data["review_count"] == 3

    def test_the_single_decision_path_is_untouched(self):
        """Fan-out mode is opt-in via the manifest; without it nothing changes."""
        out, client, _ctx = _run(_naming())
        assert "review_count" not in out.data
        assert len(_overlay(client)) == 1


class TestAnEmptyReviewFanOutIsNotAFailure:
    """`map-items` short-circuits an empty item list BEFORE writing a manifest, returning
    `manifest_uri: ""` and `empty: true`. So "nobody needed reviewing" reaches this node as
    an EMPTY STRING, not as an empty manifest — and `face-suggest` documents an empty review
    plan as a legitimate outcome (a landscape shot, faces that all appeared once,
    review_mode off). Without the `mapEmpty` branch that empty string is falsy, the node
    falls through to the single-decision path, and the run fails for carrying no decision.
    """

    def _run_empty(self, **config: Any):
        client = FakeS3Client()
        merged = {"mapEmpty": True, "mapManifestUri": "", "assetId": "asset-1"}
        merged.update(config)
        ctx = FakeNodeContext(
            config=merged,
            s3=FakeS3WithDocuments(client=client, documents={}),
            http=FakeHttp(),
            logger=MagicMock(),
        )
        return handler.__wrapped__(ctx, FakeNodeInput(data={})), client, ctx

    def test_it_succeeds_having_applied_nothing(self):
        out, client, _ctx = self._run_empty()
        assert out.data["review_count"] == 0
        assert out.data["empty"] is True
        assert _overlay(client) == []

    def test_it_emits_no_overlay_artifact(self):
        """`appearance-identify` treats a missing overlay as 'nobody was identified' and
        still writes the appearances lane, so an empty artifact would only cost a PUT."""
        out, _client, _ctx = self._run_empty()
        assert out.data["resolutions"] is None

    def test_it_makes_no_entity_writes(self):
        _out, _client, ctx = self._run_empty()
        assert ctx.http.calls == []

    def test_the_flag_is_honoured_as_a_substituted_string(self):
        """A resolved node output arrives as a real boolean, but the same field written by
        hand or round-tripped through substitution arrives as "true"."""
        out, _client, _ctx = self._run_empty(mapEmpty="true")
        assert out.data["empty"] is True

    def test_a_false_flag_does_not_short_circuit_the_fold(self):
        out, client, _ctx = _run_fold([_naming(), _naming()], mapEmpty=False)
        assert out.data["review_count"] == 2
        assert len(_overlay(client)) == 2

    def test_a_false_flag_with_a_string_spelling_does_not_short_circuit(self):
        out, client, _ctx = _run_fold([_naming()], mapEmpty="false")
        assert out.data["review_count"] == 1
        assert len(_overlay(client)) == 1

    def test_the_flag_does_not_disturb_the_single_decision_path(self):
        out, client, _ctx = _run(_naming())
        assert "empty" not in out.data
        assert len(_overlay(client)) == 1


class TestTheOverlayReferenceIsSerializable:
    """``resolutions`` must be the ``{uri, sha256, …}`` payload, never the object.

    A node's output is written to S3 as JSON. ``ArtifactReference`` has no serializer, so
    emitting the object produced the literal string
    ``"ArtifactReference(uri='s3://…', schema_version=1, …)"`` in the output document.

    Nothing failed at that point, which is why it survived. ``appearance-identify``'s
    reference resolver accepts any non-empty string as a manifest URI, so the repr sailed
    through and the run died one call later on
    ``Not an s3:// URI: "ArtifactReference(uri='s3://…')"`` — an error naming a repr, two
    nodes away from the node that made it. On a test deployment that failed the review-gated
    pipeline at its final step, after 23 reviews had been opened, decided and applied.

    The single-decision path already emitted ``to_payload()["artifact"]``; the fan-out fold
    did not.
    """

    @staticmethod
    def _is_payload(value) -> bool:
        return isinstance(value, dict) and "uri" in value

    def test_the_fold_emits_a_payload_dict(self):
        out, _client, _ctx = _run_fold([_naming(), _naming()])
        assert self._is_payload(out.data["resolutions"]), out.data["resolutions"]

    def test_it_is_not_an_artifact_reference_object(self):
        out, _client, _ctx = _run_fold([_naming()])
        assert type(out.data["resolutions"]).__name__ != "ArtifactReference"

    def test_the_uri_is_a_real_s3_uri_not_a_repr(self):
        """The exact shape of the bug: a string that merely CONTAINS an s3:// URI."""
        out, _client, _ctx = _run_fold([_naming()])
        uri = out.data["resolutions"]["uri"]
        assert uri.startswith("s3://"), uri
        assert "ArtifactReference" not in uri

    def test_the_whole_output_survives_json_round_trip(self):
        """What actually happens to it: the middleware writes the output document as JSON.
        `default=str` is how the repr got in, so a plain dump must succeed unaided."""
        import json

        out, _client, _ctx = _run_fold([_naming(), None])
        encoded = json.dumps(out.data)
        assert "ArtifactReference" not in encoded
        assert json.loads(encoded)["resolutions"]["uri"].startswith("s3://")

    def test_the_checksum_survives_so_a_consumer_can_verify_it(self):
        """A consumer verifies part checksums against the manifest; a reference carrying
        only a URI would make that impossible."""
        out, _client, _ctx = _run_fold([_naming()])
        assert out.data["resolutions"].get("sha256")

    def test_the_deferral_only_run_still_emits_a_payload(self):
        """Zero rows is a legitimate result and still produces a real artifact — the
        consumer must be able to read it and find nothing, not fail to read it."""
        out, _client, _ctx = _run_fold([None, None])
        assert self._is_payload(out.data["resolutions"])


# ---------------------------------------------------------------------------
# 1.1.0 — celebrity evidence binding
# ---------------------------------------------------------------------------


class EvidenceFakeHttp(FakeHttp):
    """FakeHttp that also answers ``POST /entities/{id}/evidence``."""

    def __init__(self, *, evidence_status: int = 201, **kw: Any) -> None:
        super().__init__(**kw)
        self.evidence_status = evidence_status

    def post(self, url: str, json: dict | None = None, **_kw: Any) -> FakeResponse:  # noqa: A002
        if url.endswith("/evidence"):
            self.calls.append((url, json or {}))
            return FakeResponse(self.evidence_status, {"data": {"evidenceKey": "k"}})
        return super().post(url, json=json, **_kw)


def _candidate_artifact(client: FakeS3Client, vote: dict | None) -> str:
    """Write a REAL candidate artifact (real writer: gzip, sha256, manifest) and
    return its manifest URI — the same string a decision's ``candidateRef``
    carries."""
    from node_middleware.artifact_io import write_artifact as _write

    record: dict[str, Any] = {"cluster_id": "cl-0000", "best_frames": []}
    if vote is not None:
        record["celebrity_vote"] = vote
    reference = _write(
        client,
        bucket=BUCKET,
        tenant_id="t-1",
        run_id="nr-1",
        stage="candidate",
        items=[record],
        producer={"node_id": "face-suggest", "version": "1.0.0"},
    )
    return reference.uri


def _run_with_artifact(vote: dict | None, *, target: dict, http=None):
    """Run a naming decision whose candidateRef points at a real artifact."""
    client = FakeS3Client()
    uri = _candidate_artifact(client, vote)
    http = http or EvidenceFakeHttp()
    ctx = FakeNodeContext(
        config={},
        s3=FakeS3Helpers(client=client),
        http=http,
        logger=MagicMock(),
    )
    decision = {
        "kind": "name",
        "target": target,
        "candidateRef": {"clusterId": "cl-0000", "runId": "nr-1", "artifactUri": uri},
    }
    data = {
        "asset_id": "asset-1",
        "review_id": "rev-1",
        "identityDecision": decision,
        "decision": "approve",
    }
    return handler.__wrapped__(ctx, FakeNodeInput(data=data)), http


VOTE_WITH_ID = {
    "name": "Jane Doe",
    "score": 99.0,
    "datapoints": 3,
    "instant": False,
    "celebrityId": "1JANE",
}


class TestCelebrityEvidence:
    def test_a_confirmed_vote_binds_the_id_on_a_mint(self):
        result, http = _run_with_artifact(
            VOTE_WITH_ID, target={"name": "Jane Doe", "identityKind": "human_person"}
        )
        assert result.data["celebrity_evidence_attached"] is True
        body = http.body_for("/evidence")
        assert body["modality"] == "celebrity"
        assert body["pointer"] == {
            "provider": "aws-rekognition",
            "celebrity_id": "1JANE",
        }
        # The SAME review authorizes the binding that authorized the naming —
        # one decision, one audit trail.
        assert body["authorization"] == {"reviewId": "rev-1"}

    def test_a_different_name_refutes_the_vote_and_binds_nothing(self):
        """Binding the vote's id to a name the reviewer actually chose would
        attribute one person's evidence to another — the exact wrong answer the
        record exists to prevent."""
        result, http = _run_with_artifact(VOTE_WITH_ID, target={"name": "John Roe"})
        assert result.data["celebrity_evidence_attached"] is False
        assert not any(url.endswith("/evidence") for url, _ in http.calls)
        # The naming itself is untouched.
        assert result.data["action"] == "minted"

    def test_name_comparison_is_case_and_whitespace_insensitive(self):
        result, _http = _run_with_artifact(VOTE_WITH_ID, target={"name": "  jane doe "})
        assert result.data["celebrity_evidence_attached"] is True

    def test_an_id_less_vote_binds_nothing(self):
        """A 1.0.0-shaped vote has a name but no key; a NAME is a display string
        and must never be minted into a pointer."""
        vote = {k: v for k, v in VOTE_WITH_ID.items() if k != "celebrityId"}
        result, http = _run_with_artifact(vote, target={"name": "Jane Doe"})
        assert result.data["celebrity_evidence_attached"] is False
        assert not any(url.endswith("/evidence") for url, _ in http.calls)

    def test_a_link_to_an_existing_identity_binds_nothing(self):
        """The linked entity's name was not part of this decision, so the vote is
        not evidence FOR it."""
        result, http = _run_with_artifact(VOTE_WITH_ID, target={"entityId": "e-existing"})
        assert result.data["action"] == "linked"
        assert result.data["celebrity_evidence_attached"] is False
        assert not any(url.endswith("/evidence") for url, _ in http.calls)

    def test_a_refused_binding_never_fails_the_naming(self):
        """A 409 means the id already binds a different identity — a merge
        candidate for a human, logged, and the naming stands."""
        result, _http = _run_with_artifact(
            VOTE_WITH_ID,
            target={"name": "Jane Doe"},
            http=EvidenceFakeHttp(evidence_status=409),
        )
        assert result.data["action"] == "minted"
        assert result.data["celebrity_evidence_attached"] is False

    def test_a_missing_artifact_is_a_silent_skip(self):
        """A 72-hour-old review whose run artifacts were swept simply has no
        evidence to bind; the identity is still named."""
        http = EvidenceFakeHttp()
        ctx = FakeNodeContext(
            config={},
            s3=FakeS3Helpers(client=FakeS3Client()),
            http=http,
            logger=MagicMock(),
        )
        decision = {
            "kind": "name",
            "target": {"name": "Jane Doe"},
            "candidateRef": {
                "clusterId": "cl-0000",
                "runId": "nr-1",
                "artifactUri": f"s3://{BUCKET}/gone/manifest.json",
            },
        }
        data = {
            "asset_id": "asset-1",
            "review_id": "rev-1",
            "identityDecision": decision,
            "decision": "approve",
        }
        result = handler.__wrapped__(ctx, FakeNodeInput(data=data))
        assert result.data["action"] == "minted"
        assert result.data["celebrity_evidence_attached"] is False
        assert not any(url.endswith("/evidence") for url, _ in http.calls)

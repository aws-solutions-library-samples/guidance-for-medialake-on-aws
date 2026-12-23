"""``POST /entities/faces/resolve`` — the concurrent-run duplicate-identity race.

Two person-identity runs over two assets that share somebody the tenant has never seen
each search the face index early, both miss, and both mint: one person, two identities.
This route re-searches and mints under a per-tenant lease, so the second arrival finds
the face the first just enrolled.

The concurrency tests run the REAL route, repositories (moto DynamoDB) and lease against
an in-memory Rekognition stand-in whose search is slow enough to hold both requests in
the race window. ``test_without_the_lease_the_race_mints_twice`` is the control: it
proves the harness actually produces the duplicate the lease exists to prevent, so the
passing test is evidence rather than luck.

"""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import boto3
import pytest
from moto import mock_aws

from tests._support.activity import make_test_ctx
from tests._support.entity_tables import seed_core

TENANT = "tenant-1"
TABLE = "test-entities-table"


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


class FakeRekognition:
    """An in-memory face index. A crop key names its person: ``crops/<person>/<n>.jpg``.

    ``search_face`` matches every stored face of the same person at 99.9. It sleeps so
    two concurrent requests are both inside the search before either indexes — the
    window the production race lives in.
    """

    def __init__(self, *, search_delay: float = 0.0) -> None:
        self.faces: list[dict[str, str]] = []
        self.search_delay = search_delay
        self.index_calls = 0
        self._lock = threading.Lock()

    @staticmethod
    def _person(key: str) -> str:
        return key.split("/")[1]

    def search_face(self, collection_id, *, bucket, key, max_candidates, min_similarity):
        time.sleep(self.search_delay)
        with self._lock:
            person = self._person(key)
            return [
                {
                    "entity_id": face["entity_id"],
                    "face_id": face["face_id"],
                    "similarity": 99.9,
                    "collection_id": collection_id,
                    "face_model_version": "7.0",
                }
                for face in self.faces
                if face["person"] == person and min_similarity <= 99.9
            ][:max_candidates]

    def check_crop(self, *, bucket, key):
        """``DetectFaces``: ``/crowd/`` crops hold two comparable faces, ``/blank/`` none.
        ``/backstop/`` passes here and is refused only AFTER indexing (the detectors
        disagreed), which is the one path that leaves a stray vector."""
        from infra.rekognition import NoFaceInCropError, TooManyFacesInCropError

        if "/crowd/" in key:
            raise TooManyFacesInCropError("a second face occupies the crop")
        if "/blank/" in key:
            raise NoFaceInCropError("no face in the crop")

    def index_face(self, collection_id, *, bucket, key, external_image_id=""):
        from infra.rekognition import FaceIndexResult

        self.check_crop(bucket=bucket, key=key)
        if "/backstop/" in key:
            from infra.rekognition import TooManyFacesInCropError

            with self._lock:
                self.index_calls += 1
            raise TooManyFacesInCropError(
                "a second face showed up after indexing", stray_face_id="face-stray"
            )
        with self._lock:
            self.index_calls += 1
            face_id = f"face-{len(self.faces) + 1}"
            self.faces.append(
                {"face_id": face_id, "entity_id": external_image_id, "person": self._person(key)}
            )
        return FaceIndexResult(
            face_id=face_id, face_model_version="7.0", bounding_box={}, image_id="img"
        )


def _service_ctx():
    from shared_utilities.request_context import RequestContext

    return RequestContext(
        tenant_id=TENANT,
        user_id="pipeline-node",
        principal_type="service",
        principal_id="pipeline-node",
        permissions=["entities:create", "entities.faces:attach", "entities.faces:identify"],
    )


def _body(person: str, run: str, **overrides: Any) -> dict[str, Any]:
    body = {
        "cropKey": f"crops/{person}/{run}.jpg",
        "sourceAssetId": f"asset-{run}",
        "authorization": {"policyRef": "faces/unattended-resolve@v1", "runId": run},
        "mint": {
            "entityTypeId": "person",
            "name": f"Unknown person ({run})",
            "identityKind": "unknown_recurring_identity",
            "mintKey": f"mint-{person}-{run}",
        },
    }
    body.update(overrides)
    return body


def _event(body: dict[str, Any]) -> dict[str, Any]:
    return {
        "httpMethod": "POST",
        "path": "/entities/faces/resolve",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": TENANT, "sub": "pipeline-node"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def _call(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from api.handler import handler

    response = handler(_event(body), MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    return response["statusCode"], raw.get("data", raw)


@pytest.fixture(autouse=True)
def _faces_persistent(monkeypatch):
    """person-faces these tests run with the tenant face switch at `persistent`.

    The switch itself and every refusal it causes are covered by
    ``test_face_routes_mode_gate.py``.
    """
    monkeypatch.setattr("routes.face_settings.effective_mode_for", lambda _tenant: "persistent")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", TABLE)
    monkeypatch.setenv("DERIVED_BUCKET", "mlake-dev-derived")
    monkeypatch.setenv("FACES_ENABLED", "true")
    monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "true")
    monkeypatch.setenv("FACES_UNATTENDED_IDENTITIES", "true")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


@pytest.fixture
def world(monkeypatch):
    """Moto table with an active default index, the real repositories, fake Rekognition."""
    from infra import identity_repository as identity_module
    from infra import repositories as entity_module

    with mock_aws():
        boto3.client("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        for module, names in (
            (identity_module, ("_resource", "_dynamodb_client")),
            (entity_module, ("_dynamodb_resource", "_dynamodb_client")),
        ):
            for name in names:
                monkeypatch.setattr(module, name, None)

        from infra.face_index_provisioner import default_collection_id

        # The tenant's DEFAULT index, active — so enrollment lands there without a
        # provisioning round trip.
        collection_id = default_collection_id(TENANT)
        identity = identity_module.IdentityRepository()
        identity.claim_collection(TENANT, collection_id)
        identity.activate_collection(TENANT, collection_id, face_model_version="7.0", arn="a")

        # Serialize each AWS API CALL (not the route): boto3 resources and DynamoDB's
        # condition-expression builder are not thread-safe, and moto evaluates a
        # conditional put without holding a lock across the check and the write. A
        # Lambda never shares either between two requests, and production DynamoDB
        # makes each operation atomic — so this gives the harness DynamoDB's semantics.
        # The race window (search, then mint, then enroll) spans SEVERAL calls, so it
        # is untouched by this; the control test below proves it still opens.
        from botocore.client import BaseClient

        api_lock = threading.RLock()
        real_make_api_call = BaseClient._make_api_call

        def serialized_api_call(self, operation_name, api_params):
            with api_lock:
                return real_make_api_call(self, operation_name, api_params)

        monkeypatch.setattr(BaseClient, "_make_api_call", serialized_api_call)

        rekognition = FakeRekognition(search_delay=0.2)
        monkeypatch.setattr("routes.faces._identity", identity)
        monkeypatch.setattr("routes.faces._rekognition", rekognition)
        monkeypatch.setattr("routes.identify._rekognition", rekognition)
        monkeypatch.setattr("routes.face_mint._sleep", lambda _s: time.sleep(0.01))
        # The production budgets are wall-clock seconds sized for one Lambda. On a loaded
        # test host a critical section can exceed them, which would turn "serialized"
        # into "503" (or, past the lease, into a takeover) for scheduling reasons. The
        # budgets themselves are covered by the tests that drive them explicitly.
        monkeypatch.setattr("routes.face_mint._LEASE_WAIT_SECONDS", 300.0)
        monkeypatch.setattr("routes.face_mint._SECTION_BUDGET_SECONDS", 300.0)
        monkeypatch.setattr("routes.face_mint._LEASE_SECONDS", 600.0)
        monkeypatch.setattr(
            "routes.create_entity.publish_event", lambda *_a, **_k: None, raising=False
        )
        monkeypatch.setattr("routes.face_mint.get_current_context", _service_ctx)
        monkeypatch.setattr("routes.faces.get_current_context", _service_ctx)
        yield {"identity": identity, "rekognition": rekognition}


def _resolve_direct(body: dict[str, Any]) -> dict[str, Any]:
    """The serialized core, called per thread with its OWN parsed request and context.

    Not through the HTTP handler: the route resolver keeps per-request state on a
    module-level ``app``, so two threads through it would read each other's bodies —
    a harness artefact (a Lambda never serves two requests at once) that could make
    the race test pass for the wrong reason.
    """
    from routes.face_mint import resolve

    from models import ResolveFaceRequest

    return resolve(_service_ctx(), ResolveFaceRequest.model_validate(body)).model_dump(
        by_alias=True
    )


def _person_identities(world, person: str) -> set[str]:
    return {f["entity_id"] for f in world["rekognition"].faces if f["person"] == person}


def _minted(world) -> list[dict[str, Any]]:
    """Every entity row in the table — what a refused request must not have written."""
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
    items = table.scan()["Items"]
    return [item for item in items if str(item.get("SK", "")).startswith("ENTITY#")]


# ---------------------------------------------------------------------------
# The race
# ---------------------------------------------------------------------------


class TestConcurrentRuns:
    def test_two_runs_that_both_miss_converge_on_one_identity(self, world):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(_resolve_direct, [_body("alice", "run-a"), _body("alice", "run-b")])
            )

        assert sorted(data["action"] for data in results) == ["minted", "reused"]
        entity_ids = {data["entityId"] for data in results}
        assert len(entity_ids) == 1, "one person, one identity"
        assert _person_identities(world, "alice") == entity_ids
        assert world["rekognition"].index_calls == 1

    def test_many_concurrent_runs_still_mint_once(self, world):
        bodies = [_body("bob", f"run-{n}") for n in range(6)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(_resolve_direct, bodies))

        assert sum(1 for data in results if data["action"] == "minted") == 1
        assert len({data["entityId"] for data in results}) == 1
        assert world["rekognition"].index_calls == 1

    def test_different_people_are_not_merged(self, world):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(_resolve_direct, [_body("alice", "run-a"), _body("carol", "run-b")])
            )

        assert sorted(data["action"] for data in results) == ["minted", "minted"]
        assert len({data["entityId"] for data in results}) == 2

    def test_without_the_lease_the_race_mints_twice(self, world, monkeypatch):
        """The control. If this ever passes with ONE identity the harness no longer
        reproduces the race, and the test above proves nothing.

        A barrier, not the search delay, holds both requests inside the window: under a
        loaded suite one thread can otherwise finish search, mint and enroll before the
        other has started, and the control would fail for scheduling reasons."""
        monkeypatch.setattr(world["identity"], "acquire_face_mint_lease", lambda *a, **k: True)
        both_searched = threading.Barrier(2, timeout=120)
        search = world["rekognition"].search_face

        def search_then_wait(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            found = search(*args, **kwargs)
            both_searched.wait()
            return found

        monkeypatch.setattr(world["rekognition"], "search_face", search_then_wait)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(_resolve_direct, [_body("dave", "run-a"), _body("dave", "run-b")])
            )

        assert sorted(data["action"] for data in results) == ["minted", "minted"]
        assert len(_person_identities(world, "dave")) == 2


# ---------------------------------------------------------------------------
# Single-request behaviour
# ---------------------------------------------------------------------------


class TestResolve:
    @pytest.mark.parametrize(
        ("make", "status", "code"),
        [
            ("no_block", 422, "METADATA_NAMESPACE_NOT_GOVERNED"),
            ("unavailable", 503, "SCHEMA_UNAVAILABLE"),
        ],
    )
    def test_a_mint_of_an_ungoverned_type_writes_nothing(
        self, world, monkeypatch, make, status, code
    ):
        from tests.entities.domain import metadata_fakes

        monkeypatch.setattr(
            "routes.create_entity._write_mode_resolver", getattr(metadata_fakes, make)()
        )
        got, data = _call(_body("erin", "run-a"))
        assert got == status
        assert data["error"]["code"] == code
        assert _minted(world) == []

    def test_a_miss_mints_and_enrolls(self, world):
        status, data = _call(_body("erin", "run-a"))
        assert status == 200
        assert data["action"] == "minted"
        assert data["faceAttached"] is True
        assert data["faceId"] == "face-1"
        assert world["identity"].get_face_profile(TENANT, data["entityId"])["face_count"] == 1

    def test_a_known_face_is_reused_and_nothing_is_written(self, world):
        _, first = _call(_body("erin", "run-a"))
        status, second = _call(_body("erin", "run-b"))
        assert status == 200
        assert second["action"] == "reused"
        assert second["entityId"] == first["entityId"]
        assert second["similarity"] == pytest.approx(99.9)
        assert world["rekognition"].index_calls == 1

    def test_a_retry_converges_on_the_same_identity(self, world):
        """Same mintKey twice (a retried chunk) — the second finds the face anyway, but
        the key is what would converge it if the search could not."""
        _, first = _call(_body("frank", "run-a"))
        _, again = _call(_body("frank", "run-a"))
        assert again["entityId"] == first["entityId"]

    def test_a_match_below_the_acceptance_bar_is_not_reused(self, world, monkeypatch):
        _call(_body("gina", "run-a"))
        monkeypatch.setattr(
            world["rekognition"],
            "search_face",
            lambda *a, **k: [],  # nothing at or above the caller's bar
        )
        _, data = _call(_body("gina", "run-b"))
        assert data["action"] == "minted"

    def test_a_match_exclusion_with_a_co_resolved_identity_blocks_reuse(self, world):
        """D-4: only an exclusion against an identity another cluster of THIS run resolved
        to constrains the candidate (``test_face_mint_exclusions.py`` covers the rest)."""
        _, first = _call(_body("hank", "run-a"))
        seed_core(TABLE, TENANT, "entity-other")
        world["identity"].put_match_exclusion(
            TENANT,
            entity_a=first["entityId"],
            entity_b="entity-other",
            scope="global",
            expires_at="2099-01-01T00:00:00+00:00",
            decided_by={"principal": "u-1"},
            ctx=make_test_ctx(),
        )
        _, data = _call(_body("hank", "run-b", coResolvedEntityIds=["entity-other"]))
        assert data["action"] == "minted"
        assert data["entityId"] != first["entityId"]

    def test_an_unusable_crop_is_refused_before_anything_is_minted(self, world):
        """A crowd crop is useless as a probe (the search acts on the largest face) and
        as an enrollment. Minting anyway left an identity no later search could find —
        the duplicate this route exists to prevent. The caller tries its next crop."""
        status, data = _call(_body("ivan", "run-a", cropKey="crops/ivan/crowd/1.jpg"))
        assert status == 422
        assert "FACE_CROP_UNUSABLE" in json.dumps(data)
        assert world["rekognition"].index_calls == 0
        assert not _minted(world)

    def test_a_crop_with_no_face_is_refused_the_same_way(self, world):
        status, data = _call(_body("ivan", "run-a", cropKey="crops/ivan/blank/1.jpg"))
        assert status == 422
        assert "FACE_CROP_UNUSABLE" in json.dumps(data)
        assert not _minted(world)

    def test_a_backstop_refusal_still_mints_and_says_another_crop_may_work(self, world):
        """Past the check, only the post-index backstop can refuse the crop. The mint is
        sound; the code tells the caller that a different crop may enrol."""
        status, data = _call(_body("ivan", "run-a", cropKey="crops/ivan/backstop/1.jpg"))
        assert status == 200
        assert data["action"] == "minted"
        assert data["faceAttached"] is False
        assert data["attachErrorCode"] == "FACE_CROP_UNUSABLE"
        assert "after indexing" in data["attachError"]

    def test_the_lease_is_released_on_every_path(self, world):
        _call(_body("jane", "run-a"))
        _call(_body("jane", "run-b"))
        _call(_body("ivan", "run-c", cropKey="crops/ivan/crowd/1.jpg"))
        _call(_body("ivan", "run-d", cropKey="crops/ivan/backstop/1.jpg"))
        from infra import identity_keys as keys

        row = (
            boto3.resource("dynamodb", region_name="us-east-1")
            .Table(TABLE)
            .get_item(Key={"PK": f"TENANT#{TENANT}", "SK": keys.face_mint_lease_sk()})
        )
        assert "Item" not in row


class TestRefusals:
    def test_a_busy_lease_is_a_retryable_503_and_writes_nothing(self, world, monkeypatch):
        monkeypatch.setattr(world["identity"], "acquire_face_mint_lease", lambda *a, **k: False)
        monkeypatch.setattr("routes.face_mint._LEASE_WAIT_SECONDS", 0.05)
        status, body = _call(_body("kim", "run-a"))
        assert status == 503
        assert "FACE_MINT_BUSY" in json.dumps(body)
        assert world["rekognition"].index_calls == 0

    def test_a_user_principal_is_refused(self, world, monkeypatch):
        from shared_utilities.request_context import RequestContext

        monkeypatch.setattr(
            "routes.face_mint.get_current_context",
            lambda: RequestContext(tenant_id=TENANT, user_id="u-1", principal_type="user"),
        )
        status, _ = _call(_body("lee", "run-a"))
        assert status == 403

    def test_a_caller_without_create_is_refused(self, world, monkeypatch):
        from shared_utilities.request_context import RequestContext

        monkeypatch.setattr(
            "routes.face_mint.get_current_context",
            lambda: RequestContext(
                tenant_id=TENANT,
                user_id="svc",
                principal_type="service",
                permissions=["entities.faces:attach"],
            ),
        )
        status, _ = _call(_body("lee", "run-a"))
        assert status == 403

    def test_review_gated_deployments_refuse_a_policy_mint(self, world, monkeypatch):
        monkeypatch.setenv("FACES_UNATTENDED_IDENTITIES", "false")
        status, _ = _call(_body("lee", "run-a"))
        assert status == 403

    def test_enrollment_off_is_a_404(self, world, monkeypatch):
        monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "false")
        status, _ = _call(_body("lee", "run-a"))
        assert status == 404

    def test_a_mint_key_is_required(self, world):
        body = _body("lee", "run-a")
        del body["mint"]["mintKey"]
        status, _ = _call(body)
        assert status == 400

    @pytest.mark.parametrize("similarity", [90.0, 94.9])
    def test_the_acceptance_bar_is_floored(self, world, similarity):
        status, _ = _call(_body("lee", "run-a", acceptSimilarity=similarity))
        assert status in (400, 422)


class TestLeaseRepository:
    def test_a_held_lease_refuses_a_second_owner_until_it_expires(self, world):
        identity = world["identity"]
        assert identity.acquire_face_mint_lease(
            TENANT, owner="a", now_epoch=100.0, lease_seconds=20
        )
        assert not identity.acquire_face_mint_lease(
            TENANT, owner="b", now_epoch=110.0, lease_seconds=20
        )
        # Expired: a crashed holder's lease is taken over, not waited on forever.
        assert identity.acquire_face_mint_lease(
            TENANT, owner="b", now_epoch=121.0, lease_seconds=20
        )

    def test_release_is_owner_conditional(self, world):
        identity = world["identity"]
        identity.acquire_face_mint_lease(TENANT, owner="a", now_epoch=100.0, lease_seconds=20)
        identity.release_face_mint_lease(TENANT, owner="someone-else")
        assert not identity.acquire_face_mint_lease(
            TENANT, owner="b", now_epoch=101.0, lease_seconds=20
        )
        identity.release_face_mint_lease(TENANT, owner="a")
        assert identity.acquire_face_mint_lease(
            TENANT, owner="b", now_epoch=102.0, lease_seconds=20
        )


@patch("routes.face_mint._clock")
def test_a_slow_search_answers_busy_instead_of_minting(mock_clock, world):
    """Past the section budget the lease may expire mid-mint, letting a second caller
    in — so a slow holder releases and asks the caller to retry."""
    ticks = iter([0.0, 0.0, 1000.0])
    mock_clock.side_effect = lambda: next(ticks, 1000.0)
    status, body = _call(_body("mona", "run-a"))
    assert status == 503
    assert world["rekognition"].index_calls == 0


@pytest.fixture(autouse=True)
def _governed_entity_types(monkeypatch):
    """Every entity type these tests mint is governed by a block with a usable major."""
    from tests.entities.domain.metadata_fakes import BindingResolver

    monkeypatch.setattr("routes.create_entity._write_mode_resolver", BindingResolver())

"""The evidence route ↔ repository ↔ reverse-lookup SEAM, against moto.

**This file exists because of a pattern, not a hunch.** The PersonaIdentity build
found three run-breaking bugs whose shape was identical: two components agreed on
a contract and each was tested only against itself — the whole shot pipeline's
artifact I/O, the ``timeRange`` plane rejection, the millisecond timebase. The
evidence surface has the same seam: the route tests mock ``IdentityRepository``
and the repository tests never go through the route, so a drift between what the
route passes and what the repository expects would pass both suites and fail on
the first real request.

So this file drives the REAL handler into the REAL repository over moto DynamoDB
and reads the answers back through the OTHER real routes: an attach is verified
by the reverse lookup, a conflict by a second identity's claim, convergence by a
byte-equal second answer. Only the request CONTEXT is faked — the seam under test
is route↔storage, not the auth middleware.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

TABLE_NAME = "test-entities-table"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")


@pytest.fixture()
def table(monkeypatch):
    """A real (moto) entities table, with BOTH repository modules' caches reset.

    Two module-level caches, two resets — missing either one silently reuses a
    client from a previous test's mock environment, which is this fixture's own
    version of the single-sided-test trap.
    """
    import api.handler  # noqa: F401 — registers every route once
    from infra import identity_repository as identity_module
    from infra import repositories as entity_module

    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        created = dynamodb.create_table(
            TableName=TABLE_NAME,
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
        monkeypatch.setattr(identity_module, "_resource", None)
        monkeypatch.setattr(identity_module, "_dynamodb_client", None)
        monkeypatch.setattr(entity_module, "_dynamodb_resource", None)
        yield created


def _seed_entity(table, entity_id: str, **overrides) -> None:
    item = {
        "PK": f"TENANT#tenant-1#ENTITY#{entity_id}",
        "SK": "CORE",
        "tenant_id": "tenant-1",
        "entity_id": entity_id,
        "entity_type_id": "person",
        "name": f"Person {entity_id}",
        "status": "active",
        "lifecycle_state": "active",
    }
    item.update(overrides)
    table.put_item(Item=item)


def _event(method: str, path: str, *, body: dict | None = None, query: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _call(event):
    from api.handler import handler

    response = handler(event, MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    body = raw.get("data", raw) if isinstance(raw, dict) else raw
    return response["statusCode"], body


def _attach_event(entity_id: str, **overrides) -> dict:
    body = {
        "modality": "celebrity",
        "pointer": {"provider": "aws-rekognition", "celebrity_id": "1JANE"},
        "sourceAssetId": "asset-1",
        "authorization": {"reviewId": "rev-1"},
    }
    body.update(overrides)
    return _event("POST", f"/entities/{entity_id}/evidence", body=body)


_CTX = "routes.evidence.get_current_context"
_CTX_LOOKUP = "routes.by_evidence.get_current_context"


class _Ctx:
    """A context whose attributes are STRINGS, like the real one's.

    Not a MagicMock, and the first run of this file is why: the route reads
    ``getattr(ctx, "source_service", "")`` and a MagicMock answers every getattr
    with another MagicMock — which the REAL repository then refuses to serialize.
    The mocked-repository route tests never noticed, because a mock accepts any
    argument; this file's whole point is that the storage layer gets a vote.
    """

    tenant_id = "tenant-1"
    user_id = "user-1"
    source_service = ""


def _ctx():
    return _Ctx()


class TestAttachThroughToLookup:
    def test_an_attach_is_visible_to_the_reverse_lookup_and_the_list(self, table):
        """The full loop, no mocks between the layers: route → transaction →
        reverse row → resolved back out through both read routes."""
        _seed_entity(table, "e-1")
        with patch(_CTX, side_effect=_ctx), patch(_CTX_LOOKUP, side_effect=_ctx):
            status, body = _call(_attach_event("e-1"))
            assert status == 201, body
            assert body["evidenceKey"] == "aws-rekognition/1JANE"

            status, holder = _call(
                _event(
                    "GET",
                    "/entities/by-evidence",
                    query={
                        "modality": "celebrity",
                        "provider": "aws-rekognition",
                        "celebrity_id": "1JANE",
                    },
                )
            )
            assert status == 200
            assert holder["entityId"] == "e-1"

            status, listed = _call(_event("GET", "/entities/e-1/evidence"))
            assert status == 200
            assert [i["evidenceKey"] for i in listed["items"]] == ["aws-rekognition/1JANE"]
            # Provenance survived the round trip — the reason the row exists.
            assert listed["items"][0]["authorizedBy"] == {"reviewId": "rev-1"}

    def test_a_repeat_attach_converges_on_the_first_row(self, table):
        _seed_entity(table, "e-1")
        with patch(_CTX, side_effect=_ctx):
            status1, first = _call(_attach_event("e-1"))
            status2, second = _call(
                _attach_event(
                    "e-1",
                    authorization={"policyRef": "policy/retry", "runId": "run-2"},
                )
            )
        assert status1 == 201 and status2 == 201
        # Convergence means the FIRST attachment stands, byte for byte.
        assert second["attachedAt"] == first["attachedAt"]

    def test_a_second_identity_claiming_the_pointer_gets_a_409_naming_the_holder(self, table):
        _seed_entity(table, "e-1")
        _seed_entity(table, "e-2")
        with patch(_CTX, side_effect=_ctx):
            status, _body = _call(_attach_event("e-1"))
            assert status == 201
            status, body = _call(_attach_event("e-2"))
        assert status == 409
        assert "e-1" in json.dumps(body)

    def test_voice_flows_through_the_same_seam_once_the_flag_flips(self, table, monkeypatch):
        """The diarization branch's whole integration, rehearsed end to end:
        flip the flag, call the same route, resolve by the vector address."""
        from infra.identity_repository import IdentityRepository

        monkeypatch.setenv("VOICES_ENROLLMENT_ENABLED", "true")
        _seed_entity(table, "e-1")
        # The tenant switch must keep voiceprints too, or the attach is refused.
        IdentityRepository().put_voice_settings(
            "tenant-1", voiceprints="persistent", retention_days=None, updated_by="test"
        )
        with patch(_CTX, side_effect=_ctx), patch(_CTX_LOOKUP, side_effect=_ctx):
            status, _body = _call(
                _attach_event(
                    "e-1",
                    modality="voice",
                    pointer={"vector_index_id": "idx-1", "vector_key": "t/vec-9"},
                )
            )
            assert status == 201
            status, holder = _call(
                _event(
                    "GET",
                    "/entities/by-evidence",
                    query={
                        "modality": "voice",
                        "vector_index_id": "idx-1",
                        "vector_key": "t/vec-9",
                    },
                )
            )
        assert status == 200
        assert holder["entityId"] == "e-1"

    def test_erasure_frees_the_pointer_end_to_end(self, table):
        """delete_evidence_rows (the EVIDENCE erasure step's whole action) run
        against rows the ROUTE wrote — not rows a test hand-built — and verified
        through the route the pointer would resurface on."""
        from infra.identity_repository import IdentityRepository

        _seed_entity(table, "e-1")
        with patch(_CTX, side_effect=_ctx), patch(_CTX_LOOKUP, side_effect=_ctx):
            status, _body = _call(_attach_event("e-1"))
            assert status == 201
            assert IdentityRepository().delete_evidence_rows("tenant-1", "e-1") == 1
            status, _body = _call(
                _event(
                    "GET",
                    "/entities/by-evidence",
                    query={
                        "modality": "celebrity",
                        "provider": "aws-rekognition",
                        "celebrity_id": "1JANE",
                    },
                )
            )
        assert status == 404


class TestProvenanceReachesTheWireCamelCased:
    """The defect this file caught, pinned at the mapper for BOTH surfaces.

    Storage is snake_case (`review_id`), the wire is camelCase (`reviewId`), and
    the alias generator only renames FIELD names — dict contents pass through.
    Before the fix the frontend read `authorizedBy.reviewId`, found nothing, and
    rendered every stored face and every evidence binding as "no recorded
    authorisation": the one governance fact each panel exists to show.
    """

    def test_face_rows_map_stored_provenance_to_the_wire(self):
        from models import FaceResponse

        response = FaceResponse.from_item(
            {
                "rekognition_face_id": "f-1",
                "attached_by": {"principal": "user-1", "source_service": ""},
                "authorized_by": {"policy_ref": "faces/unattended@v1", "run_id": "r-1"},
            }
        )
        assert response.authorized_by == {
            "policyRef": "faces/unattended@v1",
            "runId": "r-1",
        }
        assert response.attached_by == {"principal": "user-1", "sourceService": ""}

    def test_an_unknown_provenance_key_passes_through_rather_than_vanishing(self):
        from models import EvidenceResponse

        response = EvidenceResponse.from_item(
            {
                "modality": "celebrity",
                "authorized_by": {"review_id": "rev-1", "future_field": "kept"},
            }
        )
        assert response.authorized_by == {"reviewId": "rev-1", "future_field": "kept"}

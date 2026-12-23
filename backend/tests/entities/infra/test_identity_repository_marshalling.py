"""``IdentityRepository`` must send hand-marshalled transactions through a PLAIN client.

``attach_face`` builds its ``TransactWriteItems`` with values already serialized by
``_marshal`` (boto3's ``TypeSerializer``). The DynamoDB *resource*'s client carries
``inject_attribute_value_input`` on ``before-parameter-build.dynamodb``, so routing
pre-serialized values through it serializes them a SECOND time:
``{"N": "1"}`` → ``{"M": {"N": {"S": "1"}}}``.

Every ``Put`` still succeeds, because a map is a legal attribute value. The damage lands
only where the expression demands a number:

    Invalid UpdateExpression: Incorrect operand type for operator or function;
    operator: ADD, operand type: MAP, typeSet: ALLOWED_FOR_ADD_OPERAND

On a deployment, all 32 face attachments of an unattended identity run failed with 400,
while ``face-resolve`` logged only "face attachment failed; the identity is still minted
and named, it simply has no stored vector" and the run reported success. The tenant face
collection therefore stayed empty, ``collection_exists`` stayed false, and
match-before-mint could never reuse an identity — every asset would mint its people again.

``entities/infra/repositories.py`` documents this trap and guards against it. This module
was written against ``_table().meta.client`` and did not.

"""

from __future__ import annotations

import copy
from unittest.mock import MagicMock, patch

import boto3
import pytest
from boto3.dynamodb.types import TypeSerializer

from tests._support.activity import make_test_ctx

TRANSFORM_HANDLER = "inject_attribute_value_input"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")


def _handler_names(client) -> list[str]:
    emitter = client.meta.events._emitter
    return [
        getattr(handler, "__name__", type(handler).__name__)
        for handler in emitter._handlers.prefix_search("before-parameter-build.dynamodb")
    ]


class TestTheDoubleSerializationIsReal:
    """Pins the mechanism, so the tests below are about a real hazard and not folklore."""

    def test_the_resource_client_carries_the_transform_handler(self):
        assert TRANSFORM_HANDLER in _handler_names(boto3.resource("dynamodb").meta.client)

    def test_a_plain_client_does_not(self):
        assert TRANSFORM_HANDLER not in _handler_names(boto3.client("dynamodb"))

    def test_the_resource_client_turns_a_number_into_a_map(self):
        """The exact corruption: `ADD face_count :one` then fails with `operand type: MAP`."""
        client = boto3.resource("dynamodb").meta.client
        params = {
            "TransactItems": [
                {
                    "Update": {
                        "TableName": "t",
                        "Key": {"PK": {"S": "a"}, "SK": {"S": "b"}},
                        "UpdateExpression": "ADD face_count :one",
                        "ExpressionAttributeValues": {":one": TypeSerializer().serialize(1)},
                    }
                }
            ]
        }
        mutated = copy.deepcopy(params)
        client.meta.events.emit(
            "before-parameter-build.dynamodb.TransactWriteItems",
            params=mutated,
            model=client.meta.service_model.operation_model("TransactWriteItems"),
            context={},
        )
        values = mutated["TransactItems"][0]["Update"]["ExpressionAttributeValues"]
        assert values[":one"] == {"M": {"N": {"S": "1"}}}


class TestTheRepositoryUsesAPlainClient:
    def test_client_is_not_the_resources_client(self):
        from infra import identity_repository as repo

        repo._dynamodb_client = None
        assert TRANSFORM_HANDLER not in _handler_names(repo._client())

    def test_client_is_cached(self):
        from infra import identity_repository as repo

        repo._dynamodb_client = None
        assert repo._client() is repo._client()


def _attach(repo, client):
    return repo.IdentityRepository().attach_face(
        "t-1",
        "e-1",
        face_id="face-abc",
        collection_id="mlake-dev-t-t1-abc",
        face_model_version="7.0",
        source_asset_id="asset-1",
        source_representation_id="rep-1",
        frame_time_ms=1234,
        bounding_box={"Left": 0.1, "Top": 0.2, "Width": 0.3, "Height": 0.4},
        crop_key="tenants/t-1/faces/candidates/run-1/cl-0000/crop-0.jpg",
        attached_by={"kind": "pipeline"},
        authorized_by={"policy_ref": "faces/unattended-resolve@v1", "run_id": "run-1"},
        ctx=make_test_ctx(),
    )


class TestAttachFace:
    @pytest.fixture
    def wired(self, monkeypatch):
        from infra import identity_repository as repo

        table = MagicMock()
        table.name = "test-entities-table"
        client = MagicMock()
        with (
            patch.object(repo, "_table", return_value=table),
            patch.object(repo, "_client", return_value=client),
            patch.object(repo.IdentityRepository, "get_face_profile", return_value=None),
        ):
            yield repo, client

    def test_the_transaction_goes_through_the_plain_client(self, wired):
        repo, client = wired
        _attach(repo, client)
        assert client.transact_write_items.call_count == 1

    def test_the_counter_operand_is_a_number_not_a_map(self, wired):
        """Single-serialized. A MAP here is the 400 that silently cost every vector."""
        repo, client = wired
        _attach(repo, client)
        items = client.transact_write_items.call_args.kwargs["TransactItems"]
        update = next(item["Update"] for item in items if "Update" in item)
        assert update["ExpressionAttributeValues"][":one"] == {"N": "1"}
        assert "ADD face_count :one" in update["UpdateExpression"]

    def test_the_face_row_is_marshalled_exactly_once(self, wired):
        """A doubly-serialized Put still SUCCEEDS, which is why this was invisible until
        the counter update in the same transaction failed."""
        repo, client = wired
        _attach(repo, client)
        items = client.transact_write_items.call_args.kwargs["TransactItems"]
        put = next(item["Put"] for item in items if "Put" in item)
        assert put["Item"]["rekognition_face_id"] == {"S": "face-abc"}
        assert put["Item"]["frame_time_ms"] == {"N": "1234"}
        assert put["Item"]["bounding_box"]["M"]["Left"] == {"N": "0.1"}

    def test_the_crop_key_is_recorded(self, wired):
        """The derived-bucket key `face-suggest` published. Without it the stored vector
        has no source image and the reviewer's gallery has nothing to show."""
        repo, client = wired
        _attach(repo, client)
        items = client.transact_write_items.call_args.kwargs["TransactItems"]
        put = next(item["Put"] for item in items if "Put" in item)
        assert put["Item"]["crop_key"]["S"].startswith("tenants/t-1/faces/")

    def test_an_unauthorized_attachment_is_refused(self, wired):
        repo, client = wired
        with pytest.raises(ValueError, match="authorization"):
            repo.IdentityRepository().attach_face(
                "t-1",
                "e-1",
                face_id="f",
                collection_id="c",
                face_model_version="7.0",
                source_asset_id="a",
                source_representation_id="r",
                frame_time_ms=0,
                bounding_box={},
                crop_key="k",
                attached_by={},
                authorized_by={},
                ctx=make_test_ctx(),
            )
        assert client.transact_write_items.call_count == 0


class TestAttachIsFencedAgainstErasure:
    """The collection-row update inside the transaction is conditioned on
    ``status = active``. An attach that read ``active`` before an erasure started,
    or that raced the erasure page cursor, is refused instead of leaving a face
    row (and a profile homed in the collection) behind on a deleted index."""

    @pytest.fixture
    def wired(self, monkeypatch):
        from infra import identity_repository as repo

        table = MagicMock()
        table.name = "test-entities-table"
        client = MagicMock()
        with (
            patch.object(repo, "_table", return_value=table),
            patch.object(repo, "_client", return_value=client),
            patch.object(repo.IdentityRepository, "get_face_profile", return_value=None),
        ):
            yield repo, client

    def test_the_collection_update_requires_active_status(self, wired):
        repo, client = wired
        _attach(repo, client)
        items = client.transact_write_items.call_args.kwargs["TransactItems"]
        collection_update = items[2]["Update"]
        assert "#s = :active" in collection_update["ConditionExpression"]
        assert collection_update["ExpressionAttributeNames"] == {"#s": "status"}
        assert collection_update["ExpressionAttributeValues"][":active"] == {"S": "active"}

    def test_a_not_active_collection_is_a_typed_refusal(self, wired):
        from botocore.exceptions import ClientError

        repo, client = wired
        client.transact_write_items.side_effect = ClientError(
            {
                "Error": {"Code": "TransactionCanceledException", "Message": "cancelled"},
                "CancellationReasons": [
                    {"Code": "None"},
                    {"Code": "None"},
                    {"Code": "ConditionalCheckFailed"},
                ],
            },
            "TransactWriteItems",
        )
        with pytest.raises(repo.HomeIndexNotActiveError):
            _attach(repo, client)

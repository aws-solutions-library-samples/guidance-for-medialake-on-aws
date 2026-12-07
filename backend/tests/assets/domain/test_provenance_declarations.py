"""Provenance declarations: a writer's stamp, recorded by the registration that mints its URI."""

import hashlib
from decimal import Decimal
from unittest.mock import MagicMock

import boto3
import pytest
from domain.provenance_declarations import (
    DeclarationRejected,
    build_declared_stamp,
    registration_stamp,
)
from domain.register_request import RegisterAssetRequest
from domain.registration_service import register_new_asset
from infra.repositories import AssetRepository
from moto import mock_aws

from tests.assets.location_helpers import wire_loc

PROMPT = "A cinematic portrait of a lighthouse keeper at dusk"
URI = "s3://intake/shared/t1/job-1/0-image-0.png"


def _produced_by(**over):
    body = {
        "savedBy": "u-1",
        "contributions": [
            {
                "role": "generation",
                "invocationId": "job-1",
                "assurance": "asserted",
                "hops": 0,
                "invokedAt": "2026-10-03T20:30:00Z",
                "model": {
                    "kind": "model",
                    "id": "higgsfield-soul-v2",
                    "coordinate": "higgsfield/higgsfield-ai/soul/v2/standard",
                    "nameAtWrite": "Higgsfield SOUL V2",
                },
                "inlinePrompt": {"id": "sha256:" + "0" * 64, "text": PROMPT, "length": len(PROMPT)},
                "parameters": {"size": "768x1024", "apiKey": "sk-live", "seed": 7},
            }
        ],
        "derivedFrom": [{"kind": "asset", "id": "mine"}, {"kind": "asset", "id": "theirs"}],
    }
    body.update(over)
    return body


def _build(**kw):
    return build_declared_stamp(
        declarer=kw.pop("declarer", "models-api"),
        produced_by=kw.pop("produced_by", _produced_by()),
        written_at="2026-10-03T20:31:00Z",
        asset_exists=lambda asset_id: asset_id == "mine",
    )


def test_a_model_save_is_stamped_origin_model_by_the_user_who_saved():
    stamp = _build()
    assert stamp["origin"] == "model"
    assert stamp["actor"] == {"kind": "user", "id": "u-1"}
    (c,) = stamp["contributions"]
    assert c["model"]["nameAtWrite"] == "Higgsfield SOUL V2"
    # The owner recomputes the inline prompt id from the text it received.
    assert c["inlinePrompt"]["id"] == "sha256:" + hashlib.sha256(PROMPT.encode()).hexdigest()
    # A credential among the parameters never reaches the stamp.
    assert c["parameters"] == {"seed": 7, "size": "768x1024"}


def test_a_source_the_tenant_does_not_own_is_dropped():
    assert _build()["derivedFrom"] == [{"kind": "asset", "id": "mine"}]


def test_only_an_allow_listed_service_may_declare():
    with pytest.raises(DeclarationRejected, match="may not declare"):
        _build(declarer="agents-runtime")


@pytest.mark.parametrize(
    "body",
    [
        None,
        {"contributions": []},
        _produced_by(savedBy=""),
        _produced_by(contributions=[]),
        _produced_by(contributions=[{"role": "generation", "invocationId": "job-1"}]),
    ],
)
def test_a_malformed_declaration_is_rejected(body):
    with pytest.raises(DeclarationRejected):
        _build(produced_by=body)


def _req(uri=URI):
    return RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc(uri),
            "classification": {"mediaType": "image", "format": "png", "grouping": "standalone"},
            "connectorId": "conn-intake",
            "objectTags": {
                "medialake-model-job": "job-1",
                "medialake-model-provider": "higgsfield",
                "medialake-model-id": "higgsfield-ai/soul/v2/standard",
            },
        }
    )


def test_registration_uses_the_declared_stamp_and_consumes_it():
    declared = _build()
    repo = MagicMock()
    # DynamoDB hands numbers back as Decimal; the stamp must re-publish as JSON numbers.
    stored = {**declared, "contributions": [{**declared["contributions"][0], "hops": Decimal(0)}]}
    repo.get_provenance_declaration.return_value = {"storage_uri": URI, "stamp": stored}
    register_new_asset(repo, tenant_id="t1", req=_req(), user_id="svc")

    rep = repo.mint_asset_atomic.call_args.kwargs["representation"]
    stamp = rep["provenance"]
    assert stamp["origin"] == "model"
    assert stamp["contributions"][0]["inlinePrompt"]["text"] == PROMPT
    assert stamp["contributions"][0]["hops"] == 0 and isinstance(
        stamp["contributions"][0]["hops"], int
    )
    assert stamp["writtenAt"] != declared["writtenAt"]  # the registration's time
    repo.delete_provenance_declaration.assert_called_once_with("t1", URI)


def test_without_a_declaration_the_connector_stamp_carries_what_the_tags_do():
    repo = MagicMock()
    repo.get_provenance_declaration.return_value = None
    stamp, declared = registration_stamp(repo, tenant_id="t1", req=_req(), written_at="now")
    assert declared is False
    assert stamp["origin"] == "connector"
    (c,) = stamp["contributions"]
    assert c["invocationId"] == "job-1"
    assert c["model"]["nameAtWrite"] == ""  # legacy: identities only, no prompt
    assert "inlinePrompt" not in c


def test_a_failed_lookup_never_fails_the_registration():
    repo = MagicMock()
    repo.get_provenance_declaration.side_effect = RuntimeError("throttled")
    stamp, declared = registration_stamp(repo, tenant_id="t1", req=_req(), written_at="now")
    assert declared is False and stamp["origin"] == "connector"


def test_repository_round_trip_is_tenant_scoped():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName="decl-table",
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
        repo = AssetRepository("decl-table")
        repo.put_provenance_declaration(
            "t1", URI, stamp=_build(), declared_by="models-api", ttl_seconds=60
        )
        item = repo.get_provenance_declaration("t1", URI)
        assert item["stamp"]["origin"] == "model" and item["declared_by"] == "models-api"
        assert int(item["purge_at"]) > int(item["declared_at"])
        assert repo.get_provenance_declaration("t2", URI) is None
        repo.delete_provenance_declaration("t1", URI)
        assert repo.get_provenance_declaration("t1", URI) is None


_RUN = {
    "verified": True,
    "invocationId": "run_1",
    "agent": {"kind": "agent", "id": "agent_interface", "nameAtWrite": "", "version": "3"},
    "kind": "chat",
    "principalId": "u-1",
}


def test_a_save_an_agent_asked_for_records_the_run():
    """Decided 2026-11-07 (B): the declarer forwards the run its own authorizer
    context verified; there is no call back to the agents service."""
    stamp = build_declared_stamp(
        declarer="models-api",
        produced_by=_produced_by(agentRun=dict(_RUN)),
        written_at="t",
        asset_exists=lambda _a: True,
    )
    assert stamp["origin"] == "model"  # a model made it; the agent asked for the save
    assert stamp["agentRun"]["agent"]["id"] == "agent_interface"
    assert stamp["agentRun"]["principal"] == {"kind": "user", "id": "u-1"}


def test_a_run_launched_by_someone_else_is_dropped():
    stamp = build_declared_stamp(
        declarer="models-api",
        produced_by=_produced_by(agentRun={**_RUN, "principalId": "u-2"}),
        written_at="t",
        asset_exists=lambda _a: True,
    )
    assert "agentRun" not in stamp


@pytest.mark.parametrize(
    "bad",
    [
        "run_1",
        {**_RUN, "verified": False},
        {**_RUN, "agent": {"kind": "agent"}},
        {k: v for k, v in _RUN.items() if k != "invocationId"},
    ],
)
def test_a_malformed_run_is_dropped(bad):
    stamp = build_declared_stamp(
        declarer="models-api",
        produced_by=_produced_by(agentRun=bad),
        written_at="t",
        asset_exists=lambda _a: True,
    )
    assert "agentRun" not in stamp


def test_the_old_invocation_claim_is_ignored():
    stamp = build_declared_stamp(
        declarer="models-api",
        produced_by=_produced_by(agentInvocationId="inv-forged"),
        written_at="t",
        asset_exists=lambda _a: True,
    )
    assert "agentRun" not in stamp

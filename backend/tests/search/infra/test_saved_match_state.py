"""The per-document match state: tenant keys, round trip and the ``doc_seq`` guard."""

from __future__ import annotations

import boto3
import pytest
from infra import saved_match_state as state
from infra.saved_match_state import DocumentMatchState, MatchedSavedMatch
from moto import mock_aws

_T = "tnt_0000000000000001"
_OTHER = "tnt_0000000000000002"
_NOW = "2026-01-01T00:00:00+00:00"


@pytest.fixture
def table(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv(state.TABLE_ENV_VAR, "state-test")
        monkeypatch.setattr(state, "_resource", None)
        boto3.client("dynamodb").create_table(
            TableName="state-test",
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
        yield


def _state(seq=1, **matched):
    return DocumentMatchState(
        seq, {k: MatchedSavedMatch(f"owner-{k}", v) for k, v in matched.items()}
    )


def test_an_unknown_document_has_no_state(table):
    assert state.get(_T, "asset", "a1") is None


def test_state_round_trips(table):
    assert state.put(_T, "asset", "a1", _state(4, sm_a=2, sm_b=1), _NOW) is True
    got = state.get(_T, "asset", "a1")
    assert got == _state(4, sm_a=2, sm_b=1)


def test_an_empty_match_set_is_kept_with_its_sequence(table):
    state.put(_T, "asset", "a1", _state(4), _NOW)
    assert state.get(_T, "asset", "a1") == DocumentMatchState(4, {})


def test_state_is_per_tenant_and_per_kind(table):
    state.put(_T, "asset", "a1", _state(1, sm_a=1), _NOW)
    assert state.get(_OTHER, "asset", "a1") is None
    assert state.get(_T, "entity", "a1") is None


def test_the_key_is_built_from_the_tenant_helper(table):
    state.put(_T, "asset", "a1", _state(1), _NOW)
    item = state._table().get_item(Key={"PK": f"TENANT#{_T}", "SK": "DOC#asset#a1"})["Item"]
    assert item["tenant_id"] == _T


def test_a_newer_or_equal_sequence_replaces(table):
    state.put(_T, "asset", "a1", _state(3, sm_a=1), _NOW)
    assert state.put(_T, "asset", "a1", _state(3, sm_b=1), _NOW) is True
    assert state.put(_T, "asset", "a1", _state(5), _NOW) is True
    assert state.get(_T, "asset", "a1") == DocumentMatchState(5, {})


def test_an_older_sequence_never_replaces_a_newer_one(table):
    state.put(_T, "asset", "a1", _state(5, sm_a=1), _NOW)
    assert state.put(_T, "asset", "a1", _state(4), _NOW) is False
    assert state.get(_T, "asset", "a1") == _state(5, sm_a=1)


def test_delete_clears_unless_a_newer_evaluation_holds_it(table):
    state.put(_T, "asset", "a1", _state(5, sm_a=1), _NOW)
    assert state.delete(_T, "asset", "a1", up_to_seq=4) is False
    assert state.get(_T, "asset", "a1") is not None
    assert state.delete(_T, "asset", "a1", up_to_seq=5) is True
    assert state.get(_T, "asset", "a1") is None


def test_deleting_what_is_not_there_succeeds(table):
    assert state.delete(_T, "asset", "nothing", up_to_seq=1) is True

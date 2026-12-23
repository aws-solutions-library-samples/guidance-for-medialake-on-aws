"""The relationship document's ``linked_by`` block (pure domain).

A link's ``created_by`` is a bare actor id: a pipeline's id or a user's, with nothing to
say which. A relationship table could therefore only print it raw, and it printed a
pipeline's UUID in its "Linked" column. The link's provenance stamp already says who
caused the write, so the read-plane document carries that as a small named block.
"""

from __future__ import annotations

from domain.read_plane import build_relationship_doc, linked_by

_PIPELINE_STAMP = {
    "origin": "pipeline",
    "actor": {"kind": "pipeline", "id": "pipe-1"},
    "writerRun": {
        "executionId": "exec-9",
        "nodeRunId": "run-1",
        "pipeline": {"kind": "pipeline", "id": "pipe-1", "nameAtWrite": "Live interviews"},
        "node": {"kind": "node", "id": "materialize", "nameAtWrite": "materialize"},
    },
    "contributions": [],
    "derivedFrom": [],
    "writtenAt": "2026-12-13T01:02:20Z",
}


def test_a_pipeline_link_is_named_as_it_was_when_written_with_its_run():
    assert linked_by(_PIPELINE_STAMP, "pipe-1") == {
        "type": "pipeline",
        "id": "pipe-1",
        "name": "Live interviews",
        "execution_id": "exec-9",
    }


def test_an_agent_link_is_named_and_has_no_run():
    stamp = {
        "origin": "agent",
        "actor": {"kind": "agent", "id": "agent-1"},
        "agentRun": {"invocationId": "i", "agent": {"id": "agent-1", "nameAtWrite": " Curator "}},
    }
    assert linked_by(stamp) == {
        "type": "agent",
        "id": "agent-1",
        "name": "Curator",
        "execution_id": "",
    }


def test_a_person_link_carries_the_id_and_no_name():
    # The reader resolves a person's name from the directory, so a rename or a removed
    # account reads correctly today; a name frozen here would not.
    stamp = {"origin": "user", "actor": {"kind": "user", "id": "user-7"}}
    assert linked_by(stamp) == {"type": "user", "id": "user-7", "name": "", "execution_id": ""}


def test_an_api_key_and_a_service_keep_their_own_types():
    key = {"origin": "user", "actor": {"kind": "api_key", "id": "key-1"}}
    assert linked_by(key)["type"] == "api_key"
    service = {"origin": "system", "actor": {"kind": "service", "id": "svc"}}
    assert linked_by(service)["type"] == "service"
    assert (
        linked_by({"origin": "system", "actor": {"kind": "system", "id": "x"}})["type"] == "system"
    )


def test_an_unknown_origin_reads_as_the_system_never_as_a_made_up_type():
    assert linked_by({"origin": "model", "actor": {"kind": "model", "id": "m"}})["type"] == "system"


def test_a_link_with_no_stamp_says_only_the_id():
    # Written before stamping. The type is empty so a reader cannot mistake a pipeline's
    # id for a person's.
    assert linked_by(None, "legacy-id") == {
        "type": "",
        "id": "legacy-id",
        "name": "",
        "execution_id": "",
    }
    assert linked_by({}, "")["type"] == ""


def test_a_malformed_stamp_does_not_raise():
    stamp = {"origin": "pipeline", "actor": "nope", "writerRun": "nope"}
    assert linked_by(stamp, "fallback-id") == {
        "type": "pipeline",
        "id": "fallback-id",
        "name": "",
        "execution_id": "",
    }


def test_the_relationship_document_carries_the_block_beside_created_by():
    forward = {
        "tenant_id": "t",
        "relationship_id": "rel-1",
        "relationship_type": "has-participant",
        "source_id": "a",
        "source_type": "interview",
        "target_id": "b",
        "target_type": "person",
        "created_at": "2026-12-13T01:02:20Z",
        "created_by": "pipe-1",
        "provenance": _PIPELINE_STAMP,
    }
    doc = build_relationship_doc(forward, {}, {}, projected_at="2026-12-13T01:02:21Z")
    assert doc["created_by"] == "pipe-1"
    assert doc["linked_by"]["name"] == "Live interviews"
    assert doc["linked_by"]["type"] == "pipeline"

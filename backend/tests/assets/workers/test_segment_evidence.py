"""Per-segment entity evidence (agent graph search).

The matcher's rules (appearance from the payload, speaker attribution through an
interview's ``has-participant`` edges, mentions from text, spans and timed edges, and the
coverage rule that keeps a range off every cue inside it), the DynamoDB read that builds
the context, and the segment indexer writing and refreshing the fields.
"""

from __future__ import annotations

from unittest.mock import patch

import boto3
import pytest
from infra.entity_links import EntityLinks
from infra.segment_evidence import (
    EMPTY_CONTEXT,
    EvidenceContext,
    Span,
    TimedFact,
    evidence_context_for_asset,
    evidence_fields,
    segment_evidence,
    time_ms,
)
from moto import mock_aws

CALLOWAY, ASHBY, KESSLER, MILWAUKEE, INTERVIEW = (
    "e-calloway",
    "e-ashby",
    "e-kessler",
    "e-mke",
    "e-iv",
)

#: An interview from 5:35.762 to 8:54.789 that mentions Calloway, Ashby and Milwaukee, with
#: Kessler attributed to diarization speaker SPEAKER_04 inside it.
_CONTEXT = EvidenceContext(
    timed=(TimedFact(MILWAUKEE, "mention", 429_000, None, "asset:mentions"),),
    spans=(
        Span(
            INTERVIEW,
            335_762,
            534_789,
            members=((CALLOWAY, "mention"), (MILWAUKEE, "mention"), (ASHBY, "mention")),
            speakers=(("SPEAKER_04", KESSLER),),
        ),
    ),
    speakers=(("SPEAKER_04", KESSLER), ("SPEAKER_00", "e-host")),
    names=(
        (CALLOWAY, ("Edmund Calloway", "Calloway")),
        (ASHBY, ("Warren Ashby", "Ashby")),
        ("e-us", ("US",)),
    ),
)


def _ev(start, end, payload, namespace="audio.transcript", context=_CONTEXT):
    return {
        (row["entityId"], row["kind"]): row["source"]
        for row in segment_evidence(
            start_ms=start, end_ms=end, payload=payload, namespace=namespace, context=context
        )
    }


class TestTimeMs:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("00:05:35.762", 335_762),
            ("07:09", 429_000),
            ("12.5", 12_500),
            (3, 3_000),
            (None, None),
            ("", None),
            ("a:b", None),
            (-1, None),
            (True, None),
        ],
    )
    def test_forms(self, raw, expected):
        assert time_ms(raw) == expected


class TestMatcher:
    def test_appearance_from_the_payload(self):
        ev = _ev(10_000, 12_000, {"personId": CALLOWAY}, namespace="appearances.people")
        assert ev == {(CALLOWAY, "appearance"): "segment:appearances.people"}

    def test_a_speaker_inside_the_interview_is_attributed_through_it(self):
        ev = _ev(400_000, 404_000, {"speaker": "SPEAKER_04", "label": "Thanks for having me."})
        assert ev[(KESSLER, "speaker")] == f"speaker:SPEAKER_04@{INTERVIEW}"

    def test_a_speaker_outside_any_interview_falls_back_to_the_asset_attribution(self):
        ev = _ev(10_000, 14_000, {"speaker": "SPEAKER_00"})
        assert ev == {("e-host", "speaker"): "speaker:SPEAKER_00"}

    def test_an_unattributed_speaker_label_adds_nothing(self):
        assert _ev(10_000, 14_000, {"speaker": "SPEAKER_09"}) == {}

    def test_text_mentions_match_whole_names_and_skip_short_ones(self):
        ev = _ev(1_000, 3_000, {"label": "Ashby said the US would back Calloway's plan; Trumpet."})
        assert set(ev) == {(ASHBY, "mention"), (CALLOWAY, "mention")}
        assert ev[(ASHBY, "mention")] == "text"

    def test_the_interview_segment_carries_what_the_interview_mentions(self):
        ev = _ev(
            335_762, 534_789, {"label": "Calloway candidacy under threat"}, "editorial.interviews"
        )
        assert {k for k in ev if ev[k] == f"span:{INTERVIEW}"} == {
            (INTERVIEW, "mention"),
            (CALLOWAY, "mention"),
            (ASHBY, "mention"),
        }
        # Milwaukee is also a timed asset mention inside the interview; the first source wins.
        assert ev[(MILWAUKEE, "mention")] == "asset:mentions"

    def test_a_cue_inside_the_interview_does_not_inherit_its_mentions(self):
        ev = _ev(500_000, 503_000, {"label": "Markets rallied."})
        assert all(not src.startswith("span:") for src in ev.values())

    def test_a_point_attaches_to_the_segment_containing_it_only(self):
        assert (MILWAUKEE, "mention") in _ev(428_000, 431_000, {})
        assert (MILWAUKEE, "mention") not in _ev(431_000, 434_000, {})

    def test_a_short_range_attaches_to_any_segment_it_touches(self):
        ctx = EvidenceContext(
            timed=(TimedFact(CALLOWAY, "appearance", 100_000, 130_000, "asset:x"),)
        )
        assert (CALLOWAY, "appearance") in _ev(125_000, 140_000, {}, context=ctx)
        assert (CALLOWAY, "appearance") not in _ev(130_001, 140_000, {}, context=ctx)

    def test_a_segment_without_times_gets_only_payload_and_text_evidence(self):
        ev = _ev(None, None, {"personId": ASHBY, "label": "Calloway"})
        assert set(ev) == {(ASHBY, "appearance"), (CALLOWAY, "mention")}

    def test_empty_context_yields_only_payload_ids(self):
        rows = segment_evidence(
            start_ms=0,
            end_ms=1,
            payload={"entityIds": ["x", 5], "label": "Edmund Calloway"},
            namespace="n",
            context=EMPTY_CONTEXT,
        )
        assert rows == [{"entityId": "x", "kind": "appearance", "source": "segment:n"}]

    def test_document_fields(self):
        fields = evidence_fields(
            [
                {"entityId": CALLOWAY, "kind": "mention", "source": "text"},
                {"entityId": CALLOWAY, "kind": "speaker", "source": "speaker:S"},
            ]
        )
        assert fields["segment_entity_ids"] == [CALLOWAY]
        assert fields["segment_entity_evidence"] == [f"mention:{CALLOWAY}", f"speaker:{CALLOWAY}"]
        assert len(fields["segment_entity_evidence_detail"]) == 2


@pytest.fixture
def entities_table(monkeypatch):
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="t-entities",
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
        monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "t-entities")
        from infra import entity_links

        monkeypatch.setattr(entity_links, "_table", None)
        yield table


def _pk(src):
    kind = "ASSET" if src.startswith("a") else "ENTITY"
    return f"TENANT#t1#{kind}#{src}"


def _rel(table, src, tgt, tgt_type, rel_type, rid, metadata=None):
    link = {
        "source_id": src,
        "target_id": tgt,
        "target_type": tgt_type,
        "relationship_type": rel_type,
        "metadata": metadata or {},
    }
    table.put_item(Item={"PK": _pk(src), "SK": f"REL#{rid}", "direction": "outgoing", **link})
    table.put_item(Item={"PK": _pk(tgt), "SK": f"REL#{rid}", "direction": "incoming", **link})


def _entity(table, eid, type_id, name, metadata=None):
    table.put_item(Item={"PK": _pk(eid), "SK": "CORE", "entity_type_id": type_id, "name": name})
    for namespace, value in (metadata or {}).items():
        table.put_item(
            Item={
                "PK": _pk(eid),
                "SK": f"META#A#{namespace}",
                "namespace": namespace,
                "production_value": value,
            }
        )


def _news_graph(table):
    _entity(
        table,
        INTERVIEW,
        "interview",
        "Calloway candidacy under threat",
        {"startTime": "00:05:35.762", "endTime": "00:08:54.789"},
    )
    for eid, name in (
        (CALLOWAY, "Edmund Calloway"),
        (KESSLER, "R.T. Kessler"),
        (MILWAUKEE, "Milwaukee"),
    ):
        _entity(table, eid, "location" if eid == MILWAUKEE else "person", name)
    _rel(table, "a1", INTERVIEW, "interview", "contains-interview", "r1")
    _rel(table, "a1", MILWAUKEE, "location", "mentions", "r2", {"firstMentionAt": "00:07:09.000"})
    _rel(table, "a1", CALLOWAY, "person", "mentions", "r3")
    _rel(table, INTERVIEW, CALLOWAY, "person", "mentions", "r4", {"evidenceModality": "text"})
    _rel(
        table,
        INTERVIEW,
        KESSLER,
        "person",
        "has-participant",
        "r5",
        {"evidenceModality": "voice", "speakerId": "SPEAKER_04"},
    )


class TestContextRead:
    def test_reads_spans_speakers_timed_edges_and_names(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _news_graph(entities_table)
        links = entity_links_for_asset("t1", "a1")
        context = evidence_context_for_asset("t1", "a1", links)

        (span,) = context.spans
        assert (span.entity_id, span.start_ms, span.end_ms) == (INTERVIEW, 335_762, 534_789)
        assert set(span.members) == {(CALLOWAY, "mention"), (KESSLER, "speaker")}
        assert span.speakers == (("SPEAKER_04", KESSLER),)
        assert context.timed == (TimedFact(MILWAUKEE, "mention", 429_000, None, "asset:mentions"),)
        names = dict(context.names)
        assert "Calloway" in names[CALLOWAY]  # the surname alias for a person
        assert INTERVIEW not in names  # a headline is not matched in cue text

    def test_an_interview_ranged_only_on_the_asset_edge_is_a_span(self, entities_table):
        """The range of `contains-interview` on the edge, as the news pipeline writes it.

        Before, such an interview was a timed fact for itself only, so its topic (which
        lives nowhere but on the interview) never reached any moment.
        """
        from infra.entity_links import entity_links_for_asset

        _entity(entities_table, INTERVIEW, "interview", "Chip sector outlook")
        _entity(entities_table, "e-topic", "topic", "Semiconductor Earnings")
        _rel(
            entities_table,
            "a1",
            INTERVIEW,
            "interview",
            "contains-interview",
            "r1",
            {"startTime": "00:12:34.000", "endTime": "00:15:15.000"},
        )
        _rel(entities_table, INTERVIEW, "e-topic", "topic", "about-topic", "r2")
        links = entity_links_for_asset("t1", "a1")
        context = evidence_context_for_asset("t1", "a1", links)

        (span,) = context.spans
        assert (span.entity_id, span.start_ms, span.end_ms) == (INTERVIEW, 754_000, 915_000)
        assert span.members == (("e-topic", "mention"),)
        rows = segment_evidence(
            start_ms=755_121,
            end_ms=905_706,
            payload={},
            namespace="editorial.interviews",
            context=context,
        )
        assert {"entityId": "e-topic", "kind": "mention", "source": f"span:{INTERVIEW}"} in rows

    def test_a_ranged_edge_to_a_person_is_not_a_span(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _entity(entities_table, CALLOWAY, "person", "Edmund Calloway")
        _rel(
            entities_table,
            "a1",
            CALLOWAY,
            "person",
            "has-participant",
            "r1",
            {"startTime": "00:01:00.000", "endTime": "00:02:00.000"},
        )
        links = entity_links_for_asset("t1", "a1")
        assert evidence_context_for_asset("t1", "a1", links).spans == ()

    def test_no_table_or_no_links_is_empty(self, monkeypatch):
        monkeypatch.delenv("ENTITIES_DATA_TABLE_NAME", raising=False)
        from infra import entity_links

        monkeypatch.setattr(entity_links, "_table", None)
        assert evidence_context_for_asset("t1", "a1", EntityLinks()) is EMPTY_CONTEXT


class TestIndexerWiring:
    def test_build_document_writes_the_fields(self):
        from workers.index_segments import logic

        doc = logic._build_document(
            tenant_id="t1",
            asset_id="a1",
            namespace="audio.speaker-turns",
            chunk_start=0,
            rev=1,
            row={"segment_id": "s1", "start_ms": 1, "end_ms": 2, "payload": {"label": "x"}},
            asset_facets={},
            access={},
            indexed_at="2026-11-20T00:00:00Z",
            evidence=[{"entityId": KESSLER, "kind": "speaker", "source": "speaker:SPEAKER_04"}],
        )
        assert doc["segment_entity_ids"] == [KESSLER]
        assert doc["segment_entity_evidence"] == [f"speaker:{KESSLER}"]

    @patch("workers.index_segments.logic.search_gateway")
    def test_refresh_recomputes_evidence_once_per_asset_per_batch(self, gateway, entities_table):
        from workers.index_segments import logic

        _news_graph(entities_table)
        gateway.update_asset_segments.return_value = 3
        gateway.asset_segment_views.return_value = [
            {
                "id": "d1",
                "namespace": "audio.speaker-turns",
                "start_ms": 400_000,
                "end_ms": 404_000,
                "payload": {"speaker": "SPEAKER_04", "label": "Edmund Calloway is out."},
            },
            {"id": None, "namespace": "x", "start_ms": 0, "end_ms": 1, "payload": {}},
        ]
        gateway.update_segment_fields.return_value = 1

        logic.begin_batch()
        assert logic.refresh_entity_links("t1", "a1") == 3
        assert logic.refresh_entity_links("t1", "a1") == 0  # same batch: already fresh

        (tenant, updates) = gateway.update_segment_fields.call_args.args
        assert tenant == "t1"
        assert [doc_id for doc_id, _ in updates] == ["d1"]
        fields = updates[0][1]
        assert fields["segment_entity_evidence"] == [f"mention:{CALLOWAY}", f"speaker:{KESSLER}"]
        gateway.update_segment_fields.assert_called_once()

        logic.begin_batch()
        logic.refresh_entity_links("t1", "a1")
        assert gateway.update_segment_fields.call_count == 2

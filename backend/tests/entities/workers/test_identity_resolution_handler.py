"""Unit tests for the Identity Resolution worker (tasks 11.1 + 11.4).

Validates the 3-pass orchestration end-to-end through the SQS handler:

- **Pass 1**: OpenSearch ``multi_match`` query with ``size=20`` against
  ``name^2``, ``aliases``, ``external_id_values`` on the shared
  ``entities-0001`` index (tenant-filtered).
- **Pass 2**: ``EntityAnalyticsGateway.structural_match()`` invoked with
  candidate IDs from Pass 1.
- **Pass 3**: Score-threshold routing via
  ``workers.identity_resolution.resolver.evaluate_resolution`` —
  auto-merge (≥ 0.85), review queue (0.60–0.85), or no action
.

Also covers SQS handler concerns: routing only on ``EntityCreated``,
malformed-event handling, and ``batchItemFailures`` reporting.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.graph_models import MatchScore
from neptune_client import NeptuneClientError

# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


def _make_sqs_event(records: list[dict]) -> dict:
    """Wrap a list of EventBridge envelopes into an SQS event."""
    sqs_records = []
    for i, body in enumerate(records):
        sqs_records.append(
            {
                "messageId": f"msg-{i}",
                "body": json.dumps(body) if isinstance(body, dict) else body,
                "receiptHandle": f"handle-{i}",
                "eventSource": "aws:sqs",
            }
        )
    return {"Records": sqs_records}


def _make_envelope(detail_type: str, detail: dict) -> dict:
    """Build a minimal EventBridge event envelope."""
    return {
        "id": "evt-12345",
        "source": "media-lake.entities",
        "detail-type": detail_type,
        "detail": detail,
        "time": "2024-01-01T00:00:00Z",
    }


def _opensearch_hit(
    entity_id: str,
    score: float = 1.0,
    name: str | None = None,
    entity_type: str | None = None,
) -> dict:
    """Build a synthetic OpenSearch hit dict.

    The default ``_source.name`` is deliberately dissimilar from the entity
    names these tests use for the new entity ("Acme", "Unique Name", ...), so
    the name-similarity pass contributes nothing incidental to the structural
    routing tests. Tests that exercise name similarity pass an explicit ``name``;
    tests that exercise same-type scoping pass an explicit ``entity_type``.
    """
    source = {"id": entity_id, "name": name or f"Candidate {entity_id}"}
    if entity_type is not None:
        # The real entity index doc carries the type under ``entity_type_id``.
        source["entity_type_id"] = entity_type
    return {"_id": entity_id, "_score": score, "_source": source}


_TENANT_ID = "tnt_0123456789abcdef"
_ENTITY_ID = "ent-new"


# ---------------------------------------------------------------------------
# Module-level fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("OPENSEARCH_ENDPOINT", "search.example.com")
    monkeypatch.setenv("OPENSEARCH_REGION", "us-east-1")


@pytest.fixture(autouse=True)
def _reset_singletons():
    """Reset module-level singletons between tests so patches take effect."""
    from workers.identity_resolution import handler as h

    h._gateway = None
    h._opensearch_client = None
    yield
    h._gateway = None
    h._opensearch_client = None


# ---------------------------------------------------------------------------
# Pass 1 — OpenSearch keyword match
# ---------------------------------------------------------------------------


class TestPass1OpenSearchKeywordMatch:
    """Keyword match via OpenSearch multi_match (size=20)."""

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_calls_opensearch_with_correct_multi_match_query(
        self, mock_get_gateway, mock_get_client, lambda_context
    ):
        from workers.identity_resolution.handler import handler

        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": []}}
        mock_get_client.return_value = os_client
        mock_get_gateway.return_value = MagicMock()

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Acme Inc",
            "aliases": ["Acme Corp"],
            "external_ids": ["ext-123"],
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        os_client.search.assert_called_once()
        kwargs = os_client.search.call_args.kwargs
        # The tenant's entities read alias, scoped to entity documents.
        assert kwargs["index"] == f"entities_{_TENANT_ID}_read"
        body = kwargs["body"]
        # size = MAX_CANDIDATES = 20
        assert body["size"] == 20
        assert body["query"]["bool"]["filter"] == [
            {"term": {"tenant_id": _TENANT_ID}},
            {"term": {"document_kind": "entity"}},
        ]
        bool_query = body["query"]["bool"]["must"][0]["bool"]
        multi_match = bool_query["must"][0]["multi_match"]
        # Fields: boosted name, aliases, and the flattened external-id values
        # ("source:value" strings) the indexer writes for multi_match recall.
        assert multi_match["fields"] == ["name^2", "aliases", "external_id_values"]
        # Query text combines name + aliases + external_ids
        assert "Acme Inc" in multi_match["query"]
        assert "Acme Corp" in multi_match["query"]
        assert "ext-123" in multi_match["query"]
        # The new entity itself is excluded by its composite doc id.
        must_not = bool_query["must_not"]
        assert {"ids": {"values": [f"{_TENANT_ID}:{_ENTITY_ID}"]}} in must_not

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_no_candidates_skips_pass_2(self, mock_get_gateway, mock_get_client, lambda_context):
        """When OpenSearch returns no hits, Neptune is not queried."""
        from workers.identity_resolution.handler import handler

        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": []}}
        mock_get_client.return_value = os_client

        gateway = MagicMock()
        mock_get_gateway.return_value = gateway

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Acme",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        gateway.structural_match.assert_not_called()

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_index_not_found_treated_as_no_match(
        self, mock_get_gateway, mock_get_client, lambda_context
    ):
        """A missing index means no candidates yet — not a failure."""
        from workers.identity_resolution.handler import handler

        os_client = MagicMock()
        os_client.search.side_effect = Exception("index_not_found_exception")
        mock_get_client.return_value = os_client
        gateway = MagicMock()
        mock_get_gateway.return_value = gateway

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Acme",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        gateway.structural_match.assert_not_called()

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_empty_query_text_returns_no_candidates(
        self, mock_get_gateway, mock_get_client, lambda_context
    ):
        """Without name/aliases/external_ids the worker cannot search."""
        from workers.identity_resolution.handler import handler

        os_client = MagicMock()
        mock_get_client.return_value = os_client
        gateway = MagicMock()
        mock_get_gateway.return_value = gateway

        detail = {"tenant_id": _TENANT_ID, "entity_id": _ENTITY_ID}
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        os_client.search.assert_not_called()
        gateway.structural_match.assert_not_called()


# ---------------------------------------------------------------------------
# Pass 2 — Neptune Analytics structural match
# ---------------------------------------------------------------------------


class TestPass2NeptuneStructuralMatch:
    """Structural match via EntityAnalyticsGateway."""

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_passes_candidate_ids_to_gateway(
        self, mock_get_gateway, mock_get_client, lambda_context
    ):
        from workers.identity_resolution.handler import handler

        os_client = MagicMock()
        os_client.search.return_value = {
            "hits": {
                "hits": [
                    _opensearch_hit("ent-1"),
                    _opensearch_hit("ent-2"),
                    _opensearch_hit("ent-3"),
                ]
            }
        }
        mock_get_client.return_value = os_client

        gateway = MagicMock()
        gateway.structural_match.return_value = [
            MatchScore(
                candidate_id="ent-1",
                combined_score=0.9,
                shared_external_ids=2,
                shared_edges=3,
                graph_proximity=0.5,
            )
        ]
        mock_get_gateway.return_value = gateway

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Acme",
            "aliases": [],
            "external_ids": [],
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        gateway.structural_match.assert_called_once_with(
            entity_id=_ENTITY_ID,
            candidate_ids=["ent-1", "ent-2", "ent-3"],
            tenant_id=_TENANT_ID,
            # Forwarded rather than read off the vertex: the graph stores external
            # ids as a framed delimited scalar, so the shared-id term is built from
            # the values this worker already received on the event.
            external_ids=[],
        )

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_forwards_external_ids_to_the_structural_match(
        self, mock_get_gateway, mock_get_client, lambda_context
    ):
        """Pass 2 must receive the entity's external ids to score the shared-id term.

        The previous query read ``e.external_ids`` off the vertex, which could
        never match: a list-valued property is rejected at write time, so the
        property was absent on every vertex and the term silently contributed
        nothing to the score.
        """
        from workers.identity_resolution.handler import handler

        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": [_opensearch_hit("ent-1")]}}
        mock_get_client.return_value = os_client

        gateway = MagicMock()
        gateway.structural_match.return_value = []
        mock_get_gateway.return_value = gateway

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Acme",
            "aliases": [],
            "external_ids": ["medialake:interview:asset-1:00:01:55"],
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        assert gateway.structural_match.call_args.kwargs["external_ids"] == [
            "medialake:interview:asset-1:00:01:55"
        ]

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_excludes_self_id_from_candidates(
        self, mock_get_gateway, mock_get_client, lambda_context
    ):
        """If OpenSearch returns the entity itself, exclude it before Pass 2."""
        from workers.identity_resolution.handler import handler

        os_client = MagicMock()
        os_client.search.return_value = {
            "hits": {
                "hits": [
                    _opensearch_hit(_ENTITY_ID),
                    _opensearch_hit("ent-other"),
                ]
            }
        }
        mock_get_client.return_value = os_client

        gateway = MagicMock()
        gateway.structural_match.return_value = []
        mock_get_gateway.return_value = gateway

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Acme",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        handler(event, lambda_context)

        gateway.structural_match.assert_called_once()
        kwargs = gateway.structural_match.call_args.kwargs
        assert _ENTITY_ID not in kwargs["candidate_ids"]
        assert "ent-other" in kwargs["candidate_ids"]


# ---------------------------------------------------------------------------
# Event routing — only EntityCreated triggers resolution
# ---------------------------------------------------------------------------


class TestCandidateIdsFromTheRealIndexShape:
    """The entity indexer writes ``_id = "{tenant_id}:{entity_id}"`` with the bare id in
    ``_source.entity_id``. Found on a deployed environment: Pass 2 received the
    prefixed ``_id`` and scored every candidate 0, because graph vertices match on
    the bare ``id``."""

    @staticmethod
    def _indexed_hit(entity_id: str) -> dict:
        return {
            "_id": f"{_TENANT_ID}:{entity_id}",
            "_score": 1.0,
            "_source": {"entity_id": entity_id, "tenant_id": _TENANT_ID, "name": "Other"},
        }

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_structural_match_receives_bare_entity_ids(
        self, mock_get_gateway, mock_get_client, lambda_context
    ):
        from workers.identity_resolution.handler import handler

        os_client = MagicMock()
        os_client.search.return_value = {
            "hits": {"hits": [self._indexed_hit("ent-1"), self._indexed_hit(_ENTITY_ID)]}
        }
        mock_get_client.return_value = os_client
        gateway = MagicMock()
        gateway.structural_match.return_value = []
        mock_get_gateway.return_value = gateway

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Acme",
            "aliases": [],
            "external_ids": [],
        }
        handler(_make_sqs_event([_make_envelope("EntityCreated", detail)]), lambda_context)

        # Bare ids, and the new entity itself (prefixed in _id) is still excluded.
        assert gateway.structural_match.call_args.kwargs["candidate_ids"] == ["ent-1"]

    @pytest.mark.parametrize(
        ("hit", "expected"),
        [
            ({"_id": f"{_TENANT_ID}:ent-9", "_source": {"entity_id": "ent-9"}}, "ent-9"),
            ({"_id": f"{_TENANT_ID}:ent-9", "_source": {}}, "ent-9"),
            ({"_id": "ent-9", "_source": {"id": "ent-9"}}, "ent-9"),
            ({"_id": "other-tenant:ent-9", "_source": {}}, "other-tenant:ent-9"),
            ({"_source": {}}, None),
        ],
    )
    def test_candidate_entity_id(self, hit, expected):
        from workers.identity_resolution.handler import _candidate_entity_id

        assert _candidate_entity_id(hit, _TENANT_ID) == expected


class TestEventRouting:
    """Only EntityCreated events trigger resolution."""

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_skips_non_entity_created_events(
        self, mock_get_gateway, mock_get_client, lambda_context
    ):
        from workers.identity_resolution.handler import handler

        os_client = MagicMock()
        mock_get_client.return_value = os_client
        gateway = MagicMock()
        mock_get_gateway.return_value = gateway

        # Send a non-EntityCreated event
        detail = {"tenant_id": _TENANT_ID, "entity_id": _ENTITY_ID}
        event = _make_sqs_event([_make_envelope("EntityUpdated", detail)])

        result = handler(event, lambda_context)

        # Skipped silently, no failure
        assert result["batchItemFailures"] == []
        os_client.search.assert_not_called()
        gateway.structural_match.assert_not_called()

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_processes_entity_created_event(
        self, mock_get_gateway, mock_get_client, lambda_context
    ):
        from workers.identity_resolution.handler import handler

        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": []}}
        mock_get_client.return_value = os_client
        gateway = MagicMock()
        mock_get_gateway.return_value = gateway

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Acme",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        os_client.search.assert_called_once()


# ---------------------------------------------------------------------------
# Malformed events & batchItemFailures
# ---------------------------------------------------------------------------


class TestMalformedEventHandling:
    """Worker reports malformed events as batch item failures."""

    def test_invalid_json_reports_failure(self, lambda_context):
        from workers.identity_resolution.handler import handler

        event = {
            "Records": [
                {
                    "messageId": "msg-bad-json",
                    "body": "not valid json {{{",
                    "receiptHandle": "handle-0",
                    "eventSource": "aws:sqs",
                }
            ]
        }

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-bad-json"

    def test_missing_tenant_id_reports_failure(self, lambda_context):
        from workers.identity_resolution.handler import handler

        envelope = _make_envelope("EntityCreated", {"entity_id": _ENTITY_ID})
        envelope["detail"] = {"entity_id": _ENTITY_ID}  # no tenant_id
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-0"

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    def test_missing_entity_id_in_entity_created_reports_failure(
        self, mock_get_client, lambda_context
    ):
        from workers.identity_resolution.handler import handler

        mock_get_client.return_value = MagicMock()

        envelope = _make_envelope("EntityCreated", {"tenant_id": _TENANT_ID})
        event = _make_sqs_event([envelope])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-0"

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_neptune_error_reports_failure(self, mock_get_gateway, mock_get_client, lambda_context):
        from workers.identity_resolution.handler import handler

        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": [_opensearch_hit("ent-1")]}}
        mock_get_client.return_value = os_client

        gateway = MagicMock()
        gateway.structural_match.side_effect = Exception("Neptune timeout")
        mock_get_gateway.return_value = gateway

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Acme",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-0"

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_mixed_success_and_failure(self, mock_get_gateway, mock_get_client, lambda_context):
        from workers.identity_resolution.handler import handler

        os_client = MagicMock()
        # First call succeeds with no candidates, second call raises
        os_client.search.side_effect = [
            {"hits": {"hits": []}},
            Exception("upstream error"),
        ]
        mock_get_client.return_value = os_client
        mock_get_gateway.return_value = MagicMock()

        event = _make_sqs_event(
            [
                _make_envelope(
                    "EntityCreated",
                    {
                        "tenant_id": _TENANT_ID,
                        "entity_id": "ent-1",
                        "name": "Alice",
                    },
                ),
                _make_envelope(
                    "EntityCreated",
                    {
                        "tenant_id": _TENANT_ID,
                        "entity_id": "ent-2",
                        "name": "Bob",
                    },
                ),
            ]
        )

        result = handler(event, lambda_context)

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-1"

    def test_empty_batch_returns_no_failures(self, lambda_context):
        from workers.identity_resolution.handler import handler

        result = handler({"Records": []}, lambda_context)

        assert result["batchItemFailures"] == []


# ---------------------------------------------------------------------------
# resolve_identity returns scores for downstream consumers
# ---------------------------------------------------------------------------


class TestResolveIdentityReturnsScores:
    """Pass 3 (threshold evaluation) is delegated — resolve_identity returns scores."""

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_returns_match_scores_from_gateway(self, mock_get_gateway, mock_get_client):
        from workers.identity_resolution.handler import resolve_identity

        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": [_opensearch_hit("ent-1")]}}
        mock_get_client.return_value = os_client

        expected = [
            MatchScore(
                candidate_id="ent-1",
                combined_score=0.92,
                shared_external_ids=2,
                shared_edges=4,
                graph_proximity=0.5,
            )
        ]
        gateway = MagicMock()
        gateway.structural_match.return_value = expected
        mock_get_gateway.return_value = gateway

        scores = resolve_identity(
            tenant_id=_TENANT_ID,
            entity_id=_ENTITY_ID,
            name="Acme",
            aliases=["Acme Corp"],
            external_ids=["ext-1"],
        )

        assert scores == expected

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_returns_empty_when_no_candidates(self, mock_get_gateway, mock_get_client):
        from workers.identity_resolution.handler import resolve_identity

        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": []}}
        mock_get_client.return_value = os_client
        gateway = MagicMock()
        mock_get_gateway.return_value = gateway

        scores = resolve_identity(
            tenant_id=_TENANT_ID,
            entity_id=_ENTITY_ID,
            name="Unknown",
            aliases=[],
            external_ids=[],
        )

        assert scores == []
        gateway.structural_match.assert_not_called()


# ---------------------------------------------------------------------------
# Pass 3 end-to-end — SQS handler routes to auto-merge / review / no-match
# ---------------------------------------------------------------------------


class TestPass3ScoreThresholdRoutingThroughHandler:
    """Full 3-pass pipeline through the handler.

    These tests drive the SQS ``handler`` entry point (Pass 1 → Pass 2 →
    Pass 3) and assert on the Pass 3 side effects produced by
    :mod:`workers.identity_resolution.resolver`. The resolver itself is
    unit-tested in ``test_identity_resolution_resolver.py``; here we
    verify the handler invokes it with the structural scores from Pass 2
    and that the resulting decision drives the expected downstream call
    (EventBridge publish, SQS send_message, or neither).
    """

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_high_score_routes_to_a_merge_proposal(
        self,
        mock_get_gateway,
        mock_get_client,
        mock_get_sqs,
        lambda_context,
        monkeypatch,
    ):
        """Score >= 0.85: the handler PROPOSES a merge. It does not merge.

        Previously it published ``EntityMerged`` from here, which merged two
        entities with no review, no ``mergedInto`` pointer and no DynamoDB write.
        The write now belongs to
        ``POST /entities/{id}/merge``.
        """
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")
        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": [_opensearch_hit("ent-canonical")]}}
        mock_get_client.return_value = os_client

        gateway = MagicMock()
        gateway.structural_match.return_value = [
            MatchScore(
                candidate_id="ent-canonical",
                combined_score=0.93,
                shared_external_ids=3,
                shared_edges=5,
                graph_proximity=0.6,
            )
        ]
        mock_get_gateway.return_value = gateway
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "msg-merge-1"}
        mock_get_sqs.return_value = sqs

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Acme Inc",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler_module().handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        # Pass 3 → a merge PROPOSAL on the review queue, marked as such.
        sqs.send_message.assert_called_once()
        payload = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert payload["proposed_action"] == "merge"
        assert payload["candidate_entity_id"] == "ent-canonical"
        assert payload["new_entity_id"] == _ENTITY_ID
        assert payload["score"] == 0.93
        assert payload["tenant_id"] == _TENANT_ID

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_mid_score_routes_to_review_queue(
        self,
        mock_get_gateway,
        mock_get_client,
        mock_get_sqs,
        lambda_context,
        monkeypatch,
    ):
        """0.60 <= score < 0.85: handler enqueues review-queue message,
        does not publish EntityMerged."""
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")

        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": [_opensearch_hit("ent-cand")]}}
        mock_get_client.return_value = os_client

        gateway = MagicMock()
        gateway.structural_match.return_value = [
            MatchScore(
                candidate_id="ent-cand",
                combined_score=0.72,
                shared_external_ids=1,
                shared_edges=2,
                graph_proximity=0.4,
            )
        ]
        mock_get_gateway.return_value = gateway

        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "rev-msg-1"}
        mock_get_sqs.return_value = sqs

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Acme Inc",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler_module().handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        # Pass 3 → review queue
        sqs.send_message.assert_called_once()
        kwargs = sqs.send_message.call_args.kwargs
        assert kwargs["QueueUrl"] == "https://sqs.test/review-queue"
        body = json.loads(kwargs["MessageBody"])
        # Structural mid-score routing: the effective score is the structural
        # one (names are dissimilar here). The merged payload carries BOTH the
        # name-similarity signal (this branch) and the proposed_action band (main).
        assert body["tenant_id"] == _TENANT_ID
        assert body["candidate_entity_id"] == "ent-cand"
        assert body["new_entity_id"] == _ENTITY_ID
        assert body["score"] == 0.72
        assert body["proposed_action"] == "review"
        assert isinstance(body["name_similarity"], float)
        assert body["name_similarity"] < 0.60
        # Auto-merge must not fire

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_low_score_routes_to_no_match(
        self,
        mock_get_gateway,
        mock_get_client,
        mock_get_sqs,
        lambda_context,
    ):
        """Score < 0.60: no merge, no review-queue enqueue."""
        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": [_opensearch_hit("ent-weak")]}}
        mock_get_client.return_value = os_client

        gateway = MagicMock()
        gateway.structural_match.return_value = [
            MatchScore(
                candidate_id="ent-weak",
                combined_score=0.40,
                shared_external_ids=0,
                shared_edges=1,
                graph_proximity=0.2,
            )
        ]
        mock_get_gateway.return_value = gateway

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Unique Name",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler_module().handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_get_sqs.assert_not_called()

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_empty_opensearch_results_route_to_no_match(
        self,
        mock_get_gateway,
        mock_get_client,
        mock_get_sqs,
        lambda_context,
    ):
        """Pass 1 returns no candidates: Pass 2 + Pass 3 both no-op."""
        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": []}}
        mock_get_client.return_value = os_client

        gateway = MagicMock()
        mock_get_gateway.return_value = gateway

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Unique Name",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler_module().handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        gateway.structural_match.assert_not_called()
        mock_get_sqs.assert_not_called()

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_top_score_selected_when_mixed_candidates(
        self,
        mock_get_gateway,
        mock_get_client,
        mock_get_sqs,
        lambda_context,
        monkeypatch,
    ):
        """When Pass 2 returns several scores, Pass 3 picks the highest."""
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "msg-best"}
        mock_get_sqs.return_value = sqs
        os_client = MagicMock()
        os_client.search.return_value = {
            "hits": {
                "hits": [
                    _opensearch_hit("ent-low"),
                    _opensearch_hit("ent-best"),
                    _opensearch_hit("ent-mid"),
                ]
            }
        }
        mock_get_client.return_value = os_client

        gateway = MagicMock()
        gateway.structural_match.return_value = [
            MatchScore(
                candidate_id="ent-low",
                combined_score=0.30,
                shared_external_ids=0,
                shared_edges=0,
                graph_proximity=0.1,
            ),
            MatchScore(
                candidate_id="ent-best",
                combined_score=0.95,
                shared_external_ids=4,
                shared_edges=6,
                graph_proximity=0.7,
            ),
            MatchScore(
                candidate_id="ent-mid",
                combined_score=0.65,
                shared_external_ids=1,
                shared_edges=2,
                graph_proximity=0.3,
            ),
        ]
        mock_get_gateway.return_value = gateway

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Acme",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler_module().handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        # The highest combined score (0.95) wins and becomes the proposal.
        sqs.send_message.assert_called_once()
        payload = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert payload["proposed_action"] == "merge"
        assert payload["candidate_entity_id"] == "ent-best"
        assert payload["score"] == 0.95


class TestCrossAssetNameSimilarityThroughHandler:
    """Cross-asset duplicates surface to review on name alone (Option C).

    A journalist recorded in a second video is created as a fresh entity whose
    structural score against the first video's entity is zero — disjoint
    subgraphs share no external id, edge or proximity. The name-similarity pass
    is what carries the pair to human review, and it must never auto-merge.
    """

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_similar_name_zero_structural_routes_to_review(
        self,
        mock_get_gateway,
        mock_get_client,
        mock_get_sqs,
        lambda_context,
        monkeypatch,
    ):
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")

        # Pass 1 surfaces the first video's entity by name; its tidy spelling is
        # "Edmund Calloway", the new one arrives abbreviated as "Calloway".
        os_client = MagicMock()
        os_client.search.return_value = {
            "hits": {"hits": [_opensearch_hit("ent-video1", name="Edmund Calloway")]}
        }
        mock_get_client.return_value = os_client

        # Pass 2 finds nothing structural: different asset, disjoint subgraph.
        gateway = MagicMock()
        gateway.structural_match.return_value = []
        mock_get_gateway.return_value = gateway

        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "rev-cross-asset"}
        mock_get_sqs.return_value = sqs

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Calloway",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler_module().handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        # Routed to review against the first video's entity, on name alone.
        sqs.send_message.assert_called_once()
        body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert body["candidate_entity_id"] == "ent-video1"
        assert body["new_entity_id"] == _ENTITY_ID
        assert body["name_similarity"] >= 0.60
        # A name resemblance asks for a review, never a merge.
        assert body["proposed_action"] == "review"

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_same_type_name_match_is_reviewed(
        self,
        mock_get_gateway,
        mock_get_client,
        mock_get_sqs,
        lambda_context,
        monkeypatch,
    ):
        """A same-type name-similar candidate is routed to review."""
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")

        os_client = MagicMock()
        os_client.search.return_value = {
            "hits": {
                "hits": [
                    _opensearch_hit(
                        "ent-persona",
                        name="Anne-Katrine Pedersen",
                        entity_type="personaIdentity",
                    )
                ]
            }
        }
        mock_get_client.return_value = os_client
        gateway = MagicMock()
        gateway.structural_match.return_value = []
        mock_get_gateway.return_value = gateway
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "rev-same-type"}
        mock_get_sqs.return_value = sqs

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Katrin Pedersen",
            "entity_type": "personaIdentity",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler_module().handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        sqs.send_message.assert_called_once()
        body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert body["candidate_entity_id"] == "ent-persona"
        assert body["name_similarity"] >= 0.60
        assert body["proposed_action"] == "review"

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_cross_type_name_match_is_not_reviewed(
        self,
        mock_get_gateway,
        mock_get_client,
        mock_get_sqs,
        lambda_context,
        monkeypatch,
    ):
        """An interview whose title contains an organisation's name must NOT be
        reviewed against that organisation — dedup is within-type only."""
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")

        os_client = MagicMock()
        os_client.search.return_value = {
            "hits": {
                "hits": [
                    _opensearch_hit(
                        "ent-org",
                        name="Redwater Holdings",
                        entity_type="organization",
                    )
                ]
            }
        }
        mock_get_client.return_value = os_client
        gateway = MagicMock()
        gateway.structural_match.return_value = []
        mock_get_gateway.return_value = gateway
        sqs = MagicMock()
        mock_get_sqs.return_value = sqs

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Calvin Ashford's Redwater Holdings selling Harbor Bank shares",
            "entity_type": "interview",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler_module().handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        # Different types: no review, no merge, despite the name overlap.
        sqs.send_message.assert_not_called()

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_dissimilar_name_zero_structural_is_no_match(
        self,
        mock_get_gateway,
        mock_get_client,
        mock_get_sqs,
        lambda_context,
    ):
        os_client = MagicMock()
        os_client.search.return_value = {
            "hits": {"hits": [_opensearch_hit("ent-other", name="Legal Issues")]}
        }
        mock_get_client.return_value = os_client

        gateway = MagicMock()
        gateway.structural_match.return_value = []
        mock_get_gateway.return_value = gateway

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Marco Pellegrin",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler_module().handler(event, lambda_context)

        assert result["batchItemFailures"] == []
        mock_get_sqs.assert_not_called()


class TestStructuralDegradeOnNeptuneClientError:
    """A permanent Neptune 4xx degrades to the name signal instead of DLQ-looping.

    The structural query can hit an openCypher construct a given Neptune
    Analytics release rejects (a 4xx). Retrying can never help, so failing the
    record would loop it to the DLQ forever and lose the name/keyword signal
    entirely. On a 4xx the worker keeps the record successful and still routes a
    name-similar candidate to review. Transient errors (5xx) must still retry.
    """

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_neptune_4xx_degrades_and_still_reviews_on_name(
        self,
        mock_get_gateway,
        mock_get_client,
        mock_get_sqs,
        lambda_context,
        monkeypatch,
    ):
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")

        os_client = MagicMock()
        os_client.search.return_value = {
            "hits": {"hits": [_opensearch_hit("ent-video1", name="Edmund Calloway")]}
        }
        mock_get_client.return_value = os_client

        gateway = MagicMock()
        gateway.structural_match.side_effect = NeptuneClientError(
            "Neptune Analytics returned 400: unsupported query",
            status_code=400,
        )
        mock_get_gateway.return_value = gateway

        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "rev-degraded"}
        mock_get_sqs.return_value = sqs

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Calloway",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler_module().handler(event, lambda_context)

        # The record is NOT a failure — a permanent Neptune error does not loop.
        assert result["batchItemFailures"] == []
        # Name similarity still carried the pair to review.
        sqs.send_message.assert_called_once()
        body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert body["candidate_entity_id"] == "ent-video1"
        assert body["name_similarity"] >= 0.60
        assert body["proposed_action"] == "review"

    @patch("workers.identity_resolution.handler._get_opensearch_client")
    @patch("workers.identity_resolution.handler._get_gateway")
    def test_neptune_5xx_still_reports_failure_for_retry(
        self, mock_get_gateway, mock_get_client, lambda_context
    ):
        os_client = MagicMock()
        os_client.search.return_value = {"hits": {"hits": [_opensearch_hit("ent-1")]}}
        mock_get_client.return_value = os_client

        gateway = MagicMock()
        gateway.structural_match.side_effect = NeptuneClientError(
            "Neptune Analytics returned 503: unavailable",
            status_code=503,
        )
        mock_get_gateway.return_value = gateway

        detail = {
            "tenant_id": _TENANT_ID,
            "entity_id": _ENTITY_ID,
            "name": "Acme",
        }
        event = _make_sqs_event([_make_envelope("EntityCreated", detail)])

        result = handler_module().handler(event, lambda_context)

        # Transient error: the record fails so SQS retries it.
        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "msg-0"


def handler_module():
    """Lazy import the handler module so test-level patches take effect."""
    from workers.identity_resolution import handler as h

    return h


class TestFifoGroupOrder:
    """A failed record stops the rest of its FIFO group; other groups carry on."""

    def test_later_records_of_a_failed_group_are_reported_not_processed(self, lambda_context):
        from workers.identity_resolution import handler as mod

        seen: list[str] = []

        def process(record):
            entity_id = json.loads(record["body"])["detail"]["entity_id"]
            seen.append(entity_id)
            if entity_id == "bad":
                raise RuntimeError("boom")

        event = _make_sqs_event(
            [
                _make_envelope("EntityCreated", {"entity_id": "bad"}),
                _make_envelope("EntityCreated", {"entity_id": "other"}),
                _make_envelope("EntityCreated", {"entity_id": "behind"}),
            ]
        )
        for record, group in zip(event["Records"], ["g1", "g2", "g1"], strict=True):
            record["attributes"] = {"MessageGroupId": group}

        with patch.object(mod, "_process_record", side_effect=process):
            result = mod.handler(event, lambda_context)

        assert result["batchItemFailures"] == [
            {"itemIdentifier": "msg-0"},
            {"itemIdentifier": "msg-2"},
        ]
        assert seen == ["bad", "other"]

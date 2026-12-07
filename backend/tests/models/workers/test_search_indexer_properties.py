"""Property-based tests for Models Search Indexer — SK prefix filtering.

**Search Indexer Filtering** — Only ``ALIAS#`` and
``PROVIDER_MODEL#`` SK prefix records produce index operations. Records with
SK prefixes ``PROVIDER#``, ``MODEL#``, ``ROUTER#``, ``MODEL_POLICY``,
``BUDGET_CONFIG`` or ``PRICE_HISTORY#`` SHALL never produce index operations.

"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from hypothesis import given, settings
from hypothesis import strategies as st

# ---------------------------------------------------------------------------
# Helpers — build DynamoDB Streams event records
# ---------------------------------------------------------------------------

_HANDLER_MODULE = "models.workers.models_search_indexer.handler"

#: Table SK prefixes the handler does NOT index (none matches an indexed prefix).
SKIP_PREFIXES = (
    "PROVIDER#",
    "MODEL#",
    "ROUTER#",
    "MODEL_POLICY",
    "BUDGET_CONFIG",
    "PRICE_HISTORY#",
)

#: The two prefixes that ARE projected into the search index.
INDEXED_PREFIXES = ("ALIAS#", "PROVIDER_MODEL#")


def _ddb_s(value: str) -> dict:
    return {"S": value}


def _make_record(event_name: str, sk: str, tenant_id: str = "t-100") -> dict:
    """Build a DynamoDB Streams record with the given SK value.

    The NewImage carries only the key attributes: both document builders read
    every business attribute with ``.get(..., default)``, so a minimal image
    exercises the filtering logic without fabricating a full item.
    """
    keys = {
        "PK": _ddb_s(f"TENANT#{tenant_id}"),
        "SK": _ddb_s(sk),
    }
    dynamodb: dict = {"Keys": keys}

    if event_name in ("INSERT", "MODIFY"):
        dynamodb["NewImage"] = {
            "PK": _ddb_s(f"TENANT#{tenant_id}"),
            "SK": _ddb_s(sk),
            "tenantId": _ddb_s(tenant_id),
        }

    return {"eventName": event_name, "eventID": "evt-prop-1", "dynamodb": dynamodb}


def _make_event(records: list[dict]) -> dict:
    return {"Records": records}


# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

_id_text = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N"), min_codepoint=48, max_codepoint=122),
    min_size=1,
    max_size=64,
)

# Strategy: SK values that SHOULD trigger index operations.
indexed_sk_strategy = st.tuples(st.sampled_from(list(INDEXED_PREFIXES)), _id_text).map(
    lambda t: f"{t[0]}{t[1]}"
)

# Strategy: SK values with skip prefixes (never indexed).
skip_prefix_strategy = st.sampled_from(list(SKIP_PREFIXES)).flatmap(
    lambda prefix: (
        st.text(
            alphabet=st.characters(min_codepoint=32, max_codepoint=126),
            min_size=0,
            max_size=32,
        )
        # PROVIDER# + a suffix starting with "MODEL#..." would still be a
        # PROVIDER# record — fine — but MODEL# + "…" must not accidentally
        # produce PROVIDER_MODEL# spellings; prefix concatenation cannot,
        # because the indexed prefixes are checked with startswith on the
        # WHOLE SK and none of the skip prefixes is a prefix of an indexed one.
        .map(lambda suffix: f"{prefix}{suffix}")
    )
)

# Strategy: completely random SK values (may or may not be indexed).
random_sk_strategy = st.text(min_size=1, max_size=100)


def _is_indexed_sk(sk: str) -> bool:
    return sk.startswith(INDEXED_PREFIXES)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestSearchIndexerFilteringProperty:
    """Search Indexer Filtering.

    Only ALIAS# / PROVIDER_MODEL# SK prefix records produce index operations.

    """

    @settings(max_examples=50)
    @given(sk=indexed_sk_strategy)
    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_indexed_sk_prefix_produces_index_on_insert(self, mock_get_client, sk):
        """INSERT with an indexed SK prefix SHALL produce an os_client.index() call."""
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record("INSERT", sk)
        result = handler(_make_event([record]), MagicMock())

        mock_client.index.assert_called_once()
        mock_client.delete.assert_not_called()
        assert result["batchItemFailures"] == []

    @settings(max_examples=50)
    @given(sk=indexed_sk_strategy)
    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_indexed_sk_prefix_produces_delete_on_remove(self, mock_get_client, sk):
        """REMOVE with an indexed SK prefix SHALL produce one os_client.delete() call."""
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record("REMOVE", sk)
        result = handler(_make_event([record]), MagicMock())

        mock_client.delete.assert_called_once()
        mock_client.index.assert_not_called()
        assert result["batchItemFailures"] == []

    @settings(max_examples=50)
    @given(sk=skip_prefix_strategy, event_name=st.sampled_from(["INSERT", "MODIFY", "REMOVE"]))
    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_skip_prefix_never_produces_index_ops(self, mock_get_client, sk, event_name):
        """Records with PROVIDER#, MODEL#, ROUTER#, MODEL_POLICY, BUDGET_CONFIG or
        PRICE_HISTORY# SK prefixes SHALL never produce index or delete operations."""
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record(event_name, sk)
        result = handler(_make_event([record]), MagicMock())

        mock_client.index.assert_not_called()
        mock_client.delete.assert_not_called()
        assert result["batchItemFailures"] == []

    @settings(max_examples=100)
    @given(sk=random_sk_strategy, event_name=st.sampled_from(["INSERT", "MODIFY", "REMOVE"]))
    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_index_ops_iff_indexed_prefix(self, mock_get_client, sk, event_name):
        """For any random SK, index/delete happens iff SK starts with an indexed prefix."""
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record(event_name, sk)
        handler(_make_event([record]), MagicMock())

        any_index_op = mock_client.index.called or mock_client.delete.called

        if _is_indexed_sk(sk):
            assert any_index_op, f"Expected index op for SK={sk!r} event={event_name}"
        else:
            assert not any_index_op, f"Unexpected index op for SK={sk!r} event={event_name}"

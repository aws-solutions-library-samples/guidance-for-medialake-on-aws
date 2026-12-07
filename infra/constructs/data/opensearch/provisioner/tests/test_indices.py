"""Tests for OpenSearch index management helpers."""

from unittest.mock import MagicMock

from opensearchpy.exceptions import RequestError

from constructs.data.opensearch.provisioner.indices import (
    create_index_if_not_exists,
    verify_index_meta,
)


class TestCreateIndexIfNotExists:
    def test_creates_index_when_not_exists(self):
        client = MagicMock()
        client.indices.exists.return_value = False

        create_index_if_not_exists(client, "test-index")

        client.indices.create.assert_called_once_with(
            index="test-index",
            body={
                "settings": {"number_of_shards": 1, "number_of_replicas": 1},
                "mappings": {"properties": {}},
            },
        )
        client.indices.put_mapping.assert_not_called()

    def test_creates_index_with_explicit_body_when_not_exists(self):
        client = MagicMock()
        client.indices.exists.return_value = False
        body = {
            "settings": {"number_of_shards": 1, "number_of_replicas": 1},
            "mappings": {"dynamic": False, "properties": {"asset_id": {"type": "keyword"}}},
        }

        create_index_if_not_exists(client, "assets-0001", body)

        client.indices.create.assert_called_once_with(index="assets-0001", body=body)
        client.indices.put_mapping.assert_not_called()

    def test_applies_mapping_to_existing_index_when_body_has_mappings(self):
        """A full deploy must converge a pre-existing (e.g. unmapped) index onto
        the known schema instead of skipping it."""
        client = MagicMock()
        client.indices.exists.return_value = True
        mappings = {"dynamic": False, "properties": {"asset_id": {"type": "keyword"}}}
        body = {"settings": {"number_of_shards": 1, "number_of_replicas": 1}, "mappings": mappings}

        create_index_if_not_exists(client, "assets-0001", body)

        client.indices.create.assert_not_called()
        client.indices.put_mapping.assert_called_once_with(index="assets-0001", body=mappings)

    def test_skips_put_mapping_for_existing_bodyless_index(self):
        client = MagicMock()
        client.indices.exists.return_value = True

        create_index_if_not_exists(client, "test-index")

        client.indices.create.assert_not_called()
        client.indices.put_mapping.assert_not_called()


class TestMappingConflictTolerance:
    """A drifted live index must not block the data-plane deploy."""

    def test_mapping_conflict_logs_error_but_does_not_raise(self):
        from unittest.mock import MagicMock

        from opensearchpy.exceptions import RequestError

        client = MagicMock()
        client.indices.exists.return_value = True
        client.indices.put_mapping.side_effect = RequestError(
            400,
            "illegal_argument_exception",
            "mapper [trigger_count] cannot be changed from type [long] to [integer]",
        )
        body = {"mappings": {"properties": {"trigger_count": {"type": "integer"}}}}

        # Must not raise — the failing index is already broken; the deploy
        # that ships the reindex self-heal must be able to complete.
        create_index_if_not_exists(client, "ml-pipelines", body)

        client.indices.put_mapping.assert_called_once()

    def test_non_conflict_errors_still_raise(self):
        from unittest.mock import MagicMock

        client = MagicMock()
        client.indices.exists.side_effect = ConnectionError("cluster unreachable")
        body = {"mappings": {"properties": {"f": {"type": "keyword"}}}}

        try:
            create_index_if_not_exists(client, "ml-pipelines", body)
            raised = False
        except ConnectionError:
            raised = True
        assert raised, "infrastructure errors must still fail the provisioner"


class TestVerifyIndexMeta:
    """The vector plane's only geometry drift detector.

    Vector geometry (`index.knn`, dimension, space_type, engine, HNSW params) is
    creation-time-only in OpenSearch, so `put_mapping` convergence cannot heal a
    wrong index. Comparing `mappings._meta` is the one deploy-time signal
    available, and a wrong metric is otherwise completely silent — cosine scores
    read as inner-product scores are still numbers and still ranked.
    """

    _EXPECTED = {
        "dimension": 512,
        "similarity_metric": "cosine",
        "modality": "video",
        "representation": "visual",
        "granularity": "segment",
    }

    def _mapping(self, index: str, meta: dict | None) -> dict:
        mappings: dict = {"properties": {}}
        if meta is not None:
            mappings["_meta"] = meta
        return {index: {"mappings": mappings}}

    def test_absent_when_the_index_does_not_exist(self):
        """A first deploy is not drift. The index is about to be created correctly."""
        client = MagicMock()
        client.indices.exists.return_value = False

        assert verify_index_meta(client, "vec-osm-0001-r001", self._EXPECTED) == "absent"
        client.indices.get_mapping.assert_not_called()

    def test_match_when_meta_agrees(self):
        client = MagicMock()
        client.indices.exists.return_value = True
        client.indices.get_mapping.return_value = self._mapping(
            "vec-osm-0001-r001", dict(self._EXPECTED)
        )

        assert verify_index_meta(client, "vec-osm-0001-r001", self._EXPECTED) == "match"

    def test_match_ignores_extra_live_meta_fields(self):
        """Live `_meta` carries descriptive fields the check does not compare.

        `index_id`, `slug`, `revision` and `declared_by` are all expected to be
        present and are all allowed to change — a revision bump is the sanctioned
        way to change geometry, so flagging it would fire the alarm on the action
        that fixes the problem.
        """
        client = MagicMock()
        client.indices.exists.return_value = True
        client.indices.get_mapping.return_value = self._mapping(
            "vec-osm-0001-r001",
            {
                **self._EXPECTED,
                "revision": 7,
                "slug": "video-visual-segment",
                "declared_by": "media-lake/indexes",
            },
        )

        assert verify_index_meta(client, "vec-osm-0001-r001", self._EXPECTED) == "match"

    def test_drift_on_a_dimension_mismatch(self):
        """The width failure: every write of the declared width is rejected outright."""
        client = MagicMock()
        client.indices.exists.return_value = True
        client.indices.get_mapping.return_value = self._mapping(
            "vec-osm-0001-r001", {**self._EXPECTED, "dimension": 384}
        )

        assert verify_index_meta(client, "vec-osm-0001-r001", self._EXPECTED) == "drift"

    def test_drift_on_a_metric_mismatch(self):
        """The silent failure, and the reason this check exists at all.

        A wrong metric rejects nothing. Every query succeeds, returns ranked
        results, and ranks them wrongly — there is no runtime symptom to notice.
        """
        client = MagicMock()
        client.indices.exists.return_value = True
        client.indices.get_mapping.return_value = self._mapping(
            "vec-osm-0001-r001", {**self._EXPECTED, "similarity_metric": "inner_product"}
        )

        assert verify_index_meta(client, "vec-osm-0001-r001", self._EXPECTED) == "drift"

    def test_drift_on_a_taxonomy_mismatch(self):
        """A reused physical name now describing different content.

        Ordinals are never reused precisely so this cannot happen; the check is
        what makes that guarantee observable rather than assumed.
        """
        client = MagicMock()
        client.indices.exists.return_value = True
        client.indices.get_mapping.return_value = self._mapping(
            "vec-osm-0001-r001", {**self._EXPECTED, "granularity": "asset"}
        )

        assert verify_index_meta(client, "vec-osm-0001-r001", self._EXPECTED) == "drift"

    def test_absent_when_the_live_index_has_no_meta(self):
        """A pre-`_meta` index: geometry unverifiable, which for a vector index is fatal-ish.

        Reported rather than passed, because "we could not check" and "it is
        correct" are different answers and only one of them is safe to act on.
        """
        client = MagicMock()
        client.indices.exists.return_value = True
        client.indices.get_mapping.return_value = self._mapping("vec-osm-0001-r001", None)

        assert verify_index_meta(client, "vec-osm-0001-r001", self._EXPECTED) == "absent"

    def test_drift_never_raises(self):
        """Detection must not block the deploy that ships the corrected declaration.

        Matches every other convergence path in this module: raising here would
        take the whole data plane's deploy down over an index that is already
        broken, including the deploy carrying the fix.
        """
        client = MagicMock()
        client.indices.exists.return_value = True
        client.indices.get_mapping.return_value = self._mapping(
            "vec-osm-0001-r001", {**self._EXPECTED, "dimension": 1}
        )

        # No pytest.raises wrapper on purpose — the assertion IS that this returns.
        assert verify_index_meta(client, "vec-osm-0001-r001", self._EXPECTED) == "drift"

    def test_unknown_when_the_mapping_cannot_be_read(self):
        client = MagicMock()
        client.indices.exists.return_value = True
        client.indices.get_mapping.side_effect = RequestError(400, "bad", {})

        assert verify_index_meta(client, "vec-osm-0001-r001", self._EXPECTED) == "unknown"

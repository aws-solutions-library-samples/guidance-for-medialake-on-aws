"""The `body_json` boundary: CloudFormation stringifies scalars, JSON does not.

A CloudFormation custom resource coerces every scalar in `ResourceProperties`
to a string, recursively. OpenSearch tolerates that for index *settings* but
NOT for a `knn_vector` field's `method.parameters`, which are strictly
Integer-typed — a stringified body fails creation with:

    mapper_parsing_exception: Failed to parse mapping [_doc]:
    value is not an instance of Integer for Integer parameter [ef_construction]

That is a deploy-time failure no local test caught, because every local test
built the body in Python where the ints were never stringified. These tests pin
the fix at the seam where the types are actually recovered.
"""

import json

from constructs.data.opensearch.provisioner.indices import index_body


class TestIndexBody:
    def test_parses_body_json_and_preserves_integer_types(self):
        """The whole point: ints come back as ints, not as numeric strings."""
        body = {
            "settings": {"index": {"knn": True, "number_of_shards": 2}},
            "mappings": {
                "properties": {
                    "embedding": {
                        "type": "knn_vector",
                        "dimension": 512,
                        "method": {
                            "name": "hnsw",
                            "engine": "faiss",
                            "parameters": {"ef_construction": 256, "m": 16},
                        },
                    }
                }
            },
        }

        parsed = index_body({"name": "vec-osm-0001-r001", "body_json": json.dumps(body)})

        params = parsed["mappings"]["properties"]["embedding"]["method"]["parameters"]
        assert params == {"ef_construction": 256, "m": 16}
        assert all(isinstance(value, int) for value in params.values())
        assert isinstance(parsed["mappings"]["properties"]["embedding"]["dimension"], int)
        # bool survives too — CloudFormation would have made this "true"
        assert parsed["settings"]["index"]["knn"] is True

    def test_still_accepts_the_legacy_body_key(self):
        """Required for ROLLBACK, which replays the PREVIOUS property set.

        An environment rolling back from this provisioner revision hands the
        handler the older `body` shape. Refusing it would convert a recoverable
        failure into UPDATE_ROLLBACK_FAILED, which needs manual intervention.
        """
        body = {"mappings": {"properties": {"asset_id": {"type": "keyword"}}}}

        assert index_body({"name": "assets", "body": body}) == body

    def test_body_json_wins_when_both_are_present(self):
        """A mixed payload can only come from a partially-migrated property set;
        the typed one is the trustworthy source."""
        typed = {"mappings": {"properties": {"n": {"type": "integer"}}}}

        result = index_body(
            {"name": "x", "body": {"mappings": {"properties": {}}}, "body_json": json.dumps(typed)}
        )

        assert result == typed

    def test_none_when_no_body_is_declared(self):
        """A bare `{"name": ...}` entry means "create with provisioner defaults",
        which `create_index_if_not_exists` handles. It must stay distinguishable
        from an empty body."""
        assert index_body({"name": "entities"}) is None

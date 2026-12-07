"""The S3 Vectors console adapter.

The properties worth pinning are the safety ones and the one genuinely non-obvious
behaviour. Safety: the bucket comes from the environment and never from a caller, and
the service calls no mutating S3 Vectors API. Behaviour: a query by ``key`` resolves
that key to its vector first and then searches with it, because no operator types 512
floats into a console.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from services import s3vectors_console

from shared_utilities.exceptions import NotFoundError, ValidationError

BUCKET = "ml2-dev-vectors"


@pytest.fixture(autouse=True)
def _bucket_env(monkeypatch):
    monkeypatch.setenv("S3_VECTOR_BUCKET_NAME", BUCKET)


@pytest.fixture
def client(monkeypatch) -> MagicMock:
    """A stand-in s3vectors client wired in via the module's lazy accessor."""
    fake = MagicMock()
    fake.list_indexes.return_value = {
        "indexes": [{"indexName": "vec-s3-0002", "indexArn": "arn:...:index/vec-s3-0002"}]
    }
    fake.get_index.return_value = {
        "index": {"indexName": "vec-s3-0002", "dimension": 384, "distanceMetric": "cosine"}
    }
    fake.get_vector_bucket.return_value = {
        "vectorBucket": {"vectorBucketName": BUCKET, "vectorBucketArn": f"arn:...:{BUCKET}"}
    }
    fake.list_vectors.return_value = {"vectors": [{"key": "asset-1#gran:segment"}]}
    fake.get_vectors.return_value = {
        "vectors": [{"key": "asset-1", "data": {"float32": [0.1, 0.2, 0.3]}}]
    }
    fake.query_vectors.return_value = {
        "vectors": [{"key": "asset-2", "distance": 0.04, "metadata": {"asset_id": "asset-2"}}]
    }
    monkeypatch.setattr(s3vectors_console, "_s3vectors", lambda: fake)
    return fake


class TestBucketConfiguration:
    def test_the_bucket_comes_from_the_environment(self):
        assert s3vectors_console.bucket_name() == BUCKET

    def test_an_unset_bucket_is_a_named_configuration_error(self, monkeypatch):
        monkeypatch.delenv("S3_VECTOR_BUCKET_NAME", raising=False)
        with pytest.raises(ValidationError):
            s3vectors_console.bucket_name()


class TestPresetRegistry:
    def test_the_four_presets_are_registered(self):
        ids = {tool["id"] for tool in s3vectors_console.list_presets()}
        assert ids == {"list_indexes", "describe_index", "sample_vectors", "bucket_summary"}

    def test_index_scoped_presets_require_an_index(self):
        presets = {tool["id"]: tool for tool in s3vectors_console.list_presets()}
        for tool_id in ("describe_index", "sample_vectors"):
            assert presets[tool_id]["parameters"][0]["name"] == "index"
            assert presets[tool_id]["parameters"][0]["required"] is True


class TestPresets:
    def test_list_indexes_pages_through_results(self, client: MagicMock):
        client.list_indexes.side_effect = [
            {"indexes": [{"indexName": "a"}], "nextToken": "t1"},
            {"indexes": [{"indexName": "b"}]},
        ]
        result = s3vectors_console.run_preset("list_indexes", {})
        names = [entry["indexName"] for entry in result["result"]["indexes"]]
        assert names == ["a", "b"]

    def test_describe_index_addresses_the_configured_bucket(self, client: MagicMock):
        s3vectors_console.run_preset("describe_index", {"index": "vec-s3-0002"})
        client.get_index.assert_called_once_with(vectorBucketName=BUCKET, indexName="vec-s3-0002")

    def test_sample_vectors_is_capped_and_omits_raw_float_payloads(self, client: MagicMock):
        s3vectors_console.run_preset("sample_vectors", {"index": "vec-s3-0002"})
        _, kwargs = client.list_vectors.call_args
        assert kwargs["maxResults"] == s3vectors_console.MAX_SAMPLE_VECTORS
        # Raw vectors are thousands of digits per row and tell an operator nothing.
        assert kwargs["returnData"] is False
        assert kwargs["returnMetadata"] is True

    def test_a_missing_index_parameter_is_rejected(self, client: MagicMock):
        with pytest.raises(ValidationError):
            s3vectors_console.run_preset("describe_index", {})

    def test_an_unknown_tool_is_not_found(self, client: MagicMock):
        with pytest.raises(NotFoundError):
            s3vectors_console.run_preset("delete_everything", {})

    def test_no_preset_calls_a_mutating_api(self, client: MagicMock):
        """The read-only claim is structural: no preset may reach a write call."""
        for tool_id, params in [
            ("list_indexes", {}),
            ("describe_index", {"index": "i"}),
            ("sample_vectors", {"index": "i"}),
            ("bucket_summary", {}),
        ]:
            s3vectors_console.run_preset(tool_id, params)

        for forbidden in (
            "put_vectors",
            "delete_vectors",
            "create_index",
            "delete_index",
            "delete_vector_bucket",
        ):
            assert not getattr(client, forbidden).called, f"{forbidden} must never be called"


class TestQuery:
    def test_a_query_by_key_resolves_the_vector_then_searches_with_it(self, client: MagicMock):
        result = s3vectors_console.query_index(index="vec-s3-0002", key="asset-1", top_k=5)

        client.get_vectors.assert_called_once()
        _, get_kwargs = client.get_vectors.call_args
        assert get_kwargs["keys"] == ["asset-1"]

        _, query_kwargs = client.query_vectors.call_args
        assert query_kwargs["queryVector"] == {"float32": [0.1, 0.2, 0.3]}
        assert query_kwargs["topK"] == 5
        # The caller asked by key, so the resolved key is echoed back.
        assert result["result"]["queriedKey"] == "asset-1"

    def test_a_query_with_an_explicit_vector_skips_the_key_lookup(self, client: MagicMock):
        s3vectors_console.query_index(index="vec-s3-0002", vector=[1.0, 2.0], top_k=3)
        client.get_vectors.assert_not_called()
        _, kwargs = client.query_vectors.call_args
        assert kwargs["queryVector"] == {"float32": [1.0, 2.0]}

    def test_top_k_is_clamped_rather_than_rejected(self, client: MagicMock):
        s3vectors_console.query_index(index="i", key="k", top_k=100_000)
        _, kwargs = client.query_vectors.call_args
        assert kwargs["topK"] == s3vectors_console.MAX_TOP_K

    def test_neither_key_nor_vector_is_rejected(self, client: MagicMock):
        with pytest.raises(ValidationError):
            s3vectors_console.query_index(index="vec-s3-0002")

    def test_a_key_that_does_not_exist_is_a_validation_error(self, client: MagicMock):
        client.get_vectors.return_value = {"vectors": []}
        with pytest.raises(ValidationError):
            s3vectors_console.query_index(index="vec-s3-0002", key="missing")

    def test_a_filter_is_passed_through_when_present(self, client: MagicMock):
        s3vectors_console.query_index(
            index="i", key="k", query_filter={"asset_id": {"$eq": "asset-9"}}
        )
        _, kwargs = client.query_vectors.call_args
        assert kwargs["filter"] == {"asset_id": {"$eq": "asset-9"}}

    def test_no_filter_key_is_sent_when_absent(self, client: MagicMock):
        s3vectors_console.query_index(index="i", key="k")
        _, kwargs = client.query_vectors.call_args
        assert "filter" not in kwargs

    def test_an_upstream_failure_is_a_structured_result_not_an_exception(self, client: MagicMock):
        client.query_vectors.side_effect = RuntimeError("index unavailable")
        result = s3vectors_console.query_index(index="i", key="k")
        assert result["ok"] is False
        assert "RuntimeError" in result["error"]


class TestUiPayloads:
    def test_the_index_list_payload_carries_the_bucket_and_indexes(self, client: MagicMock):
        payload = s3vectors_console.indexes_payload()
        assert payload["bucket"] == BUCKET
        assert payload["indexes"][0]["indexName"] == "vec-s3-0002"

    def test_the_index_list_payload_pages(self, client: MagicMock):
        client.list_indexes.side_effect = [
            {"indexes": [{"indexName": "a"}], "nextToken": "t"},
            {"indexes": [{"indexName": "b"}]},
        ]
        assert [e["indexName"] for e in s3vectors_console.indexes_payload()["indexes"]] == [
            "a",
            "b",
        ]

    def test_the_detail_payload_returns_the_index_geometry(self, client: MagicMock):
        payload = s3vectors_console.index_detail_payload("vec-s3-0002")
        assert payload["index"]["dimension"] == 384
        assert payload["index"]["distanceMetric"] == "cosine"

    def test_the_detail_payload_requires_an_index_name(self, client: MagicMock):
        with pytest.raises(ValidationError):
            s3vectors_console.index_detail_payload("  ")


class TestQueryRequestContract:
    """The wire contract the frontend depends on, and the field it must not smuggle.

    ``topK`` is asserted to *parse to its value* rather than merely be accepted: the
    model declares ``top_k`` and relies on ``BaseRequest``'s camelCase alias
    generator, so a change to that base config would silently fall back to the
    default of 10 and every console query would quietly ignore the operator's K.
    """

    def test_camel_case_top_k_parses_to_its_value(self):
        from models import S3VectorsQueryRequest

        assert (
            S3VectorsQueryRequest.model_validate(
                {"index": "vec-s3-0002", "key": "a", "topK": 5}
            ).top_k
            == 5
        )

    def test_top_k_defaults_when_absent(self):
        from models import S3VectorsQueryRequest

        assert S3VectorsQueryRequest.model_validate({"index": "i"}).top_k == 10

    def test_a_caller_supplied_bucket_is_rejected(self):
        """The security property: the bucket is deployment configuration, never input.
        ``extra="forbid"`` is what stops a caller widening this console to another
        vector bucket by adding a field."""
        from pydantic import ValidationError as PydanticValidationError

        from models import S3VectorsQueryRequest

        with pytest.raises(PydanticValidationError):
            S3VectorsQueryRequest.model_validate(
                {"index": "i", "vectorBucketName": "someone-elses-bucket"}
            )

    def test_a_non_positive_top_k_is_rejected(self):
        from pydantic import ValidationError as PydanticValidationError

        from models import S3VectorsQueryRequest

        with pytest.raises(PydanticValidationError):
            S3VectorsQueryRequest.model_validate({"index": "i", "topK": 0})


class TestHealth:
    def test_health_reports_the_bucket_and_index_count(self, client: MagicMock):
        summary = s3vectors_console.health_summary()
        assert summary["band"] == "healthy"
        assert summary["metrics"]["bucketName"] == BUCKET
        assert summary["metrics"]["indexCount"] == 1

    def test_an_unreachable_bucket_degrades_to_unknown_never_healthy(self, client: MagicMock):
        client.get_vector_bucket.side_effect = RuntimeError("access denied")
        summary = s3vectors_console.health_summary()
        assert summary["band"] == "unknown"
        assert summary["error"]

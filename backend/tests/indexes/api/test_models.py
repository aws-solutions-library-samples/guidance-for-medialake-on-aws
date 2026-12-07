"""Unit tests for Search Index API Pydantic models."""

import pytest
from pydantic import ValidationError

from indexes.api.models import (
    CreateSearchIndexRequest,
    KeywordConfigInput,
    UpdateSearchIndexRequest,
    VectorConfigInput,
)


class TestKeywordConfigInput:
    """Tests for KeywordConfigInput model."""

    def test_valid_keyword_config(self):
        config = KeywordConfigInput(schemaId="schema-123")
        assert config.schemaId == "schema-123"
        assert config.schemaVersion is None
        assert config.analyzerType is None

    def test_valid_keyword_config_with_optionals(self):
        config = KeywordConfigInput(
            schemaId="schema-123",
            schemaVersion="v2",
            analyzerType="standard",
        )
        assert config.schemaVersion == "v2"
        assert config.analyzerType == "standard"

    def test_empty_schema_id_rejected(self):
        with pytest.raises(ValidationError):
            KeywordConfigInput(schemaId="")


class TestVectorConfigInput:
    """Tests for VectorConfigInput model."""

    def test_valid_vector_config(self):
        config = VectorConfigInput(
            dimensions=1024,
            similarityMetric="cosine",
            modality="video",
        )
        assert config.dimensions == 1024
        assert config.similarityMetric == "cosine"
        assert config.modality == "video"
        assert config.modelId is None
        assert config.modelVersion is None

    def test_valid_vector_config_with_optionals(self):
        config = VectorConfigInput(
            dimensions=512,
            similarityMetric="l2",
            modality="image",
            modelId="model-abc",
            modelVersion="1.0",
        )
        assert config.modelId == "model-abc"
        assert config.modelVersion == "1.0"

    def test_dimensions_below_minimum_rejected(self):
        """Dimensions outside 1–4096."""
        with pytest.raises(ValidationError) as exc_info:
            VectorConfigInput(
                dimensions=0,
                similarityMetric="cosine",
                modality="video",
            )
        assert "dimensions" in str(exc_info.value)

    def test_dimensions_above_maximum_rejected(self):
        """Dimensions outside 1–4096."""
        with pytest.raises(ValidationError) as exc_info:
            VectorConfigInput(
                dimensions=4097,
                similarityMetric="cosine",
                modality="video",
            )
        assert "dimensions" in str(exc_info.value)

    def test_dimensions_at_boundaries(self):
        """Boundary values 1 and 4096 are valid."""
        low = VectorConfigInput(dimensions=1, similarityMetric="cosine", modality="text")
        assert low.dimensions == 1

        high = VectorConfigInput(dimensions=4096, similarityMetric="l2", modality="audio")
        assert high.dimensions == 4096

    def test_invalid_similarity_metric_rejected(self):
        with pytest.raises(ValidationError):
            VectorConfigInput(
                dimensions=256,
                similarityMetric="invalid_metric",
                modality="video",
            )

    def test_invalid_modality_rejected(self):
        with pytest.raises(ValidationError):
            VectorConfigInput(
                dimensions=256,
                similarityMetric="cosine",
                modality="unknown",
            )


class TestCreateSearchIndexRequest:
    """Tests for CreateSearchIndexRequest model."""

    def test_valid_keyword_creation(self):
        """Valid keyword request passes validation."""
        req = CreateSearchIndexRequest(
            name="My Keyword Index",
            indexType="keyword",
            storageBackend="opensearch",
            keywordConfig={"schemaId": "schema-abc"},
        )
        assert req.name == "My Keyword Index"
        assert req.indexType == "keyword"
        assert req.keywordConfig.schemaId == "schema-abc"

    def test_valid_vector_creation(self):
        """Valid vector request passes validation."""
        req = CreateSearchIndexRequest(
            name="My Vector Index",
            indexType="vector",
            storageBackend="s3_vector",
            vectorConfig={
                "dimensions": 1024,
                "similarityMetric": "cosine",
                "modality": "video",
            },
        )
        assert req.indexType == "vector"
        assert req.vectorConfig.dimensions == 1024

    def test_keyword_missing_keyword_config_rejected(self):
        """Keyword without keywordConfig.schemaId."""
        with pytest.raises(ValidationError, match="keywordConfig with schemaId is required"):
            CreateSearchIndexRequest(
                name="Bad Keyword Index",
                indexType="keyword",
                storageBackend="opensearch",
            )

    def test_keyword_with_null_keyword_config_rejected(self):
        """Keyword with explicit None keywordConfig."""
        with pytest.raises(ValidationError, match="keywordConfig with schemaId is required"):
            CreateSearchIndexRequest(
                name="Bad Keyword Index",
                indexType="keyword",
                storageBackend="opensearch",
                keywordConfig=None,
            )

    def test_vector_missing_vector_config_rejected(self):
        """Vector without vectorConfig."""
        with pytest.raises(ValidationError, match="vectorConfig is required"):
            CreateSearchIndexRequest(
                name="Bad Vector Index",
                indexType="vector",
                storageBackend="opensearch",
            )

    def test_vector_missing_dimensions_rejected(self):
        """Vector without dimensions."""
        with pytest.raises(ValidationError):
            CreateSearchIndexRequest(
                name="Bad Vector Index",
                indexType="vector",
                storageBackend="opensearch",
                vectorConfig={
                    "similarityMetric": "cosine",
                    "modality": "video",
                },
            )

    def test_vector_missing_similarity_metric_rejected(self):
        """Vector without similarityMetric."""
        with pytest.raises(ValidationError):
            CreateSearchIndexRequest(
                name="Bad Vector Index",
                indexType="vector",
                storageBackend="opensearch",
                vectorConfig={
                    "dimensions": 512,
                    "modality": "video",
                },
            )

    def test_vector_missing_modality_rejected(self):
        """Vector without modality."""
        with pytest.raises(ValidationError):
            CreateSearchIndexRequest(
                name="Bad Vector Index",
                indexType="vector",
                storageBackend="opensearch",
                vectorConfig={
                    "dimensions": 512,
                    "similarityMetric": "cosine",
                },
            )

    def test_vector_dimensions_out_of_range_rejected(self):
        """Dimensions outside 1–4096."""
        with pytest.raises(ValidationError):
            CreateSearchIndexRequest(
                name="Bad Vector Index",
                indexType="vector",
                storageBackend="opensearch",
                vectorConfig={
                    "dimensions": 5000,
                    "similarityMetric": "cosine",
                    "modality": "video",
                },
            )

    def test_name_too_short_rejected(self):
        with pytest.raises(ValidationError):
            CreateSearchIndexRequest(
                name="ab",
                indexType="keyword",
                storageBackend="opensearch",
                keywordConfig={"schemaId": "schema-abc"},
            )

    def test_name_too_long_rejected(self):
        with pytest.raises(ValidationError):
            CreateSearchIndexRequest(
                name="x" * 201,
                indexType="keyword",
                storageBackend="opensearch",
                keywordConfig={"schemaId": "schema-abc"},
            )


class TestUpdateSearchIndexRequest:
    """Tests for UpdateSearchIndexRequest model."""

    def test_valid_update(self):
        req = UpdateSearchIndexRequest(name="Updated Name", version=1)
        assert req.name == "Updated Name"
        assert req.version == 1

    def test_version_required(self):
        with pytest.raises(ValidationError):
            UpdateSearchIndexRequest(name="Updated Name")

    def test_version_must_be_positive(self):
        with pytest.raises(ValidationError):
            UpdateSearchIndexRequest(name="Updated Name", version=0)

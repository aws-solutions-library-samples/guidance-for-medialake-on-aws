"""The Bedrock knowledge-base gateway: request shapes and the never-raises retrieve.

Shapes are pinned against what the Bedrock user guide documents for a MANAGED
knowledge base with a custom multimodal embedding model, so a refactor that quietly
drops ``supplementalDataStorageConfiguration`` or uses ``vectorSearchConfiguration``
fails here rather than at the first CreateKnowledgeBase in a real account.

"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from domain.search_provider import (
    PROVIDER_BEDROCK_MANAGED_KB,
    KbRerankMode,
    SearchProvider,
    SegmentationMethod,
    SegmentationSettings,
)
from infra import bedrock_kb_gateway as gw


def _provider(**overrides) -> SearchProvider:
    base = {
        "tenant_id": "t-1",
        "provider_id": "prov-1",
        "kind": PROVIDER_BEDROCK_MANAGED_KB,
        "name": "Marengo KB",
        "region": "us-east-1",
    }
    base.update(overrides)
    return SearchProvider(**base)


_SPEC = gw.KnowledgeBaseSpec(
    service_role_arn="arn:aws:iam::123456789012:role/ml2-dev-search-kb-service-role",
    source_bucket="ml2-dev-derived-1234567-us-east-1",
    supplemental_bucket="ml2-dev-search-kb-supplemental-1234567-us-east-1",
    mirror_bucket="ml2-dev-search-kb-source-1234567-us-east-1",
    account_id="123456789012",
    deployment="ml2-dev",
    kb_name="ml2-dev-kb-t-1",
)


class TestCreateKnowledgeBaseShape:
    def _call(self, provider=None):
        client = MagicMock()
        client.create_knowledge_base.return_value = {
            "knowledgeBase": {
                "knowledgeBaseId": "KB1",
                "knowledgeBaseArn": "arn:aws:bedrock:us-east-1:123456789012:knowledge-base/KB1",
                "status": "CREATING",
            }
        }
        out = gw.KnowledgeBaseAdmin(client).create_knowledge_base(provider or _provider(), _SPEC)
        return out, client.create_knowledge_base.call_args.kwargs

    def test_returns_the_ids(self):
        out, _ = self._call()
        assert out == {
            "knowledge_base_id": "KB1",
            "knowledge_base_arn": "arn:aws:bedrock:us-east-1:123456789012:knowledge-base/KB1",
            "status": "CREATING",
        }

    def test_it_is_a_managed_kb_with_marengo_as_a_custom_multimodal_model(self):
        _, kwargs = self._call()
        cfg = kwargs["knowledgeBaseConfiguration"]
        assert cfg["type"] == "MANAGED"
        managed = cfg["managedKnowledgeBaseConfiguration"]
        assert managed["embeddingModelType"] == "CUSTOM"
        assert managed["embeddingModelArn"] == (
            "arn:aws:bedrock:us-east-1::foundation-model/twelvelabs.marengo-embed-3-0-v1:0"
        )
        bedrock_cfg = managed["embeddingModelConfiguration"]["bedrockEmbeddingModelConfiguration"]
        assert bedrock_cfg["embeddingDataType"] == "FLOAT32"
        # No `dimensions`: Marengo's 512 is fixed by the model and Bedrock rejects it.
        assert "dimensions" not in bedrock_cfg

    def test_supplemental_storage_is_required_and_is_not_the_source_bucket(self):
        _, kwargs = self._call()
        managed = kwargs["knowledgeBaseConfiguration"]["managedKnowledgeBaseConfiguration"]
        locations = managed["supplementalDataStorageConfiguration"]["storageLocations"]
        assert locations == [
            {"type": "S3", "s3Location": {"uri": f"s3://{_SPEC.supplemental_bucket}"}}
        ]
        assert _SPEC.supplemental_bucket != _SPEC.source_bucket

    def test_segmentation_defaults_are_dynamic_4s_for_both_modalities(self):
        _, kwargs = self._call()
        managed = kwargs["knowledgeBaseConfiguration"]["managedKnowledgeBaseConfiguration"]
        model_cfg = managed["embeddingModelConfiguration"]["bedrockEmbeddingModelConfiguration"][
            "modelConfiguration"
        ]
        assert model_cfg["version"] == "1"
        assert model_cfg["audio"] == {
            "segmentation": {"method": "dynamic", "dynamic": {"minDurationSec": 4}}
        }
        assert model_cfg["video"] == {
            "segmentation": {"method": "dynamic", "dynamic": {"minDurationSec": 4}}
        }

    def test_fixed_segmentation_uses_duration_sec(self):
        _, kwargs = self._call(
            _provider(video_segmentation=SegmentationSettings(SegmentationMethod.FIXED, 6))
        )
        managed = kwargs["knowledgeBaseConfiguration"]["managedKnowledgeBaseConfiguration"]
        model_cfg = managed["embeddingModelConfiguration"]["bedrockEmbeddingModelConfiguration"][
            "modelConfiguration"
        ]
        assert model_cfg["video"] == {
            "segmentation": {"method": "fixed", "fixed": {"durationSec": 6}}
        }

    def test_it_is_tagged_for_the_sweeper_and_passes_the_service_role(self):
        _, kwargs = self._call()
        assert kwargs["roleArn"] == _SPEC.service_role_arn
        assert kwargs["tags"][gw.DEPLOYMENT_TAG_KEY] == "ml2-dev"
        assert kwargs["tags"][gw.TENANT_TAG_KEY] == "t-1"
        assert kwargs["name"] == "ml2-dev-kb-t-1"


class TestCreateDataSourceShape:
    def _call(self, provider=None):
        client = MagicMock()
        client.create_data_source.return_value = {
            "dataSource": {"dataSourceId": "DS1", "status": "AVAILABLE"}
        }
        out = gw.KnowledgeBaseAdmin(client).create_data_source(
            provider or _provider(), _SPEC, "KB1"
        )
        return out, client.create_data_source.call_args.kwargs

    def test_it_is_a_managed_connector_over_the_mirrored_prefix(self):
        """The connector filters by PREFIX only (patterns were inert live), so the data
        source reads the worker's proxy mirror in the supplemental bucket, not Derived."""
        out, kwargs = self._call()
        assert out["data_source_id"] == "DS1"
        assert kwargs["knowledgeBaseId"] == "KB1"
        assert kwargs["dataDeletionPolicy"] == "DELETE"
        cfg = kwargs["dataSourceConfiguration"]
        assert cfg["type"] == "MANAGED_KNOWLEDGE_BASE_CONNECTOR"
        params = cfg["managedKnowledgeBaseConnectorConfiguration"]["connectorParameters"]
        assert params["type"] == "S3"
        assert params["connectionConfiguration"] == {
            "bucketName": _SPEC.mirror_bucket,
            "bucketOwnerAccountId": "123456789012",
        }
        # Bedrock refuses a data source in the supplemental bucket.
        assert _SPEC.mirror_bucket != _SPEC.supplemental_bucket

    def test_it_parses_with_multimodal_embeddings(self):
        """The default (text) parsing "indexes" media as empty documents and Retrieve
        returns nothing, while the job reports COMPLETE — seen live."""
        _, kwargs = self._call()
        assert kwargs["vectorIngestionConfiguration"] == {
            "parsingConfiguration": {"parsingStrategy": "MULTI_MODAL_EMBEDDINGS"}
        }

    def test_the_tenant_mirror_prefix_is_the_only_filter(self):
        _, kwargs = self._call()
        params = kwargs["dataSourceConfiguration"]["managedKnowledgeBaseConnectorConfiguration"][
            "connectorParameters"
        ]
        assert params["filterConfiguration"] == {"inclusionPrefixes": ["kb-source/t-1/"]}

    def test_mirror_keys_keep_the_asset_representation_spine(self):
        """So the retrieval join reads the asset id from the key exactly as for Derived."""
        assert gw.kb_source_key("t-1", "a1", "rep-1", "proxy.mp4") == (
            "kb-source/t-1/assets/a1/representations/rep-1/proxy.mp4"
        )


class TestIngestionAndDelete:
    def test_ingestion_job_statistics_are_summed(self):
        client = MagicMock()
        started = datetime(2026, 9, 17, tzinfo=UTC)
        client.get_ingestion_job.return_value = {
            "ingestionJob": {
                "ingestionJobId": "JOB1",
                "status": "COMPLETE",
                "startedAt": started,
                "updatedAt": started,
                "statistics": {
                    "numberOfNewDocumentsIndexed": 10,
                    "numberOfModifiedDocumentsIndexed": 2,
                    "numberOfDocumentsFailed": 1,
                },
            }
        }
        job = gw.KnowledgeBaseAdmin(client).describe_ingestion_job("KB1", "DS1", "JOB1")
        assert job["status"] == "COMPLETE"
        assert job["documents_indexed"] == 12
        assert job["documents_failed"] == 1
        assert job["started_at"] == started.isoformat()

    def test_deletes_report_already_gone_and_propagate_other_errors(self):
        client = MagicMock()
        client.delete_data_source.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException", "Message": "x"}}, "DeleteDataSource"
        )
        assert gw.KnowledgeBaseAdmin(client).delete_data_source("KB1", "DS1") is False
        client.delete_knowledge_base.side_effect = ClientError(
            {"Error": {"Code": "ConflictException", "Message": "ds attached"}},
            "DeleteKnowledgeBase",
        )
        with pytest.raises(ClientError):
            gw.KnowledgeBaseAdmin(client).delete_knowledge_base("KB1")


class TestRetrieve:
    """Never raises; uses managedSearchConfiguration; reduces hits to joinable segments."""

    def _response(self):
        return {
            "retrievalResults": [
                {
                    "score": 0.83,
                    "location": {
                        "type": "S3",
                        "s3Location": {
                            "uri": "s3://derived/tenant/t-1/assets/a1/representations/r1/v1/proxy.mp4"
                        },
                    },
                    "content": {"type": "VIDEO", "video": {"s3Uri": "s3://derived/.../proxy.mp4"}},
                    "metadata": {
                        "_file_type": "VIDEO",
                        "_media_start_time_ms": "74000",
                        "_media_end_time_ms": 81000,
                        "x-amz-bedrock-kb-document-id": "doc-1",
                    },
                },
                {
                    # An image returned inline, with no S3 location: unjoinable, dropped.
                    "score": 0.5,
                    "content": {"type": "IMAGE", "byteContent": "data:image/png;base64,AAAA"},
                    "metadata": {"_file_type": "IMAGE"},
                },
                {
                    "score": 0.4,
                    "content": {
                        "type": "AUDIO",
                        "audio": {
                            "s3Uri": "s3://derived/tenant/t-1/assets/a2/representations/r2/v1/proxy.mp3"
                        },
                    },
                    "metadata": {"_file_type": "AUDIO", "_media_start_time_ms": 0},
                },
            ]
        }

    def test_uses_managed_search_configuration_and_no_rerank_by_default(self):
        client = MagicMock()
        client.retrieve.return_value = self._response()
        out = gw.retrieve(
            knowledge_base_id="KB1", query_text="penalty kick", number_of_results=20, client=client
        )
        assert out.ok
        kwargs = client.retrieve.call_args.kwargs
        assert kwargs["knowledgeBaseId"] == "KB1"
        assert kwargs["retrievalQuery"] == {"text": "penalty kick"}
        cfg = kwargs["retrievalConfiguration"]
        assert "vectorSearchConfiguration" not in cfg
        assert cfg["managedSearchConfiguration"]["numberOfResults"] == 20
        assert cfg["managedSearchConfiguration"]["rerankingModelType"] == "NONE"

    def test_segments_are_reduced_and_unjoinable_hits_dropped(self):
        client = MagicMock()
        client.retrieve.return_value = self._response()
        out = gw.retrieve(
            knowledge_base_id="KB1", query_text="q", number_of_results=20, client=client
        )
        assert len(out.segments) == 2
        video, audio = out.segments
        assert video.s3_uri.endswith("/a1/representations/r1/v1/proxy.mp4")
        assert video.file_type == "VIDEO"
        assert video.start_ms == 74000 and video.end_ms == 81000
        assert video.start_seconds == 74.0 and video.end_seconds == 81.0
        assert video.score == pytest.approx(0.83)
        assert video.document_id == "doc-1"
        # Audio location fell back to content.audio.s3Uri; no end time → None.
        assert audio.file_type == "AUDIO" and audio.end_ms is None

    def test_modality_filter_uses_the_file_type_metadata(self):
        client = MagicMock()
        client.retrieve.return_value = {"retrievalResults": []}
        gw.retrieve(
            knowledge_base_id="KB1",
            query_text="q",
            number_of_results=5,
            file_types=("VIDEO",),
            client=client,
        )
        cfg = client.retrieve.call_args.kwargs["retrievalConfiguration"][
            "managedSearchConfiguration"
        ]
        assert cfg["filter"] == {"equals": {"key": "_file_type", "value": "VIDEO"}}
        gw.retrieve(
            knowledge_base_id="KB1",
            query_text="q",
            number_of_results=5,
            file_types=("VIDEO", "AUDIO"),
            client=client,
        )
        cfg = client.retrieve.call_args.kwargs["retrievalConfiguration"][
            "managedSearchConfiguration"
        ]
        assert cfg["filter"] == {"in": {"key": "_file_type", "value": ["VIDEO", "AUDIO"]}}

    def test_cohere_rerank_is_a_custom_bedrock_reranking_model(self):
        client = MagicMock()
        client.retrieve.return_value = {"retrievalResults": []}
        gw.retrieve(
            knowledge_base_id="KB1",
            query_text="q",
            number_of_results=5,
            rerank=KbRerankMode.COHERE_RERANK_3_5,
            region="us-east-1",
            client=client,
        )
        cfg = client.retrieve.call_args.kwargs["retrievalConfiguration"][
            "managedSearchConfiguration"
        ]
        assert cfg["rerankingModelType"] == "CUSTOM"
        model_arn = cfg["rerankingConfiguration"]["bedrockRerankingConfiguration"][
            "modelConfiguration"
        ]["modelArn"]
        assert model_arn == "arn:aws:bedrock:us-east-1::foundation-model/cohere.rerank-v3-5:0"

    def test_depth_is_clamped_to_bedrocks_ceiling(self):
        client = MagicMock()
        client.retrieve.return_value = {"retrievalResults": []}
        gw.retrieve(knowledge_base_id="KB1", query_text="q", number_of_results=500, client=client)
        cfg = client.retrieve.call_args.kwargs["retrievalConfiguration"][
            "managedSearchConfiguration"
        ]
        assert cfg["numberOfResults"] == 100

    def test_blank_query_is_an_empty_ok_without_a_call(self):
        client = MagicMock()
        out = gw.retrieve(
            knowledge_base_id="KB1", query_text="   ", number_of_results=5, client=client
        )
        assert out.ok and out.segments == ()
        client.retrieve.assert_not_called()

    def test_a_client_error_is_an_outcome_not_an_exception(self):
        client = MagicMock()
        client.retrieve.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "Retrieve"
        )
        out = gw.retrieve(
            knowledge_base_id="KB1", query_text="q", number_of_results=5, client=client
        )
        assert not out.ok
        assert out.error == "ThrottlingException"
        assert out.segments == ()

    def test_an_unreachable_endpoint_is_an_outcome_not_an_exception(self):
        client = MagicMock()
        client.retrieve.side_effect = EndpointConnectionError(endpoint_url="https://x")
        out = gw.retrieve(
            knowledge_base_id="KB1", query_text="q", number_of_results=5, client=client
        )
        assert not out.ok
        assert out.error == "EndpointConnectionError"


class TestConstantsParity:
    def test_model_id_matches_the_cdk_constant(self):
        from pathlib import Path

        cdk = (
            Path(__file__).resolve().parents[4] / "infra" / "constants" / "_services" / "search.py"
        ).read_text()
        assert f'EMBEDDING_MODEL_ID = "{gw.EMBEDDING_MODEL_ID}"' in cdk

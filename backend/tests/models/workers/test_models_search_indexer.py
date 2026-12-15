"""Unit tests for Models Search Indexer — DynamoDB Streams → OpenSearch models-0001.

Tests the models_search_indexer worker that syncs DynamoDB Streams events to the
``models-0001`` OpenSearch index. Covers ALIAS# and PROVIDER_MODEL# indexing
(INSERT/MODIFY), REMOVE deletion, tenant-scoped document ids, capability
derivation, SK prefix filtering, batch failure reporting, and tenant isolation.

"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Helpers — build DynamoDB Streams event records
# ---------------------------------------------------------------------------


def _ddb_s(value: str) -> dict:
    return {"S": value}


def _ddb_n(value: int) -> dict:
    return {"N": str(value)}


def _ddb_bool(value: bool) -> dict:
    return {"BOOL": value}


def _ddb_list(values: list[str]) -> dict:
    return {"L": [{"S": v} for v in values]}


def _alias_keys(tenant_id: str = "t-100", alias_id: str = "media-analysis-default") -> dict:
    return {
        "PK": _ddb_s(f"TENANT#{tenant_id}"),
        "SK": _ddb_s(f"ALIAS#{alias_id}"),
    }


def _alias_new_image(
    tenant_id: str = "t-100",
    alias_id: str = "media-analysis-default",
    display_name: str = "Media Analysis Default",
    description: str = "Default alias for media analysis",
    status: str = "active",
    capability: str = "chat",
    tags: list[str] | None = None,
) -> dict:
    """Build a DynamoDB NewImage for an alias record (camelCase attributes)."""
    if tags is None:
        tags = ["general"]
    return {
        **_alias_keys(tenant_id, alias_id),
        "tenantId": _ddb_s(tenant_id),
        "aliasId": _ddb_s(alias_id),
        "displayName": _ddb_s(display_name),
        "description": _ddb_s(description),
        "status": _ddb_s(status),
        "capability": _ddb_s(capability),
        "tags": _ddb_list(tags),
        "enabled": _ddb_bool(True),
        "routes": {"L": [{"M": {}}]},
        "createdBy": _ddb_s("user-1"),
        "createdAt": _ddb_s("2025-01-01T00:00:00Z"),
        "updatedAt": _ddb_s("2025-01-01T00:00:00Z"),
        "version": _ddb_n(1),
    }


def _pm_keys(
    tenant_id: str = "t-100",
    provider_id: str = "bedrock",
    provider_model_id: str = "anthropic.claude-3-haiku",
) -> dict:
    return {
        "PK": _ddb_s(f"TENANT#{tenant_id}"),
        "SK": _ddb_s(f"PROVIDER_MODEL#{provider_id}#{provider_model_id}"),
    }


def _pm_new_image(
    tenant_id: str = "t-100",
    provider_id: str = "bedrock",
    provider_model_id: str = "anthropic.claude-3-haiku",
    model_name: str = "Claude 3 Haiku",
    input_modalities: list[str] | None = None,
    output_modalities: list[str] | None = None,
    status: str = "active",
    streaming: bool = True,
) -> dict:
    """Build a DynamoDB NewImage for a synced provider-model record."""
    if input_modalities is None:
        input_modalities = ["TEXT", "IMAGE"]
    if output_modalities is None:
        output_modalities = ["TEXT"]
    return {
        **_pm_keys(tenant_id, provider_id, provider_model_id),
        "tenantId": _ddb_s(tenant_id),
        "providerId": _ddb_s(provider_id),
        "providerModelId": _ddb_s(provider_model_id),
        "modelName": _ddb_s(model_name),
        "providerName": _ddb_s("Anthropic"),
        "region": _ddb_s("us-east-1"),
        "inputModalities": _ddb_list(input_modalities),
        "outputModalities": _ddb_list(output_modalities),
        "responseStreamingSupported": _ddb_bool(streaming),
        "inferenceTypesSupported": _ddb_list(["ON_DEMAND"]),
        "status": _ddb_s(status),
        "lastSyncedAt": _ddb_s("2026-01-01T00:00:00Z"),
    }


def _make_record(
    event_name: str,
    keys: dict,
    new_image: dict | None = None,
    event_id: str = "evt-1",
) -> dict:
    dynamodb: dict = {"Keys": keys}
    if new_image is not None:
        dynamodb["NewImage"] = new_image
    return {"eventName": event_name, "eventID": event_id, "dynamodb": dynamodb}


def _make_event(records: list[dict]) -> dict:
    return {"Records": records}


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

_HANDLER_MODULE = "models.workers.models_search_indexer.handler"


class TestAliasIndexing:
    """ALIAS# INSERT/MODIFY → index document."""

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_insert_indexes_alias_with_tenant_scoped_id(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record("INSERT", _alias_keys(), new_image=_alias_new_image())
        result = handler(_make_event([record]), MagicMock())

        mock_client.index.assert_called_once()
        call_kwargs = mock_client.index.call_args
        assert call_kwargs.kwargs["index"] == "models-0001"
        # Tenant-scoped doc id — a bare aliasId would let two tenants with the
        # same alias id overwrite each other's documents.
        assert call_kwargs.kwargs["id"] == "t-100#ALIAS#media-analysis-default"
        doc = call_kwargs.kwargs["body"]
        assert doc["entity_type"] == "alias"
        assert doc["id"] == "media-analysis-default"
        assert doc["name"] == "Media Analysis Default"
        assert doc["status"] == "active"
        assert doc["capabilities"] == ["chat"]
        assert doc["route_count"] == 1
        assert result["batchItemFailures"] == []

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_index_issues_no_delete(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record("MODIFY", _alias_keys(), new_image=_alias_new_image())
        handler(_make_event([record]), MagicMock())

        mock_client.index.assert_called_once()
        mock_client.delete.assert_not_called()

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_modify_reindexes_alias(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        new_image = _alias_new_image(status="deprecated", display_name="Updated Alias")
        record = _make_record("MODIFY", _alias_keys(), new_image=new_image)
        result = handler(_make_event([record]), MagicMock())

        doc = mock_client.index.call_args.kwargs["body"]
        assert doc["status"] == "deprecated"
        assert doc["name"] == "Updated Alias"
        assert result["batchItemFailures"] == []


class TestProviderModelIndexing:
    """Validates: PROVIDER_MODEL# records are indexed with entity_type discrimination."""

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_insert_indexes_provider_model(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record("INSERT", _pm_keys(), new_image=_pm_new_image())
        result = handler(_make_event([record]), MagicMock())

        mock_client.index.assert_called_once()
        call_kwargs = mock_client.index.call_args
        assert call_kwargs.kwargs["id"] == "t-100#PROVIDER_MODEL#bedrock#anthropic.claude-3-haiku"
        doc = call_kwargs.kwargs["body"]
        assert doc["entity_type"] == "provider_model"
        assert doc["id"] == "bedrock/anthropic.claude-3-haiku"
        assert doc["name"] == "Claude 3 Haiku"
        assert doc["provider_id"] == "bedrock"
        assert doc["provider_model_id"] == "anthropic.claude-3-haiku"
        # Modalities are lowercased at index time (bedrock syncs uppercase).
        assert doc["input_modalities"] == ["text", "image"]
        assert doc["output_modalities"] == ["text"]
        assert doc["streaming"] is True
        assert doc["last_synced_at"] == "2026-01-01T00:00:00Z"
        assert doc["updated_at"] == "2026-01-01T00:00:00Z"
        mock_client.delete.assert_not_called()
        assert result["batchItemFailures"] == []

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_projects_unsupported_reason(self, mock_get_client):
        """A not-invocable model's reason reaches the index; an invocable one is null.

        Without it the grid (which reads the index) showed ElevenLabs voice
        changer / voice design / realtime models as plain Active.
        """
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        image = _pm_new_image(provider_id="elevenlabs", provider_model_id="eleven_ttv_v3")
        image["unsupportedReason"] = _ddb_s("voice design is not supported yet")
        handler(
            _make_event([_make_record("INSERT", _pm_keys(), new_image=image)]),
            MagicMock(),
        )
        assert (
            mock_client.index.call_args.kwargs["body"]["unsupported_reason"]
            == "voice design is not supported yet"
        )

        handler(
            _make_event([_make_record("MODIFY", _pm_keys(), new_image=_pm_new_image())]),
            MagicMock(),
        )
        assert mock_client.index.call_args.kwargs["body"]["unsupported_reason"] is None

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_derives_chat_capability_for_text_to_text(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record(
            "INSERT",
            _pm_keys(),
            new_image=_pm_new_image(input_modalities=["TEXT"], output_modalities=["TEXT"]),
        )
        handler(_make_event([record]), MagicMock())

        doc = mock_client.index.call_args.kwargs["body"]
        assert doc["capabilities"] == ["chat"]

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_derives_transcribe_capability_for_audio_to_text(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record(
            "INSERT",
            _pm_keys(provider_id="fal", provider_model_id="fal-ai/wizper"),
            new_image=_pm_new_image(
                provider_id="fal",
                provider_model_id="fal-ai/wizper",
                model_name="Wizper",
                input_modalities=["audio"],
                output_modalities=["text"],
                streaming=False,
            ),
        )
        handler(_make_event([record]), MagicMock())

        doc = mock_client.index.call_args.kwargs["body"]
        assert doc["capabilities"] == ["transcribe"]

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_derives_embed_capability_for_embedding_output(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record(
            "INSERT",
            _pm_keys(provider_model_id="amazon.titan-embed-text-v2"),
            new_image=_pm_new_image(
                provider_model_id="amazon.titan-embed-text-v2",
                model_name="Titan Embeddings",
                input_modalities=["TEXT"],
                output_modalities=["EMBEDDING"],
                streaming=False,
            ),
        )
        handler(_make_event([record]), MagicMock())

        doc = mock_client.index.call_args.kwargs["body"]
        assert doc["capabilities"] == ["embed"]


def _audioshake_image(
    provider_model_id: str = "multi_voice",
    output_modalities: list[str] | None = None,
    input_modalities: list[str] | None = None,
) -> dict:
    """A synced AudioShake row as DynamoDB stores it: access, details and a spec."""
    image = _pm_new_image(
        provider_id="audioshake",
        provider_model_id=provider_model_id,
        model_name="Multi Voice",
        input_modalities=input_modalities or ["audio", "video"],
        output_modalities=output_modalities or ["audio"],
        streaming=False,
    )
    image.update(
        {
            "access": _ddb_s("request_access"),
            "category": _ddb_s("speechSeparation"),
            "description": _ddb_s("One track per speaker."),
            "creditsPerMinute": {"N": "0.1"},
            "audioAnalysis": {
                "M": {
                    "modelVersion": _ddb_s("unversioned"),
                    "maxDurationSeconds": _ddb_n(5400),
                    "outputFormats": _ddb_list(["wav", "mp3"]),
                    "supportedLanguages": _ddb_list(["en", "fr"]),
                    "mode": _ddb_s("audio-separate"),
                }
            },
        }
    )
    return image


class TestProviderAccessAndDetails:
    """The AudioShake availability and detail fields reach the index the grid reads."""

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_projects_access_and_provider_details(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record(
            "INSERT", _pm_keys(provider_id="audioshake"), new_image=_audioshake_image()
        )
        handler(_make_event([record]), MagicMock())

        doc = mock_client.index.call_args.kwargs["body"]
        assert doc["access"] == "request_access"
        assert doc["category"] == "speechSeparation"
        assert doc["description"] == "One track per speaker."
        # DynamoDB numbers deserialize as Decimal; the float mapping gets a float.
        assert doc["credits_per_minute"] == 0.1
        assert isinstance(doc["credits_per_minute"], float)
        # Lifted flat out of the audioAnalysis spec.
        assert doc["max_duration_seconds"] == 5400.0
        assert doc["output_formats"] == ["wav", "mp3"]
        assert doc["supported_languages"] == ["en", "fr"]

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_a_row_without_them_reads_as_enabled_with_nulls(self, mock_get_client):
        """Absent access is written as `enabled`; absent details as null, so a reindex
        clears a value the provider stopped publishing."""
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        handler(
            _make_event([_make_record("INSERT", _pm_keys(), new_image=_pm_new_image())]),
            MagicMock(),
        )

        doc = mock_client.index.call_args.kwargs["body"]
        assert doc["access"] == "enabled"
        assert doc["description"] == ""
        for field in (
            "category",
            "credits_per_minute",
            "max_duration_seconds",
            "output_formats",
            "supported_languages",
        ):
            assert doc[field] is None, field

    @pytest.mark.parametrize(
        ("output_modalities", "input_modalities", "expected"),
        [
            # A stem model returns audio files but generates nothing: no `audio`, and no
            # `chat` fallback either — its contract is declared, not under-described.
            (["audio"], ["audio", "video"], []),
            (["metadata"], ["audio", "video"], []),
            # Lyric transcription stays speech-to-text.
            (["text"], ["audio", "video"], ["transcribe"]),
            # Alignment takes a transcript as text but cannot follow a prompt.
            (["text"], ["audio", "video", "text"], ["transcribe"]),
        ],
    )
    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_audio_analysis_rows_derive_no_generative_audio_or_chat(
        self, mock_get_client, output_modalities, input_modalities, expected
    ):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        image = _audioshake_image(
            output_modalities=output_modalities, input_modalities=input_modalities
        )
        handler(
            _make_event([_make_record("INSERT", _pm_keys(provider_id="audioshake"), image)]),
            MagicMock(),
        )

        assert mock_client.index.call_args.kwargs["body"]["capabilities"] == expected

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_the_same_modalities_without_the_spec_keep_audio(self, mock_get_client):
        """The rule keys off the declared spec, not the provider: ElevenLabs TTS stays."""
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        image = _pm_new_image(input_modalities=["text"], output_modalities=["audio"])
        handler(_make_event([_make_record("INSERT", _pm_keys(), image)]), MagicMock())

        assert mock_client.index.call_args.kwargs["body"]["capabilities"] == ["audio"]


class TestRemove:
    """REMOVE → delete document."""

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_remove_deletes_only_the_tenant_scoped_alias_doc(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record("REMOVE", _alias_keys(alias_id="old-alias"))
        result = handler(_make_event([record]), MagicMock())

        mock_client.delete.assert_called_once_with(
            index="models-0001", id="t-100#ALIAS#old-alias", ignore=[404]
        )
        assert result["batchItemFailures"] == []

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_remove_deletes_provider_model(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record("REMOVE", _pm_keys())
        result = handler(_make_event([record]), MagicMock())

        mock_client.delete.assert_called_once_with(
            index="models-0001",
            id="t-100#PROVIDER_MODEL#bedrock#anthropic.claude-3-haiku",
            ignore=[404],
        )
        assert result["batchItemFailures"] == []


class TestSkPrefixFiltering:
    """Non-indexed SK prefixes are skipped."""

    @pytest.mark.parametrize(
        "sk_prefix",
        [
            "PROVIDER#bedrock",
            "MODEL#some-model",
            "MODEL_POLICY",
            "BUDGET_CONFIG",
            "PRICE_HISTORY#bedrock#claude-3#2026-01-01T00:00:00Z",
        ],
    )
    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_skips_non_indexed_sk_prefix(self, mock_get_client, sk_prefix):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        keys = {"PK": _ddb_s("TENANT#t-100"), "SK": _ddb_s(sk_prefix)}
        new_image = {"PK": _ddb_s("TENANT#t-100"), "SK": _ddb_s(sk_prefix)}
        record = _make_record("INSERT", keys, new_image=new_image)

        result = handler(_make_event([record]), MagicMock())

        mock_client.index.assert_not_called()
        mock_client.delete.assert_not_called()
        assert result["batchItemFailures"] == []


class TestBatchFailures:
    """Partial batch failures reported."""

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_processing_failure_reports_item_identifier(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.index.side_effect = Exception("OpenSearch unavailable")

        record = _make_record(
            "INSERT", _alias_keys(), new_image=_alias_new_image(), event_id="evt-fail-1"
        )
        result = handler(_make_event([record]), MagicMock())

        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "evt-fail-1"

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_partial_failure_continues_processing(self, mock_get_client):
        """First record fails, second succeeds — only first in failures."""
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.index.side_effect = [Exception("OS down"), None]

        r1 = _make_record(
            "INSERT",
            _alias_keys(alias_id="a-1"),
            new_image=_alias_new_image(alias_id="a-1"),
            event_id="evt-1",
        )
        r2 = _make_record(
            "INSERT",
            _alias_keys(alias_id="a-2"),
            new_image=_alias_new_image(alias_id="a-2"),
            event_id="evt-2",
        )

        result = handler(_make_event([r1, r2]), MagicMock())

        assert mock_client.index.call_count == 2
        assert len(result["batchItemFailures"]) == 1
        assert result["batchItemFailures"][0]["itemIdentifier"] == "evt-1"

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_empty_records_returns_empty_failures(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        result = handler(_make_event([]), MagicMock())

        assert result == {"batchItemFailures": []}
        mock_client.index.assert_not_called()
        mock_client.delete.assert_not_called()


class TestTenantIsolation:
    """Tenant_id included and doc ids tenant-scoped."""

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_tenant_id_included_in_indexed_document(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        record = _make_record(
            "INSERT",
            _alias_keys(tenant_id="t-tenant-abc"),
            new_image=_alias_new_image(tenant_id="t-tenant-abc"),
        )
        handler(_make_event([record]), MagicMock())

        doc = mock_client.index.call_args.kwargs["body"]
        assert doc["tenant_id"] == "t-tenant-abc"

    @patch(f"{_HANDLER_MODULE}._get_os_client")
    def test_same_alias_id_in_two_tenants_gets_distinct_doc_ids(self, mock_get_client):
        from models.workers.models_search_indexer.handler import handler

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        r1 = _make_record(
            "INSERT",
            _alias_keys(tenant_id="t-1", alias_id="shared"),
            new_image=_alias_new_image(tenant_id="t-1", alias_id="shared"),
            event_id="evt-1",
        )
        r2 = _make_record(
            "INSERT",
            _alias_keys(tenant_id="t-2", alias_id="shared"),
            new_image=_alias_new_image(tenant_id="t-2", alias_id="shared"),
            event_id="evt-2",
        )

        handler(_make_event([r1, r2]), MagicMock())

        doc_ids = {c.kwargs["id"] for c in mock_client.index.call_args_list}
        assert doc_ids == {"t-1#ALIAS#shared", "t-2#ALIAS#shared"}


class TestSearchMappings:
    """The canonical mapping module stays dependency-free and self-consistent."""

    def test_mapping_module_loads_and_covers_document_fields(self):
        from models.workers.models_search_indexer import search_mappings

        assert search_mappings.INDEX_MODELS == "models-0001"
        props = search_mappings.MODELS_MAPPING["mappings"]["properties"]
        # Every field the indexer writes must be explicitly mapped.
        for field in (
            "tenant_id",
            "entity_type",
            "id",
            "name",
            "status",
            "capabilities",
            "provider_id",
            "provider_model_id",
            "input_modalities",
            "output_modalities",
            "streaming",
            "last_synced_at",
            "updated_at",
            "unsupported_reason",
            "access",
            "category",
            "credits_per_minute",
            "max_duration_seconds",
            "output_formats",
            "supported_languages",
        ):
            assert field in props, f"unmapped field: {field}"
        # `id` MUST be keyword — dynamic-mapped text `id` is what 400ed the
        # search client's tie-break sort.
        assert props["id"]["type"] == "keyword"
        assert props["name"]["fields"]["keyword"]["type"] == "keyword"
        # The access filter is a term query, and the rates are fractional (0.1 credits
        # per minute), so each is mapped explicitly rather than left to a dynamic guess.
        for field in ("access", "category", "output_formats", "supported_languages"):
            assert props[field]["type"] == "keyword", field
        for field in ("credits_per_minute", "max_duration_seconds"):
            assert props[field]["type"] == "float", field

    def test_template_body_shape(self):
        from models.workers.models_search_indexer import search_mappings

        body = search_mappings.index_template_body(
            search_mappings.INDEX_MODELS, search_mappings.MODELS_MAPPING
        )
        assert body["index_patterns"] == ["models-0001", "models-0001-*"]
        assert "mappings" in body["template"]
        assert "settings" in body["template"]


def test_provider_model_document_projects_the_hugging_face_spec() -> None:
    """The trust badge and pinned pair reach the index (runtime-models-huggingface 2.7)."""
    from models.workers.models_search_indexer.handler import _to_provider_model_document

    spec = {
        "repo": "black-forest-labs/FLUX.1-schnell",
        "downstream": "fal-ai",
        "mappedId": "fal-ai/flux/schnell",
        "task": "text-to-image",
        "trust": "reviewed",
        "license": "Apache-2.0",
    }
    doc = _to_provider_model_document(
        {
            "tenantId": "t",
            "providerId": "huggingface",
            "providerModelId": "x:fal-ai",
            "huggingface": spec,
        }
    )
    assert doc["hf_repo"] == "black-forest-labs/FLUX.1-schnell"
    assert doc["hf_downstream"] == "fal-ai"
    assert doc["hf_trust"] == "reviewed"
    other = _to_provider_model_document(
        {"tenantId": "t", "providerId": "fal", "providerModelId": "y"}
    )
    assert other["hf_repo"] is None and other["hf_trust"] is None


class TestDeclaredCapabilities:
    """A row's spec declares capabilities no modality pair names (mirrors the TS resolver)."""

    def _doc(self, **extra):
        from models.workers.models_search_indexer.handler import _to_provider_model_document

        item = {
            "tenantId": "default",
            "providerId": "internal",
            "providerModelId": "huggingface/onnx-community/swin#default",
            "inputModalities": ["image"],
            "outputModalities": ["labels"],
            **extra,
        }
        return _to_provider_model_document(item)

    def test_a_vision_row_is_vision_not_chat(self):
        doc = self._doc(vision={"task": "image-classification", "numLabels": 1000})
        assert doc["capabilities"] == ["vision"]

    def test_without_the_spec_the_fallback_still_applies(self):
        assert self._doc()["capabilities"] == ["chat"]

    def test_decision_and_media_embedding_rows(self):
        assert "decide" in self._doc(decision={"options": 2})["capabilities"]
        doc = self._doc(outputModalities=["embedding"], mediaEmbedding={"dim": 512})
        assert doc["capabilities"] == ["embed", "media-embedding"]

    def test_an_upscale_row_is_found_by_the_upscale_facet(self):
        # The SeedVR2 row as catalog-sync writes it: image and video out, plus its spec.
        doc = self._doc(
            inputModalities=["image", "video"],
            outputModalities=["image", "video"],
            upscale={"family": "seedvr2", "tasks": ["video-upscale", "image-upscale"]},
        )
        assert doc["capabilities"] == ["image", "video", "upscale"]

    def test_an_embed_inference_type_is_embed(self):
        doc = self._doc(
            inputModalities=["text"], outputModalities=[], inferenceTypesSupported=["EMBEDDING"]
        )
        assert doc["capabilities"] == ["embed"]

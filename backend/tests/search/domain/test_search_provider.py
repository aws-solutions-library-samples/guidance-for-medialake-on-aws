"""Search provider domain rules: region gating, validation, status derivation."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from domain.search_provider import (
    PROVIDER_BEDROCK_MANAGED_KB,
    SUPPORTED_REGIONS,
    KbRerankMode,
    ProviderResources,
    ProviderStatus,
    SearchProvider,
    SearchProviderError,
    SegmentationMethod,
    SegmentationSettings,
    is_supported_region,
    provider_availability,
    provider_channel_spec,
    require_supported_region,
    status_after_ingestion,
)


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


class TestRegionGating:
    """Where a provider may exist is a Region fact, and the UI needs the reason."""

    @pytest.mark.parametrize("region", ["us-east-1", "eu-west-1"])
    def test_supported_regions_are_accepted(self, region):
        assert is_supported_region(region)
        require_supported_region(region)  # does not raise

    @pytest.mark.parametrize("region", ["us-west-2", "eu-central-1", "ap-northeast-2", ""])
    def test_other_regions_are_refused_with_a_stable_code(self, region):
        with pytest.raises(SearchProviderError) as exc:
            require_supported_region(region)
        assert exc.value.code == "UNSUPPORTED_REGION"

    def test_availability_payload_carries_reason_only_when_unavailable(self):
        ok = provider_availability("us-east-1")
        assert ok["available"] is True and ok["reason"] is None
        assert ok["kind"] == PROVIDER_BEDROCK_MANAGED_KB
        no = provider_availability("us-west-2")
        assert no["available"] is False
        assert "in-Region" in no["reason"]
        assert no["supportedRegions"] == list(SUPPORTED_REGIONS)

    def test_supported_regions_mirror_the_cdk_constant(self):
        """The CDK constant and this module are two copies of one fact; a drift here
        lets the API accept a Region the IAM role was never granted for."""
        # The CDK constant (SearchService.BedrockKnowledgeBase.SUPPORTED_REGIONS) is
        # an alias of the region-feature table, so read the fact from where it lives.
        cdk = (
            Path(__file__).resolve().parents[4] / "infra" / "constants" / "_regions.py"
        ).read_text()
        match = re.search(r'"search\.bedrock_knowledge_base":\s*\(([^)]*)\)', cdk)
        assert match, "Regions.FEATURES['search.bedrock_knowledge_base'] not found"
        cdk_regions = tuple(re.findall(r'"([a-z0-9-]+)"', match.group(1)))
        assert cdk_regions == SUPPORTED_REGIONS


class TestValidation:
    def test_a_well_formed_provider_validates(self):
        _provider().validate()

    def test_unknown_kind_is_refused(self):
        with pytest.raises(SearchProviderError) as exc:
            _provider(kind="coactive").validate()
        assert exc.value.code == "UNKNOWN_PROVIDER_KIND"

    def test_blank_name_is_refused(self):
        with pytest.raises(SearchProviderError) as exc:
            _provider(name="   ").validate()
        assert exc.value.code == "INVALID_NAME"

    def test_unsupported_region_is_refused_before_anything_is_written(self):
        with pytest.raises(SearchProviderError) as exc:
            _provider(region="us-west-2").validate()
        assert exc.value.code == "UNSUPPORTED_REGION"

    @pytest.mark.parametrize("duration", [0, 31, -1])
    def test_segment_duration_outside_bedrock_bounds_is_refused(self, duration):
        with pytest.raises(SearchProviderError) as exc:
            _provider(
                video_segmentation=SegmentationSettings(
                    method=SegmentationMethod.FIXED, duration_sec=duration
                )
            ).validate()
        assert exc.value.code == "INVALID_SEGMENTATION"
        assert "video" in exc.value.message

    @pytest.mark.parametrize("depth", [0, 101])
    def test_retrieve_depth_is_bounded_by_bedrocks_ceiling(self, depth):
        with pytest.raises(SearchProviderError) as exc:
            _provider(retrieve_depth=depth).validate()
        assert exc.value.code == "INVALID_RETRIEVE_DEPTH"

    def test_defaults_are_bedrocks_defaults(self):
        p = _provider()
        assert p.audio_segmentation == SegmentationSettings(SegmentationMethod.DYNAMIC, 4)
        assert p.video_segmentation == SegmentationSettings(SegmentationMethod.DYNAMIC, 4)
        assert p.include_images is True
        assert p.rerank is KbRerankMode.NONE
        assert p.status is ProviderStatus.PROVISIONING


class TestQueryability:
    """READY/SYNCING with a KB id is queryable; anything else must skip the lane."""

    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            (ProviderStatus.PROVISIONING, False),
            (ProviderStatus.INITIAL_SYNC, False),
            (ProviderStatus.READY, True),
            (ProviderStatus.SYNCING, True),
            (ProviderStatus.FAILED, False),
            (ProviderStatus.DELETING, False),
        ],
    )
    def test_status_decides(self, status, expected):
        p = _provider(status=status, resources=ProviderResources(knowledge_base_id="KB1"))
        assert p.is_queryable is expected

    def test_ready_without_a_kb_id_is_not_queryable(self):
        """A READY row with no KB id is a corrupted row, not a lane to query."""
        assert _provider(status=ProviderStatus.READY).is_queryable is False


class TestStatusAfterIngestion:
    """The provider's status is the RESOURCE's, derived from Bedrock's job status."""

    def test_first_sync_completing_makes_the_provider_ready(self):
        assert (
            status_after_ingestion(ProviderStatus.INITIAL_SYNC, "COMPLETE") is ProviderStatus.READY
        )

    def test_first_sync_failing_fails_the_provider(self):
        """Nothing was ever indexed, so there is no last-good index to fall back on."""
        assert (
            status_after_ingestion(ProviderStatus.INITIAL_SYNC, "FAILED") is ProviderStatus.FAILED
        )

    def test_first_sync_in_progress_stays(self):
        assert (
            status_after_ingestion(ProviderStatus.INITIAL_SYNC, "IN_PROGRESS")
            is ProviderStatus.INITIAL_SYNC
        )

    def test_later_sync_completing_returns_to_ready(self):
        assert status_after_ingestion(ProviderStatus.SYNCING, "COMPLETE") is ProviderStatus.READY

    def test_later_sync_failing_keeps_the_last_good_index(self):
        """A failed re-sync must not take a working provider offline."""
        assert status_after_ingestion(ProviderStatus.SYNCING, "FAILED") is ProviderStatus.READY

    def test_no_job_status_changes_nothing(self):
        assert status_after_ingestion(ProviderStatus.READY, None) is ProviderStatus.READY


class TestWithStatus:
    def test_bumps_revision_and_clears_error_unless_given(self):
        p = _provider(last_error="boom", revision=3)
        nxt = p.with_status(ProviderStatus.READY)
        assert nxt.revision == 4
        assert nxt.last_error is None
        failed = p.with_status(ProviderStatus.FAILED, error="CreateKnowledgeBase: denied")
        assert failed.last_error == "CreateKnowledgeBase: denied"

    def test_resources_are_replaced_when_given_and_kept_otherwise(self):
        p = _provider(resources=ProviderResources(knowledge_base_id="KB1"))
        kept = p.with_status(ProviderStatus.INITIAL_SYNC)
        assert kept.resources.knowledge_base_id == "KB1"
        swapped = p.with_status(
            ProviderStatus.INITIAL_SYNC,
            resources=ProviderResources(knowledge_base_id="KB1", data_source_id="DS1"),
        )
        assert swapped.resources.data_source_id == "DS1"


class TestProviderChannelSpec:
    def test_it_is_a_provider_channel_over_the_asset_projection(self):
        spec = provider_channel_spec("sp-1")
        assert spec["kind"] == "provider"
        assert spec["providerId"] == "sp-1"
        assert spec["projection"] == "asset"
        assert spec["channelId"] == "knowledge-base"
        assert spec["modalities"] == [] and spec["keywordFields"] == []

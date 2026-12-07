"""Reading the generation origin off a landed object's tags.

Verified live and the reason this exists: a saved generated image registered with
``produced_by == {"kind": "connector_run"}``. That is true — the connector did
register it — and it left nothing in the run-graph naming the model that made the
media. The tags were already there; nothing read them.

"""

from __future__ import annotations

from domain.generation_origin import (
    decode_source_asset_tag,
    generated_by_from_object_tags,
)

_GENERATED = {
    "medialake-model-job": "47f086e50ee74cb0dcb45294f86b3e55",
    "medialake-model-provider": "bedrock",
    "medialake-model-id": "amazon.nova-canvas-v1:0",
    "medialake-context": "shared_media",
    "medialake-uploaded-by": "user-1",
}


class TestNotAGeneration:
    def test_no_tags_is_not_a_generation(self):
        assert generated_by_from_object_tags(None) is None
        assert generated_by_from_object_tags({}) is None

    def test_an_ordinary_upload_is_not_a_generation(self):
        # The common case by far. Every uploaded object carries medialake-* tags,
        # so absence of the job tag is what distinguishes them.
        tags = {"medialake-context": "asset", "medialake-uploaded-by": "user-1"}
        assert generated_by_from_object_tags(tags) is None

    def test_the_job_id_alone_decides(self):
        # It is the one tag always present when a model produced the object: it
        # outlives the artifact, carries the cost row, and is what the lineage
        # vertex is keyed on. A payload without it is not a generation whatever
        # else it carries.
        tags = {k: v for k, v in _GENERATED.items() if k != "medialake-model-job"}
        assert generated_by_from_object_tags(tags) is None

    def test_a_blank_job_id_is_not_a_job_id(self):
        assert generated_by_from_object_tags({"medialake-model-job": ""}) is None


class TestAGeneration:
    def test_the_producer_kind_is_named(self):
        # So the projector reads it identically whether it arrived here or on
        # produced_by from a publisher that knew.
        result = generated_by_from_object_tags(_GENERATED)
        assert result["kind"] == "model_invocation"

    def test_the_job_id_is_carried(self):
        result = generated_by_from_object_tags(_GENERATED)
        assert result["jobId"] == "47f086e50ee74cb0dcb45294f86b3e55"

    def test_the_model_and_provider_are_camel_cased_for_the_event(self):
        # The lineage events are camelCase; the tags are hyphenated. Translating
        # here keeps the projector from knowing about tag names.
        result = generated_by_from_object_tags(_GENERATED)
        assert result["modelId"] == "amazon.nova-canvas-v1:0"
        assert result["provider"] == "bedrock"

    def test_unrelated_tags_are_not_carried(self):
        # ``source_tags`` already carries everything for search. This record exists
        # only to key a lineage vertex.
        result = generated_by_from_object_tags(_GENERATED)
        assert set(result) == {"kind", "jobId", "provider", "modelId"}

    def test_an_absent_model_id_stays_absent(self):
        # Not an empty string: that would read as a model with no name rather than
        # an unknown one, and S3 rejects blank tag values anyway.
        result = generated_by_from_object_tags({"medialake-model-job": "job-1"})
        assert "modelId" not in result
        assert "provider" not in result


class TestATransformedSave:
    def test_the_source_asset_and_derivation_travel_together(self):
        result = generated_by_from_object_tags(
            {
                **_GENERATED,
                "medialake-source-asset": "asset-source",
                "medialake-derivation": "derivative_of",
            }
        )
        assert result["sourceAssetId"] == "asset-source"
        assert result["derivation"] == "derivative_of"

    def test_a_net_new_generation_carries_neither(self):
        # It was made from an instruction, not from an asset. Claiming a source
        # would be worse than admitting none.
        result = generated_by_from_object_tags(_GENERATED)
        assert "sourceAssetId" not in result
        assert "derivation" not in result


class TestSeveralSourceAssets:
    """A generation made from more than one asset.

    A derivative composited from two images consumed both. The tag carries them
    space-separated because an S3 tag value admits only letters, numbers, spaces
    and ``+ - = . _ : / @`` — the ``|`` framing the graph layer uses for
    multivalue properties is not legal in a tag.
    """

    def test_reads_every_source_from_the_tag(self):
        result = generated_by_from_object_tags(
            {
                **_GENERATED,
                "medialake-source-asset": "asset-a asset-b asset-c",
                "medialake-derivation": "derivative_of",
            }
        )
        assert result["sourceAssetIds"] == ["asset-a", "asset-b", "asset-c"]

    def test_names_the_first_as_the_primary_source(self):
        # The single-target derivations claim against one asset, and every reader
        # written before several sources existed asks for ``sourceAssetId``.
        result = generated_by_from_object_tags(
            {
                **_GENERATED,
                "medialake-source-asset": "asset-a asset-b",
                "medialake-derivation": "derivative_of",
            }
        )
        assert result["sourceAssetId"] == "asset-a"

    def test_a_single_source_reads_back_unchanged(self):
        # Objects tagged before several sources were expressible must keep working.
        result = generated_by_from_object_tags(
            {**_GENERATED, "medialake-source-asset": "asset-source"}
        )
        assert result["sourceAssetIds"] == ["asset-source"]
        assert result["sourceAssetId"] == "asset-source"

    def test_drops_a_repeated_source(self):
        # The same asset twice is one source; a repeat would project a second
        # identical edge.
        result = generated_by_from_object_tags(
            {**_GENERATED, "medialake-source-asset": "asset-a asset-b asset-a"}
        )
        assert result["sourceAssetIds"] == ["asset-a", "asset-b"]

    def test_tolerates_padding_between_members(self):
        result = generated_by_from_object_tags(
            {**_GENERATED, "medialake-source-asset": "  asset-a   asset-b  "}
        )
        assert result["sourceAssetIds"] == ["asset-a", "asset-b"]

    def test_a_net_new_generation_lists_no_sources(self):
        result = generated_by_from_object_tags(_GENERATED)
        assert "sourceAssetIds" not in result
        assert "sourceAssetId" not in result


class TestDecodeSourceAssetTag:
    def test_an_absent_tag_is_no_sources(self):
        assert decode_source_asset_tag(None) == []
        assert decode_source_asset_tag("") == []

    def test_round_trips_the_encoder_used_on_save(self):
        # Mirrors `encodeSourceAssetTag` in the models service. Divergence here is
        # silent: it produces assets whose lineage cannot be read.
        ids = ["01a060b3225f_c474cec12e57", "01a0644c9724_82c813504d4c"]
        assert decode_source_asset_tag(" ".join(ids)) == ids


class TestContributionFromObjectTags:
    def test_a_generated_object_becomes_a_model_contribution_and_sources(self):
        from domain.generation_origin import (
            TAG_DERIVATION,
            TAG_MODEL_ID,
            TAG_MODEL_JOB,
            TAG_MODEL_PROVIDER,
            TAG_SOURCE_ASSET,
            contribution_from_object_tags,
            derived_from_object_tags,
        )

        tags = {
            TAG_MODEL_JOB: "job-1",
            TAG_MODEL_PROVIDER: "bedrock",
            TAG_MODEL_ID: "amazon.nova-canvas-v1:0",
            TAG_DERIVATION: "variation",
            TAG_SOURCE_ASSET: "asset-a",
        }
        assert contribution_from_object_tags(tags) == {
            "role": "variation",
            "invocationId": "job-1",
            "model": {
                "kind": "model",
                "id": "amazon.nova-canvas-v1:0",
                "coordinate": "bedrock/amazon.nova-canvas-v1:0",
                "nameAtWrite": "",
            },
            "assurance": "asserted",
            "hops": 0,
        }
        assert derived_from_object_tags(tags) == [{"kind": "asset", "id": "asset-a"}]

    def test_no_job_or_no_model_is_no_contribution(self):
        from domain.generation_origin import TAG_MODEL_JOB, contribution_from_object_tags

        assert contribution_from_object_tags(None) is None
        assert contribution_from_object_tags({TAG_MODEL_JOB: "job-1"}) is None

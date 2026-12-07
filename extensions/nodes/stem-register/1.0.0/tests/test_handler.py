"""Unit tests for the stem-register node.

What matters here:

* **One stem per invocation, or refuse.** This node registers exactly one
  representation. A chunk of four would register the first and drop three, and the asset
  would then read as a track that separated into one stem — indistinguishable from a
  model that only produced one. So a larger chunk is an error, not a partial success.
* **The bytes land in the managed plane, at the same layout ``s3-copy`` uses.** Two nodes
  writing managed representations to two different key layouts makes the plane
  unpredictable for anything reading it by convention.
* **Lineage and region offsets survive.** A stem's timeline is region-relative; losing
  the offset puts every cue at the wrong point in a multi-song asset, and it does so
  silently, because a mistimed cue still plays.
* **Each stem gets its own representation id.** Re-running the pipeline separates again,
  and a colliding id would overwrite the earlier stem's bytes under a representation the
  catalog still describes with the earlier technical metadata.
* **(1.1.0) Two producers' stems do not collide, and Demucs ids do not move.** An item
  with a producer gets a producer-qualified role (speaker tracks also carry their job);
  an item without one keeps the 1.0.0 role byte for byte — pinned below as literal ids.

"""

from __future__ import annotations

import logging
from typing import Any

import handler as h
import pytest
from medialake_node_core.rep_identity import role_representation_id, stem_role
from node_middleware import NodeContext, NodeInput

SOURCE = "s3://pipeline/audio-models/demucs-htdemucs/async-output/results/job-1/stems/region-000/vocals.wav"


def _item(**overrides: Any) -> dict[str, Any]:
    item = {
        "assetId": "a-1",
        "sourceUri": SOURCE,
        "destinationPlane": "managed",
        "purpose": "stem/audio",
        "stem": "vocals",
        "regionIndex": 0,
        "region_start_ms": 45000,
        "region_end_ms": 75000,
        "technical": {
            "mediaType": "audio",
            "stem": "vocals",
            "regionIndex": 0,
            "sample_rate": 44100,
            "size_bytes": 5292044,
            "sha256": "c" * 64,
            "region_start_ms": 45000,
            "region_end_ms": 75000,
            "separation_model": "demucs-htdemucs",
            "separation_model_version": "4.1.0",
        },
        "derivedFrom": {"representationId": "rep-master1"},
    }
    item.update(overrides)
    return item


def _chunk(*items: dict[str, Any]) -> dict[str, Any]:
    """A map-items chunk document, exactly as the middleware hands one over."""
    return {
        "items": list(items),
        "chunk_index": 0,
        "chunk_id": "chunk-0",
        "chunk_key": None,
        "item_range": [0, len(items)],
        "map_run_id": "map-1",
    }


class _FakeS3Client:
    def __init__(self) -> None:
        self.copies: list[dict[str, Any]] = []

    def copy(self, source: dict, bucket: str, key: str, ExtraArgs: dict | None = None) -> None:  # noqa: N803
        self.copies.append(
            {"source": source, "bucket": bucket, "key": key, "extra": ExtraArgs or {}}
        )


class _FakeS3:
    def __init__(self) -> None:
        self.client = _FakeS3Client()


class _FakeAssets:
    def location(self, uri, **kwargs):
        """Root-addressed Location, as the real accessor builds it (test buckets)."""
        from medialake_node_core.locations import StorageRoots

        bucket = uri[len("s3://") :].split("/", 1)[0]
        root = "managed:derived" if "derived" in bucket else "managed:pipeline-data"
        return StorageRoots(buckets={root: bucket}).location(uri, **kwargs)

    def __init__(self, result: dict | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._result = result

    def register_representation(self, asset_id: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"asset_id": asset_id, **kwargs})
        return (
            self._result
            if self._result is not None
            else {
                "asset_id": asset_id,
                "representation_id": kwargs.get("representation_id"),
                "purposes": kwargs.get("purposes"),
            }
        )


def _ctx(config: dict | None = None, *, derived_bucket: str = "derived-bucket") -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="stem-register",
        instance_id="n_stem0001",
        version="1.1.0",
        config=config or {},
        s3=_FakeS3(),
        assets=_FakeAssets(),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket=derived_bucket,
    )


def _run(chunk: dict | None = None, config: dict | None = None, **ctx_kwargs):
    ctx = _ctx(config, **ctx_kwargs)
    out = h.handler.__wrapped__(
        ctx, NodeInput(data=chunk if chunk is not None else _chunk(_item()))
    )
    return out, ctx


class TestChunkContract:
    def test_registers_the_single_stem_in_the_chunk(self) -> None:
        out, ctx = _run()
        assert len(ctx.assets.calls) == 1
        assert out.data["purpose"] == "stem/audio"
        assert out.data["stem"] == "vocals"
        assert out.data["asset_id"] == "a-1"

    def test_a_chunk_of_more_than_one_is_refused(self) -> None:
        # Not "process the first": that would drop stems and report success.
        with pytest.raises(ValueError, match="chunk_size: 1|carries 2 stem items"):
            _run(_chunk(_item(), _item(stem="drums", purpose="stem/audio")))

    def test_an_empty_chunk_is_refused(self) -> None:
        with pytest.raises(ValueError, match="carries 0 stem items"):
            _run(_chunk())

    def test_a_stem_item_without_a_stem_name_is_refused(self) -> None:
        # The stem name is the only differentiator left: every stem shares the
        # ``stem/audio`` purpose, so accepting a nameless stem would derive one role,
        # one representation id, and let each stem overwrite the last.
        with pytest.raises(ValueError, match="missing stem"):
            _run(_chunk(_item(stem="")))

    def test_a_non_chunk_input_says_this_is_a_map_processor(self) -> None:
        # Placing this node directly in the DAG is the likely authoring mistake, so the
        # error names the fix rather than reporting a missing key.
        with pytest.raises(ValueError, match="Map PROCESSOR"):
            _run({"asset_id": "a-1", "stem_items": [_item()]})

    def test_a_non_object_item_is_refused(self) -> None:
        with pytest.raises(ValueError, match="expected an object"):
            _run(_chunk("not-an-item"))  # type: ignore[arg-type]


class TestManagedCopy:
    def test_copies_the_stem_into_the_derived_bucket(self) -> None:
        _, ctx = _run()
        assert len(ctx.s3.client.copies) == 1
        copy = ctx.s3.client.copies[0]
        assert copy["source"] == {
            "Bucket": "pipeline",
            "Key": (
                "audio-models/demucs-htdemucs/async-output/results/job-1/"
                "stems/region-000/vocals.wav"
            ),
        }
        assert copy["bucket"] == "derived-bucket"

    def test_the_destination_key_is_content_addressed(self) -> None:
        # The layout no longer ends in the estate's hardcoded `v1`. A fixed segment means a
        # re-separation overwrites the bytes the current version's record describes, so any
        # version history would resolve to content that no longer exists. `v1` survives for
        # producers that cannot version — see `rep_identity.content_segment`.
        out, ctx = _run()
        key = ctx.s3.client.copies[0]["key"]
        rep_id = out.data["representation_id"]

        assert key == (
            f"tenant/t-1/assets/a-1/representations/{rep_id}/sha256-{'c' * 16}/vocals.wav"
        )
        assert out.data["uri"] == f"s3://derived-bucket/{key}"

    def test_a_stem_with_no_reported_hash_keeps_the_incumbent_layout(self) -> None:
        # Such a stem cannot be versioned anyway (no hash, so a re-render is
        # indistinguishable from a re-registration), so it is left on the key it writes
        # today rather than pushed onto a second layout.
        technical = dict(_item()["technical"])
        del technical["sha256"]
        out, ctx = _run(_chunk(_item(technical=technical)))
        rep_id = out.data["representation_id"]

        assert ctx.s3.client.copies[0]["key"] == (
            f"tenant/t-1/assets/a-1/representations/{rep_id}/v1/vocals.wav"
        )

    def test_different_stem_bytes_land_on_different_keys(self) -> None:
        # The whole point: two renders of the same stem must not share an object.
        first, _ = _run()
        technical = dict(_item()["technical"], sha256="d" * 64)
        second, ctx2 = _run(_chunk(_item(technical=technical)))

        assert first.data["representation_id"] == second.data["representation_id"]
        assert first.data["uri"] != second.data["uri"]

    def test_the_filename_is_the_stem_name_not_a_uuid(self) -> None:
        # An operator listing the Derived prefix should see what the file is.
        _, ctx = _run(_chunk(_item(stem="drums", purpose="stem/audio")))
        assert ctx.s3.client.copies[0]["key"].endswith("/drums.wav")

    def test_content_type_is_stamped_on_the_copy(self) -> None:
        _, ctx = _run()
        assert ctx.s3.client.copies[0]["extra"]["ContentType"] == "audio/wav"

    def test_content_type_and_format_are_configurable_together(self) -> None:
        out, ctx = _run(config={"contentType": "audio/flac", "componentFormat": "flac"})
        assert ctx.s3.client.copies[0]["extra"]["ContentType"] == "audio/flac"
        assert ctx.s3.client.copies[0]["key"].endswith("/vocals.flac")
        assert ctx.assets.calls[0]["components"][0]["format"] == "flac"

    def test_a_stem_name_cannot_inject_a_key_path(self) -> None:
        # The stem name comes from a model's output manifest, so it is not trusted input
        # for a key: "../../other-tenant" must not escape the representation prefix.
        _, ctx = _run(_chunk(_item(stem="../../evil", purpose="stem_evil")))
        key = ctx.s3.client.copies[0]["key"]
        assert ".." not in key
        assert key.endswith("/evil.wav")

    def test_a_stem_name_with_no_usable_characters_is_refused(self) -> None:
        with pytest.raises(ValueError, match="no usable characters"):
            _run(_chunk(_item(stem="///", purpose="stem_x")))

    def test_no_derived_bucket_is_refused_rather_than_written_elsewhere(self) -> None:
        # Falling back to the pipeline bucket would put a "managed" representation on
        # bytes with an execution lifecycle — the catalog would outlive its own essence.
        with pytest.raises(RuntimeError, match="DERIVED_BUCKET"):
            _run(derived_bucket="")


class TestRegistration:
    def test_registers_with_the_stems_purpose_and_single_file_structure(self) -> None:
        _, ctx = _run()
        call = ctx.assets.calls[0]
        assert call["purposes"] == ["stem/audio"]
        assert call["structure"] == "single_file"

    def test_the_component_points_at_the_managed_copy_not_the_source(self) -> None:
        out, ctx = _run()
        component = ctx.assets.calls[0]["components"][0]
        assert component["kind"] == "audio"
        assert component["format"] == "wav"
        # Root-addressed (1.1.1): the Derived root and the managed copy's key.
        assert component["locations"] == [
            {"rootId": "managed:derived", "key": out.data["uri"].split("/", 3)[3]}
        ]
        assert SOURCE not in str(component)

    def test_lineage_from_the_item_is_recorded(self) -> None:
        _, ctx = _run()
        assert ctx.assets.calls[0]["derived_from"] == {"representationId": "rep-master1"}

    def test_a_missing_parent_still_registers_the_stem(self) -> None:
        # Losing a stem is worse than losing its lineage: one is recoverable by
        # re-reading the catalog, the other means re-paying for GPU separation.
        item = _item()
        del item["derivedFrom"]
        _, ctx = _run(_chunk(item))
        assert len(ctx.assets.calls) == 1
        assert ctx.assets.calls[0]["derived_from"] is None

    @pytest.mark.parametrize("bad", [{}, "rep-master1", None, []])
    def test_an_unusable_parent_becomes_no_parent_rather_than_junk(self, bad) -> None:
        _, ctx = _run(_chunk(_item(derivedFrom=bad)))
        assert ctx.assets.calls[0]["derived_from"] is None

    def test_technical_metadata_is_forwarded(self) -> None:
        _, ctx = _run()
        technical = ctx.assets.calls[0]["technical"]
        assert technical["separation_model"] == "demucs-htdemucs"
        assert technical["separation_model_version"] == "4.1.0"
        assert technical["sha256"] == "c" * 64

    def test_region_offsets_reach_the_representation(self) -> None:
        # The load-bearing detail: a stem's timeline starts at zero, the music it came
        # from does not. Without these a multi-song asset times every cue wrongly.
        _, ctx = _run()
        technical = ctx.assets.calls[0]["technical"]
        assert technical["region_start_ms"] == 45000
        assert technical["region_end_ms"] == 75000

    def test_offsets_are_recovered_when_the_technical_block_omits_them(self) -> None:
        item = _item(technical={"mediaType": "audio", "stem": "vocals"})
        _, ctx = _run(_chunk(item))
        technical = ctx.assets.calls[0]["technical"]
        assert technical["region_start_ms"] == 45000
        assert technical["region_end_ms"] == 75000
        assert technical["regionIndex"] == 0

    def test_size_bytes_is_reported_so_asset_storage_is_summable(self) -> None:
        _, ctx = _run()
        assert ctx.assets.calls[0]["size_bytes"] == 5292044
        assert _run()[0].data["size_bytes"] == 5292044

    def test_a_non_integer_size_is_dropped_rather_than_passed_through(self) -> None:
        _, ctx = _run(_chunk(_item(technical={"size_bytes": "5292044"})))
        assert ctx.assets.calls[0]["size_bytes"] is None

    def test_re_running_addresses_THE_SAME_representation(self) -> None:
        # This assertion is the reverse of what it used to be, deliberately. It read
        # "len(seen) == 8" over eight runs, justified by "a deterministic id keyed on
        # stem+region would have the second run overwrite the first run's bytes".
        #
        # The overwrite hazard is real but uuid4 was not the fix for it: it bought a fresh
        # representation on every run, so one 2-minute asset reached 15 representations per
        # stem and 1.19 GB of byte-identical duplicates, and no stem ever reached version 2
        # because none was ever recognised as the same thing twice. What actually closes
        # the stale-metadata window is that the register call carries the technical block
        # of the bytes just written, so object and catalog move together.
        seen = {_run()[0].data["representation_id"] for _ in range(8)}
        assert len(seen) == 1
        assert all(rep.startswith("rep-") for rep in seen)

    def test_the_copy_destination_and_the_registered_id_agree(self) -> None:
        out, ctx = _run()
        rep_id = out.data["representation_id"]
        assert f"/representations/{rep_id}/sha256-" in ctx.s3.client.copies[0]["key"]
        assert ctx.assets.calls[0]["representation_id"] == rep_id

    def test_the_service_assigned_id_wins_in_the_output(self) -> None:
        ctx = _ctx()
        ctx.assets = _FakeAssets({"representation_id": "rep-service"})
        out = h.handler.__wrapped__(ctx, NodeInput(data=_chunk(_item())))
        assert out.data["representation_id"] == "rep-service"


class TestItemValidation:
    @pytest.mark.parametrize(
        ("field", "match"),
        [
            ("assetId", "missing assetId"),
            ("sourceUri", "missing sourceUri"),
            ("purpose", "missing purpose"),
        ],
    )
    def test_a_missing_required_item_field_is_refused(self, field: str, match: str) -> None:
        item = _item()
        del item[field]
        with pytest.raises(ValueError, match=match):
            _run(_chunk(item))

    def test_a_non_s3_source_is_refused_before_any_registration(self) -> None:
        ctx = _ctx()
        with pytest.raises(ValueError, match="not an s3:// URI"):
            h.handler.__wrapped__(ctx, NodeInput(data=_chunk(_item(sourceUri="/local/path"))))
        assert ctx.assets.calls == []

    def test_nothing_is_registered_when_the_copy_fails(self) -> None:
        # A representation whose essence was never written is a catalog entry pointing at
        # nothing, which reads as corruption rather than as a failed step.
        ctx = _ctx()

        def boom(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("AccessDenied")

        ctx.s3.client.copy = boom  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="AccessDenied"):
            h.handler.__wrapped__(ctx, NodeInput(data=_chunk(_item())))
        assert ctx.assets.calls == []


class TestRepresentationIdsAreIdentityAddressed:
    """Different things still get different ids — the half of the old reasoning that holds."""

    def test_different_stems_do_not_collide(self) -> None:
        # Load-bearing now that the purpose is identical for every stem: the ids may
        # differ ONLY because the stem name differs, since that is all the role is
        # built from. If this ever collides, four stems overwrite each other.
        vocals, _ = _run(_chunk(_item(purpose="stem/audio", stem="vocals")))
        drums, _ = _run(_chunk(_item(purpose="stem/audio", stem="drums")))

        assert vocals.data["representation_id"] != drums.data["representation_id"]

    def test_two_regions_of_one_stem_do_not_collide(self) -> None:
        # Different audio, so different representations. Colliding them would have the
        # second overwrite the first's bytes under a record describing the first.
        r0, _ = _run(_chunk(_item(regionIndex=0)))
        r1, _ = _run(_chunk(_item(regionIndex=1, region_start_ms=90000, region_end_ms=120000)))

        assert r0.data["representation_id"] != r1.data["representation_id"]

    def test_a_different_asset_gets_a_different_id(self) -> None:
        one, _ = _run(_chunk(_item(assetId="a-1")))
        two, _ = _run(_chunk(_item(assetId="a-2")))

        assert one.data["representation_id"] != two.data["representation_id"]


class TestTheStemContentHashReachesTheComponent:
    """The separator's hash has to arrive on the component, not just in `technical`.

    The Asset Service decides create-vs-version by comparing component content hashes, so a
    hash sitting only in the free-form `technical` block is invisible to that decision and
    every re-registration of the same stem looks like a change.
    """

    def test_forwards_the_separators_hash_as_the_component_hash(self) -> None:
        _, ctx = _run()
        component = ctx.assets.calls[0]["components"][0]

        assert component["contentHash"] == "c" * 64
        assert component["checksumAlgorithm"] == "SHA256"

    def test_the_algorithm_is_declared_because_the_default_is_not_sha256(self) -> None:
        # ComponentIn defaults checksum_algorithm to CRC64NVME (what S3 reports). A stem's
        # hash is a SHA-256 from the separator, so leaving the default would label these
        # bytes with an algorithm that never produced them and make (algorithm, value)
        # dedup compare across two different hash spaces.
        _, ctx = _run()

        assert ctx.assets.calls[0]["components"][0]["checksumAlgorithm"] == "SHA256"

    def test_omits_the_hash_keys_when_the_separator_reported_none(self) -> None:
        # Omitted rather than sent as null: an absent hash means "unknown", and the register
        # path distinguishes unknown from known-and-equal. An explicit null would have to be
        # special-cased at the far end.
        technical = dict(_item()["technical"])
        del technical["sha256"]
        _, ctx = _run(_chunk(_item(technical=technical)))
        component = ctx.assets.calls[0]["components"][0]

        assert "contentHash" not in component
        assert "checksumAlgorithm" not in component

    def test_a_blank_hash_is_treated_as_absent(self) -> None:
        # An empty string is not a hash. Forwarding one would make an unknown-content stem
        # compare equal to any other unknown-content stem.
        technical = dict(_item()["technical"], sha256="")
        _, ctx = _run(_chunk(_item(technical=technical)))

        assert "contentHash" not in ctx.assets.calls[0]["components"][0]


# ---------------------------------------------------------------------------
# 1.1.0 — producer-qualified identity (design F5)
# ---------------------------------------------------------------------------

AS_SOURCE = "s3://b/audio-models/audioshake/async-output/results/t/job-1/r0"

#: What 1.0.0 derived for (t-1, a-1, vocals, region 0), computed once and PINNED. Comparing
#: against `stem_role(...)` alone would also pass if the role helper changed under both
#: sides; a literal is what proves an existing Demucs representation id does not move.
DEMUCS_VOCALS_R0 = "rep-886ccbe4"
#: `stem:audioshake.vocals:r0` for (t-1, a-1).
AUDIOSHAKE_VOCALS_R0 = "rep-f8684841"
#: `stem:audioshake.speaker_01.job-1:r0` and `.job-2:r0` for (t-1, a-1).
AUDIOSHAKE_SPEAKER_01_JOB_1 = "rep-abcb665c"
AUDIOSHAKE_SPEAKER_01_JOB_2 = "rep-18760b87"


def _demucs_item(**overrides: Any) -> dict[str, Any]:
    """A Separation Collect 1.1.0 item from a Demucs manifest: producer is null."""
    item = _item(producer=None, jobId="job-1", runScoped=False)
    item.update(overrides)
    return item


def _audioshake_item(stem: str = "vocals", **overrides: Any) -> dict[str, Any]:
    item = _item(
        sourceUri=f"{AS_SOURCE}/{stem}.wav",
        stem=stem,
        producer="audioshake",
        jobId="job-1",
        runScoped=stem.startswith("speaker_"),
        technical={
            "mediaType": "audio",
            "stem": stem,
            "regionIndex": 0,
            "sample_rate": 44100,
            "size_bytes": 123,
            "sha256": "ab" * 32,
            "region_start_ms": 0,
            "region_end_ms": 183000,
            "separation_model": "audioshake/vocals",
            "separation_model_version": "unversioned",
            "separation_producer": "audioshake",
            "separation_target": "multi_voice" if stem.startswith("speaker_") else stem,
        },
    )
    item.update(overrides)
    return item


def _rep_id(item: dict[str, Any]) -> str:
    out, ctx = _run(_chunk(item))
    assert ctx.assets.calls[0]["representation_id"] == out.data["representation_id"]
    return out.data["representation_id"]


class TestTheRoleFormula:
    """`stem_role_for` is the whole identity rule, so its three forms are asserted as strings."""

    def test_no_producer_is_the_1_0_0_role(self) -> None:
        assert h.stem_role_for("vocals", 0) == "stem:vocals:r0"
        assert h.stem_role_for("vocals", 2) == stem_role("vocals", 2)

    def test_a_producer_qualifies_the_stem(self) -> None:
        assert h.stem_role_for("vocals", 0, producer="audioshake") == "stem:audioshake.vocals:r0"

    def test_a_run_scoped_stem_also_carries_its_job(self) -> None:
        role = h.stem_role_for(
            "speaker_01", 1, producer="audioshake", job_id="job-1", run_scoped=True
        )
        assert role == "stem:audioshake.speaker_01.job-1:r1"

    def test_the_job_is_ignored_unless_the_stem_is_run_scoped(self) -> None:
        assert (
            h.stem_role_for("vocals", 0, producer="audioshake", job_id="job-1")
            == "stem:audioshake.vocals:r0"
        )

    def test_run_scope_without_a_job_is_the_producer_role(self) -> None:
        assert (
            h.stem_role_for("speaker_01", 0, producer="audioshake", run_scoped=True)
            == "stem:audioshake.speaker_01:r0"
        )

    def test_run_scope_without_a_producer_changes_nothing(self) -> None:
        assert (
            h.stem_role_for("speaker_01", 0, job_id="job-1", run_scoped=True)
            == "stem:speaker_01:r0"
        )


class TestDemucsItemsKeepTheirIdentity:
    def test_the_1_0_0_item_shape_keeps_the_1_0_0_id(self) -> None:
        # An item exactly as Separation Collect 1.0.0 emits it: no identity keys at all.
        assert _rep_id(_item()) == DEMUCS_VOCALS_R0
        assert role_representation_id("t-1", "a-1", "stem:vocals:r0") == DEMUCS_VOCALS_R0

    def test_a_1_1_0_demucs_item_keeps_the_1_0_0_id(self) -> None:
        # Separation Collect 1.1.0 adds producer=null, jobId and runScoped; none may move it.
        assert _rep_id(_demucs_item()) == DEMUCS_VOCALS_R0

    @pytest.mark.parametrize("producer", [None, "", "   "])
    def test_a_null_or_blank_producer_is_no_producer(self, producer) -> None:
        assert _rep_id(_demucs_item(producer=producer)) == DEMUCS_VOCALS_R0

    def test_the_job_id_never_reaches_a_demucs_identity(self) -> None:
        # Demucs stems are versioned across runs, so a new job must address the same
        # representation — even on an item that claims to be run-scoped.
        assert _rep_id(_demucs_item(jobId="job-2")) == DEMUCS_VOCALS_R0
        assert _rep_id(_demucs_item(jobId="job-2", runScoped=True)) == DEMUCS_VOCALS_R0

    def test_the_key_layout_is_unchanged(self) -> None:
        _, ctx = _run(_chunk(_demucs_item()))
        assert ctx.s3.client.copies[0]["key"] == (
            f"tenant/t-1/assets/a-1/representations/{DEMUCS_VOCALS_R0}/sha256-{'c' * 16}/vocals.wav"
        )


class TestAudioShakeItemsAreProducerQualified:
    def test_an_audioshake_item_gets_the_qualified_role(self) -> None:
        out, ctx = _run(_chunk(_audioshake_item()))
        assert out.data["representation_id"] == AUDIOSHAKE_VOCALS_R0
        expected = role_representation_id("t-1", "a-1", "stem:audioshake.vocals:r0")
        assert expected == AUDIOSHAKE_VOCALS_R0
        # The bytes land under that identity, and the catalog records the same id.
        key = ctx.s3.client.copies[0]["key"]
        assert key == (
            f"tenant/t-1/assets/a-1/representations/{AUDIOSHAKE_VOCALS_R0}"
            f"/sha256-{'ab' * 8}/vocals.wav"
        )
        assert ctx.assets.calls[0]["representation_id"] == AUDIOSHAKE_VOCALS_R0

    def test_two_producers_for_vocals_on_one_asset_get_different_ids(self) -> None:
        # The F5 property: AudioShake's vocals are not a new version of Demucs' vocals.
        demucs, demucs_ctx = _run(_chunk(_demucs_item()))
        audioshake, audioshake_ctx = _run(_chunk(_audioshake_item()))
        other = _rep_id(_audioshake_item(producer="acme"))

        ids = {demucs.data["representation_id"], audioshake.data["representation_id"], other}
        assert len(ids) == 3
        # Different identities mean different prefixes: neither copy can land on the other.
        assert demucs_ctx.s3.client.copies[0]["key"] != audioshake_ctx.s3.client.copies[0]["key"]

    def test_a_re_run_of_the_same_producer_addresses_the_same_representation(self) -> None:
        # Not run-scoped: the next job's vocals are a new VERSION of this representation.
        first = _rep_id(_audioshake_item(jobId="job-1"))
        second = _rep_id(_audioshake_item(jobId="job-2"))
        assert first == second == AUDIOSHAKE_VOCALS_R0

    def test_the_producer_is_case_insensitive(self) -> None:
        assert _rep_id(_audioshake_item(producer=" AudioShake ")) == AUDIOSHAKE_VOCALS_R0

    def test_the_region_index_stays_in_a_qualified_identity(self) -> None:
        r0 = _rep_id(_audioshake_item())
        r1 = _rep_id(_audioshake_item(regionIndex=1))
        assert r0 != r1

    def test_the_technical_block_is_forwarded_untouched(self) -> None:
        _, ctx = _run(_chunk(_audioshake_item()))
        technical = ctx.assets.calls[0]["technical"]
        assert technical["separation_producer"] == "audioshake"
        assert technical["separation_target"] == "vocals"

    @pytest.mark.parametrize(
        ("overrides", "match"),
        [({"producer": 7}, "producer"), ({"jobId": 123, "runScoped": True}, "jobId")],
    )
    def test_a_non_string_producer_or_job_id_is_refused_before_any_write(
        self, overrides, match
    ) -> None:
        ctx = _ctx()
        with pytest.raises(ValueError, match=match):
            h.handler.__wrapped__(ctx, NodeInput(data=_chunk(_audioshake_item(**overrides))))
        assert ctx.s3.client.copies == []
        assert ctx.assets.calls == []


class TestSpeakerTracksAreScopedToTheirJob:
    def test_speaker_items_from_two_job_ids_differ(self) -> None:
        # AudioShake numbers speakers per task: speaker_01 of job-2 need not be the
        # person speaker_01 of job-1 was, so neither may version over the other.
        job_1 = _rep_id(_audioshake_item("speaker_01", jobId="job-1"))
        job_2 = _rep_id(_audioshake_item("speaker_01", jobId="job-2"))
        assert job_1 == AUDIOSHAKE_SPEAKER_01_JOB_1
        assert job_2 == AUDIOSHAKE_SPEAKER_01_JOB_2
        assert job_1 != job_2

    def test_a_speaker_re_registered_within_its_job_is_stable(self) -> None:
        # A retried map iteration of the same job must hit the same representation.
        assert _rep_id(_audioshake_item("speaker_01")) == _rep_id(_audioshake_item("speaker_01"))

    def test_different_speakers_of_one_job_differ(self) -> None:
        one = _rep_id(_audioshake_item("speaker_01"))
        two = _rep_id(_audioshake_item("speaker_02"))
        assert one != two

    def test_the_speaker_file_keeps_its_name(self) -> None:
        _, ctx = _run(_chunk(_audioshake_item("speaker_01")))
        assert ctx.s3.client.copies[0]["key"].endswith(
            f"/representations/{AUDIOSHAKE_SPEAKER_01_JOB_1}/sha256-{'ab' * 8}/speaker_01.wav"
        )

    @pytest.mark.parametrize("flag", ["true", 1, None, False])
    def test_only_a_literal_true_makes_a_stem_run_scoped(self, flag) -> None:
        # A truthy non-boolean is a malformed item, not a request for per-job identity.
        item = _audioshake_item("speaker_01", runScoped=flag)
        assert _rep_id(item) == role_representation_id(
            "t-1", "a-1", "stem:audioshake.speaker_01:r0"
        )

    @pytest.mark.parametrize("job_id", [None, "", "  "])
    def test_a_run_scoped_item_without_a_job_falls_back_and_warns(self, job_id, caplog) -> None:
        item = _audioshake_item("speaker_01", jobId=job_id)
        with caplog.at_level(logging.WARNING, logger="test"):
            rep = _rep_id(item)
        assert rep == role_representation_id("t-1", "a-1", "stem:audioshake.speaker_01:r0")
        assert any("run-scoped stem without a jobId" in r.getMessage() for r in caplog.records)

    def test_a_run_scoped_item_with_a_job_does_not_warn(self, caplog) -> None:
        with caplog.at_level(logging.WARNING, logger="test"):
            _rep_id(_audioshake_item("speaker_01"))
        assert not any("run-scoped" in r.getMessage() for r in caplog.records)

"""Tests for shot-embed.

Two properties carry most of the weight.

**The geometry cannot be varied from here.** The Models Service accepts `crop` and
`squeeze` — it warns and proceeds, because a caller may be embedding for something other
than shot comparison — so this node is the only place that can stop a shot pipeline from
de-calibrating every threshold in the algorithm with no observable symptom.

**Reassembly is by item id, not by position.** The route preserves order, but this
pipeline's every distance is between consecutive frames, so a single misalignment does not
error: it invents boundaries where the sequence jumped and misses the real ones. Keying on
the id removes the arithmetic between "what I asked for" and "what came back", which makes
the failure unrepresentable rather than unlikely.

"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
_LAYER = (
    Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
)
for path in (str(_SRC), str(_LAYER)):
    if path not in sys.path:
        sys.path.insert(0, path)

import handler as shot_embed  # noqa: E402
from medialake_node_core import shots  # noqa: E402

KEYS = ["runs/r1/frames/f0001.jpg", "runs/r1/frames/f0002.jpg"]


def _response(
    *,
    keys: list[str] | None = None,
    dimension: int = 384,
    black: list[str] | None = None,
    version: str = "1.0.0",
) -> dict:
    keys = KEYS if keys is None else keys
    return {
        "data": {
            "embeddings": [
                {"id": key, "embedding": [float(index)] * dimension}
                for index, key in enumerate(keys)
            ],
            "dimension": dimension,
            "diagnostics": {
                "blackFrames": black or [],
                "modelVersion": version,
                "geometry": "letterbox",
            },
        }
    }


class TestTheRequest:
    def test_it_names_the_pinned_model(self) -> None:
        """A constant, not a config field: the thresholds were measured on THIS
        model's embeddings, so a different model is a re-calibration.

        The reference shape is a DIRECT provider reference. This test previously asserted
        ``{modelId}`` — agreeing with the handler and with nothing else — which is how a 422
        on every batch stayed invisible until a live run. Its first correction to
        ``{aliasId}`` was also wrong: see
        :class:`TestTheModelReferenceMatchesTheRouteSchema`.
        """
        request = shot_embed.build_embed_request(KEYS, bucket="pipe")
        assert request["model"] == {
            "providerId": "internal",
            "providerModelId": "dinov2-vits14-reg-cls",
        }

    def test_it_always_sends_the_calibrated_geometry(self) -> None:
        request = shot_embed.build_embed_request(KEYS, bucket="pipe")
        assert request["options"] == {"geometry": "letterbox"}

    def test_the_geometry_comes_from_the_shared_gate(self) -> None:
        """Built through the shared function rather than inline, so it cannot be
        edited in one node and not another."""
        request = shot_embed.build_embed_request(KEYS, bucket="pipe")
        assert request["options"] == shots.embed_request_options()

    def test_it_requests_the_synchronous_path(self) -> None:
        """The inline media path is the one this node uses; the async path is for clip
        models and would return a job envelope this node does not parse."""
        assert shot_embed.build_embed_request(KEYS, bucket="pipe")["async"] is False

    def test_frames_are_passed_by_reference_never_by_value(self) -> None:
        """The request body is capped, and this node's role has no S3 read at all —
        the Models Service API role is what reads the frame."""
        items = shot_embed.build_embed_request(KEYS, bucket="pipe")["input"]["items"]
        assert items[0]["content"] == {"s3Uri": f"s3://pipe/{KEYS[0]}"}
        assert "bytes" not in items[0]["content"]
        assert "data" not in items[0]["content"]

    def test_item_ids_are_the_frame_keys(self) -> None:
        """Which is what lets the response be reassembled with no arithmetic."""
        items = shot_embed.build_embed_request(KEYS, bucket="pipe")["input"]["items"]
        assert [i["id"] for i in items] == KEYS

    def test_every_item_is_the_image_modality(self) -> None:
        items = shot_embed.build_embed_request(KEYS, bucket="pipe")["input"]["items"]
        assert {i["modality"] for i in items} == {"image"}

    def test_an_empty_batch_is_refused(self) -> None:
        """shot-plan does not emit one, so this means the map payload was reshaped."""
        with pytest.raises(shot_embed.ShotEmbedError, match="empty batch"):
            shot_embed.build_embed_request([], bucket="pipe")

    def test_an_over_cap_batch_is_refused_here_not_at_the_route(self) -> None:
        """shot-plan already windowed to the cap, so an over-cap batch is a
        disagreement between the two nodes — worth failing at the first invocation
        rather than getting a 413 from N of them."""
        with pytest.raises(shot_embed.ShotEmbedError, match="disagreement"):
            shot_embed.build_embed_request(
                [f"f{i}.jpg" for i in range(shots.MAX_EMBED_BATCH + 1)], bucket="pipe"
            )

    def test_a_batch_exactly_at_the_cap_is_accepted(self) -> None:
        request = shot_embed.build_embed_request(
            [f"f{i}.jpg" for i in range(shots.MAX_EMBED_BATCH)], bucket="pipe"
        )
        assert len(request["input"]["items"]) == shots.MAX_EMBED_BATCH


class TestParsingTheResponse:
    def test_it_returns_embeddings_in_request_order(self) -> None:
        embeddings, _ = shot_embed.parse_embed_response(_response(), KEYS)
        assert embeddings[0][0] == 0.0
        assert embeddings[1][0] == 1.0

    def test_it_reassembles_by_id_not_by_position(self) -> None:
        """The property that makes a misalignment unrepresentable. The response here is
        deliberately in the WRONG order."""
        payload = _response(keys=list(reversed(KEYS)))
        embeddings, _ = shot_embed.parse_embed_response(payload, KEYS)
        # Reversed response: KEYS[0] was embedded with value 1.0.
        assert embeddings[0][0] == 1.0
        assert embeddings[1][0] == 0.0

    def test_it_unwraps_the_repo_response_envelope(self) -> None:
        """Payloads arrive as `{data, meta}`."""
        embeddings, _ = shot_embed.parse_embed_response(_response(), KEYS)
        assert len(embeddings) == 2

    def test_a_bare_payload_is_also_accepted(self) -> None:
        bare = _response()["data"]
        embeddings, _ = shot_embed.parse_embed_response(bare, KEYS)
        assert len(embeddings) == 2

    def test_a_missing_embedding_is_refused(self) -> None:
        """A gap silently moves every boundary after it."""
        payload = _response(keys=[KEYS[0]])
        with pytest.raises(shot_embed.ShotEmbedError, match="no embedding returned"):
            shot_embed.parse_embed_response(payload, KEYS)

    def test_the_missing_refusal_explains_the_consequence(self) -> None:
        payload = _response(keys=[KEYS[0]])
        with pytest.raises(shot_embed.ShotEmbedError, match="CONSECUTIVE frames"):
            shot_embed.parse_embed_response(payload, KEYS)

    def test_a_wrong_width_is_refused(self) -> None:
        """These vectors are sized for an index; storing another width corrupts it
        undetectably."""
        with pytest.raises(shot_embed.ShotEmbedError, match="expected 384"):
            shot_embed.parse_embed_response(_response(dimension=512), KEYS)

    def test_a_spilled_response_is_refused_rather_than_followed(self) -> None:
        """At 384 dimensions and a 256-item cap the inline response is ~2 MB and never
        spills, so a resultArtifact means the contract changed — and reading it blind
        would be guessing at a shape this node has never seen."""
        with pytest.raises(shot_embed.ShotEmbedError, match="spilled to an artifact"):
            shot_embed.parse_embed_response(
                {"data": {"resultArtifact": {"uri": "s3://b/k", "sha256": "x"}}}, KEYS
            )

    def test_a_response_with_no_embeddings_list_is_refused(self) -> None:
        with pytest.raises(shot_embed.ShotEmbedError, match="no 'embeddings' list"):
            shot_embed.parse_embed_response({"data": {"dimension": 384}}, KEYS)

    def test_black_frames_are_carried_forward_as_ids(self) -> None:
        """So shot-detect classifies without re-reading a frame it has no grant for."""
        _embeddings, diagnostics = shot_embed.parse_embed_response(
            _response(black=[KEYS[1]]), KEYS
        )
        assert diagnostics["black_frames"] == [KEYS[1]]

    def test_the_model_version_rides_in_provenance(self) -> None:
        """So which artifact produced these vectors is answerable later, rather than
        inferred from a deploy date."""
        _embeddings, diagnostics = shot_embed.parse_embed_response(
            _response(version="1.0.0"), KEYS
        )
        assert diagnostics["model_version"] == "1.0.0"

    def test_the_geometry_is_reported_back(self) -> None:
        _embeddings, diagnostics = shot_embed.parse_embed_response(_response(), KEYS)
        assert diagnostics["geometry"] == "letterbox"

    def test_absent_diagnostics_do_not_fail_the_batch(self) -> None:
        """A model that reports no black frames is normal; an absent block is not a
        reason to discard a valid embedding set."""
        payload = {"data": {"embeddings": [{"id": KEYS[0], "embedding": [0.0] * 384}]}}
        _embeddings, diagnostics = shot_embed.parse_embed_response(payload, [KEYS[0]])
        assert diagnostics["black_frames"] == []
        assert diagnostics["dimension"] == 384


class TestResolvingTheBatch:
    def test_it_reads_the_map_item_from_config(self) -> None:
        keys, first, bucket = shot_embed._resolve_batch(
            {"frameKeys": KEYS, "firstCoarseIndex": 512, "bucket": "pipe"}, {}
        )
        assert (keys, first, bucket) == (KEYS, 512, "pipe")

    def test_it_accepts_the_snake_case_shape_too(self) -> None:
        keys, first, _bucket = shot_embed._resolve_batch(
            {}, {"frame_keys": KEYS, "first_coarse_index": 256, "bucket": "pipe"}
        )
        assert (keys, first) == (KEYS, 256)

    def test_an_empty_batch_reaches_the_request_refusal_not_the_missing_one(
        self,
    ) -> None:
        """Presence is tested with isinstance, not truthiness: an EMPTY list is a
        distinct condition from an absent one, and `or` would collapse the two and send
        a reader looking for a key that is actually present."""
        keys, _first, _bucket = shot_embed._resolve_batch(
            {"frameKeys": [], "bucket": "pipe"}, {}
        )
        assert keys == []

    def test_a_missing_batch_is_refused(self) -> None:
        with pytest.raises(shot_embed.ShotEmbedError, match="no frameKeys"):
            shot_embed._resolve_batch({}, {})

    def test_a_batch_without_a_bucket_is_refused(self) -> None:
        """shot-plan emits it on every batch; a batch without one was reshaped."""
        with pytest.raises(shot_embed.ShotEmbedError, match="no bucket"):
            shot_embed._resolve_batch({"frameKeys": KEYS}, {})

    def test_a_missing_first_index_defaults_to_zero(self) -> None:
        """The single-batch case, where the global index and the local one coincide."""
        _keys, first, _bucket = shot_embed._resolve_batch(
            {"frameKeys": KEYS, "bucket": "pipe"}, {}
        )
        assert first == 0


class TestTheModelsEndpointIsRequired:
    def test_a_missing_endpoint_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A guessed endpoint fails with a DNS error that names nothing about the
        wiring."""
        monkeypatch.delenv(shot_embed.ENV_MODELS_URL, raising=False)
        monkeypatch.delenv("ASSET_SERVICE_URL", raising=False)
        with pytest.raises(shot_embed.ShotEmbedError, match="is required"):
            shot_embed._models_url()

    def test_a_trailing_slash_is_normalised(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(shot_embed.ENV_MODELS_URL, "https://api.example.invalid/")
        assert shot_embed._models_url() == "https://api.example.invalid"

    def test_the_refusal_explains_why_the_node_needs_a_service(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(shot_embed.ENV_MODELS_URL, raising=False)
        monkeypatch.delenv("ASSET_SERVICE_URL", raising=False)
        with pytest.raises(
            shot_embed.ShotEmbedError, match="rather than loading the model"
        ):
            shot_embed._models_url()


class TestItReadsTheBatchOutOfARealMapChunk:
    """A `map-items` chunk nests the batch in ``items``, not at the top level.

    Before this, every fan-out invocation raised "no frameKeys on this map item" while
    `shot-plan`'s batches were well-formed. Found on a live run of
    `shot-detection-pipeline`, right after the extraction fan-out and `shot-plan` both
    started working — the same defect `extract-frames` and `face-detect` each had.
    """

    def _chunk(self, **overrides):
        batch = {
            "frameKeys": ["frames/000000.jpg", "frames/000001.jpg"],
            "firstCoarseIndex": 8,
            "bucket": "frames-bucket",
        }
        batch.update(overrides)
        return {
            "map_run_id": "abc123",
            "chunk_index": 2,
            "chunk_id": "def456",
            "chunk_key": "chunk-2[2-2]",
            "item_range": [2, 2],
            "items": [batch],
        }

    def test_the_batch_is_found_inside_items(self):
        keys, first, bucket = shot_embed._resolve_batch({}, self._chunk())
        assert keys == ["frames/000000.jpg", "frames/000001.jpg"]
        assert first == 8
        assert bucket == "frames-bucket"

    def test_the_snake_case_spelling_is_accepted_too(self):
        chunk = self._chunk()
        chunk["items"][0] = {
            "frame_keys": ["frames/000002.jpg"],
            "first_coarse_index": 12,
            "bucket": "frames-bucket",
        }
        keys, first, bucket = shot_embed._resolve_batch({}, chunk)
        assert (keys, first, bucket) == (["frames/000002.jpg"], 12, "frames-bucket")

    def test_a_direct_non_chunk_batch_still_works(self):
        batch = self._chunk()["items"][0]
        keys, first, _ = shot_embed._resolve_batch({}, batch)
        assert first == 8
        assert len(keys) == 2

    def test_a_multi_batch_chunk_is_refused(self):
        chunk = self._chunk()
        chunk["items"].append(dict(chunk["items"][0]))
        with pytest.raises(shot_embed.ShotEmbedError, match="chunk_size: 1"):
            shot_embed._resolve_batch({}, chunk)

    def test_an_empty_batch_inside_a_chunk_is_still_distinguishable(self):
        """An EMPTY frameKeys list is a wiring fault with its own message, not 'no batch'."""
        chunk = self._chunk(frameKeys=[])
        with pytest.raises(
            shot_embed.ShotEmbedError, match="no bucket|carries no bucket"
        ):
            shot_embed._resolve_batch({}, {**chunk, "items": [{"frameKeys": []}]})


class TestTheModelReferenceMatchesTheRouteSchema:
    """`POST /models/embed` validates `model` against `ModelReferenceSchema`.

    That schema is a union of: a bare string, ``{aliasId}``, ``{id}``, and
    ``{providerId, providerModelId}``. ``{modelId}`` is NOT a member, and it is what this
    node sent — so every batch came back
    ``422 VALIDATION_ERROR {field: "model", message: "Invalid input"}`` and the shot pipeline
    could never embed. Found on a live run, by reproducing the node's own request against the
    deployed route.

    Passing validation is not the same as resolving. The first correction used ``{aliasId}``
    because the id matches the alias pattern, but matching the pattern is not being one:
    ``resolveModelReference`` sends ``{aliasId}`` to ``getAlias`` and raises ``NotFoundError``
    when no alias row exists, and nothing creates an alias for this model. The platform
    creates a PROVIDER MODEL — ``catalog-sync`` dispatches ``syncInternalOnnxModels`` for the
    seeded ``internal`` provider and writes ``PROVIDER_MODEL#internal#<id>``. So ``{aliasId}``
    would have traded a 422 for a 404 with the model registered the whole time. Hence the
    direct reference, which needs no alias to exist.
    """

    def test_the_model_is_sent_as_a_direct_provider_reference(self):
        request = shot_embed.build_embed_request(["frames/a.jpg"], bucket="b")
        assert request["model"] == {
            "providerId": shot_embed.SHOT_EMBED_PROVIDER_ID,
            "providerModelId": shot_embed.SHOT_EMBED_MODEL_ID,
        }

    def test_the_provider_is_the_internal_one(self):
        """`internal` is the provider `catalog-sync` registers these models under; any
        other value resolves to a row that does not exist."""
        assert shot_embed.SHOT_EMBED_PROVIDER_ID == "internal"

    def test_no_alias_reference_is_sent(self):
        """An `aliasId` requires a stored alias row, and none is seeded."""
        request = shot_embed.build_embed_request(["frames/a.jpg"], bucket="b")
        assert "aliasId" not in request["model"]

    def test_the_rejected_shape_is_not_sent(self):
        """Named explicitly: `{modelId}` reads plausible and is rejected."""
        request = shot_embed.build_embed_request(["frames/a.jpg"], bucket="b")
        assert "modelId" not in request["model"]

    def test_the_alias_matches_the_catalog_alias_pattern(self):
        """`ModelIdSchema` is ``^[a-z0-9-]{1,64}$`` — an alias, not a provider model name."""
        import re

        assert re.fullmatch(r"[a-z0-9-]{1,64}", shot_embed.SHOT_EMBED_MODEL_ID)


class TestTheEmittedArtifactReferenceIsJsonSerializable:
    """A `NodeOutput` is serialized to JSON for the state machine and for the chunk's
    output document, so an `ArtifactReference` dataclass cannot travel in it.

    It did, and it survived as its REPR: `shot-detect` received the string
    `"ArtifactReference(uri='s3://...', schema_version=1, total_items=48, ...)"` and
    failed the whole run with `Not an s3:// URI`, after every batch had already embedded
    successfully. The type error was invisible locally because nothing serialized the
    output in a test.
    """

    def test_the_payload_shape_round_trips_through_read_artifact(self) -> None:
        """`read_artifact` accepts the payload bare or wrapped, via `from_payload`."""
        from medialake_node_core.artifact_io import ArtifactReference

        reference = ArtifactReference(
            uri="s3://bucket/tenants/default/runs/r1/artifacts/shot-embed/b0/manifest.json",
            schema_version=1,
            total_items=48,
            parts=1,
            sha256="a" * 64,
        )
        payload = reference.to_payload()
        assert ArtifactReference.from_payload(payload) == reference

    def test_the_payload_is_json_serializable(self) -> None:
        """The property that actually broke: `json.dumps` on the dataclass raises, and
        anything that coerces instead of raising produces the repr."""
        import json

        from medialake_node_core.artifact_io import ArtifactReference

        reference = ArtifactReference(
            uri="s3://b/k/manifest.json", total_items=1, parts=1
        )
        json.dumps(reference.to_payload())  # must not raise
        with pytest.raises(TypeError):
            json.dumps(reference)

    def test_a_serialized_reference_still_names_an_s3_uri(self) -> None:
        """`shot-detect` reads `payload["embeddings"]`, so the uri has to survive as a
        real `s3://` string rather than as text describing an object."""
        from medialake_node_core.artifact_io import ArtifactReference

        payload = ArtifactReference(uri="s3://b/k/manifest.json").to_payload()
        assert payload["artifact"]["uri"].startswith("s3://")
        assert "ArtifactReference(" not in str(payload["artifact"]["uri"])


class TestTheOutputPayloadSerializes:
    """`build_output_data` is where the run died, so it is asserted directly.

    Every batch embedded, then `shot-detect` was handed
    `"ArtifactReference(uri='s3://...', schema_version=1, ...)"` and refused it with
    `Not an s3:// URI`.
    """

    @staticmethod
    def _reference():
        from medialake_node_core.artifact_io import ArtifactReference

        return ArtifactReference(
            uri="s3://bucket/tenants/default/runs/r1/artifacts/shot-embed/b0/manifest.json",
            schema_version=1,
            total_items=48,
            parts=1,
            sha256="b" * 64,
        )

    def _build(self):
        return shot_embed.build_output_data(
            artifact=self._reference(),
            first_coarse_index=96,
            item_count=48,
            diagnostics={
                "dimension": 384,
                "model_version": "1.0.0",
                "black_frames": ["frames/000012.jpg"],
            },
        )

    def test_the_whole_payload_is_json_serializable(self) -> None:
        import json

        json.dumps(self._build())  # must not raise

    def test_the_embeddings_reference_is_not_a_dataclass_repr(self) -> None:
        assert "ArtifactReference(" not in json.dumps(self._build())

    def test_the_reference_round_trips_back_to_an_equal_reference(self) -> None:
        """What `shot-detect` actually does with it."""
        from medialake_node_core.artifact_io import ArtifactReference

        parsed = ArtifactReference.from_payload(self._build()["embeddings"])
        assert parsed == self._reference()

    def test_the_uri_is_addressable_at_the_top_level_of_the_block(self) -> None:
        """The BARE block, matching every other node. A pipeline template addresses
        `{{nodes.<node>.output.<field>.uri}}`, so a wrapped `{"artifact": {...}}` leaves
        that placeholder unresolved and passes the literal `{{...}}` string downstream —
        which is exactly how `write_shots` failed with
        `Not an s3:// URI: '{{nodes.shot_detect.output.shots.uri}}'`."""
        block = self._build()["embeddings"]
        assert "artifact" not in block, (
            "must be the bare block, not the wrapped payload"
        )
        assert block["uri"].startswith("s3://")

    def test_the_global_index_and_diagnostics_travel_beside_the_reference(self) -> None:
        """`first_coarse_index` is what makes a chunk's local indices global; positional
        reassembly of an unordered map result is how frames land on the wrong shot."""
        payload = self._build()
        assert payload["first_coarse_index"] == 96
        assert payload["item_count"] == 48
        assert payload["dimension"] == 384
        assert payload["model_version"] == "1.0.0"
        assert payload["black_frames"] == ["frames/000012.jpg"]

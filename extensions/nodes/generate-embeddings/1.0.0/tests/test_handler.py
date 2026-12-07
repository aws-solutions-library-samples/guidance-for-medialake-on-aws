"""Unit tests for the generate-embeddings node handler (2.0.0).

Covers the four things that would silently corrupt a vector index if wrong:

1. Media reaches the Models Service as an ``s3://`` URI, never a presigned URL —
   the provider reads the object itself, and a fetchable URL would either fail in
   the provider or force a size ceiling.
2. Clip vectors get distinct, time-bounded keys. Collapsing them would make a
   video's segments overwrite each other down to one vector.
3. The declared ``execution`` mode matches what the service answers, so a
   statically-wired Step Functions edge is never left dead.
4. The output surface is total — every key present on every outcome — because a
   missing key becomes the literal ``"{{nodes...}}"`` string in a downstream
   template and then a metadata value on a stored vector.

Plus the standard AI-node guard: no provider SDK in the handler.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import handler as handler_module
import pytest
from handler import handler, vector_key
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput


def _manifest_support():
    """The shared manifest reader (``extensions/nodes/tests/_manifest_support.py``).

    Loaded by path: this suite runs in its own pytest process, where that directory is
    not importable. It reads ``parameters`` / derived ``config_schema`` / ``defaults`` /
    handles through the platform's own code, which is what these assertions need since
    R4 removed ``fields``/``config_schema``/``default_values`` from manifests and the
    handle contract replaced authored ``types`` with ``kinds``.
    """
    import importlib.util
    import sys as _sys
    from pathlib import Path as _Path

    name = "_manifest_support_for_node_tests"
    if name in _sys.modules:
        return _sys.modules[name]
    path = _Path(__file__).resolve().parents[3] / "tests" / "_manifest_support.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    _sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

_MARENGO = {
    "kind": "providerModel",
    "providerId": "bedrock",
    "providerModelId": "twelvelabs.marengo-embed-3-0-v1:0",
}

#: Every key the node promises on every outcome. Asserted as a set equality, not
#: a subset: an accidentally-added key is as much a contract change as a missing
#: one, because downstream templates are written against this surface.
#:
#: 1.1.0 adds the three segmentation facts. They are on EVERY outcome including the
#: skip path, because a key that exists on success and not on skip produces a
#: ``KeyError`` in one branch only — the hardest kind of bug to notice.
EXPECTED_KEYS = {
    "asset_id",
    "representation_id",
    "modality",
    "dimension",
    "model",
    "vectors",
    "vector_count",
    "usage",
    # 2.0.0 removed the always-null `job_handle` key: the job is the Async job port.
    "skipped_reason",
    # What was REQUESTED of the model, carried so the store step records
    # `segmentation_method` / `segmentation_params` as fact rather than inferring
    # them. This is what retired the `model_native` taxonomy value.
    "segmentation",
    "embedding_options",
    "embedding_scopes",
}


class FakeModels:
    """Stub Models client recording embed calls and replaying one response."""

    def __init__(self, response: dict[str, Any]) -> None:
        self._response = response
        self.embed_calls: list[dict[str, Any]] = []

    def embed(
        self,
        model: Any,
        items: list[dict[str, Any]],
        *,
        async_: bool = False,
        options: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.embed_calls.append(
            {
                "model": model,
                "items": items,
                "async_": async_,
                "options": options,
                "metadata": metadata,
            }
        )
        return self._response


def _subject(
    *,
    uri: str | None,
    representation_id: str | None = "rep-9",
    purpose: str = "proxy/viewing",
) -> Any:
    """A resolved single-file subject."""
    from node_middleware.assets import ResolvedComponent, ResolvedSubject

    return ResolvedSubject(
        asset_id="asset-1",
        representation_id=representation_id or "",
        purpose=purpose,
        purpose_requested=[purpose],
        structure="single_file",
        primary_component_id="comp-1",
        components=[ResolvedComponent(component_id="comp-1", role="primary", uri=uri)],
        _signed=True,
    )


class FakeAssets:
    """Stub asset accessor answering from an ordered accepts list.

    Nothing matching RAISES, the way the real resolver does — there is no "pending"
    answer that a caller could mistake for "try again later".
    """

    def __init__(self, by_purpose: dict[str, Any]) -> None:
        self._by_purpose = by_purpose
        self.resolve_calls: list[list[str]] = []

    def resolve_subject(self, asset_id: str, *, accepts, **_kwargs) -> Any:
        from node_middleware.assets import SubjectUnresolvedError

        self.resolve_calls.append(list(accepts))
        for purpose in accepts:
            match = self._by_purpose.get(purpose)
            if match is not None:
                return match
        raise SubjectUnresolvedError(
            f"no representation on {asset_id!r} for accepts={list(accepts)!r}",
            asset_id=asset_id,
            accepts=list(accepts),
        )


def _make_ctx(
    models: FakeModels,
    assets: FakeAssets | None = None,
    **config_overrides: Any,
) -> NodeContext:
    config: dict[str, Any] = {
        "model": dict(_MARENGO),
        "modality": "image",
        "execution": "async",
        "purpose": "proxy/viewing",
        "dimension": 1024,
    }
    config.update(config_overrides)
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="generate-embeddings",
        instance_id="inst-1",
        version="1.0.0",
        config=config,
        models=models,
        assets=assets,
        logger=logging.getLogger("test-generate-embeddings"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


def _job_response(job_id: str = "job-1") -> dict[str, Any]:
    return {
        "jobId": job_id,
        "status": "queued",
        "statusUrl": f"/v1/models/jobs/{job_id}",
    }


def _inline_response(*vectors: list[float], clips: bool = False) -> dict[str, Any]:
    embeddings = []
    for index, vector in enumerate(vectors):
        metadata: dict[str, Any] = {"dim": len(vector), "scope": "whole"}
        if clips:
            metadata = {
                "dim": len(vector),
                "scope": "clip",
                "startMs": index * 6000,
                "endMs": (index + 1) * 6000,
            }
        embeddings.append({"id": "asset-1", "vector": vector, "metadata": metadata})
    return {
        "embeddings": embeddings,
        "provider": {
            "id": "bedrock",
            "modelId": "amazon.titan-embed-text-v2:0",
            "region": "us-east-1",
        },
        "usage": {"units": 1, "estimatedCostUsd": 0.0001},
    }


# ---------------------------------------------------------------------------
# Async path
# ---------------------------------------------------------------------------


class TestAsyncPath:
    def test_media_is_sent_as_an_s3_uri(self) -> None:
        """The provider reads the object; a presigned URL would fail inside it."""
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/tenants/t-1/proxy.jpg")})
        models = FakeModels(_job_response())
        ctx = _make_ctx(models, assets)

        handler.__wrapped__(ctx, NodeInput(data={"detail": {"asset_id": "asset-1"}}))

        item = models.embed_calls[0]["items"][0]
        assert item["content"] == {"s3Uri": "s3://b/tenants/t-1/proxy.jpg"}
        assert item["modality"] == "image"
        assert models.embed_calls[0]["async_"] is True

    def test_emits_a_job_handle_the_wait_node_can_correlate(self) -> None:
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.jpg")})
        models = FakeModels(_job_response("job-42"))
        ctx = _make_ctx(models, assets)

        out = handler.__wrapped__(ctx, NodeInput(data={"detail": {"asset_id": "asset-1"}}))

        # FLAT contract (mediaconvert-submit shape): the wait node reads
        # event_source/job_id from the TOP LEVEL of the upstream data dict —
        # a nested job_handle key would arrive as None/None and fail the wait.
        # The completion router correlates on exactly these two keys; a
        # different source string means the paused execution is never resumed.
        assert out.data["event_source"] == "media-lake.models"
        assert out.data["job_id"] == "job-42"
        # Asset context rides in metadata — the ONLY field the router carries
        # from the pending-job record into the completion job_handle.
        meta = out.data["metadata"]
        assert meta["asset_id"] == "asset-1"
        assert meta["representation_id"] == "rep-9"
        assert meta["modality"] == "image"

    def test_inline_answer_on_the_async_path_is_a_hard_error(self) -> None:
        """A dead wired branch must fail loudly, not produce an empty job handle."""
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.jpg")})
        models = FakeModels(_inline_response([0.1] * 1024))
        ctx = _make_ctx(models, assets)

        with pytest.raises(ValueError, match="answered inline.*re-save the pipeline"):
            handler.__wrapped__(ctx, NodeInput(data={"detail": {"asset_id": "asset-1"}}))

    def test_dimension_is_forwarded_as_an_option(self) -> None:
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.jpg")})
        models = FakeModels(_job_response())
        ctx = _make_ctx(models, assets, dimension=512)

        handler.__wrapped__(ctx, NodeInput(data={"detail": {"asset_id": "asset-1"}}))

        assert models.embed_calls[0]["options"] == {"dimension": 512}


# ---------------------------------------------------------------------------
# Inline path
# ---------------------------------------------------------------------------


class TestInlinePath:
    def test_text_embeds_inline_and_produces_one_asset_scoped_key(self) -> None:
        models = FakeModels(_inline_response([0.5] * 1024))
        ctx = _make_ctx(
            models,
            modality="text",
            execution="sync",
            text="a field of poppies at dusk",
            assetId="asset-1",
        )

        out = handler.__wrapped__(ctx, NodeInput(data={}))

        assert models.embed_calls[0]["async_"] is False
        assert models.embed_calls[0]["items"][0]["content"] == {
            "text": "a field of poppies at dusk"
        }
        assert out.data["vector_count"] == 1
        assert out.data["dimension"] == 1024
        # No representation resolved for text, so the key stays asset-scoped.
        assert out.data["vectors"][0]["key"] == "asset-1"
        assert out.data["model"]["provider_model_id"] == "amazon.titan-embed-text-v2:0"

    def test_clip_vectors_get_distinct_time_bounded_keys(self) -> None:
        """Collapsing clip keys would reduce a video to one vector at the store."""
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        models = FakeModels(_inline_response([0.1] * 1024, [0.2] * 1024, [0.3] * 1024, clips=True))
        ctx = _make_ctx(models, assets, modality="video", execution="sync")

        out = handler.__wrapped__(ctx, NodeInput(data={"detail": {"asset_id": "asset-1"}}))

        keys = [v["key"] for v in out.data["vectors"]]
        assert keys == [
            "asset-1#rep:rep-9#seg:0-6000",
            "asset-1#rep:rep-9#seg:6000-12000",
            "asset-1#rep:rep-9#seg:12000-18000",
        ]
        assert len(set(keys)) == 3
        assert out.data["vectors"][1]["start_ms"] == 6000
        assert out.data["vectors"][1]["end_ms"] == 12000

    def test_queued_answer_on_the_inline_path_is_a_hard_error(self) -> None:
        models = FakeModels(_job_response())
        ctx = _make_ctx(models, modality="text", execution="sync", text="x", assetId="a-1")

        with pytest.raises(ValueError, match="queued job.*re-save the pipeline"):
            handler.__wrapped__(ctx, NodeInput(data={}))

    def test_mixed_dimensions_report_none_rather_than_guessing(self) -> None:
        models = FakeModels(_inline_response([0.1] * 1024, [0.2] * 512, clips=True))
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        ctx = _make_ctx(models, assets, modality="video", execution="sync")

        out = handler.__wrapped__(ctx, NodeInput(data={"detail": {"asset_id": "asset-1"}}))

        assert out.data["dimension"] is None


# ---------------------------------------------------------------------------
# Resolution, validation and the output surface
# ---------------------------------------------------------------------------


class TestResolutionAndValidation:
    def test_asset_id_resolution_ladder(self) -> None:
        """config → detail.asset_id → asset_id, matching transcribe-audio."""
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.jpg")})

        models = FakeModels(_job_response())
        handler.__wrapped__(
            _make_ctx(models, assets, assetId="from-config"),
            NodeInput(data={"detail": {"asset_id": "from-detail"}, "asset_id": "from-flat"}),
        )
        assert models.embed_calls[0]["items"][0]["id"] == "from-config"

        models = FakeModels(_job_response())
        handler.__wrapped__(
            _make_ctx(models, assets),
            NodeInput(data={"detail": {"asset_id": "from-detail"}, "asset_id": "from-flat"}),
        )
        assert models.embed_calls[0]["items"][0]["id"] == "from-detail"

        models = FakeModels(_job_response())
        handler.__wrapped__(_make_ctx(models, assets), NodeInput(data={"asset_id": "from-flat"}))
        assert models.embed_calls[0]["items"][0]["id"] == "from-flat"

    def test_media_uri_override_bypasses_resolution(self) -> None:
        assets = FakeAssets({})
        models = FakeModels(_job_response())
        ctx = _make_ctx(models, assets, mediaUri="s3://b/fresh/proxy.jpg", assetId="asset-1")

        out = handler.__wrapped__(ctx, NodeInput(data={}))

        assert assets.resolve_calls == []
        assert models.embed_calls[0]["items"][0]["content"] == {"s3Uri": "s3://b/fresh/proxy.jpg"}
        # No representation was resolved, so none is claimed in the handle metadata.
        assert out.data["metadata"]["representation_id"] is None

    def test_https_media_uri_is_rejected_not_downloaded(self) -> None:
        models = FakeModels(_job_response())
        ctx = _make_ctx(models, FakeAssets({}), mediaUri="https://cdn/proxy.jpg", assetId="a-1")

        with pytest.raises(ValueError, match="must be an s3:// URI"):
            handler.__wrapped__(ctx, NodeInput(data={}))

    def test_an_unresolvable_representation_fails_when_configured_to(self) -> None:
        # Nothing matches -> the resolver raises, and the reason names WHICH refusal
        # it was rather than the single "still pending" that used to cover absent,
        # archived and denied alike.
        assets = FakeAssets({})
        ctx = _make_ctx(FakeModels(_job_response()), assets)

        with pytest.raises(ValueError, match="SubjectUnresolvedError"):
            handler.__wrapped__(ctx, NodeInput(data={"detail": {"asset_id": "asset-1"}}))

    def test_an_unresolvable_representation_skips_when_tolerated(self) -> None:
        assets = FakeAssets({})
        ctx = _make_ctx(FakeModels(_job_response()), assets, failOnMissing=False)

        out = handler.__wrapped__(ctx, NodeInput(data={"detail": {"asset_id": "asset-1"}}))

        assert out.status == "skipped"
        assert out.data["vector_count"] == 0
        assert "SubjectUnresolvedError" in out.data["skipped_reason"]

    def test_a_representation_with_no_uri_is_reported_as_such(self) -> None:
        # Distinct from "nothing resolved": something DID resolve, but it has no
        # object behind it, which is a data problem rather than a missing proxy.
        assets = FakeAssets({"proxy/viewing": _subject(uri=None)})
        ctx = _make_ctx(FakeModels(_job_response()), assets, failOnMissing=False)

        out = handler.__wrapped__(ctx, NodeInput(data={"detail": {"asset_id": "asset-1"}}))

        assert out.status == "skipped"
        assert "no S3 URI" in out.data["skipped_reason"]

    def test_empty_text_names_the_template_mistake(self) -> None:
        """An unresolved {{...}} is the most common authoring error here."""
        ctx = _make_ctx(
            FakeModels(_inline_response([0.1] * 8)),
            modality="text",
            execution="sync",
            text="   ",
            assetId="a-1",
        )
        with pytest.raises(
            ValueError, match=r"Text is required when Modality is Text.*\{\{\.\.\.\}\}"
        ):
            handler.__wrapped__(ctx, NodeInput(data={}))

    def test_unknown_modality_is_rejected(self) -> None:
        ctx = _make_ctx(FakeModels(_job_response()), FakeAssets({}), modality="hologram")
        with pytest.raises(ValueError, match="modality must be one of"):
            handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

    @pytest.mark.parametrize(
        "case",
        ["async", "sync", "skipped"],
        ids=["async-job", "inline-vectors", "skipped"],
    )
    def test_output_surface_is_total_on_every_outcome(self, case: str) -> None:
        if case == "async":
            assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.jpg")})
            ctx = _make_ctx(FakeModels(_job_response()), assets)
            out = handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))
            # The async path emits the flat job-handle contract, not the
            # envelope: the wait node reads these keys from data's top level.
            assert set(out.data) == {"event_source", "job_id", "metadata"}
            return
        elif case == "sync":
            ctx = _make_ctx(
                FakeModels(_inline_response([0.1] * 4)),
                modality="text",
                execution="sync",
                text="hello",
                assetId="a-1",
            )
            out = handler.__wrapped__(ctx, NodeInput(data={}))
        else:
            assets = FakeAssets({"proxy/viewing": _subject(uri=None)})
            ctx = _make_ctx(FakeModels(_job_response()), assets, failOnMissing=False)
            out = handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

        assert set(out.data) == EXPECTED_KEYS


def test_handler_imports_no_provider_sdk() -> None:
    """AI nodes route through the Models Service; a provider SDK here is a leak.

    Checked against import statements rather than the whole file, so prose that
    legitimately explains *why* a provider is not called directly is not mistaken
    for the violation it documents.
    """
    import re

    source = (Path(__file__).resolve().parents[1] / "src" / "handler.py").read_text()
    imports = " ".join(
        line.strip() for line in source.splitlines() if re.match(r"^\s*(import|from)\s+\S", line)
    ).lower()
    for forbidden in ("boto3", "botocore", "bedrock", "twelvelabs"):
        assert forbidden not in imports, f"handler imports '{forbidden}'"


# ---------------------------------------------------------------------------
# Vector key rule
# ---------------------------------------------------------------------------


class TestVectorKey:
    """The key IS the identity of a vector, so every axis of difference matters.

    The load-bearing case is ``#opt:``. Marengo returns several embeddings per
    clip sharing one time range (visual / audio / transcription); without that
    axis they collapse onto one key and the Indexes Service rejects the whole
    batch with "Request must not contain duplicate keys" — which is how the first
    live video run failed, after the embedding was already generated and paid for.
    """

    def test_whole_asset_embedding_keys_on_the_asset_alone(self) -> None:
        assert vector_key("a-1", None, None, None) == "a-1"

    def test_representation_is_part_of_identity(self) -> None:
        # A proxy and a master are different pixels, so different vectors.
        assert vector_key("a-1", "rep-9", None, None) == "a-1#rep:rep-9"

    def test_clip_bounds_are_part_of_identity(self) -> None:
        assert vector_key("a-1", "rep-9", 0, 6000) == "a-1#rep:rep-9#seg:0-6000"

    def test_embedding_option_separates_vectors_sharing_a_time_range(self) -> None:
        visual = vector_key("a-1", "rep-9", 0, 6000, "visual")
        audio = vector_key("a-1", "rep-9", 0, 6000, "audio")
        assert visual != audio
        assert visual.endswith("#opt:visual")
        assert audio.endswith("#opt:audio")

    def test_option_is_normalized_so_casing_cannot_fork_a_key(self) -> None:
        assert vector_key("a-1", None, None, None, " Visual ") == vector_key(
            "a-1", None, None, None, "visual"
        )

    def test_absent_axes_add_nothing(self) -> None:
        # Partial bounds are not a clip: a key claiming a range it cannot state
        # would not match the same content on re-embed.
        assert vector_key("a-1", None, 0, None) == "a-1"
        assert vector_key("a-1", None, None, None, "") == "a-1"

    def test_the_same_content_reproduces_the_same_key(self) -> None:
        # This is what makes a re-run overwrite rather than accumulate.
        first = vector_key("a-1", "rep-9", 6000, 12000, "audio")
        second = vector_key("a-1", "rep-9", 6000, 12000, "audio")
        assert first == second

    def test_integral_bounds_survive_a_float_or_string_from_json(self) -> None:
        """The `#seg:` axis must not depend on the provider's JSON number type.

        A `6000.0` or `"6000"` reaching a bare `isinstance(v, int)` check drops
        the axis, every clip of one representation collapses onto one key, and
        the write fails as "Request must not contain duplicate keys".
        """
        canonical = vector_key("a-1", "rep-9", 0, 6000)
        assert vector_key("a-1", "rep-9", 0.0, 6000.0) == canonical
        assert vector_key("a-1", "rep-9", "0", "6000") == canonical

    def test_a_fractional_bound_is_not_silently_truncated(self) -> None:
        # Truncating 6000.5 to 6000 would claim a range the vector does not have,
        # and two adjacent clips could then collide.
        assert vector_key("a-1", None, 0, 6000.5) == "a-1"

    def test_a_bool_is_not_treated_as_a_bound(self) -> None:
        # `bool` is an `int` subclass in Python; True keyed as 1 would be worse
        # than no axis at all.
        assert vector_key("a-1", None, True, True) == "a-1"

    def test_the_rule_is_byte_identical_across_both_nodes(self) -> None:
        """generate-embeddings and store-embeddings each carry a copy.

        The inline path builds keys in one and the asynchronous path in the
        other. If the copies drift, switching a pipeline between paths duplicates
        every vector instead of replacing it — and nothing else would catch it,
        because each node's own tests would still pass.
        """
        import inspect
        import re
        from pathlib import Path

        this_node = Path(inspect.getfile(handler_module)).resolve()
        nodes_root = this_node.parents[3]
        sources = sorted(nodes_root.glob("*-embeddings/*/src/handler.py"))
        assert len(sources) >= 2, f"expected both embedding nodes, found {sources}"

        def extracted(path: Path) -> str:
            text = path.read_text()
            match = re.search(r"^def vector_key\(.*?(?=^def |\Z)", text, re.MULTILINE | re.DOTALL)
            assert match, f"{path} declares no vector_key"
            return match.group(0).strip()

        bodies = {path: extracted(path) for path in sources}
        distinct = set(bodies.values())
        assert len(distinct) == 1, (
            "vector_key has diverged between the embedding nodes:\n"
            + "\n".join(str(p) for p in bodies)
        )


# ---------------------------------------------------------------------------
# 1.1.0 — requestable Marengo options
# ---------------------------------------------------------------------------


def _options_sent(models: FakeModels) -> dict:
    """The `options` block the node handed the Models Service."""
    return models.embed_calls[0]["options"] or {}


class TestEmbeddingOptionsAreRequestable:
    """The families, scopes and segmentation the node can now ask for.

    The property running through all of these: **an unset option is OMITTED, never
    defaulted to the provider's own value.** That is not a style choice. The Models
    Service used to pin video to `['visual','audio']` — narrower than Marengo 3.0's
    own `['visual','audio','transcription']` — and so suppressed the transcription
    family entirely, with nothing in the request or the response reporting that a
    family had been dropped. Re-sending a default from here would rebuild that bug
    one layer up.
    """

    def test_nothing_is_sent_when_nothing_is_configured(self) -> None:
        """The zero-config path must stay zero-config.

        `dimension` still rides because it has a real default on the node; the four
        new options must be absent so the model's own defaults apply.
        """
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        models = FakeModels(_job_response())
        ctx = _make_ctx(models, assets, modality="video")

        handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

        options = _options_sent(models)
        for key in ("embeddingOptions", "embeddingScopes", "segmentation", "fused"):
            assert key not in options, f"{key} was sent when not configured"

    def test_families_are_forwarded(self) -> None:
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        models = FakeModels(_job_response())
        ctx = _make_ctx(
            models,
            assets,
            modality="video",
            embeddingOptions=["visual", "audio", "transcription"],
        )

        handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

        assert _options_sent(models)["embeddingOptions"] == ["visual", "audio", "transcription"]

    def test_a_comma_separated_string_is_accepted(self) -> None:
        """Filling an array field as text is an ordinary thing for an author to do.

        Read as one option literally named `"visual,audio"` it would request a family
        the model has never heard of — a `ValidationException` at invoke time, from a
        config that looks right in the editor.
        """
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        models = FakeModels(_job_response())
        ctx = _make_ctx(models, assets, modality="video", embeddingOptions="visual, audio")

        handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

        assert _options_sent(models)["embeddingOptions"] == ["visual", "audio"]

    def test_an_unknown_family_is_refused_by_name(self) -> None:
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        ctx = _make_ctx(
            FakeModels(_job_response()), assets, modality="video", embeddingOptions=["speech"]
        )
        with pytest.raises(ValueError, match="speech"):
            handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

    def test_fused_is_not_a_requestable_family(self) -> None:
        """`fused` is a RETURNED option value, not a requestable one.

        Fusion is asked for with `fusedEmbedding`, which becomes
        `embeddingType: fused_embedding`. Accepting it in the family list would send
        a value the request schema has no field for.
        """
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        ctx = _make_ctx(
            FakeModels(_job_response()), assets, modality="video", embeddingOptions=["fused"]
        )
        with pytest.raises(ValueError, match="fused"):
            handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

    def test_scopes_are_forwarded(self) -> None:
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        models = FakeModels(_job_response())
        ctx = _make_ctx(models, assets, modality="video", embeddingScopes=["clip", "asset"])

        handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

        assert _options_sent(models)["embeddingScopes"] == ["clip", "asset"]

    def test_an_unknown_scope_is_refused(self) -> None:
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        ctx = _make_ctx(
            FakeModels(_job_response()), assets, modality="video", embeddingScopes=["shot"]
        )
        with pytest.raises(ValueError, match="shot"):
            handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

    def test_dynamic_duration_maps_to_min_duration(self) -> None:
        """One config field, two provider parameters, chosen by method.

        `dynamic` takes `minDurationSec` and `fixed` takes `durationSec`; the model
        rejects the wrong one. Exposing both fields would let an author pair them
        wrongly, so the node maps its single duration onto whichever the chosen
        method accepts.
        """
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        models = FakeModels(_job_response())
        ctx = _make_ctx(
            models,
            assets,
            modality="video",
            segmentationMethod="dynamic",
            segmentationDurationSec=3,
        )

        handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

        assert _options_sent(models)["segmentation"] == {"method": "dynamic", "minDurationSec": 3}

    def test_fixed_duration_maps_to_duration(self) -> None:
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        models = FakeModels(_job_response())
        ctx = _make_ctx(
            models,
            assets,
            modality="video",
            segmentationMethod="fixed",
            segmentationDurationSec=8,
        )

        handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

        assert _options_sent(models)["segmentation"] == {"method": "fixed", "durationSec": 8}

    def test_a_method_with_no_duration_sends_only_the_method(self) -> None:
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        models = FakeModels(_job_response())
        ctx = _make_ctx(models, assets, modality="video", segmentationMethod="dynamic")

        handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

        assert _options_sent(models)["segmentation"] == {"method": "dynamic"}

    def test_an_unknown_segmentation_method_is_refused(self) -> None:
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        ctx = _make_ctx(
            FakeModels(_job_response()), assets, modality="video", segmentationMethod="shot"
        )
        with pytest.raises(ValueError, match="segmentationMethod"):
            handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

    def test_fused_sets_the_flag(self) -> None:
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        models = FakeModels(_job_response())
        ctx = _make_ctx(models, assets, modality="video", fusedEmbedding=True)

        handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

        assert _options_sent(models)["fused"] is True

    @pytest.mark.parametrize(
        "option",
        [
            {"embeddingOptions": ["visual"]},
            {"embeddingScopes": ["clip"]},
            {"segmentationMethod": "dynamic"},
            {"fusedEmbedding": True},
        ],
        ids=["families", "scopes", "segmentation", "fused"],
    )
    def test_segmented_only_options_are_refused_for_an_image(self, option: dict) -> None:
        """Refused HERE so the message can name the node's own field.

        Marengo's error for an illegal field is a `oneOf` failure naming every branch
        of the request schema, which says nothing about which field was wrong.
        """
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.jpg")})
        ctx = _make_ctx(FakeModels(_job_response()), assets, modality="image", **option)
        with pytest.raises(ValueError, match="single embedding"):
            handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))


class TestSegmentationIsStampedOnTheOutput:
    """What was REQUESTED travels to the store step, so it is recorded as fact.

    This is the mechanism that retired the `model_native` taxonomy value: the
    producer knows which segmentation ran because it asked for it, so nothing
    downstream has to guess from the shape of the output.
    """

    def test_the_async_path_carries_it_inside_metadata(self) -> None:
        """`metadata` is the ONLY surviving channel on the async path.

        The wait node persists just `metadata` and the completion router rebuilds the
        payload as `{"job_handle": {event_source, job_id, metadata}}`. Anything put at
        the top level of the async output is discarded before the store step sees it.
        """
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        models = FakeModels(_job_response())
        ctx = _make_ctx(
            models,
            assets,
            modality="video",
            embeddingOptions=["visual", "audio", "transcription"],
            embeddingScopes=["clip"],
            segmentationMethod="dynamic",
            segmentationDurationSec=4,
        )

        out = handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

        metadata = out.data["metadata"]
        assert metadata["segmentation"] == {"method": "dynamic", "minDurationSec": 4}
        assert metadata["embedding_options"] == ["visual", "audio", "transcription"]
        assert metadata["embedding_scopes"] == ["clip"]

    def test_the_inline_path_carries_it_at_the_top_level(self) -> None:
        """Same facts, same key names, so the store step needs no branch on execution."""
        models = FakeModels(_inline_response([0.1] * 4))
        ctx = _make_ctx(
            models,
            modality="text",
            execution="sync",
            text="hello",
            assetId="a-1",
        )

        out = handler.__wrapped__(ctx, NodeInput(data={}))

        # Text is not segmented, so there is nothing to report — but the keys are
        # present, which is what keeps the surface total.
        assert out.data["segmentation"] is None
        assert out.data["embedding_options"] is None

    def test_the_skip_path_still_carries_the_keys(self) -> None:
        assets = FakeAssets({"proxy/viewing": _subject(uri=None)})
        ctx = _make_ctx(FakeModels(_job_response()), assets, failOnMissing=False)

        out = handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))

        assert out.status == "skipped"
        assert out.data["segmentation"] is None
        assert out.data["embedding_scopes"] is None


class TestTheManifestIsDrivenByTheModelCatalog:
    """The option dropdowns must come from the SELECTED MODEL, not from this manifest.

    Before this, the three Marengo family names were hardcoded in three separate
    places — the provider request builder's default map, this manifest's dropdown, and
    the `store-embeddings` routing keys. An encoder with different family names meant
    editing all three, and the first one missed failed at invoke time with a Bedrock
    `oneOf` error naming every branch of the request schema.

    `GET /models/selectable` returns `embeddingCapabilities` per provider model, and that
    is where the real choices live. The static `options` on these parameters remain only
    as a fallback for a client that has not read the model's capabilities.

    WHAT CHANGED, AND WHAT DID NOT. This class used to also pin a per-field
    `options_from_model: {depends_on, capability_key, default_key}` link. R4
    (`4ae9d3ec3`, "Declare parameters once") dropped that key from every manifest on
    the grounds that nothing read it, and that holds: no client resolves options from
    it — the canvas renders these as ordinary selects. So the link is not reinstated
    here; asserting it would demand metadata the platform deliberately stopped
    carrying, and the invariants that CAN still be checked are checked below.
    Re-adding capability-driven dropdowns is a canvas feature, and belongs with a
    `NodeParameter` field and a reader, not with this test.
    """

    @staticmethod
    def _manifest() -> dict:
        import json

        return json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text(encoding="utf-8")
        )

    @staticmethod
    def _field(manifest: dict, name: str) -> dict:
        return _manifest_support().parameter(manifest, name)

    #: Parameter -> the `embeddingCapabilities` key that supplies its real choices.
    _DRIVEN = {
        "embeddingOptions": "families",
        "embeddingScopes": "scopes",
        "segmentationMethod": "segmentationMethods",
        "fusedEmbedding": "supportsFused",
        "dimension": "fixedDimension",
    }

    def test_every_capability_driven_parameter_still_exists(self) -> None:
        """Each parameter the model capabilities drive is still declared.

        The capability keys are published by the Models Service; this is the half of
        the pairing that lives here. A renamed or dropped parameter would leave a
        capability with nothing to drive.
        """
        names = _manifest_support().parameter_names(self._manifest())
        missing = sorted(set(self._DRIVEN) - names)
        assert not missing, f"capability-driven parameters no longer declared: {missing}"

    def test_the_node_declares_the_model_the_capabilities_come_from(self) -> None:
        """The capabilities ride on the MODEL picker's response, so a model field must exist.

        `model` is the `model_reference` parameter whose picker response carries
        `embeddingCapabilities`; without one there is nowhere for the choices to come from.
        """
        manifest = self._manifest()
        model_params = [
            p for p in _manifest_support().parameters(manifest) if p["type"] == "model_reference"
        ]
        assert [p["name"] for p in model_params] == ["model"]
        assert model_params[0].get("capability") == "embed"

    def test_the_fallback_values_agree_with_what_the_node_accepts(self) -> None:
        """A fallback that offers something the handler refuses is worse than none.

        The static options are only a fallback, but a client using them must not be
        able to build a config this node rejects.
        """
        manifest = self._manifest()
        offered = {o["value"] for o in self._field(manifest, "embeddingOptions")["options"]}
        assert offered <= handler_module.EMBEDDING_OPTIONS, (
            f"manifest offers {sorted(offered - handler_module.EMBEDDING_OPTIONS)}, which the "
            "handler refuses"
        )

        scopes = {o["value"] for o in self._field(manifest, "embeddingScopes")["options"]}
        assert scopes <= handler_module.EMBEDDING_SCOPES

        methods = {
            o["value"] for o in self._field(manifest, "segmentationMethod")["options"] if o["value"]
        }
        assert methods <= handler_module.SEGMENTATION_METHODS

    def test_fused_is_offered_as_a_flag_and_never_as_a_family(self) -> None:
        """`fused` comes BACK as an option value but is asked for a different way.

        Fusion is requested through `embeddingType: fused_embedding`, so offering it in
        the family dropdown would let an author send a value the request schema has no
        field for. The two are easy to conflate precisely because the response reuses
        the option name.
        """
        manifest = self._manifest()
        offered = {o["value"] for o in self._field(manifest, "embeddingOptions")["options"]}
        assert "fused" not in offered
        assert "fused" not in handler_module.EMBEDDING_OPTIONS
        # `boolean` since R4 collapsed the `checkbox` synonym into it.
        assert self._field(manifest, "fusedEmbedding")["type"] == "boolean"

    def test_fused_defaults_to_off_but_is_fully_supported(self) -> None:
        """Supported end to end, and off by default — two separate facts.

        OFF because a fused vector answers a different question from the per-family
        ones, and most retrieval wants the families. SUPPORTED because every link in
        the chain exists: this checkbox, the Models Service's `embeddingType`, the
        normalizer accepting the `fused` option, `store-embeddings` mapping it to
        `multimodal`, and a `video-multimodal-segment` index to hold the result.
        Ticking the box needs no other change.

        The description must not still warn that storing will fail — it did while the
        index was undeclared, and a stale warning is worse than none because it tells
        an author not to use something that works.
        """
        field = self._field(self._manifest(), "fusedEmbedding")
        assert field.get("default") is False
        assert "will refuse" not in field["description"]
        assert "multimodal" in field["description"]

    def test_the_fused_family_has_somewhere_to_go(self) -> None:
        """The declaration that makes "supported" true rather than aspirational.

        Read from the canonical vector-plane declarations, so this fails if the
        multimodal index is ever removed while the checkbox still offers fusion —
        which is exactly the trap this pairing exists to close.
        """
        import importlib.util
        import sys

        path = (
            Path(__file__).resolve().parents[5]
            / "backend"
            / "src"
            / "indexes"
            / "infra"
            / "vector_mappings.py"
        )
        assert path.exists(), f"canonical declarations not found at {path}"
        spec = importlib.util.spec_from_file_location("_vm_under_test", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        finally:
            sys.modules.pop(spec.name, None)

        multimodal = [
            d for d in module.SYSTEM_VECTOR_INDEXES if d["representation"] == "multimodal"
        ]
        assert multimodal, (
            "this node offers a fusedEmbedding checkbox but no vector index declares "
            "representation 'multimodal', so a fused vector would be refused at the "
            "store step. Either declare one or remove the checkbox."
        )
        assert {d["modality"] for d in multimodal} == {"video"}


# ---------------------------------------------------------------------------
# 2.0.0: each payload matches the port it is emitted on
# ---------------------------------------------------------------------------

#: What the skip payload cannot carry: it names no model and has no vector rows.
_SKIP_ABSENT = (
    "model.provider_id",
    "model.provider_model_id",
    "model.region",
    "vectors[].key",
    "vectors[].vector",
    "vectors[].start_ms",
    "vectors[].end_ms",
    "vectors[].embedding_option",
)


class TestPayloadsMatchTheirPorts:
    def test_inline_payload_matches_embeddings(self) -> None:
        models = FakeModels(_inline_response([0.5] * 8))
        ctx = _make_ctx(models, modality="text", execution="sync", text="hello", assetId="a-1")
        out = handler.__wrapped__(ctx, NodeInput(data={}))
        assert_output_matches_manifest(out.data, _MANIFEST, handle="embeddings", label="inline")

    def test_async_payload_matches_async_job(self) -> None:
        assets = FakeAssets({"proxy/viewing": _subject(uri="s3://b/p.mp4")})
        ctx = _make_ctx(FakeModels(_job_response()), assets, modality="video")
        out = handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))
        assert_output_matches_manifest(out.data, _MANIFEST, handle="job_handle", label="async")

    @pytest.mark.parametrize("execution", ["async", "sync"])
    def test_skip_payload_matches_embeddings_on_both_paths(self, execution: str) -> None:
        assets = FakeAssets({"proxy/viewing": _subject(uri=None)})
        ctx = _make_ctx(
            FakeModels(_job_response()), assets, execution=execution, failOnMissing=False
        )
        out = handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a-1"}))
        assert out.status == "skipped"
        assert "job_handle" not in out.data
        assert_output_matches_manifest(
            out.data, _MANIFEST, handle="embeddings", absent_ok=_SKIP_ABSENT, label="skip"
        )


# ---------------------------------------------------------------------------
# 2.0.0: Execution is derived, never chosen
# ---------------------------------------------------------------------------


def _conditions():
    """``shared_utilities.node_conditions``, the evaluator the pipelines service runs."""
    import sys as _sys

    layer = Path(__file__).resolve().parents[5] / "layers" / "shared-utilities" / "python"
    if str(layer) not in _sys.path:
        _sys.path.append(str(layer))
    from shared_utilities import node_conditions  # noqa: PLC0415

    return node_conditions


def _param(name: str) -> dict:
    return next(p for p in _MANIFEST["parameters"] if p["name"] == name)


class TestExecutionIsDerived:
    @pytest.mark.parametrize(
        ("modality", "model", "expected"),
        [
            ("text", _MARENGO, "sync"),
            ("text", {"kind": "alias", "aliasId": "default-embed"}, "async"),
            ("text", "bedrock/amazon.titan-embed-text-v2:0", "async"),
            ("image", _MARENGO, "async"),
            ("video", _MARENGO, "async"),
            ("audio", {"kind": "alias", "aliasId": "default-embed"}, "async"),
        ],
    )
    def test_the_rule(self, modality: str, model: Any, expected: str) -> None:
        value, _reason = _conditions().derive(
            _param("execution")["derived"], {"modality": modality, "model": model}
        )
        assert value == expected

    @pytest.mark.parametrize(
        ("execution", "port"), [("sync", "embeddings"), ("async", "job_handle")]
    )
    def test_exactly_one_data_port_fires_for_each_value(self, execution: str, port: str) -> None:
        nc = _conditions()
        data_ports = [
            o
            for o in _MANIFEST["connections"]["outputs"]
            if not set(o["kinds"]) & {"error", "trigger"}
        ]
        firing = [o["name"] for o in data_ports if nc.fires(o, {"execution": execution})]
        assert firing == [port]

    def test_execution_is_not_chosen(self) -> None:
        execution = _param("execution")
        assert "default" not in execution
        assert execution["face"] is False

    def test_text_is_required_only_for_text(self) -> None:
        nc = _conditions()
        text = _param("text")
        assert "default" not in text
        assert nc.evaluate(text["required_when"], {"modality": "text"})
        assert not nc.evaluate(text["required_when"], {"modality": "image"})

    def test_failing_on_missing_media_is_declared(self) -> None:
        assert set(_param("failOnMissing")["decides_failure"]) == {"when_true", "when_false"}

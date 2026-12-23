"""Unit tests for the analyze-image node handler.

Verifies the node resolves the asset's image to an **anonymously fetchable**
URL (presigning cookie-gated CloudFront resolutions — found live as a 403 in
the Models Service), injects it into the configured image slot, delegates the
invocation to the Models Service with a prompt referenced by id, parses the
model's JSON answer, and never imports a provider SDK.

Three inputs beyond the asset are each covered below:

* ``imageUri`` — an explicit ``s3://`` / ``https://`` image that BYPASSES asset
  resolution, which is the only way to analyze a video frame (an asset's
  representations resolve to the video, never to a still).
* ``maxTokens`` — sent as ``input.maxTokens`` so a rich structured answer is
  not truncated mid-object.
* list indexes in ``{{path}}`` interpolation, so a Map chunk item
  (``{items: [...]}``) is addressable.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import handler as handler_module
import pytest
from handler import handler
from node_middleware import NodeContext, NodeInput


class FakeModels:
    """Stub Models client recording invoke calls and replaying a response."""

    def __init__(self, response: dict[str, Any]) -> None:
        self._response = response
        self.invoke_calls: list[dict[str, Any]] = []

    def invoke(
        self,
        *,
        model: Any,
        input: dict[str, Any],
        mode: str,
        prompt: dict[str, Any],
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.invoke_calls.append(
            {"model": model, "input": input, "mode": mode, "prompt": prompt, "metadata": metadata},
        )
        return self._response


def _subject(
    *,
    uri: str | None = None,
    delivery: str | None = None,
    signed_url: str | None = None,
    purpose: str = "proxy/viewing",
) -> Any:
    """A resolved single-file subject, already signed."""
    from node_middleware.assets import ResolvedComponent, ResolvedSubject

    return ResolvedSubject(
        asset_id="asset-1",
        representation_id="rep-1",
        purpose=purpose,
        purpose_requested=[purpose],
        structure="single_file",
        primary_component_id="comp-1",
        components=[
            ResolvedComponent(
                component_id="comp-1",
                role="primary",
                kind="image",
                uri=uri,
                signed_url=signed_url,
                delivery=delivery,
            )
        ],
        _signed=True,
    )


class FakeAssets:
    """Stub asset accessor answering from an ordered accepts list.

    Mirrors the real resolver: ONE call carries the whole preference order, and
    nothing matching raises rather than reporting an indistinguishable "pending".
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


class FakeS3Client:
    """Stub S3 client recording presign calls."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def generate_presigned_url(
        self, *, ClientMethod: str, Params: dict[str, Any], ExpiresIn: int
    ) -> str:
        self.calls.append({"method": ClientMethod, "params": Params, "expires_in": ExpiresIn})
        return f"https://{Params['Bucket']}.s3.amazonaws.com/{Params['Key']}?X-Amz-Signature=test"


_DIRECT_REF = {
    "kind": "providerModel",
    "providerId": "bedrock",
    "providerModelId": "anthropic.claude-3-5-sonnet-20240620-v1:0",
}


def _make_ctx(
    models: FakeModels,
    assets: FakeAssets,
    *,
    config_overrides: dict[str, Any] | None = None,
) -> NodeContext:
    config: dict[str, Any] = {
        "model": dict(_DIRECT_REF),
        "prompt": {"promptId": "image-topic-summary", "range": "^1"},
    }
    if config_overrides:
        config.update(config_overrides)
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="analyze-image",
        instance_id="inst-1",
        version="1.1.0",
        config=config,
        models=models,
        assets=assets,
        logger=logging.getLogger("test-analyze-image"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


def _ok_response(
    text: str = '{"topics": ["sky", "field"], "summary": "A field."}',
) -> dict[str, Any]:
    return {
        "output": {"messages": [{"role": "assistant", "content": text}]},
        "provider": {"id": "bedrock", "modelId": "anthropic.claude-3-5-sonnet-20240620-v1:0"},
        "usage": {"inputTokens": 500, "outputTokens": 60},
        "diagnostics": {"promptVersion": "1.0.0", "enforcementMode": "native_structured_output"},
    }


@pytest.fixture(autouse=True)
def _reset_s3_client():
    handler_module._s3_client = None
    yield
    handler_module._s3_client = None


def test_an_asset_travels_as_a_reference_the_models_service_resolves() -> None:
    """v3: the image variable is an asset reference, never a URL this node minted.

    The Models Service resolves the representation the prompt's variable asks for,
    so no cookie-gated or presigned URL is ever built here for an asset.
    """
    signed = "https://bucket.s3.amazonaws.com/k?X-Amz-Signature=abc"
    assets = FakeAssets({"proxy/viewing": _subject(signed_url=signed, delivery="presigned")})
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, assets)

    handler.__wrapped__(ctx, NodeInput(data={"detail": {"asset_id": "asset-1"}}))

    variables = models.invoke_calls[0]["prompt"]["variables"]
    assert variables["image"] == {"assetId": "asset-1", "accepts": "proxy"}
    assert models.invoke_calls[0]["prompt"]["promptRef"] == {
        "promptId": "image-topic-summary",
        "range": "^1",
    }
    assert "slots" not in models.invoke_calls[0]["prompt"]


def test_a_cloudfront_asset_is_not_presigned_here() -> None:
    """The cookie-gated URL that 403'd the Models Service is no longer this node's
    problem: an asset goes as a reference and the service resolves it itself."""
    fake_s3 = FakeS3Client()
    handler_module._s3_client = fake_s3
    assets = FakeAssets(
        {
            "proxy/viewing": _subject(
                signed_url="https://dxxxx.cloudfront.net/media/proxy/t/a/rep/proxy.webp",
                uri="s3://content-bucket/tenants/t-1/assets/asset-1/proxy.webp",
                delivery="cloudfront",
            )
        }
    )
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, assets)

    handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-1"}))

    assert models.invoke_calls[0]["prompt"]["variables"]["image"] == {"assetId": "asset-1", "accepts": "proxy"}
    assert fake_s3.calls == []


def test_falls_back_through_purposes_until_immediate() -> None:
    """No proxy → the next accepts entry (the ingested original) wins."""
    signed = "https://bucket.s3.amazonaws.com/orig?X-Amz-Signature=abc"
    assets = FakeAssets(
        {
            # No proxy/viewing entry at all — absence is what makes the next
            # accepts entry win. There is no "pending" answer any more.
            "source/original": _subject(signed_url=signed, delivery="presigned"),
        }
    )
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, assets)

    handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-1"}))

    # ONE call carrying the whole ordered preference, not one probe per purpose.
    assert assets.resolve_calls == [["proxy/viewing", "source/original"]]
    assert models.invoke_calls[0]["prompt"]["variables"]["image"] == {"assetId": "asset-1", "accepts": "proxy"}


def test_no_usable_representation_raises() -> None:
    assets = FakeAssets({})
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, assets)

    with pytest.raises(ValueError, match="no usable image representation"):
        handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-1"}))
    assert models.invoke_calls == []


def test_the_image_variable_overrides_a_stale_upstream_mapping() -> None:
    """The freshly resolved image must always win over a mapped variable of the same name."""
    signed = "https://bucket.s3.amazonaws.com/k?X-Amz-Signature=abc"
    assets = FakeAssets({"proxy/viewing": _subject(signed_url=signed, delivery="presigned")})
    models = FakeModels(_ok_response())
    ctx = _make_ctx(
        models,
        assets,
        config_overrides={
            "variables": {"image": "{{stale.url}}", "note": "{{note}}"},
        },
    )

    handler.__wrapped__(
        ctx,
        NodeInput(
            data={
                "asset_id": "asset-1",
                "stale": {"url": "https://old.example/img.png"},
                "note": "check colors",
            }
        ),
    )

    variables = models.invoke_calls[0]["prompt"]["variables"]
    assert variables["image"] == {"assetId": "asset-1", "accepts": "proxy"}
    assert variables["note"] == "check colors"


def test_parses_fenced_json_and_surfaces_topics_and_summary() -> None:
    text = '```json\n{"topics": ["sunset"], "summary": "A sunset."}\n```'
    assets = FakeAssets(
        {
            "proxy/viewing": _subject(
                signed_url="https://b.s3.amazonaws.com/k?X-Amz-Signature=s",
                delivery="presigned",
            )
        }
    )
    models = FakeModels(_ok_response(text))
    ctx = _make_ctx(models, assets)

    out = handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-1"}))

    assert out.data["analysis"] == {"topics": ["sunset"], "summary": "A sunset."}
    assert out.data["topics"] == ["sunset"]
    assert out.data["summary"] == "A sunset."
    assert out.data["analysis_text"] == text
    assert out.data["prompt_diagnostics"]["promptVersion"] == "1.0.0"


def test_missing_prompt_or_model_config_raises() -> None:
    assets = FakeAssets({})
    models = FakeModels(_ok_response())

    ctx = _make_ctx(models, assets, config_overrides={"model": None})
    with pytest.raises(ValueError, match="'model' config field is required"):
        handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a"}))

    ctx = _make_ctx(models, assets, config_overrides={"prompt": {}})
    with pytest.raises(ValueError, match="must reference a prompt by promptId"):
        handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a"}))


# ---------------------------------------------------------------------------
# Explicit imageUri
# ---------------------------------------------------------------------------


def test_explicit_s3_image_uri_bypasses_asset_resolution() -> None:
    """The whole point of the field: no representation lookup happens at all.

    On a video asset every purpose resolves to the video, so going through the
    resolver would hand the vision model an .mp4. An explicit frame URI must
    therefore never touch ``ctx.assets``.
    """
    fake_s3 = FakeS3Client()
    handler_module._s3_client = fake_s3
    assets = FakeAssets({"proxy/viewing": _subject(signed_url="https://should.not/be/used")})
    models = FakeModels(_ok_response())
    ctx = _make_ctx(
        models,
        assets,
        config_overrides={"imageUri": "s3://frames-bucket/frames/00008.40.jpg"},
    )

    out = handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-1"}))

    assert assets.resolve_calls == []
    assert fake_s3.calls == [
        {
            "method": "get_object",
            "params": {"Bucket": "frames-bucket", "Key": "frames/00008.40.jpg"},
            "expires_in": handler_module._PRESIGN_EXPIRES_IN,
        }
    ]
    slots = models.invoke_calls[0]["prompt"]["variables"]
    assert "X-Amz-Signature" in slots["image"]
    assert out.data["image_source"] == "explicit_uri"
    # The UNSIGNED uri is what gets recorded — a presigned URL is a credential.
    assert out.data["image_uri"] == "s3://frames-bucket/frames/00008.40.jpg"
    assert "X-Amz-Signature" not in out.data["image_uri"]


def test_explicit_https_image_uri_is_passed_through_unsigned() -> None:
    assets = FakeAssets({})
    models = FakeModels(_ok_response())
    url = "https://example.test/frames/00008.40.jpg"
    ctx = _make_ctx(models, assets, config_overrides={"imageUri": url})

    handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-1"}))

    assert models.invoke_calls[0]["prompt"]["variables"]["image"] == url


def test_explicit_image_uri_needs_no_asset_id_at_all() -> None:
    """A Map chunk carrying only frame URIs has no asset id to offer."""
    handler_module._s3_client = FakeS3Client()
    models = FakeModels(_ok_response())
    ctx = _make_ctx(
        models,
        FakeAssets({}),
        config_overrides={"imageUri": "s3://b/frames/1.jpg"},
    )

    out = handler.__wrapped__(ctx, NodeInput(data={}))

    assert out.data["asset_id"] == ""
    assert models.invoke_calls[0]["prompt"]["variables"]["image"]


def test_explicit_image_uri_resolves_a_map_chunk_item_by_index() -> None:
    """``{{items.0.uri}}`` must resolve — the middleware hands a processor
    iteration ``{chunk_index, items: [...]}``, so every per-item reference goes
    through a list index, so a dict-only walker would return None here."""
    handler_module._s3_client = FakeS3Client()
    models = FakeModels(_ok_response())
    assets = FakeAssets({})
    ctx = _make_ctx(models, assets, config_overrides={"imageUri": "{{items.0.uri}}"})

    out = handler.__wrapped__(
        ctx,
        NodeInput(
            data={
                "chunk_index": 3,
                "items": [{"uri": "s3://b/frames/00011.30.jpg", "t": 11.3}],
            }
        ),
    )

    assert out.data["image_uri"] == "s3://b/frames/00011.30.jpg"
    assert assets.resolve_calls == []


def test_out_of_range_and_non_numeric_list_segments_do_not_resolve() -> None:
    """A list index that misses must yield nothing, not an IndexError."""
    walk = handler_module._resolve_path
    chunk = {"items": [{"uri": "a"}]}
    assert walk(chunk, "items.4.uri") is None
    assert walk(chunk, "items.x.uri") is None
    assert walk(chunk, "items.-1.uri") is None
    assert walk(chunk, "items.0.uri") == "a"


def test_unresolvable_image_uri_reference_falls_back_to_asset_resolution() -> None:
    """A {{path}} that resolves to nothing must NOT be sent as a literal.

    Interpolation returns "" for a missing path, so the node falls through to
    the asset branch rather than asking the model to fetch "{{frame.uri}}".
    """
    signed = "https://bucket.s3.amazonaws.com/k?X-Amz-Signature=abc"
    assets = FakeAssets({"proxy/viewing": _subject(signed_url=signed, delivery="presigned")})
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, assets, config_overrides={"imageUri": "{{frame.uri}}"})

    out = handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-1"}))

    assert assets.resolve_calls == [["proxy/viewing", "source/original"]]
    assert out.data["image_source"] == "asset_representation"
    assert models.invoke_calls[0]["prompt"]["variables"]["image"] == {"assetId": "asset-1", "accepts": "proxy"}


def test_neither_image_uri_nor_asset_id_raises() -> None:
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, FakeAssets({}))

    with pytest.raises(ValueError, match="could not resolve an image to analyze"):
        handler.__wrapped__(ctx, NodeInput(data={}))
    assert models.invoke_calls == []


@pytest.mark.parametrize(
    "bad_uri",
    [
        "s3://bucket-only-no-key",
        "frames/00008.40.jpg",
        "http://insecure.test/f.jpg",
    ],
)
def test_unusable_explicit_image_uri_raises(bad_uri: str) -> None:
    """Fail loudly rather than guess: a bucket with no key presigns to a 404,
    and http:// would leak the fetch in clear text."""
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, FakeAssets({}), config_overrides={"imageUri": bad_uri})

    with pytest.raises(ValueError, match="must be an s3://bucket/key URI"):
        handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a"}))
    assert models.invoke_calls == []


# ---------------------------------------------------------------------------
# maxTokens
# ---------------------------------------------------------------------------


#: The maxTokens tests pin only maxTokens: 1.3.0 sends ``low`` effort when unset.
_NO_EFFORT: dict[str, Any] = {"reasoningEffort": "none"}


def _invoke_with_max_tokens(config_overrides: dict[str, Any]) -> dict[str, Any]:
    handler_module._s3_client = FakeS3Client()
    models = FakeModels(_ok_response())
    ctx = _make_ctx(
        models,
        FakeAssets({}),
        config_overrides={"imageUri": "s3://b/f.jpg", **config_overrides},
    )
    handler.__wrapped__(ctx, NodeInput(data={"asset_id": "a"}))
    return models.invoke_calls[0]["input"]


def test_max_tokens_defaults_to_4096_when_unset() -> None:
    """A vision prompt returning one object per detected graphic is exactly the
    shape a provider's low default truncates mid-object."""
    assert _invoke_with_max_tokens(_NO_EFFORT) == {"maxTokens": 4096}


def test_max_tokens_override_is_forwarded() -> None:
    assert _invoke_with_max_tokens({**_NO_EFFORT, "maxTokens": 512}) == {"maxTokens": 512}


def test_max_tokens_zero_leaves_it_to_the_provider() -> None:
    assert _invoke_with_max_tokens({**_NO_EFFORT, "maxTokens": 0}) == {}


def test_unparseable_max_tokens_falls_back_to_the_default() -> None:
    """Never silently drop the cap because a config value was malformed."""
    assert _invoke_with_max_tokens({**_NO_EFFORT, "maxTokens": "lots"}) == {"maxTokens": 4096}


# ---------------------------------------------------------------------------
# Map eligibility is a manifest fact — assert it, since map-items fails closed
# ---------------------------------------------------------------------------


def test_manifest_declares_an_explicitly_safe_write_scope() -> None:
    """``map-items`` treats an UNDECLARED write_scope as ``shared_resource`` and
    rejects the processor, so the declaration is load-bearing, not cosmetic."""
    import json

    version_root = Path(handler_module.__file__).resolve().parents[1]
    manifest = json.loads((version_root / "node-manifest.json").read_text())
    assert manifest["version"] == "1.0.0"
    assert manifest["write_scope"] in {"read_only", "item_isolated", "aggregate_only"}
    assert manifest["map_compatible"] is True


def test_handler_source_has_no_provider_sdk_imports() -> None:
    """AI nodes must delegate to the Models Service — no provider SDK in-node.

    boto3 appears only inside ``_get_s3_client`` for presigning; assert no
    bedrock/anthropic/openai client usage.
    """
    source = (Path(handler_module.__file__)).read_text()
    for forbidden in ("bedrock", "anthropic", "openai.", "fireworks"):
        assert forbidden not in source.lower(), forbidden


def test_an_unsigned_cloudfront_subject_still_goes_as_a_reference() -> None:
    """The delivery plane of the resolver's URL no longer matters for an asset: the
    node never ships that URL (the 403 on a test deployment came from doing so)."""
    unsigned = _subject(
        signed_url="https://dxxxx.cloudfront.net/media/proxy/t/a/proxy.webp",
        uri="s3://content-bucket/t/a/proxy.webp",
        delivery="cloudfront",
    )
    unsigned._signed = False
    assets = FakeAssets({"proxy/viewing": unsigned})
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, assets)

    handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-1"}))

    assert models.invoke_calls[0]["prompt"]["variables"]["image"] == {"assetId": "asset-1", "accepts": "proxy"}


def test_the_default_model_is_an_active_bedrock_model() -> None:
    """The default is not Claude 3.5 Sonnet (20240620), which Bedrock shut down:
    that default fails every call that does not set a model."""
    import json

    manifest = json.loads((Path(__file__).resolve().parents[1] / "node-manifest.json").read_text())
    model = next(p for p in manifest["parameters"] if p["name"] == "model")
    assert model["default"] == {
        "kind": "providerModel",
        "providerId": "bedrock",
        "providerModelId": "anthropic.claude-sonnet-5-5",
    }


# ---------------------------------------------------------------------------
# reasoningEffort
# ---------------------------------------------------------------------------


def test_reasoning_effort_is_sent_as_input_reasoning() -> None:
    assert _invoke_with_max_tokens({"reasoningEffort": "low"}) == {
        "maxTokens": 4096,
        "reasoning": {"effort": "low"},
    }


@pytest.mark.parametrize("value", ["", "none"])
def test_no_reasoning_effort_sends_the_1_1_0_request(value: Any) -> None:
    """``none`` (or empty) keeps a model without reasoning working: no setting is sent."""
    assert _invoke_with_max_tokens({"reasoningEffort": value}) == {"maxTokens": 4096}


@pytest.mark.parametrize("config", [{}, {"reasoningEffort": None}])
def test_an_absent_reasoning_effort_is_low(config: dict[str, Any]) -> None:
    """1.3.0: absent means the manifest default, ``low`` — 1.2.0 sent no setting."""
    assert _invoke_with_max_tokens(config) == {
        "maxTokens": 4096,
        "reasoning": {"effort": "low"},
    }


def test_an_unknown_reasoning_effort_is_refused_naming_the_node() -> None:
    with pytest.raises(ValueError, match="analyze-image: reasoningEffort"):
        _invoke_with_max_tokens({"reasoningEffort": "max"})


def test_the_manifest_defaults_reasoning_effort_to_low() -> None:
    """Sonnet 5.5 thinks at high effort unless bounded, and the thinking shares
    maxTokens with the answer, so the default model needs a bounded default effort."""
    import json

    manifest = json.loads((Path(__file__).resolve().parents[1] / "node-manifest.json").read_text())
    effort = next(p for p in manifest["parameters"] if p["name"] == "reasoningEffort")
    assert effort["default"] == "low"
    assert [o["value"] for o in effort["options"]] == ["none", "low", "medium", "high"]


def test_turning_the_safety_checker_off_rides_on_the_request_metadata() -> None:
    """The setting travels with the call; the Models Service checks the permission."""
    assets = FakeAssets({"proxy/viewing": _subject(signed_url="https://b/k?X-Amz-Signature=a", delivery="presigned")})
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, assets, config_overrides={"safetyChecker": False})

    handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-1"}))

    assert models.invoke_calls[0]["metadata"] == {"safetyChecker": False}
    # The default sends nothing: the service's default (on) applies.
    models2 = FakeModels(_ok_response())
    handler.__wrapped__(_make_ctx(models2, assets), NodeInput(data={"asset_id": "asset-1"}))
    assert models2.invoke_calls[0]["metadata"] == {}


def test_a_label_or_exact_version_binding_is_sent_as_is() -> None:
    assets = FakeAssets({"proxy/viewing": _subject(signed_url="https://b/k?X-Amz-Signature=a", delivery="presigned")})
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, assets, config_overrides={"prompt": {"promptId": "p", "label": "production"}})
    handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-1"}))
    assert models.invoke_calls[0]["prompt"]["promptRef"] == {"promptId": "p", "label": "production"}

    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, assets, config_overrides={"prompt": {"promptId": "p", "version": "2.1.0"}})
    handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-1"}))
    assert models.invoke_calls[0]["prompt"]["promptRef"] == {"promptId": "p", "version": "2.1.0"}


# ---------------------------------------------------------------- 1.3.0 hedgeAfterSeconds


class SlowFirstModels:
    """The first call answers after ``first_delay`` seconds, every later one at once."""

    def __init__(self, first_delay: float, *, first_fails: bool = False) -> None:
        import threading

        self.first_delay = first_delay
        self.first_fails = first_fails
        self.calls = 0
        self._lock = threading.Lock()

    def invoke(self, **request: Any) -> dict[str, Any]:
        import time

        with self._lock:
            self.calls += 1
            n = self.calls
        if n == 1:
            time.sleep(self.first_delay)
            if self.first_fails:
                raise RuntimeError("first call failed")
        return _ok_response(f'{{"call": {n}}}')


def test_no_hedge_sends_one_request():
    models = SlowFirstModels(0.0)
    out = handler_module._invoke_hedged(models, 0, model="m")
    assert models.calls == 1 and out["output"]["messages"][0]["content"] == '{"call": 1}'


def test_a_slow_answer_is_raced_by_a_second_request_and_the_first_to_arrive_is_kept():
    models = SlowFirstModels(2.0)
    out = handler_module._invoke_hedged(models, 0.05, model="m")
    assert models.calls == 2 and out["output"]["messages"][0]["content"] == '{"call": 2}'


def test_an_answer_inside_the_hedge_time_sends_no_second_request():
    models = SlowFirstModels(0.0)
    handler_module._invoke_hedged(models, 5, model="m")
    assert models.calls == 1


def test_a_failed_slow_call_still_returns_the_other_answer():
    models = SlowFirstModels(0.1, first_fails=True)
    out = handler_module._invoke_hedged(models, 0.05, model="m")
    assert out["output"]["messages"][0]["content"] == '{"call": 2}'


@pytest.mark.parametrize("raw", ["soon", -1, 601])
def test_an_invalid_hedge_time_is_refused(raw):
    with pytest.raises(ValueError, match="hedgeAfterSeconds"):
        handler_module._resolve_hedge_seconds({"hedgeAfterSeconds": raw})


def test_the_hedge_is_off_by_default():
    assert handler_module._resolve_hedge_seconds({}) == 0.0
    assert handler_module._resolve_hedge_seconds({"hedgeAfterSeconds": "15"}) == 15.0

"""``NodeContext.record_model_invocation*`` — contributions for provenance."""

from __future__ import annotations

from medialake_node_core.context import NodeContext


def _ctx() -> NodeContext:
    return NodeContext(
        tenant_id="t",
        pipeline_id="p",
        execution_id="e",
        instance_id="n_1",
        correlation_id="c",
        node_id="analyze-text",
        version="1.1.0",
    )


def test_records_a_contract_contribution_and_drops_what_names_no_call():
    ctx = _ctx()
    ctx.record_model_invocation(
        invocation_id="inv-1",
        prompt_id="greeter",
        prompt_version=2,
        prompt_name="Greeter",
        prompt_slug="greeter",
        provider_id="bedrock",
        model_id="claude",
        model_name="Claude",
    )
    ctx.record_model_invocation(prompt_id="x", prompt_version=9)  # no invocation/model → nothing
    assert ctx.model_invocations == [
        {
            "role": "analyze-text",
            "invocationId": "inv-1",
            "model": {
                "kind": "model",
                "id": "claude",
                "coordinate": "bedrock/claude",
                "nameAtWrite": "Claude",
            },
            "prompt": {
                "kind": "prompt",
                "id": "greeter",
                "version": 2,
                "coordinate": "greeter",
                "nameAtWrite": "Greeter",
            },
            "assurance": "asserted",
            "hops": 0,
        }
    ]


def test_from_result_reads_the_models_service_snapshot():
    ctx = _ctx()
    result = {
        "output": {"messages": [{"role": "assistant", "content": "…"}]},
        "provider": {"id": "bedrock", "modelId": "anthropic.claude-3-haiku", "region": "us-east-1"},
        "diagnostics": {
            "promptVersion": 4,
            "enforcementMode": "native_structured_output",
            "invocationId": "inv-abc",
        },
        "generation": {
            "invocationId": "inv-abc",
            "invokedAt": "2026-10-02T21:00:00.000Z",
            "enforcementMode": "native_structured_output",
            "model": {
                "kind": "model",
                "id": "mdl_haiku",
                "coordinate": "bedrock/anthropic.claude-3-haiku",
                "nameAtWrite": "Claude 3 Haiku",
            },
            "prompt": {
                "kind": "prompt",
                "id": "01M3PRODUCTSHOT",
                "version": 4,
                "coordinate": "product-shot-description",
                "nameAtWrite": "Product Shot Description",
            },
        },
    }
    record = ctx.record_model_invocation_from_result(
        result, prompt_id="product-shot-description", prompt_alias="latest", role="description"
    )
    assert record == {
        "role": "description",
        "invocationId": "inv-abc",
        "invokedAt": "2026-10-02T21:00:00.000Z",
        "enforcementMode": "native_structured_output",
        "model": {
            "kind": "model",
            "id": "mdl_haiku",
            "coordinate": "bedrock/anthropic.claude-3-haiku",
            "nameAtWrite": "Claude 3 Haiku",
        },
        "prompt": {
            "kind": "prompt",
            "id": "01M3PRODUCTSHOT",
            "version": 4,
            "coordinate": "product-shot-description",
            "nameAtWrite": "Product Shot Description",
        },
        "promptAlias": "latest",
        "assurance": "asserted",
        "hops": 0,
    }
    assert ctx.model_invocations == [record]


def test_from_result_tolerates_a_bare_or_partial_result():
    ctx = _ctx()
    assert ctx.record_model_invocation_from_result(None, prompt_id="p") is None
    # No invocation id and no model: nothing identifies a call, so nothing is recorded.
    assert ctx.record_model_invocation_from_result({"output": {}}, prompt_id="p") is None
    assert ctx.model_invocations == []


def test_from_result_without_a_snapshot_falls_back_to_identities_only():
    """A result that predates the Models snapshot still attributes — by id, with
    empty names rather than guessed ones."""
    ctx = _ctx()
    record = ctx.record_model_invocation_from_result(
        {
            "provider": {"id": "bedrock", "modelId": "m"},
            "diagnostics": {"promptVersion": 1, "invocationId": "inv-xyz"},
        },
        prompt_id="image-topic-summary",
    )
    assert record["invocationId"] == "inv-xyz"
    assert record["model"] == {
        "kind": "model",
        "id": "m",
        "coordinate": "bedrock/m",
        "nameAtWrite": "",
    }
    assert record["prompt"] == {
        "kind": "prompt",
        "id": "image-topic-summary",
        "version": 1,
        "nameAtWrite": "",
    }


def test_an_absent_invocation_id_records_nothing():
    """An invocation id is the join to the ledger and the graph; without it the
    contribution cannot be verified or de-duplicated, so it is not a contribution."""
    ctx = _ctx()
    record = ctx.record_model_invocation_from_result(
        {"provider": {"id": "bedrock", "modelId": "m"}, "diagnostics": {"promptVersion": 1}},
        prompt_id="p",
    )
    assert record is None and ctx.model_invocations == []

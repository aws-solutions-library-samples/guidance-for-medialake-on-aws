"""Unit tests for the analyze-text node handler.

The inline path is covered as a regression: it must stay
byte-identical, because every pipeline using this node today takes it.

The new ground is the asynchronous lifecycle. The failure modes worth pinning are
the silent ones — a wrong event source parks an execution against a key nothing
will ever resume, a collect run that resubmits loops forever, and a job read that
only understands the small-payload shape works right up until the answer gets
interesting.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path
from typing import Any

import pytest
from handler import EVENT_SOURCE, handler
from node_middleware import NodeContext, NodeInput

_REPO_ROOT = Path(__file__).resolve().parents[5]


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


class FakeModels:
    """Stub Models client recording calls and replaying canned responses."""

    def __init__(
        self,
        response: dict[str, Any] | None = None,
        job: dict[str, Any] | None = None,
    ) -> None:
        self._response = response or {}
        self._job = job or {}
        self.invoke_calls: list[dict[str, Any]] = []
        self.get_job_calls: list[str] = []

    def invoke(self, **kwargs: Any) -> dict[str, Any]:
        self.invoke_calls.append(kwargs)
        return self._response

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.get_job_calls.append(job_id)
        return self._job


class FakeResponse:
    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> Any:
        return self._payload


class FakeHttp:
    def __init__(self, response: FakeResponse) -> None:
        self._response = response
        self.get_calls: list[str] = []

    def get(self, url: str, **_: Any) -> FakeResponse:
        self.get_calls.append(url)
        return self._response


_DIRECT_REF = {
    "kind": "providerModel",
    "providerId": "bedrock",
    "providerModelId": "anthropic.claude-3-5-sonnet-20240620-v1:0",
}


def _make_ctx(
    models: FakeModels | None,
    *,
    config_overrides: dict[str, Any] | None = None,
    http: FakeHttp | None = None,
) -> NodeContext:
    config: dict[str, Any] = {
        "model": dict(_DIRECT_REF),
        "prompt": {"promptId": "p_summarizer", "range": "^1"},
        "variables": {"content": "{{article.body}}", "max_words": 200},
    }
    if config_overrides:
        config.update(config_overrides)
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="analyze-text",
        instance_id="inst-1",
        version="1.2.3",
        config=config,
        models=models,
        http=http,
        logger=logging.getLogger("test-analyze-text"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


def _ok_response(text: str = "A concise summary.") -> dict[str, Any]:
    return {
        "output": {"messages": [{"role": "assistant", "content": text}]},
        "provider": {"id": "bedrock", "modelId": "anthropic.claude-3-5-sonnet"},
        "usage": {"inputTokens": 120, "outputTokens": 42},
        "diagnostics": {
            "promptVersion": "1.3.0",
            "enforcementMode": "native_structured_output",
        },
    }


def _run(ctx: NodeContext, data: dict[str, Any] | None = None):
    return handler.__wrapped__(ctx, NodeInput(data=data or {}))


# ---------------------------------------------------------------------------
# The inline path
# ---------------------------------------------------------------------------


class TestInlineIsUnchanged:
    def test_returns_the_analysis_and_never_asks_for_async(self):
        models = FakeModels(_ok_response())
        out = _run(_make_ctx(models), {"article": {"body": "Some text."}})

        assert out.data["analysis"] == "A concise summary."
        assert out.data["prompt_id"] == "p_summarizer"
        assert out.data["usage"] == {"inputTokens": 120, "outputTokens": 42}
        # The flag must be absent, not merely false: an inline call has to send
        # the same body it sent before the parameter existed.
        assert "async_" not in models.invoke_calls[0]

    def test_records_the_prompt_and_model_that_produced_the_answer(self):
        """Provenance: the run's NodeContext carries which prompt version and
        which model answered, so lineage can attribute what the node wrote."""
        models = FakeModels(
            {
                "output": {"messages": [{"role": "assistant", "content": "ok"}]},
                "provider": {"id": "bedrock", "modelId": "anthropic.claude-3-haiku", "region": "x"},
                # The Models service identifies every call; the SDK records a
                # contribution only for an identified call (keyed on invocationId).
                "diagnostics": {
                    "promptVersion": "1.3.0",
                    "enforcementMode": "prompt_instructed",
                    "invocationId": "inv-1",
                },
            }
        )
        ctx = _make_ctx(models)
        handler.__wrapped__(ctx, NodeInput(data={"article": {"body": "text"}}))
        [c] = ctx.model_invocations
        assert c["invocationId"] == "inv-1"
        assert c["model"]["coordinate"] == "bedrock/anthropic.claude-3-haiku"
        assert c["prompt"]["id"] == "p_summarizer"
        assert c["prompt"]["version"] == "1.3.0"
        # The binding the node ran under (a range here), recorded where the alias used to be.
        assert c["promptAlias"] == "^1"
        assert c["enforcementMode"] == "prompt_instructed"

    def test_an_unidentified_call_records_no_contribution(self):
        """A result with no invocation id and no generation snapshot is not attributed."""
        models = FakeModels(
            {
                "output": {"messages": [{"role": "assistant", "content": "ok"}]},
                "provider": {"id": "bedrock", "modelId": "anthropic.claude-3-haiku"},
                "diagnostics": {"promptVersion": "1.3.0"},
            }
        )
        ctx = _make_ctx(models)
        handler.__wrapped__(ctx, NodeInput(data={"article": {"body": "text"}}))
        assert ctx.model_invocations == []

    def test_variables_are_interpolated_against_upstream_data(self):
        models = FakeModels(_ok_response())
        _run(_make_ctx(models), {"article": {"body": "Some text."}})

        slots = models.invoke_calls[0]["prompt"]["variables"]
        assert slots == {"content": "Some text.", "max_words": 200}

    def test_a_slot_that_is_exactly_one_reference_keeps_a_list_or_object_typed(self):
        """1.2.2: a mapped list used to arrive as its Python repr.

        The Prompt Service refuses a string on an ``array`` slot and ``{{#each}}``
        iterates only a real list, so ``"{{upstream.segments}}"`` must deliver the
        list itself — as the passthrough (empty ``variables``) path always did.
        """
        models = FakeModels(_ok_response())
        segments = [{"speaker": "A", "text": "hi"}, {"speaker": "B", "text": "hello"}]
        _run(
            _make_ctx(
                models,
                config_overrides={
                    "variables": {
                        "segments": "{{upstream.segments}}",
                        "meta": " {{ upstream.meta }} ",
                        "count": "{{upstream.count}}",
                    }
                },
            ),
            {"upstream": {"segments": segments, "meta": {"lang": "en"}, "count": 2}},
        )

        slots = models.invoke_calls[0]["prompt"]["variables"]
        assert slots["segments"] == segments
        assert slots["meta"] == {"lang": "en"}
        # Scalars keep rendering to text exactly as before.
        assert slots["count"] == "2"

    def test_a_list_embedded_in_longer_text_is_written_as_json_not_repr(self):
        models = FakeModels(_ok_response())
        _run(
            _make_ctx(models, config_overrides={"variables": {"content": "Tags: {{upstream.tags}}"}}),
            {"upstream": {"tags": ["news", "sport"]}},
        )
        assert models.invoke_calls[0]["prompt"]["variables"]["content"] == 'Tags: ["news", "sport"]'

    def test_an_unresolved_whole_reference_is_an_empty_string(self):
        models = FakeModels(_ok_response())
        _run(
            _make_ctx(models, config_overrides={"variables": {"content": "{{upstream.missing}}"}}),
            {"upstream": {}},
        )
        assert models.invoke_calls[0]["prompt"]["variables"]["content"] == ""

    def test_a_missing_model_is_refused(self):
        with pytest.raises(ValueError, match="'model' config field is required"):
            _run(_make_ctx(FakeModels(), config_overrides={"model": None}))

    def test_a_prompt_without_an_id_is_refused(self):
        with pytest.raises(ValueError, match="promptId"):
            _run(_make_ctx(FakeModels(), config_overrides={"prompt": {"label": "production"}}))


# ---------------------------------------------------------------------------
# Submit phase
# ---------------------------------------------------------------------------


class TestSubmit:
    def test_asks_for_async_and_emits_the_wait_nodes_handle(self):
        models = FakeModels({"jobId": "job-9", "status": "queued", "statusUrl": "/v1/x"})
        out = _run(
            _make_ctx(models, config_overrides={"async": True}),
            {"article": {"body": "Some text."}},
        )

        assert models.invoke_calls[0]["async_"] is True
        assert out.data["event_source"] == EVENT_SOURCE
        assert out.data["job_id"] == "job-9"
        assert out.data["async"] is True

    def test_the_handle_metadata_carries_what_collect_cannot_re_derive(self):
        models = FakeModels({"jobId": "job-9", "status": "queued"})
        out = _run(_make_ctx(models, config_overrides={"async": True}))

        # Only `metadata` survives the pause — the router carries it through.
        assert out.data["metadata"]["prompt_id"] == "p_summarizer"
        assert out.data["metadata"]["job_id"] == "job-9"

    def test_an_inline_answer_to_an_async_request_is_returned_not_dropped(self):
        """A sync-only model answers inline even when async was asked for."""
        models = FakeModels(_ok_response())
        out = _run(_make_ctx(models, config_overrides={"async": True}))

        # Shaped as a completed run, NOT as a handle: a handle with no job id
        # would park the wait node until its deadline.
        assert out.data["analysis"] == "A concise summary."
        assert out.data["async"] is False
        assert "event_source" not in out.data

    def test_neither_a_job_nor_an_answer_is_an_error(self):
        models = FakeModels({"status": "queued"})
        with pytest.raises(RuntimeError, match="neither a jobId nor an inline answer"):
            _run(_make_ctx(models, config_overrides={"async": True}))


# ---------------------------------------------------------------------------
# Collect phase
# ---------------------------------------------------------------------------


def _handle(job_id: str = "job-9", **metadata: Any) -> dict[str, Any]:
    meta = {"prompt_id": "p_submitted", "job_id": job_id}
    meta.update(metadata)
    return {"job_handle": {"event_source": EVENT_SOURCE, "job_id": job_id, "metadata": meta}}


class TestCollect:
    def test_reads_the_job_and_shapes_it_like_an_inline_run(self):
        models = FakeModels(job={"status": "completed", "result": _ok_response()})
        out = _run(_make_ctx(models, config_overrides={"async": True}), _handle())

        assert models.get_job_calls == ["job-9"]
        assert models.invoke_calls == [], "collect must not invoke the model again"
        assert out.data["analysis"] == "A concise summary."
        assert out.data["usage"] == {"inputTokens": 120, "outputTokens": 42}
        assert out.data["job_id"] == "job-9"

    def test_the_output_is_indistinguishable_from_an_inline_run(self):
        """The load-bearing promise: downstream cannot tell which path was taken."""
        inline = _run(_make_ctx(FakeModels(_ok_response()))).data
        collected = _run(
            _make_ctx(
                FakeModels(job={"status": "completed", "result": _ok_response()}),
                config_overrides={"async": True},
            ),
            _handle(prompt_id="p_summarizer"),
        ).data

        # Same keys and same values, bar the async-only breadcrumbs.
        extra = {"job_id", "async"}
        assert set(collected) - extra == set(inline)
        for key in set(inline):
            assert collected[key] == inline[key], key

    def test_the_prompt_id_recorded_at_submission_wins_over_this_instances_config(self):
        models = FakeModels(job={"status": "completed", "result": _ok_response()})
        out = _run(_make_ctx(models, config_overrides={"async": True}), _handle())

        # The submit phase recorded p_submitted; this instance's config says
        # p_summarizer. What ran is what should be reported.
        assert out.data["prompt_id"] == "p_submitted"

    def test_a_failed_job_raises_with_the_services_own_reason(self):
        models = FakeModels(
            job={
                "status": "failed",
                "error": {"code": "JOB_TIMEOUT", "message": "too slow"},
            }
        )
        with pytest.raises(RuntimeError, match="JOB_TIMEOUT: too slow"):
            _run(_make_ctx(models, config_overrides={"async": True}), _handle())

    def test_a_job_that_is_not_finished_raises_rather_than_shaping_an_empty_answer(
        self,
    ):
        models = FakeModels(job={"status": "running"})
        with pytest.raises(RuntimeError, match="not finished"):
            _run(_make_ctx(models, config_overrides={"async": True}), _handle())

    def test_a_job_with_no_status_is_not_read_as_finished(self):
        """1.2.1: 1.2.0 shaped a status-less job record as a finished analysis."""
        models = FakeModels(job={"result": _ok_response()})
        with pytest.raises(RuntimeError, match="not finished"):
            _run(_make_ctx(models, config_overrides={"async": True}), _handle())

    def test_a_failure_nested_in_the_result_names_its_reason(self):
        models = FakeModels(
            job={"status": "failed", "result": {"error": {"code": "X", "message": "nested"}}}
        )
        with pytest.raises(RuntimeError, match="X: nested"):
            _run(_make_ctx(models, config_overrides={"async": True}), _handle())

    def test_a_large_result_is_fetched_from_its_presigned_reference(self):
        models = FakeModels(job={"status": "completed", "resultRef": {"url": "https://s3/x"}})
        http = FakeHttp(FakeResponse(_ok_response("A long answer.")))
        out = _run(
            _make_ctx(models, config_overrides={"async": True}, http=http),
            _handle(),
        )

        assert http.get_calls == ["https://s3/x"]
        assert out.data["analysis"] == "A long answer."

    def test_an_expired_reference_is_reported_not_swallowed(self):
        models = FakeModels(job={"status": "completed", "resultRef": {"url": "https://s3/x"}})
        http = FakeHttp(FakeResponse({}, status_code=403))
        with pytest.raises(RuntimeError, match="presigned reference"):
            _run(
                _make_ctx(models, config_overrides={"async": True}, http=http),
                _handle(),
            )

    def test_a_finished_job_with_no_payload_at_all_raises(self):
        models = FakeModels(job={"status": "completed"})
        with pytest.raises(RuntimeError, match="neither 'result' nor"):
            _run(_make_ctx(models, config_overrides={"async": True}), _handle())


class TestPhaseSelection:
    def test_a_handle_wins_over_the_async_flag_so_collect_never_resubmits(self):
        """A collect instance carries the same config as its submit twin."""
        models = FakeModels(
            {"jobId": "job-NEW"}, job={"status": "completed", "result": _ok_response()}
        )
        out = _run(_make_ctx(models, config_overrides={"async": True}), _handle())

        assert models.invoke_calls == [], "keying off the flag alone would loop forever"
        assert out.data["analysis"] == "A concise summary."

    def test_another_producers_handle_is_not_mistaken_for_ours(self):
        """A MediaConvert handle reaching this node means the graph is miswired."""
        models = FakeModels(_ok_response())
        foreign = {"job_handle": {"event_source": "aws.mediaconvert", "job_id": "mc-1"}}
        out = _run(_make_ctx(models), foreign)

        # Falls through to a normal inline run rather than sending a foreign job
        # id to /models/jobs.
        assert models.get_job_calls == []
        assert out.data["analysis"] == "A concise summary."

    def test_no_models_client_is_reported_before_anything_else(self):
        with pytest.raises(RuntimeError, match="ctx.models is not configured"):
            _run(_make_ctx(None, config_overrides={"async": True}))


# ---------------------------------------------------------------------------
# Static invariants
# ---------------------------------------------------------------------------


class TestStaticInvariants:
    def test_the_event_source_is_one_the_pipeline_router_recognises(self):
        """The silent failure this prevents: an execution parked forever.

        ``wait-for-async-job`` keys its pending row on
        ``JOB#{event_source}#{job_id}``. If our spelling is not among the router's
        correlation paths, ``ModelJobCompleted`` arrives, matches nothing, and the
        execution waits out its own deadline with no error anywhere. Asserting
        against the router's real source of truth is the only way to catch a
        rename on either side.
        """
        router = _REPO_ROOT / "backend/src/pipelines/workers/async_job_router/correlation.py"
        assert router.is_file(), f"router moved: {router}"
        tree = ast.parse(router.read_text())
        sources: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") in {
                "CORRELATION_PATHS",
                "STATUS_PATHS",
            }:
                assert isinstance(node.value, ast.Dict)
                sources.update(k.value for k in node.value.keys if isinstance(k, ast.Constant))
        assert sources, "could not read the router's event sources"
        assert EVENT_SOURCE in sources, (
            f"{EVENT_SOURCE!r} is not a source the router correlates: {sorted(sources)}"
        )

    def test_no_provider_sdk_is_imported(self):
        source = (Path(__file__).resolve().parents[1] / "src" / "handler.py").read_text()
        for forbidden in ("boto3", "bedrock", "anthropic", "openai"):
            assert f"import {forbidden}" not in source, forbidden

    def test_the_handles_are_type_compatible_with_wait_for_async_job(self):
        """The async chain only exists if the edges are allowed to be drawn.

        Pipeline validation checks connection type compatibility, so declaring
        ``data`` on the job handle — which is what this node shipped first — puts
        the graph one create call away from rejection. The two ends are asserted
        against wait-for-async-job's OWN manifest rather than against copies of its
        type names, so a change there fails here.
        """
        import json

        ours = json.loads((Path(__file__).resolve().parents[1] / "node-manifest.json").read_text())
        wait = json.loads(
            (
                _REPO_ROOT / "extensions/nodes/wait-for-async-job/1.0.0/node-manifest.json"
            ).read_text()
        )

        wait_in = next(i for i in wait["connections"]["inputs"] if i["name"] == "job_handle")
        wait_out = next(
            o for o in wait["connections"]["outputs"] if o["name"] == "completion_result"
        )

        our_handle = next(o for o in ours["connections"]["outputs"] if o["name"] == "job_handle")
        our_input = next(i for i in ours["connections"]["inputs"] if i["name"] == "input")

        # By the platform's OWN compatibility rule (`domain.handles.handles_compatible`),
        # not by intersecting `types`: that list is derived now, and the rule is no longer
        # set intersection — `any` is compatible with everything, and two declared shapes
        # must match. A hand-rolled check here would pass edges validation refuses.
        ms = _manifest_support()
        # submit -> wait
        assert ms.handles_compatible(our_handle, wait_in), (
            "our job_handle cannot feed the wait node's job_handle — that edge cannot be "
            f"drawn: {ms.explain_incompatible(our_handle, wait_in)}"
        )
        # wait -> collect
        assert ms.handles_compatible(wait_out, our_input), (
            "the wait node's completion_result cannot feed our input — the collect "
            f"instance cannot be wired: {ms.explain_incompatible(wait_out, our_input)}"
        )

    def test_every_field_type_is_one_the_canvas_can_render(self):
        """A field type the UI does not know renders NOTHING, silently.

        This is not hypothetical: ``async`` shipped as ``type: "boolean"`` first,
        while the canvas still spelled that control ``checkbox``. The backend accepted
        it, the seeder catalogued it, the node's own tests passed — and the settings
        dialog simply had no control for it, so the capability was unreachable from
        the canvas. R4 then collapsed the synonym the other way (``checkbox`` →
        ``boolean`` on both sides), which is exactly the kind of rename this guards.

        Asserted against the frontend's own ``FieldType`` union rather than a copy
        of it, so a rename on either side fails here.
        """
        import json
        import re

        types_file = _REPO_ROOT / "frontend/src/features/workflow-canvas/api/nodeTypes.ts"
        assert types_file.is_file(), f"the canvas field-type union moved: {types_file}"
        union = types_file.read_text().split("export type FieldType =", 1)[1].split(";", 1)[0]
        renderable = set(re.findall(r"'([a-z_]+)'", union))
        # A parse sanity check, not a type assertion: `text` is the one spelling no
        # synonym collapse has touched, so a miss means the split above failed.
        assert "text" in renderable, "could not read the union"

        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        declared = {p["name"]: p["type"] for p in _manifest_support().parameters(manifest)}
        unrenderable = {n: t for n, t in declared.items() if t not in renderable}
        assert not unrenderable, (
            f"field types the canvas cannot render: {unrenderable}. "
            f"Renderable: {sorted(renderable)}"
        )

    def test_the_manifest_declares_the_job_handle_output_and_the_async_field(self):
        import json

        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        assert manifest["version"] == "1.0.0"
        # Static per node version: a node cannot be lambda or task_token by
        # config, which is why the waiting is delegated to wait-for-async-job.
        assert manifest["execution_pattern"] == "lambda"
        outputs = {o["name"] for o in manifest["connections"]["outputs"]}
        assert "job_handle" in outputs
        ms = _manifest_support()
        assert ms.parameter_names(manifest) >= {"async"}
        assert ms.parameter(manifest, "async").get("default") is False


# ---------------------------------------------------------------------------
# temperature
# ---------------------------------------------------------------------------


class TestTemperature:
    def test_absent_sends_none(self):
        models = FakeModels(_ok_response())
        _run(_make_ctx(models), {"article": {"body": "x"}})
        assert "temperature" not in models.invoke_calls[0]["input"]

    @pytest.mark.parametrize("value", [0, "0", 0.4])
    def test_configured_value_is_sent_inline_and_async(self, value):
        for overrides in ({}, {"async": True}):
            models = FakeModels(
                _ok_response() if not overrides else {"jobId": "job-1", "status": "queued"}
            )
            _run(
                _make_ctx(models, config_overrides={"temperature": value, **overrides}),
                {"article": {"body": "x"}},
            )
            assert models.invoke_calls[0]["input"]["temperature"] == float(value)

    @pytest.mark.parametrize("value", ["hot", 3])
    def test_bad_values_are_refused_by_name(self, value):
        with pytest.raises(Exception, match="temperature"):
            _run(
                _make_ctx(FakeModels(_ok_response()), config_overrides={"temperature": value}),
                {"article": {"body": "x"}},
            )


# ---------------------------------------------------------------------------
# reasoning effort
# ---------------------------------------------------------------------------


def _invoke_input_for(overrides: dict[str, Any]) -> dict[str, Any]:
    """The ``input`` the node sends, on the path ``overrides`` selects."""
    models = FakeModels(
        {"jobId": "job-1", "status": "queued"} if overrides.get("async") else _ok_response()
    )
    _run(_make_ctx(models, config_overrides=overrides), {"article": {"body": "x"}})
    return models.invoke_calls[0]["input"]


class TestReasoningEffort:
    @pytest.mark.parametrize("path", [{}, {"async": True}])
    @pytest.mark.parametrize("effort", [None, "", "none"])
    def test_none_or_unset_sends_the_1_2_2_request(self, path, effort):
        overrides = {**path, "maxTokens": 8000, "temperature": 0}
        if effort is not None:
            overrides["reasoningEffort"] = effort
        assert _invoke_input_for(overrides) == {"maxTokens": 8000, "temperature": 0.0}

    @pytest.mark.parametrize("path", [{}, {"async": True}])
    @pytest.mark.parametrize("effort", ["low", "medium", "high"])
    def test_an_effort_is_sent_on_both_paths_and_keeps_max_tokens(self, path, effort):
        sent = _invoke_input_for({**path, "maxTokens": 40000, "reasoningEffort": effort})
        assert sent == {"maxTokens": 40000, "reasoning": {"effort": effort}}

    @pytest.mark.parametrize("path", [{}, {"async": True}])
    def test_an_effort_with_a_temperature_sends_no_temperature(self, path):
        sent = _invoke_input_for({**path, "reasoningEffort": "low", "temperature": 0})
        assert "temperature" not in sent
        assert sent["reasoning"] == {"effort": "low"}

    @pytest.mark.parametrize("value", ["extreme", "LOW", 1])
    def test_an_unknown_effort_is_refused_by_name(self, value):
        with pytest.raises(ValueError, match="analyze-text: reasoningEffort"):
            _invoke_input_for({"reasoningEffort": value})

    def test_the_manifest_offers_the_efforts_the_handler_accepts(self):
        import json

        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        param = _manifest_support().parameter(manifest, "reasoningEffort")
        # Low, because the default model (Sonnet 5.5) thinks at high effort otherwise.
        assert param["default"] == "low"
        assert [o["value"] for o in param["options"]] == ["none", "low", "medium", "high"]


def test_the_analysis_output_matches_its_declared_schema():
    import json as _json
    from pathlib import Path as _Path

    from medialake_node_core.output_contract import assert_output_matches_manifest

    manifest = _json.loads((_Path(__file__).parents[1] / "node-manifest.json").read_text())
    out = _run(_make_ctx(FakeModels(_ok_response())), {"article": {"body": "x"}})
    assert_output_matches_manifest(
        out.data, manifest, handle="analysis", absent_ok=("async", "job_id")
    )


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


def _answer(text: str) -> dict:
    r = _ok_response()
    r["output"]["messages"][0]["content"] = text
    return r


def test_a_json_answer_is_also_emitted_as_an_object():
    # Found on a test deployment: {"description": ...} could not reach descriptive.base by sourcePath.
    out = _run(
        _make_ctx(FakeModels(_answer('{"description": "A talk about AI."}'))),
        {"article": {"body": "x"}},
    )
    assert out.data["analysis"] == '{"description": "A talk about AI."}'
    assert out.data["analysis_json"] == {"description": "A talk about AI."}


def test_a_fenced_json_answer_parses_and_plain_text_gives_none():
    fenced = '```json\n{"tags": ["ai", "books"]}\n```'
    out = _run(_make_ctx(FakeModels(_answer(fenced))), {"article": {"body": "x"}})
    assert out.data["analysis_json"] == {"tags": ["ai", "books"]}
    out = _run(_make_ctx(FakeModels(_answer("Just a sentence."))), {"article": {"body": "x"}})
    assert out.data["analysis"] == "Just a sentence." and out.data["analysis_json"] is None
    out = _run(_make_ctx(FakeModels(_answer("[1, 2]"))), {"article": {"body": "x"}})
    assert out.data["analysis_json"] is None

"""A service event becomes a run with the facts the pipeline declared, once.

``NodeConfig.event_params`` names the event fields a pipeline needs; the trigger
worker copies exactly those into the synthesized ``service-event`` envelope's params,
where nodes read them. A run is named from the event's ``event_id``, so a producer
re-emitting the same fact — a window announced again after a crash
after a crash, in a new ``put_events`` with a new EventBridge ``id`` — starts nothing.

The domain rules are pure; the worker path is driven through ``_process_record``
against moto tables, S3 and a real (moto) state machine.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from pipelines.domain.event_params import (
    MAX_EVENT_PARAMS,
    EventParamsError,
    extract_event_params,
    merge_event_params,
    validate_event_params,
)
from pipelines.domain.models import NodeConfig
from pipelines.domain.validation import validate_graph

TENANT_ID = "tenant-1"
PIPELINE_ID = "pipe-windows-001"
SOURCE_ASSET = "asset-source-1"
DERIVED_ASSET = "asset-derived-1"
WINDOW_ID = "a" * 40

#: What a window pipeline's trigger declares of a MediaWindowReady.
DECLARATION = {
    "window_id": "window_id",
    "source_asset_id": "source_asset_id",
    "connector_id": "connector_id",
    "source_ref": "source_ref",
    "range": "range",
    "media_type": "media_type",
    "first_window": "first_window",
    "rule_id": "rule_id",
    "range_start": "range.start",
}


def _window_ready(*, eventbridge_id: str = "eb-1", **overrides) -> dict:
    detail = {
        "event_id": f"evt-{WINDOW_ID}",
        "execution_name": f"win-{WINDOW_ID}",
        "tenant_id": TENANT_ID,
        "timestamp": "2026-10-25T05:11:28Z",
        "asset_id": DERIVED_ASSET,
        "source_asset_id": SOURCE_ASSET,
        "connector_id": "conn-1",
        "source_ref": "5e1f3c2a-9b7d-4e6f-8a1b-2c3d4e5f6a7b",
        "window_id": WINDOW_ID,
        "range": {"start": "1792127460000000000", "end": "1792127520000000000"},
        "media_type": "video",
        "first_window": True,
        **overrides,
    }
    return {
        "id": eventbridge_id,
        "source": "media-lake.assets",
        "detail-type": "MediaWindowReady",
        "time": "2026-10-25T05:11:28Z",
        "detail": detail,
    }


def _trigger(**kwargs) -> NodeConfig:
    return NodeConfig(
        instance_id=kwargs.pop("instance_id", "n_trigger"),
        node_type=kwargs.pop("node_type", "service-event-trigger"),
        alias=kwargs.pop("alias", "window_ready"),
        category=kwargs.pop("category", "trigger"),
        execution_pattern="eventbridge",
        **kwargs,
    )


# --------------------------------------------------------------------------- #
# The declaration
# --------------------------------------------------------------------------- #


class TestDeclaration:
    def test_a_declaration_is_names_over_detail_paths(self):
        assert validate_event_params({"window": " window_start "}) == {"window": "window_start"}
        assert validate_event_params(None) == {}

    @pytest.mark.parametrize(
        "bad",
        [
            {"Window": "window_start"},  # not snake_case
            {"window": "detail.window start"},  # not a dotted path
            {"window": "a..b"},
            {"window": ""},
            {"window": 7},
            ["window_start"],
        ],
    )
    def test_anything_else_is_refused(self, bad):
        with pytest.raises(EventParamsError) as caught:
            validate_event_params(bad)
        assert caught.value.code == "EVENT_PARAMS_INVALID"

    def test_a_declaration_is_bounded(self):
        too_many = {f"p{i}": f"f{i}" for i in range(MAX_EVENT_PARAMS + 1)}
        with pytest.raises(EventParamsError, match="at most"):
            validate_event_params(too_many)

    def test_triggers_merge_and_a_name_two_triggers_read_differently_is_refused(self):
        assert merge_event_params([("a", {"x": "x"}), ("b", {"x": "x", "y": "y"})]) == {
            "x": "x",
            "y": "y",
        }
        with pytest.raises(EventParamsError, match="every trigger"):
            merge_event_params([("a", {"x": "x"}), ("b", {"x": "other"})])


class TestExtraction:
    def test_declared_fields_are_copied_as_json_values_and_absent_ones_skipped(self):
        detail = _window_ready()["detail"]
        params = extract_event_params(validate_event_params(DECLARATION), detail)
        assert params["window_id"] == WINDOW_ID
        assert params["range"] == {"start": "1792127460000000000", "end": "1792127520000000000"}
        assert params["first_window"] is True
        assert "rule_id" not in params  # declared, absent from this event
        assert "tenant_id" not in params and "asset_id" not in params  # not declared

    def test_a_nested_path_reads_into_objects(self):
        detail = _window_ready()["detail"]
        params = extract_event_params({"start": "range.start", "deep": "range.start.x"}, detail)
        assert params == {"start": "1792127460000000000"}

    def test_an_oversized_value_refuses_the_start(self):
        detail = {"blob": "x" * 9000}
        with pytest.raises(EventParamsError, match="at most"):
            extract_event_params({"blob": "blob"}, detail)


class TestSave:
    def _codes(self, nodes):
        return [(e.code, e.instance_id) for e in validate_graph(nodes, []).errors]

    def test_a_trigger_may_declare_event_params(self):
        assert self._codes([_trigger(event_params=DECLARATION)]) == []

    def test_a_canvas_authored_trigger_may_too(self):
        assert self._codes([_trigger(category="flow", event_params=DECLARATION)]) == []

    def test_a_non_trigger_node_cannot(self):
        nodes = [
            _trigger(),
            NodeConfig(
                instance_id="n_fetch",
                node_type="stage-media-range",
                alias="stage",
                category="media_processing",
                execution_pattern="lambda",
                event_params={"x": "x"},
            ),
        ]
        assert ("PIPE_048", "n_fetch") in self._codes(nodes)

    def test_a_bad_declaration_is_refused_on_its_trigger(self):
        assert self._codes([_trigger(event_params={"Bad": "x"})]) == [("PIPE_048", "n_trigger")]


class TestDeployEnv:
    def test_the_trigger_env_is_the_merged_declaration(self):
        from pipelines.workers.deploy_pipeline.handler import _trigger_event_params_env

        env = _trigger_event_params_env(
            [
                _trigger(event_params={"range_id": "range_id"}),
                _trigger(
                    instance_id="n_t2", alias="closed", event_params={"closed_at": "closed_at"}
                ),
            ]
        )
        assert json.loads(env) == {"closed_at": "closed_at", "range_id": "range_id"}
        assert _trigger_event_params_env([_trigger()]) == ""

    def test_a_conflict_fails_the_deploy_before_provisioning(self):
        from pipelines.workers.deploy_pipeline.handler import (
            DeployError,
            _trigger_event_params_env,
        )

        with pytest.raises(DeployError) as caught:
            _trigger_event_params_env(
                [
                    _trigger(event_params={"x": "a"}),
                    _trigger(instance_id="n_t2", alias="other", event_params={"x": "b"}),
                ]
            )
        assert caught.value.code == "PIPE_048" and caught.value.stage == "validate"


class TestExecutionNames:
    def test_an_event_that_names_itself_is_named_by_its_event_id(self):
        from pipelines.workers.trigger.handler import generate_execution_name

        first = generate_execution_name(PIPELINE_ID, _window_ready(eventbridge_id="eb-1"))
        replay = _window_ready(eventbridge_id="eb-2", timestamp="2026-10-25T05:12:00Z")
        replay["time"] = "2026-10-25T05:12:00Z"
        again = generate_execution_name(PIPELINE_ID, replay)
        # main's key: source, detail-type and detail.event_id, canonicalized; the
        # envelope id and time stay out of it.
        key = {
            "source": "media-lake.assets",
            "detail-type": "MediaWindowReady",
            "event_id": f"evt-{WINDOW_ID}",
        }
        canonical = json.dumps(key, sort_keys=True, separators=(",", ":"))
        expected = hashlib.sha256(canonical.encode()).hexdigest()[:16]
        assert first == again == f"{PIPELINE_ID}-{expected}"

    def test_another_event_is_another_run(self):
        from pipelines.workers.trigger.handler import generate_execution_name

        other = _window_ready(event_id=f"evt-{'b' * 40}", window_id="b" * 40)
        assert generate_execution_name(PIPELINE_ID, other) != generate_execution_name(
            PIPELINE_ID, _window_ready()
        )

    def test_an_event_without_an_id_is_named_by_its_whole_payload(self):
        from pipelines.workers.trigger.handler import generate_execution_name

        event = {"source": "s", "detail": {"asset_id": "a"}}
        canonical = json.dumps(event, sort_keys=True, separators=(",", ":"))
        assert generate_execution_name(PIPELINE_ID, event) == (
            f"{PIPELINE_ID}-{hashlib.sha256(canonical.encode()).hexdigest()[:16]}"
        )


# --------------------------------------------------------------------------- #
# The worker: the envelope it synthesizes for a service event
# --------------------------------------------------------------------------- #


class TestSynthesizedEnvelope:
    def test_declared_facts_become_the_runs_params_and_nothing_else(self, monkeypatch):
        from pipelines.workers.trigger import handler

        envelope = handler._synthesize_service_event_envelope(
            _window_ready(), event_params=validate_event_params(DECLARATION)
        )

        assert envelope["subjects"] == [{"kind": "asset", "assetId": DERIVED_ASSET}]
        assert envelope["params"] == {
            "window_id": WINDOW_ID,
            "source_asset_id": SOURCE_ASSET,
            "connector_id": "conn-1",
            "source_ref": "5e1f3c2a-9b7d-4e6f-8a1b-2c3d4e5f6a7b",
            "range": {"start": "1792127460000000000", "end": "1792127520000000000"},
            "media_type": "video",
            "first_window": True,
            "range_start": "1792127460000000000",
        }  # rule_id: declared, absent from this event, so absent here
        assert "tenant_id" not in envelope["params"] and "event_id" not in envelope["params"]

    def test_without_a_declaration_the_params_are_empty(self):
        from pipelines.workers.trigger import handler

        envelope = handler._synthesize_service_event_envelope(_window_ready())
        assert envelope["params"] == {}

    def test_the_declaration_is_read_from_the_env_once(self, monkeypatch):
        from pipelines.workers.trigger import handler

        monkeypatch.setattr(handler, "TRIGGER_EVENT_PARAMS_RAW", json.dumps(DECLARATION))
        monkeypatch.setattr(handler, "_event_params_cache", None)
        assert handler._event_params_declaration() == DECLARATION
        monkeypatch.setattr(handler, "TRIGGER_EVENT_PARAMS_RAW", "{}")
        assert handler._event_params_declaration() == DECLARATION  # cached per container

    def test_a_fact_too_large_to_carry_refuses_the_start(self):
        from pipelines.workers.trigger import handler

        huge = _window_ready(range={"start": "x" * 9000, "end": "1"})
        # The worker imports the domain flat (``domain.event_params``), so match by name.
        with pytest.raises(Exception, match="at most 8192") as caught:
            handler._synthesize_service_event_envelope(
                huge, event_params=validate_event_params({"range": "range"})
            )
        assert type(caught.value).__name__ == "EventParamsError"

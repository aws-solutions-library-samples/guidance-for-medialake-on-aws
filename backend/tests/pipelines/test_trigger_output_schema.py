"""The triggers' declared ``output_schema`` is what the platform actually writes for them.

Why this file exists
--------------------
A trigger node runs no Lambda. Its output — what ``{{nodes.<trigger>.output.*}}`` reads —
is ``nodes/<trigger>/output.json``, written by the trigger worker from the envelope a
PRODUCER put on the event: the manual-run route, a connector, or (for the compound
trigger) a domain event plus the pinned snapshot of the join. So the only honest check of
a trigger's declaration runs those producers and that worker, not a fixture.

Three things are asserted, each against real code:

1. **Declared matches emitted** (``assert_output_matches_manifest``) for every producer
   shape each trigger is started by.
2. **Every shipped reference into these triggers resolves at runtime**, through the real
   node variable resolver (including its snake_case aliasing of ``trigger-output/``
   payloads), against the output built from that body's own trigger configuration — so a
   compound trigger's ``conditions.<id>.*`` is checked against the ids that body declares.
3. **Except exactly the references gate G15 records as known-unresolved.** Those are
   real defects (a location read off an envelope that never carries one), listed in
   ``scripts/extlint/g15_pending_output_schemas.json``; this file proves each one really
   does fail, so the list cannot hold an entry that is secretly fine.

Gate G15 answers the same question statically; this answers it by execution, which is
what keeps G15's trigger rules (``*`` segments, snake_case spellings) honest.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml
from domain.trigger_conditions import (
    ASSETS_SOURCE,
    METADATA_EVENT_TYPES,
    REPRESENTATION_EVENT_TYPES,
    ConditionKind,
    TriggerSpec,
    TriggerState,
    apply_observation,
    observation_from_event,
    snapshot,
)

from shared_utilities.trigger_envelope import OriginKind, build_envelope

_REPO_ROOT = Path(__file__).resolve().parents[3]
_NODES = _REPO_ROOT / "extensions" / "nodes"
_BODIES = _REPO_ROOT / "extensions" / "templates" / "resources"
_ALLOWLIST = _REPO_ROOT / "scripts" / "extlint" / "g15_pending_output_schemas.json"
_CORE = _REPO_ROOT / "layers" / "node-middleware-python" / "python" / "medialake_node_core"

TENANT = "t-1"
PIPELINE = "pipe-1"
ASSET = "0a1b2c3d4e5f_0123456789ab"

#: Same reference syntax gate G15 scans for.
_REFERENCE = re.compile(r"\{\{\s*nodes\.([A-Za-z0-9_]+)\.output\.([A-Za-z0-9_.\[\]*]+?)\s*\}\}")


def _load(name: str, path: Path):
    """Import a stdlib-only layer module by path (the layer is not on this suite's path)."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_contract = _load("_trigger_schema_output_contract", _CORE / "output_contract.py")
_resolver = _load("_trigger_schema_node_variable_resolver", _CORE / "node_variable_resolver.py")


#: The shipped version of every trigger whose manifest this file holds to what the code emits.
_MANIFEST_VERSION = "1.0.0"


def _manifest(node_id: str) -> dict[str, Any]:
    version = _MANIFEST_VERSION
    return json.loads((_NODES / node_id / version / "node-manifest.json").read_text())


# ---------------------------------------------------------------------------
# Producers — each runs the real code that puts the envelope on the event
# ---------------------------------------------------------------------------


def _worker_output(event: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """What the trigger worker writes to ``nodes/<trigger>/output.json`` under ``data``.

    ``_write_trigger_node_output`` is ``_normalize_trigger_output`` plus ``extra``; it is
    reproduced through a capturing S3 rather than re-stated.
    """
    from pipelines.workers.trigger.handler import _write_trigger_node_output

    put: dict[str, Any] = {}

    class _S3:
        @staticmethod
        def put_object(**kwargs: Any) -> None:
            put.update(kwargs)

    _write_trigger_node_output(
        _S3(),
        bucket="data",
        prefix="executions/t-1/pipe-1/e-1/",
        trigger_instance_id="n_trigger",
        event_payload=event,
        correlation_id="c-1",
        extra=extra,
    )
    return json.loads(put["Body"])["data"]


def _manual_route_event(body_input: dict[str, Any]) -> dict[str, Any]:
    """Drive POST /pipelines/{id}/executions and capture the event it enqueues."""
    from aws_lambda_powertools.event_handler import APIGatewayRestResolver
    from domain.models import DeploymentStatus

    from pipelines.api.routes.trigger_pipeline import register_trigger_pipeline_route

    captured: list[dict[str, Any]] = []
    pipeline = MagicMock(status=DeploymentStatus.DEPLOYED, state_machine_arn="arn:sm")
    repo = MagicMock()
    repo.get.return_value = pipeline
    with (
        patch("pipelines.api.routes.trigger_pipeline._get_repository", return_value=repo),
        patch("pipelines.api.routes.trigger_pipeline.authorize"),
        patch(
            "pipelines.api.routes.trigger_pipeline.enqueue_trigger_event",
            side_effect=lambda _p, event: captured.append(event),
        ),
        patch("pipelines.api.routes.trigger_pipeline.get_current_context") as ctx,
    ):
        ctx.return_value = MagicMock(tenant_id=TENANT, user_id="user-1")
        app = APIGatewayRestResolver()
        register_trigger_pipeline_route(app)
        response = app.resolve(
            {
                "httpMethod": "POST",
                "path": f"/pipelines/{PIPELINE}/executions",
                "headers": {},
                "body": json.dumps({"input": body_input}),
                "requestContext": {"requestId": "r-1"},
            },
            None,
        )
    assert response["statusCode"] == 202, response
    assert len(captured) == 1
    return captured[0]


def _rerun_event() -> dict[str, Any]:
    from pipelines.infra.trigger_enqueue import build_rerun_trigger_event

    class _Execution:
        trigger_input = {"instructions": "again"}
        trigger_input_uri = ""
        input_subjects = [{"kind": "asset", "assetId": ASSET}]

    event, _ = build_rerun_trigger_event(
        tenant_id=TENANT,
        pipeline_id=PIPELINE,
        execution=_Execution(),
        directives={"execution_name": "rerun-1"},
    )
    return event


def _run_group_event() -> dict[str, Any]:
    """The run-group fan-out's envelope: one subject, the trigger-form values as params.

    Built with the shared builder the route calls (``run_groups.py``), because driving
    the fan-out needs its whole repository layer; the envelope is the only part the
    trigger output reads.
    """
    return {
        "detail": {
            "envelope": build_envelope(
                origin=OriginKind.RUN_GROUP,
                subject_asset_ids=[ASSET],
                params={"instructions": "from the form"},
            )
        }
    }


def _load_connector(version: str):
    """The s3 connector handler by path, as ``test_trigger_producer_contract`` loads it."""
    import os

    src = _REPO_ROOT / "extensions" / "connectors" / "s3" / version / "src"
    for key, value in {
        "CONNECTOR_ID": "conn-test",
        "TENANT_ID": TENANT,
        "EVENT_BUS_NAME": "bus-test",
        "DEPLOYED_VERSION": version,
        "AWS_DEFAULT_REGION": "us-east-1",
    }.items():
        os.environ.setdefault(key, value)
    sys.path.insert(0, str(src))
    try:
        spec = importlib.util.spec_from_file_location(
            f"_trigger_schema_s3_connector_{version.replace('.', '_')}", src / "handler.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(src))
    return module


#: Every connector version in the repo publishes ObjectIngested with the trigger envelope.
_ENVELOPE_CONNECTORS = ("1.0.0",)


def _connector_event(version: str, *, started: bool = False) -> dict[str, Any]:
    """What an ingest publishes, through the connector's own builder and publish path.

    ``started`` is the first-part announcement (ObjectIngestStarted), whose
    envelope also carries the multipart ``uploadId``.
    """
    module = _load_connector(version)
    source = (
        _REPO_ROOT / "extensions" / "connectors" / "s3" / version / "src" / "handler.py"
    ).read_text()
    # The call site's params are what the declaration names; pin them to the source so a
    # changed call site fails here rather than silently diverging from params.connectorId.
    call_site = (
        'params={"connectorId": CONNECTOR_ID, "uploadId": upload_id}'
        if started
        else 'params={"connectorId": CONNECTOR_ID}'
    )
    assert call_site in source, version
    params = {"connectorId": module.CONNECTOR_ID}
    if started:
        params["uploadId"] = "up-1"

    captured: dict[str, Any] = {}

    class _Events:
        @staticmethod
        def put_events(*, Entries):  # noqa: N803 — boto3's parameter name
            captured["entries"] = Entries
            return {"FailedEntryCount": 0}

    original = module._get_events_client
    module._get_events_client = lambda: _Events()
    try:
        module._publish_connector_event(
            "ObjectIngestStarted" if started else "ObjectIngested",
            {
                "asset_id": ASSET,
                "envelope": module._build_trigger_envelope(
                    origin_kind="connector",
                    subject_asset_ids=[ASSET],
                    params=params,
                ),
            },
        )
    finally:
        module._get_events_client = original
    entry = captured["entries"][0]
    return {
        "source": entry["Source"],
        "detail-type": entry["DetailType"],
        "detail": json.loads(entry["Detail"]),
    }


def _condition_event(cond: Any, version: int) -> dict[str, Any]:
    """A domain event that satisfies ``cond`` — the shape the assets domain publishes."""
    if cond.kind is ConditionKind.REPRESENTATION:
        return {
            "source": ASSETS_SOURCE,
            "detail-type": REPRESENTATION_EVENT_TYPES[0],
            "detail": {
                "tenant_id": TENANT,
                "asset_id": ASSET,
                "representation_id": f"rep-{cond.id}",
                "version_id": f"ver-{version}",
                "content_hash": f"sha-{cond.id}",
                "purposes": list(cond.purposes),
                "components": [{"kind": k} for k in (cond.component_kinds or ("video",))],
                "derived_from": {"representationId": "rep-src"},
                "event_id": f"ev-{cond.id}",
            },
        }
    return {
        "source": ASSETS_SOURCE,
        "detail-type": METADATA_EVENT_TYPES[0],
        "detail": {
            "tenant_id": TENANT,
            "asset_id": ASSET,
            "namespace": cond.namespace,
            "grain": cond.grain,
            "alias": cond.alias,
            "meta_version": version,
            "derived_from": "rep-src",
            "event_id": f"ev-{cond.id}",
        },
    }


def _compound_output(instance_id: str, config: dict[str, Any]) -> dict[str, Any]:
    """Fold one satisfying event per condition, then write what the worker writes."""
    from pipelines.workers.trigger.handler import _synthesize_service_event_envelope

    spec = TriggerSpec.from_config(instance_id, config)
    state = TriggerState(
        tenant_id=TENANT,
        pipeline_id=PIPELINE,
        trigger_instance_id=instance_id,
        asset_id=ASSET,
        fingerprint=spec.fingerprint(),
    )
    last_event: dict[str, Any] = {}
    for index, cond in enumerate(spec.conditions, start=1):
        last_event = _condition_event(cond, version=index + 2)
        obs = observation_from_event(cond, last_event)
        assert obs is not None, f"fabricated event does not satisfy condition {cond.id!r}"
        state = apply_observation(spec, state, cond.id, obs).state
    envelope = _synthesize_service_event_envelope(last_event)
    assert envelope is not None
    event = {**last_event, "detail": {**last_event["detail"], "envelope": envelope}}
    return _worker_output(event, extra=snapshot(spec, state))


#: The default configuration the manifest ships, for the declaration check.
def _default_compound_config() -> dict[str, Any]:
    params = {
        p["name"]: p.get("default") for p in _manifest("asset-conditions-trigger")["parameters"]
    }
    return {"conditions": params["conditions"], "pairing": params["pairing"]}


# ---------------------------------------------------------------------------
# 1. Declared matches emitted
# ---------------------------------------------------------------------------

#: A run with a subject carries every declared envelope field.
_SUBJECTLESS_ABSENT = ["assetId", "subject.assetId", "subjects[].assetId"]


class TestManualTrigger:
    _MANIFEST = _manifest("manual-trigger")

    def test_a_run_on_an_asset_with_parameters(self) -> None:
        event = _manual_route_event({"assetId": ASSET, "instructions": "describe it"})
        data = _worker_output(event)
        _contract.assert_output_matches_manifest(data, self._MANIFEST, label="manual")
        assert data["params"] == {"instructions": "describe it"}

    def test_a_run_on_several_assets(self) -> None:
        data = _worker_output(_manual_route_event({"assetIds": [ASSET, "a-2"], "x": 1}))
        _contract.assert_output_matches_manifest(data, self._MANIFEST, label="several")
        assert [s["assetId"] for s in data["subjects"]] == [ASSET, "a-2"]

    def test_a_run_with_no_subject(self) -> None:
        data = _worker_output(_manual_route_event({"topic": "news"}))
        assert data["subject"] is None
        _contract.assert_output_matches_manifest(
            data, self._MANIFEST, absent_ok=_SUBJECTLESS_ABSENT, label="no subject"
        )

    def test_a_run_with_no_parameters_has_an_empty_params(self) -> None:
        data = _worker_output(_manual_route_event({"assetId": ASSET}))
        _contract.assert_output_matches_manifest(
            data, self._MANIFEST, absent_ok=["params.*"], label="no params"
        )

    def test_a_re_run(self) -> None:
        data = _worker_output(_rerun_event())
        assert data["origin"]["kind"] == "rerun"
        _contract.assert_output_matches_manifest(data, self._MANIFEST, label="rerun")

    def test_a_run_group_fan_out(self) -> None:
        data = _worker_output(_run_group_event())
        assert data["origin"]["kind"] == "run-group"
        _contract.assert_output_matches_manifest(data, self._MANIFEST, label="run group")

    def test_a_location_on_the_request_is_refused_not_carried(self) -> None:
        """Why `asset.bucket`/`asset.key` are not declared: the route refuses them."""
        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        from pipelines.api.routes.trigger_pipeline import register_trigger_pipeline_route
        from shared_utilities import register_exception_handlers

        with patch("pipelines.api.routes.trigger_pipeline.get_current_context"):
            app = APIGatewayRestResolver()
            register_exception_handlers(app)
            register_trigger_pipeline_route(app)
            response = app.resolve(
                {
                    "httpMethod": "POST",
                    "path": f"/pipelines/{PIPELINE}/executions",
                    "headers": {},
                    "body": json.dumps(
                        {"input": {"kind": "asset", "assetId": ASSET, "uri": "s3://b/k"}}
                    ),
                    "requestContext": {"requestId": "r-1"},
                },
                None,
            )
        assert response["statusCode"] in (400, 422), response


def _webhook_event(params: dict[str, Any], subjects: list[str]) -> dict[str, Any]:
    """The EventBridge event the webhooks ingress publishes for a trigger endpoint.

    Built by the real producer (``build_webhook_received``) over a real endpoint record,
    so a change to the envelope the ingress emits is seen here.
    """
    from shared_utilities.webhooks.verifiers import AuthPolicy, VerifierSpec
    from webhooks.domain.events import EVENT_SOURCE, WEBHOOK_RECEIVED, build_webhook_received
    from webhooks.domain.mapping import MappingResult
    from webhooks.domain.models import (
        BodyRef,
        Endpoint,
        EndpointKind,
        EndpointStatus,
        EndpointTarget,
    )

    endpoint = Endpoint(
        endpoint_id="whk_abc",
        tenant_id=TENANT,
        kind=EndpointKind.TRIGGER,
        status=EndpointStatus.ACTIVE,
        target=EndpointTarget(pipeline_id=PIPELINE, trigger_instance_id="n_trigger"),
        auth=AuthPolicy(verifiers=[VerifierSpec(type="none", config={})]),
    )
    detail = build_webhook_received(
        endpoint=endpoint,
        delivery_id="dlv_1",
        received_at="2026-10-04T12:00:00Z",
        mapped=MappingResult(params=params, subject_asset_ids=subjects),
        body=BodyRef(bucket="b", key="k", content_type="application/json", size=2, sha256="0" * 64),
        sender_delivery_id=None,
        sender_principal=None,
        execution_name=f"{PIPELINE}-0123456789abcdef",
    )
    return {"source": EVENT_SOURCE, "detail-type": WEBHOOK_RECEIVED, "detail": detail}


class TestWebhookTrigger:
    _MANIFEST = _manifest("webhook-trigger")

    def test_a_delivery_that_names_an_asset(self) -> None:
        data = _worker_output(_webhook_event({"issueKey": "MED-42"}, [ASSET]))
        assert data["origin"]["kind"] == "webhook"
        assert data["params"] == {"issueKey": "MED-42"}
        _contract.assert_output_matches_manifest(
            data,
            self._MANIFEST,
            # A location is mapped only when the endpoint sets one.
            absent_ok=["params.source_location"],
            label="webhook with subject",
        )

    def test_a_parameters_only_delivery(self) -> None:
        data = _worker_output(
            _webhook_event({"issueKey": "MED-42", "source_location": "s3://b/in.mp4"}, [])
        )
        assert data["subjects"] == []
        _contract.assert_output_matches_manifest(
            data,
            self._MANIFEST,
            absent_ok=_SUBJECTLESS_ABSENT,
            label="params only",
        )


class TestConnectorIngestTrigger:
    _MANIFEST = _manifest("connector-ingest-trigger")

    @pytest.mark.parametrize("version", _ENVELOPE_CONNECTORS)
    def test_an_ingest(self, version: str) -> None:
        data = _worker_output(_connector_event(version))
        assert data["origin"]["kind"] == "connector"
        # Only an Object Ingest Started run carries the upload (tested below).
        _contract.assert_output_matches_manifest(
            data, self._MANIFEST, absent_ok=["params.uploadId"], label=f"s3 {version}"
        )
        assert data["params"] == {"connectorId": "conn-test"}


class TestConnectorIngestTriggerEventSelection:
    """The trigger selects ingest events; an Object Ingest Started run also carries uploadId."""

    _MANIFEST = json.loads(
        (_NODES / "connector-ingest-trigger" / "1.0.0" / "node-manifest.json").read_text()
    )

    def test_an_ingest_started_on_the_first_part(self) -> None:
        data = _worker_output(_connector_event("1.0.0", started=True))
        assert data["params"] == {"connectorId": "conn-test", "uploadId": "up-1"}
        _contract.assert_output_matches_manifest(data, self._MANIFEST, label="started")

    def test_a_completed_ingest_has_no_upload(self) -> None:
        data = _worker_output(_connector_event("1.0.0"))
        _contract.assert_output_matches_manifest(
            data, self._MANIFEST, absent_ok=["params.uploadId"], label="ingested"
        )


class TestAssetConditionsTrigger:
    _MANIFEST = _manifest("asset-conditions-trigger")

    def test_the_manifest_default_join(self) -> None:
        data = _compound_output("n_ready", _default_compound_config())
        assert data["origin"]["kind"] == "service-event"
        _contract.assert_output_matches_manifest(data, self._MANIFEST, label="default join")
        # One representation and one metadata condition: both shapes are exercised.
        assert {"representationId", "metaVersion"} <= {
            key for cond in data["conditions"].values() for key in cond
        }


def _manifest_at(node_id: str, version: str) -> dict[str, Any]:
    return json.loads((_NODES / node_id / version / "node-manifest.json").read_text())


class TestMetadataTrigger:
    """The value trigger's output: envelope + pinned version + current/previous/changed."""

    _MANIFEST = _manifest_at("metadata-trigger", "1.0.0")

    def test_a_change_after_a_start(self) -> None:
        from domain.trigger_conditions import (
            Observation,
            mark_started,
            metadata_trigger_config,
            with_values,
        )

        from pipelines.workers.trigger.handler import _synthesize_service_event_envelope

        spec = TriggerSpec.from_config(
            "n_routed",
            metadata_trigger_config(
                {
                    "namespace": "blk-routing",
                    "where": [{"field": "editorialDomain", "op": "in", "values": ["news"]}],
                    "watchFields": ["editorialDomain", "programForm"],
                    "rerun": "on_change",
                }
            ),
        )
        cond = spec.conditions[0]
        state = TriggerState(
            tenant_id=TENANT,
            pipeline_id=PIPELINE,
            trigger_instance_id="n_routed",
            asset_id=ASSET,
            fingerprint=spec.fingerprint(),
        )
        first = with_values(
            cond,
            Observation(id=cond.namespace, version=3),
            {"editorialDomain": "news", "programForm": "news_form"},
        )
        state = mark_started(apply_observation(spec, state, cond.id, first).state)
        second = with_values(
            cond,
            Observation(id=cond.namespace, version=5),
            {"editorialDomain": "news", "programForm": "long_form"},
        )
        state = apply_observation(spec, state, cond.id, second).state
        event = {
            "source": ASSETS_SOURCE,
            "detail-type": "MetadataAliasUpdated",
            "detail": {
                "tenant_id": TENANT,
                "asset_id": ASSET,
                "namespace": cond.namespace,
                "grain": "whole",
                "alias": "production",
                "to_version": 5,
                "event_id": "ev-1",
            },
        }
        envelope = _synthesize_service_event_envelope(event)
        assert envelope is not None
        data = _worker_output(
            {**event, "detail": {**event["detail"], "envelope": envelope}},
            extra=snapshot(spec, state),
        )
        _contract.assert_output_matches_manifest(data, self._MANIFEST, label="on_change")
        assert (
            data["assetId"] == ASSET and data["metaVersion"] == 5 and data["previousVersion"] == 3
        )
        assert data["changed"] == ["programForm"] and data["previous"]["programForm"] == "news_form"


class TestPipelineEventTrigger:
    """The manifest declares the envelope: what a completed run of the source pipeline carries."""

    _MANIFEST = _manifest_at("pipeline-event-trigger", "1.0.0")

    def test_an_execution_completed(self) -> None:
        from pipelines.workers.trigger.handler import _synthesize_service_event_envelope

        event = {
            "source": "media-lake.pipelines",
            "detail-type": "ExecutionCompleted",
            "detail": {
                "tenant_id": TENANT,
                "pipeline_id": "pipe-dvp",
                "execution_id": "e-dvp",
                "asset_ids": [ASSET],
                "correlation_id": "c-1",
            },
        }
        envelope = _synthesize_service_event_envelope(event)
        assert envelope is not None, "ExecutionCompleted must synthesise a subject envelope"
        data = _worker_output({**event, "detail": {**event["detail"], "envelope": envelope}})
        _contract.assert_output_matches_manifest(data, self._MANIFEST, label="completed")
        assert data["assetId"] == ASSET


# ---------------------------------------------------------------------------
# 2 + 3. Every shipped reference resolves at runtime — except the recorded defects
# ---------------------------------------------------------------------------


class _FakeS3:
    """Serves the trigger's output.json the way the worker wrote it."""

    def __init__(self, instance_id: str, data: dict[str, Any]) -> None:
        self._key = f"/nodes/{instance_id}/output.json"
        self._body = {"data": data, "source_instance_id": instance_id}

    def node_output_uri(self, instance_id: str) -> str:
        return f"s3://data/executions/t-1/pipe-1/e-1/nodes/{instance_id}/output.json"

    def get_json(self, uri: str) -> Any:
        if uri.endswith(self._key):
            return self._body
        raise FileNotFoundError(uri)


def _known_unresolved() -> set[tuple[str, str]]:
    raw = json.loads(_ALLOWLIST.read_text())
    return {
        (e["body"], e["reference"])
        for key in ("known_unresolved", "no_longer_published")
        for e in raw.get(key, [])
    }


_TRIGGERS = ("manual-trigger", "connector-ingest-trigger", "asset-conditions-trigger")


def _substitute_defaults(value: Any, defaults: dict[str, Any]) -> Any:
    """Apply manifest variable defaults as hydration does; a whole-value one keeps its type."""
    if isinstance(value, str):
        if value.startswith("${") and value.endswith("}") and value.count("${") == 1:
            name = value[2:-1]
            if name in defaults:
                return defaults[name]
        for name, default in defaults.items():
            value = value.replace(f"${{{name}}}", str(default))
        return value
    if isinstance(value, list):
        return [_substitute_defaults(item, defaults) for item in value]
    if isinstance(value, dict):
        return {key: _substitute_defaults(item, defaults) for key, item in value.items()}
    return value


def _variable_defaults(body_path: Path) -> dict[str, Any]:
    manifest_path = body_path.parent / "manifest.yaml"
    if not manifest_path.exists():
        return {}
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    return {
        decl["name"]: decl.get("default")
        for decl in (manifest.get("spec") or {}).get("variables") or []
        if decl.get("substitute_into", "body") == "body" and "default" in decl
    }


def _shipped_references() -> list[tuple[str, str, str, str, dict[str, Any]]]:
    """``(body, trigger node id, alias, path, trigger config)`` for every reference.

    The trigger config is the one an import deploys: manifest variable defaults applied
    (news-interview-lower-third-routed-pipeline 4.0.0's `where` values are a variable).
    """
    found = []
    for path in sorted(_BODIES.glob("*/*/*/body.json")):
        text = path.read_text(encoding="utf-8")
        body = _substitute_defaults(json.loads(text), _variable_defaults(path))
        triggers = {}
        for node in body.get("nodes") or []:
            alias = (node.get("alias") or node.get("instanceId") or "").strip()
            if node.get("nodeType") in _TRIGGERS and node.get("version") == "1.0.0" and alias:
                triggers[alias] = (node["nodeType"], node.get("instanceId") or alias, node)
        rel = str(path.parent.relative_to(_BODIES))
        for match in _REFERENCE.finditer(text):
            alias, ref_path = match.group(1), match.group(2)
            if alias in triggers:
                node_type, instance_id, node = triggers[alias]
                found.append((rel, node_type, alias, ref_path, node))
    return found


def _output_for(node_type: str, node: dict[str, Any]) -> dict[str, Any]:
    if node_type == "manual-trigger":
        # The richest manual shape: a subject AND the parameter names bodies read, with the
        # body's declared trigger-form defaults, which the run-group API always applies.
        form_defaults = {
            field["name"]: field["default"]
            for field in (node.get("configuration") or {}).get("trigger_form") or []
            if "default" in field
        }
        # `scriptAssetId` / `productionEntityId` are the screenplay pipelines' run-form
        # fields and `edlAssetId` / `frameRate` / `recordStart` the EDL import's. A blank
        # optional one reaches its node as the literal template, which screenplay-parse
        # and edl-parse read as "not set".
        run_form = {
            "scriptAssetId": "x",
            "productionEntityId": "x",
            "edlAssetId": "x",
            "frameRate": "24",
            "recordStart": "01:00:00:00",
        }
        return _worker_output(
            _manual_route_event(
                {"assetId": ASSET, "instructions": "x", **run_form, **form_defaults}
            )
        )
    if node_type == "connector-ingest-trigger":
        return _worker_output(_connector_event(_ENVELOPE_CONNECTORS[-1]))
    return _compound_output(node.get("instanceId") or "n_trigger", node.get("configuration") or {})


def _resolves(alias: str, ref_path: str, data: dict[str, Any]) -> bool:
    ref = f"{{{{nodes.{alias}.output.{ref_path}}}}}"
    try:
        out = _resolver.resolve_node_variables(
            {"v": ref},
            aliases={alias: "n_trigger"},
            execution_prefix="executions/t-1/pipe-1/e-1/",
            s3_helpers=_FakeS3("n_trigger", data),
        )
    except _resolver.UnresolvedReferenceError:
        # The middleware now fails the run on an unresolved reference rather than
        # handing the node the literal template.
        return False
    return out["v"] != ref and "{{" not in str(out["v"])


class TestShippedReferencesResolve:
    def test_the_scan_is_not_vacuous(self) -> None:
        refs = _shipped_references()
        kinds = {node_type for _, node_type, *_ in refs}
        assert kinds == set(_TRIGGERS), f"no shipped reference into {set(_TRIGGERS) - kinds}"
        # One body per shipped pipeline (about 220 references); a floor, not an exact count.
        assert len(refs) > 200

    def test_every_reference_resolves_except_the_recorded_defects(self) -> None:
        known = _known_unresolved()
        outputs: dict[tuple[str, str], dict[str, Any]] = {}
        failing: set[tuple[str, str]] = set()
        for body, node_type, alias, ref_path, node in _shipped_references():
            key = (body, alias)
            if key not in outputs:
                outputs[key] = _output_for(node_type, node)
            if not _resolves(alias, ref_path, outputs[key]):
                failing.add((body, f"{alias}.{ref_path}"))
        known_here = {k for k in known if (k[0], k[1].split(".", 1)[0]) in outputs}
        assert failing - known == set(), (
            "shipped references into a trigger that nothing produces (each reaches its "
            f"node as the literal '{{{{...}}}}'): {sorted(failing - known)}"
        )
        # Every recorded defect must really fail; a fixed one is removed from the list.
        assert known_here - failing == set(), (
            f"known_unresolved entries that now resolve — delete them: {sorted(known_here - failing)}"
        )

    def test_a_compound_reference_to_an_undeclared_condition_id_fails(self) -> None:
        """Non-vacuous for the `*` segment: the id must be one THIS body declared."""
        # Select by the condition the assertions name, not by the first asset-conditions body
        # in path order: other bodies declare other ids.
        body, _, alias, _, node = next(
            r
            for r in _shipped_references()
            if r[1] == "asset-conditions-trigger" and r[3].startswith("conditions.transcript.")
        )
        data = _output_for("asset-conditions-trigger", node)
        assert _resolves(alias, "conditions.transcript.versionId", data), body
        assert not _resolves(alias, "conditions.transcripts.versionId", data)
        # And a field the condition's KIND does not carry fails too: a representation
        # condition has no metadata version.
        assert not _resolves(alias, "conditions.transcript.metaVersion", data)


class TestManualTriggerForm:
    """The manifest declares the trigger form on the canvas; its output is the same worker envelope
    with declared defaults applied by the run-group API (``params`` always carries them)."""

    _MANIFEST = _manifest_at("manual-trigger", "1.0.0")

    def test_a_run_group_fan_out_with_form_values(self) -> None:
        data = _worker_output(_run_group_event())
        assert data["origin"]["kind"] == "run-group"
        _contract.assert_output_matches_manifest(data, self._MANIFEST, label="run group")

    def test_a_run_with_no_parameters(self) -> None:
        data = _worker_output(_manual_route_event({"assetId": ASSET}))
        _contract.assert_output_matches_manifest(
            data, self._MANIFEST, absent_ok=["params.*"], label="no params"
        )


class TestBatchSettledTrigger:
    """The settlement consumer composes the envelope (``build_batch_settled_detail``) and the
    worker writes it as-is; the manifest declares that shape, ``params.batch`` included."""

    _MANIFEST = _manifest_at("batch-settled-trigger", "1.0.0")

    def _event(self) -> dict[str, Any]:
        fixture = json.loads(
            (
                _REPO_ROOT / "contracts" / "events" / "fixtures" / "batch-settled.valid.json"
            ).read_text()
        )
        return {
            "source": fixture["source"],
            "detail-type": fixture["detail-type"],
            "detail": {**fixture["detail"], "event_id": "ev-batch-1"},
        }

    def test_the_fixture_is_the_declared_envelope(self) -> None:
        data = _worker_output(self._event())
        assert data["origin"]["kind"] == "batch"
        assert data["origin"]["triggeredBy"] == "user-7"
        assert data["params"]["batch"]["batch_id"] == "rg-0a1b2c3d4e5f"
        assert [s["assetId"] for s in data["subjects"]] == [
            "0a1b2c3d4e5f_0123456789ab",
            "0a1b2c3d4e5f_7c1d2e3f4a5b",
        ]
        _contract.assert_output_matches_manifest(
            data,
            self._MANIFEST,
            # The fixture's params.batch is the trimmed form the envelope carries; the
            # full detail (members, batch_source, trigger_form_values) sits beside it.
            absent_ok=[
                "params.batch.members",
                "params.batch.batch_source",
                "params.batch.trigger_form_values",
                "params.*",
            ],
            label="batch settled",
        )

    def test_what_the_consumer_builds_is_the_declared_envelope(self) -> None:
        """The real composer, not the fixture: every declared path is present."""
        from pipelines.domain.batch_settlement import build_batch_settled_detail

        detail = build_batch_settled_detail(
            tenant_id=TENANT,
            batch_id="rg-1",
            kind="run_group",
            created_by="user-7",
            permissions_snapshot=["assets:download"],
            source={"pipeline_id": "pipe-social", "pipeline_name": "Social Reframe"},
            members=[
                {
                    "ref": {"kind": "asset", "assetId": ASSET},
                    "ref_key": f"ASSET#{ASSET}",
                    "asset_type": "video",
                    "outcome": "succeeded",
                    "execution_id": "exec-1",
                    "error_class": None,
                }
            ],
            produced=[
                {
                    "asset_id": ASSET,
                    "representation_id": "rep-rf-1",
                    "version": 1,
                    "kind": "representation",
                    "purposes": ["proxy/reframe"],
                    "execution_id": "exec-1",
                    "subject_ref_key": f"ASSET#{ASSET}",
                }
            ],
            settled_at="2026-11-08T10:05:00+00:00",
            trigger_form_values={"aspect_ratios": ["9x16"]},
        )
        event = {
            "source": "media-lake.pipelines",
            "detail-type": "BatchSettled",
            "detail": {**detail, "event_id": "ev-batch-2"},
        }
        data = _worker_output(event)
        _contract.assert_output_matches_manifest(
            data, self._MANIFEST, absent_ok=["params.*"], label="batch settled (composer)"
        )


class TestRepresentationRegisteredTrigger:
    """The manifest declares what the worker writes for a RepresentationRegistered domain
    event: the trigger-output/2 envelope, not representation_id / purposes / version, which
    the worker never emits and a referencing pipeline would resolve to nothing."""

    @pytest.mark.parametrize("version", ["1.0.0"])
    def test_the_domain_event_is_the_declared_envelope(self, version: str) -> None:
        from pipelines.workers.trigger.handler import _synthesize_service_event_envelope

        manifest = _manifest_at("representation-registered-trigger", version)

        fixture = json.loads(
            (
                _REPO_ROOT
                / "contracts"
                / "events"
                / "fixtures"
                / "representation-registered.valid.json"
            ).read_text()
        )
        event = {
            "source": fixture["source"],
            "detail-type": fixture["detail-type"],
            "detail": {**fixture["detail"], "event_id": "ev-rep-1"},
        }
        envelope = _synthesize_service_event_envelope(event)
        assert envelope is not None
        data = _worker_output({**event, "detail": {**event["detail"], "envelope": envelope}})
        _contract.assert_output_matches_manifest(data, manifest, label="registered")
        # The worker writes the trigger-output/2 envelope and nothing else for a domain
        # event: the representation's own fields stay on the event, not in the output.
        assert data["assetId"] == fixture["detail"]["asset_id"]
        assert data["subject"] == {"kind": "asset", "assetId": fixture["detail"]["asset_id"]}
        assert data["origin"] == {
            "kind": "service-event",
            "triggeredBy": "media-lake.assets/RepresentationRegistered",
        }


class TestServiceEventTrigger:
    """``service-event-trigger`` declares the ``trigger-output/3`` output."""

    _MANIFEST = json.loads(
        (_NODES / "service-event-trigger" / "1.0.0" / "node-manifest.json").read_text()
    )
    #: The fan-out item params are written only for a ``FanOutItem`` event (held to the
    #: worker in TestServiceEventTriggerFanOutItem), so a plain domain event omits them.
    _FAN_OUT = [p for p in _contract.declared_output_paths(_MANIFEST) if p.startswith("params.")]
    _SEGMENT_ONLY = ["subject.extent", "subject.provenance", "subject.metadata.versions", *_FAN_OUT]

    def _domain_event(self, detail: dict[str, Any]) -> dict[str, Any]:
        from pipelines.workers.trigger.handler import _synthesize_service_event_envelope

        event = {"source": "media-lake.assets", "detail-type": "AssetCreated", "detail": detail}
        envelope = _synthesize_service_event_envelope(event)
        assert envelope is not None
        return {**event, "detail": {**detail, "envelope": envelope}}

    def test_an_asset_event(self) -> None:
        data = _worker_output(self._domain_event({"asset_id": ASSET}))
        assert data["assetId"] == ASSET
        assert data["subject"] == {"kind": "asset", "assetId": ASSET}
        _contract.assert_output_matches_manifest(
            data, self._MANIFEST, absent_ok=["entityId", *self._SEGMENT_ONLY], label="asset"
        )

    def test_an_entity_event(self) -> None:
        data = _worker_output(self._domain_event({"entity_id": "ent-1"}))
        assert data["entityId"] == "ent-1" and "assetId" not in data
        _contract.assert_output_matches_manifest(
            data,
            self._MANIFEST,
            absent_ok=["assetId", "subject.assetId", "subjects[].assetId", *self._SEGMENT_ONLY],
            label="entity",
        )

    def test_a_segment_row_subject(self) -> None:
        envelope = build_envelope(
            origin=OriginKind.SERVICE_EVENT,
            subjects=[
                {
                    "kind": "asset_segment",
                    "assetId": ASSET,
                    "extent": {
                        "kind": "time_range",
                        "timeRange": {
                            "start_time": {"value": 1, "rate": 1},
                            "duration": {"value": 2, "rate": 1},
                        },
                    },
                    "provenance": [{"namespace": "transcript", "version": 4, "rowId": "r-1"}],
                    "metadata": {"versions": {"transcript": 4}},
                }
            ],
            triggered_by="media-lake.assets/MetadataAliasUpdated",
        )
        data = _worker_output(
            {
                "source": "media-lake.assets",
                "detail-type": "MetadataAliasUpdated",
                "detail": {"envelope": envelope},
            }
        )
        assert data["assetId"] == ASSET, "a segment's flat alias is its owning asset"
        assert data["subject"]["kind"] == "asset_segment"
        _contract.assert_output_matches_manifest(
            data, self._MANIFEST, absent_ok=["entityId", *self._FAN_OUT], label="segment row"
        )


class TestServiceEventTriggerFanOutItem:
    """``service-event-trigger`` declares the fan-out item (``params.item``,
    ``params.fan_out``): held to what the worker writes for a ``FanOutItem`` event."""

    _MANIFEST = json.loads(
        (_NODES / "service-event-trigger" / "1.0.0" / "node-manifest.json").read_text()
    )
    _NOT_HERE = ["entityId", "subject.extent", "subject.provenance", "subject.metadata.versions"]

    def _output(self, **detail_extra: Any) -> dict[str, Any]:
        from tests.pipelines.test_trigger_handler import TestFanOutItemEvents

        events = TestFanOutItemEvents()
        with patch("pipelines.workers.trigger.handler.TRIGGER_INSTANCE_ID", "n_trigger"):
            _, s3 = events._start(events._event(**detail_extra))
        # The worker's own node output for the trigger (the document references read).
        outputs = [
            json.loads(c.kwargs["Body"])["data"]
            for c in s3.put_object.call_args_list
            if c.kwargs["Key"].endswith("/output.json") and "/nodes/" in c.kwargs["Key"]
        ]
        assert outputs, "the worker wrote no trigger node output"
        return outputs[0]

    def test_an_asset_item(self) -> None:
        data = self._output()
        assert data["params"]["item"] == {"speaker": "S1", "start": 12.5}
        assert data["params"]["fan_out"]["fan_out_group_id"] == "fo_abc"
        _contract.assert_output_matches_manifest(
            data, self._MANIFEST, absent_ok=self._NOT_HERE, label="fan-out asset item"
        )

    def test_an_ordinary_service_event(self) -> None:
        """It still triggers on ordinary service events, with no fan-out params."""
        detail = {"asset_id": ASSET}
        from pipelines.workers.trigger.handler import _synthesize_service_event_envelope

        event = {"source": "media-lake.assets", "detail-type": "AssetCreated", "detail": detail}
        envelope = _synthesize_service_event_envelope(event)
        data = _worker_output({**event, "detail": {**detail, "envelope": envelope}})
        fan_out = [
            p for p in _contract.declared_output_paths(self._MANIFEST) if p.startswith("params.")
        ]
        _contract.assert_output_matches_manifest(
            data, self._MANIFEST, absent_ok=[*self._NOT_HERE, *fan_out], label="service event"
        )

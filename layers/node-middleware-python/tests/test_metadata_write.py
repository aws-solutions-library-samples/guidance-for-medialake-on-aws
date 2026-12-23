"""Tests — the sanctioned versioned metadata-write client."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from medialake_node_core.metadata_write import MetadataWriteClient, MetadataWriteRejected


@dataclass
class FakeResponse:
    status_code: int = 200
    body: dict = field(default_factory=dict)

    def json(self) -> Any:
        return self.body


@dataclass
class FakeHttp:
    response: FakeResponse = field(default_factory=FakeResponse)
    calls: list = field(default_factory=list)
    responses: list = field(default_factory=list)  # optional per-call queue

    def _record(self, method: str, endpoint: str, json: dict | None) -> FakeResponse:
        self.calls.append({"method": method, "endpoint": endpoint, "json": json})
        if self.responses:
            return self.responses.pop(0)
        return self.response

    def patch(self, endpoint: str, json: dict | None = None) -> FakeResponse:
        return self._record("PATCH", endpoint, json)

    def post(self, endpoint: str, json: dict | None = None) -> FakeResponse:
        return self._record("POST", endpoint, json)


def _ok_body() -> dict:
    return {
        "data": {
            "metaVersion": 3,
            "alias": "candidate",
            "complianceStatus": "compliant",
            "validationErrors": [],
            "effectiveWriteMode": "review",
            "gateReason": "review_hold",
            "provenanceVerified": True,
        }
    }


def _client(http: FakeHttp) -> MetadataWriteClient:
    return MetadataWriteClient(
        http_client=http,
        node_run_id="nr-9",
        asset_service_url="https://svc.test",
        entity_service_url="https://svc.test",
    )


class TestAssetWrite:
    def test_endpoint_and_body(self):
        http = FakeHttp(FakeResponse(200, _ok_body()))
        result = _client(http).write_asset_metadata(
            "a1",
            namespace="rights",
            value={"license": "CC"},
            confidence=0.8,
            compliance_status="compliant",
            write_mode_override="gated",
        )
        call = http.calls[0]
        # E1 route shape: ONE write route, namespace in the body.
        assert call["endpoint"] == "https://svc.test/v1/assets/a1/metadata"
        assert call["json"]["namespace"] == "rights"
        assert call["json"]["value"] == {"license": "CC"}
        assert call["json"]["createdByRunId"] == "nr-9"
        assert call["json"]["confidence"] == 0.8
        assert call["json"]["complianceStatus"] == "compliant"
        assert call["json"]["writeModeOverride"] == "gated"
        assert result["meta_version"] == 3
        assert result["alias"] == "candidate"
        assert result["gate_reason"] == "review_hold"

    def test_generated_by_rides_the_body_as_provenance(self):
        http = FakeHttp(FakeResponse(200, _ok_body()))
        block = {"promptId": "product-shot-description", "promptVersion": "3.0.0", "modelId": "m"}
        _client(http).write_asset_metadata(
            "a1", namespace="descriptive", value={"d": "x"}, generated_by=block
        )
        assert http.calls[0]["json"]["generatedBy"] == block

    def test_optional_fields_omitted(self):
        http = FakeHttp(FakeResponse(200, _ok_body()))
        _client(http).write_asset_metadata("a1", namespace="rights", value={"x": 1})
        body = http.calls[0]["json"]
        assert set(body) == {"namespace", "value", "createdByRunId"}

    def test_422_raises_rejected(self):
        http = FakeHttp(
            FakeResponse(
                422,
                {
                    "data": None,
                    "error": {
                        "message": "invalid",
                        "validationErrors": [{"field": "license"}],
                    },
                },
            )
        )
        with pytest.raises(MetadataWriteRejected) as exc_info:
            _client(http).write_asset_metadata("a1", namespace="rights", value={"x": 1})
        assert exc_info.value.validation_errors == [{"field": "license"}]

    def test_5xx_raises_runtime_error(self):
        http = FakeHttp(FakeResponse(500, {"error": {"message": "boom"}}))
        with pytest.raises(RuntimeError, match="500"):
            _client(http).write_asset_metadata("a1", namespace="rights", value={"x": 1})

    def test_missing_url_raises(self):
        client = MetadataWriteClient(
            http_client=FakeHttp(), node_run_id="nr-9", asset_service_url=""
        )
        # Explicit empty URL + no env fallback set in this test context.
        import os

        if not os.environ.get("ASSET_SERVICE_URL"):
            with pytest.raises(RuntimeError, match="ASSET_SERVICE_URL"):
                client.write_asset_metadata("a1", namespace="rights", value={"x": 1})


def _segments_ok_body(**overrides) -> dict:
    data = {
        "version": 2,
        "alias": "production",
        "segmentCount": 3,
        "segmentIds": ["s1", "s2", "s3"],
        "committed": True,
        "gateReason": "gate_pass",
        "complianceStatus": "compliant",
    }
    data.update(overrides)
    return {"data": data}


def _tr(start: float) -> dict:
    return {
        "start_time": {"value": start, "rate": 1.0},
        "duration": {"value": 1.0, "rate": 1.0},
    }


class TestSegmentsWrite:
    """The lane write — synchronous, strict,
    replacing the deleted SegmentBatchExtracted event path."""

    def test_endpoint_body_and_response(self):
        http = FakeHttp(FakeResponse(201, _segments_ok_body()))
        result = _client(http).write_segments(
            "a1",
            namespace="audio.transcript",
            items=[{"timeRange": _tr(0), "payload": {"label": "line"}}],
            confidence=0.9,
        )
        call = http.calls[0]
        assert call["method"] == "POST"
        assert call["endpoint"] == "https://svc.test/v1/assets/a1/segments"
        body = call["json"]
        # The namespace rides the BODY, never the path (platform rule).
        assert body["namespace"] == "audio.transcript"
        assert body["commit"] is True
        assert body["confidence"] == 0.9
        # run provenance only — no identity assertion is possible.
        assert body["producedBy"] == {"runId": "nr-9"}
        assert result["version"] == 2
        assert result["alias"] == "production"
        assert result["segment_ids"] == ["s1", "s2", "s3"]
        assert result["committed"] is True

    def test_model_id_rides_produced_by_as_run_provenance(self):
        """the model that produced the lane is run provenance — it joins
        the runId under producedBy and never becomes an identity claim.

        It rides inside ``generatedBy`` rather than at the top level: that is where
        ``ProducedByRequest`` declares a model id, and the route forbids extras.
        """
        http = FakeHttp(FakeResponse(201, _segments_ok_body()))
        _client(http).write_segments(
            "a1",
            namespace="audio.transcript",
            items=[{"timeRange": _tr(0), "payload": {"label": "line"}}],
            model_id="fal/fal-ai/wizper",
        )
        body = http.calls[0]["json"]
        assert body["producedBy"] == {
            "runId": "nr-9",
            "generatedBy": {"modelId": "fal/fal-ai/wizper"},
        }
        assert "createdBy" not in body and "createdByType" not in body

    def test_producer_and_propose_ride_the_write(self):
        """A/B: which method wrote the version, and 'hold it for review'."""
        http = FakeHttp(FakeResponse(201, _segments_ok_body()))
        _client(http).write_segments(
            "a1",
            namespace="editorial.stories",
            items=[{"timeRange": _tr(0), "payload": {"label": "story"}}],
            producer={
                "label": "Pegasus persona",
                "prompt_id": "p-1",
                "prompt_version": "3.0.0",
                "pipeline_id": "",
            },
            propose=True,
        )
        body = http.calls[0]["json"]
        # The prompt the producer names becomes the ATTRIBUTION when none was resolved:
        # one record, which the lineage UI links to.
        assert body["producedBy"] == {
            "runId": "nr-9",
            "label": "Pegasus persona",
            "generatedBy": {"promptId": "p-1", "promptVersion": "3.0.0"},
        }
        assert body["destination"] == "candidate"

    def test_resolved_attribution_wins_over_the_producers_prompt(self):
        http = FakeHttp(FakeResponse(201, _segments_ok_body()))
        _client(http).write_segments(
            "a1",
            namespace="editorial.stories",
            items=[{"timeRange": _tr(0), "payload": {"label": "story"}}],
            producer={"label": "Pegasus persona", "prompt_id": "stale", "pipeline_id": "p-9"},
            generated_by={"prompt_id": "resolved", "prompt_version": 4, "model_id": "m-1"},
        )
        produced_by = http.calls[0]["json"]["producedBy"]
        assert produced_by["generatedBy"]["promptId"] == "resolved"
        # The model rides INSIDE generatedBy, which declares it.
        assert produced_by["generatedBy"]["modelId"] == "m-1"
        # The producer's pipeline is not on the wire at all: the segment contract has
        # no such field, and the server derives the pipeline from the verified run.
        assert "pipelineId" not in produced_by
        assert "modelId" not in produced_by


#: Exactly what ``ProducedByRequest`` (backend/src/assets/domain/models.py) declares.
#: That model is a ``BaseRequest``, so ``extra="forbid"`` makes any other key a 400 on
#: the whole batch — not a dropped field.
_PRODUCED_BY_DECLARED = {"runId", "label", "generatedBy", "contributions"}


class TestProducedByStaysInsideTheContract:
    """Every segment call may only send keys the route's model declares.

    This is the guard the original break walked straight past. ``One provenance stamp
    per metadata and segment version`` removed ``model_id`` and ``pipeline_id`` from
    ``ProducedByRequest``; this client kept sending both, and because the model forbids
    extras the result was not a dropped field but ``producedBy.pipelineId: Extra inputs
    are not permitted`` on EVERY segment write that named a producer — after the
    caller had already paid for the work that produced the rows.
    """

    def test_write_segments_sends_only_declared_keys(self):
        http = FakeHttp(FakeResponse(201, _segments_ok_body()))
        _client(http).write_segments(
            "a1",
            namespace="video.shots",
            items=[{"timeRange": _tr(0), "payload": {"shotIndex": 0}}],
            producer={"label": "Shot detect", "pipeline_id": "p-9", "prompt_id": "p-1"},
            generated_by={"prompt_id": "resolved", "model_id": "m-1"},
            model_id="m-2",
            contributions=[{"invocationId": "inv-1", "model": {"modelId": "m-1"}}],
        )
        sent = set(http.calls[0]["json"]["producedBy"])
        assert sent <= _PRODUCED_BY_DECLARED, f"undeclared: {sorted(sent - _PRODUCED_BY_DECLARED)}"

    def test_commit_segments_sends_only_declared_keys(self):
        http = FakeHttp(FakeResponse(200, _segments_ok_body()))
        _client(http).commit_segments(
            "a1",
            namespace="video.shots",
            version=3,
            producer={"label": "Shot detect", "pipeline_id": "p-9"},
            model_id="m-2",
        )
        sent = set(http.calls[0]["json"]["producedBy"])
        assert sent <= _PRODUCED_BY_DECLARED, f"undeclared: {sorted(sent - _PRODUCED_BY_DECLARED)}"

    def test_a_bare_model_id_is_still_attributed(self):
        """No prompt, no block, just a model: it must not be silently dropped."""
        http = FakeHttp(FakeResponse(201, _segments_ok_body()))
        _client(http).write_segments(
            "a1",
            namespace="video.shots",
            items=[{"timeRange": _tr(0), "payload": {}}],
            model_id="m-7",
        )
        produced_by = http.calls[0]["json"]["producedBy"]
        assert produced_by["generatedBy"] == {"modelId": "m-7"}
        assert set(produced_by) <= _PRODUCED_BY_DECLARED

    def test_assembly_threads_the_version_and_commits_once(self):
        http = FakeHttp()
        http.responses = [
            FakeResponse(201, _segments_ok_body(version=5, alias="open", committed=False)),
            FakeResponse(201, _segments_ok_body(version=5, alias="open", committed=False)),
            FakeResponse(200, _segments_ok_body(version=5, segmentCount=4)),
        ]
        client = _client(http)

        first = client.write_segments(
            "a1", namespace="ns", items=[{"timeRange": _tr(0), "payload": {}}], commit=False
        )
        assert first["alias"] == "open"
        client.write_segments(
            "a1",
            namespace="ns",
            items=[{"timeRange": _tr(9), "payload": {}}],
            version=first["version"],
            commit=False,
        )
        committed = client.commit_segments("a1", namespace="ns", version=first["version"])

        assert http.calls[0]["json"].get("version") is None
        assert http.calls[1]["json"]["version"] == 5
        assert http.calls[2]["endpoint"] == "https://svc.test/v1/assets/a1/segments/commit"
        assert http.calls[2]["json"]["version"] == 5
        assert committed["segment_count"] == 4

    def test_422_raises_rejected_with_every_failure(self):
        http = FakeHttp(
            FakeResponse(
                422,
                {
                    "error": {
                        "message": "one or more segments failed validation",
                        "validationErrors": [
                            {"index": 0, "rule": "timerange"},
                            {"index": 2, "rule": "enum"},
                        ],
                    }
                },
            )
        )
        with pytest.raises(MetadataWriteRejected) as exc_info:
            _client(http).write_segments(
                "a1", namespace="ns", items=[{"timeRange": _tr(0), "payload": {}}]
            )
        assert len(exc_info.value.validation_errors) == 2

    def test_409_stale_version_raises_runtime_error(self):
        http = FakeHttp(
            FakeResponse(
                409,
                {
                    "error": {
                        "code": "SEGMENT_VERSION_CONFLICT",
                        "message": "version 3 is not the open candidate",
                    }
                },
            )
        )
        with pytest.raises(RuntimeError, match="409"):
            _client(http).commit_segments("a1", namespace="ns", version=3)

    def test_gated_commit_reports_the_alias_reached(self):
        # a caller must never infer publication from a 200.
        http = FakeHttp(
            FakeResponse(200, _segments_ok_body(alias="candidate", gateReason="gate_hold"))
        )
        result = _client(http).commit_segments("a1", namespace="ns", version=2)
        assert result["alias"] == "candidate"
        assert result["gate_reason"] == "gate_hold"

    def test_missing_url_raises(self, monkeypatch):
        monkeypatch.delenv("ASSET_SERVICE_URL", raising=False)
        client = MetadataWriteClient(
            http_client=FakeHttp(), node_run_id="nr-9", asset_service_url=""
        )
        with pytest.raises(RuntimeError, match="ASSET_SERVICE_URL"):
            client.write_segments("a1", namespace="ns", items=[])


class TestEntityWrite:
    def test_endpoint_and_run_id(self):
        http = FakeHttp(FakeResponse(200, _ok_body()))
        result = _client(http).write_entity_metadata(
            "e1", namespace="person-core", value={"birthplace": "Oslo"}
        )
        call = http.calls[0]
        # E1 route shape: ONE write route, namespace in the body.
        assert call["endpoint"] == "https://svc.test/v1/entities/e1/metadata"
        assert call["json"]["namespace"] == "person-core"
        assert call["json"]["createdByRunId"] == "nr-9"
        assert result["alias"] == "candidate"

    def test_entity_url_falls_back_to_asset_url(self, monkeypatch):
        monkeypatch.setenv("ASSET_SERVICE_URL", "https://gw.test")
        monkeypatch.delenv("ENTITY_SERVICE_URL", raising=False)
        http = FakeHttp(FakeResponse(200, _ok_body()))
        client = MetadataWriteClient(http_client=http, node_run_id="nr-9")
        client.write_entity_metadata("e1", namespace="ns", value={"x": 1})
        assert http.calls[0]["endpoint"].startswith("https://gw.test/v1/entities/")


class TestNoExecutionModeClaim:
    def test_client_never_sends_execution_mode(self):
        """Adversarial F1 closure at the client layer: no code path can put an
        execution-mode claim on the wire."""
        http = FakeHttp(FakeResponse(200, _ok_body()))
        _client(http).write_asset_metadata("a1", namespace="ns", value={"x": 1})
        _client(http).write_entity_metadata("e1", namespace="ns", value={"x": 1})
        segments_http = FakeHttp(FakeResponse(201, _segments_ok_body()))
        _client(segments_http).write_segments(
            "a1", namespace="ns", items=[{"timeRange": _tr(0), "payload": {}}]
        )
        http.calls.extend(segments_http.calls)
        import json as json_mod

        for call in http.calls:
            payload = json_mod.dumps(call["json"])
            assert "executionMode" not in payload
            assert "execution_mode" not in payload


def test_a_rejected_write_names_the_fields_in_its_message() -> None:
    from medialake_node_core.metadata_write import MetadataWriteRejected

    errs = [
        {
            "field": "descriptive.base.note",
            "rule": "unknown",
            "message": "not a field of descriptive.base",
        },
        {
            "field": "descriptive.base.description",
            "message": "description is limited to 4096 characters",
        },
    ]
    exc = MetadataWriteRejected("Metadata failed in-process schema validation", errs)
    assert str(exc) == (
        "Metadata failed in-process schema validation: descriptive.base.note: not a field of "
        "descriptive.base; descriptive.base.description: description is limited to 4096 characters"
    )
    assert exc.validation_errors == errs
    assert str(MetadataWriteRejected("Rejected", [])) == "Rejected"
    many = [{"field": f"f{i}", "message": "bad"} for i in range(8)]
    assert str(MetadataWriteRejected("Rejected", many)).endswith("f4: bad; and 3 more")


# ---------------------------------------------------------------------------
# The namespace rule as the client sees it
# ---------------------------------------------------------------------------


def _refusal(status: int, code: str, namespace: str = "rights") -> FakeResponse:
    error: dict = {"code": code, "message": f"refused {namespace}"}
    if status == 422:
        error["details"] = [{"field": namespace, "message": "no block"}]
    return FakeResponse(status, {"error": error})


_NAMESPACE_CODES = [
    "METADATA_NAMESPACE_NOT_GOVERNED",
    "METADATA_NAMESPACE_NO_USABLE_MAJOR",
    "METADATA_NAMESPACE_WRONG_SCOPE",
]


@pytest.mark.parametrize("code", _NAMESPACE_CODES)
def test_a_namespace_refusal_exposes_its_code_and_fields(code):
    http = FakeHttp(_refusal(422, code))
    with pytest.raises(MetadataWriteRejected) as raised:
        _client(http).write_asset_metadata("a1", namespace="rights", value={"x": 1})
    assert raised.value.error_code == code
    assert raised.value.is_namespace_refusal is True
    assert raised.value.validation_errors == [{"field": "rights", "message": "no block"}]


def test_a_value_validation_422_is_not_a_namespace_refusal():
    http = FakeHttp(
        FakeResponse(
            422,
            {
                "error": {
                    "code": "ASSET_VALIDATION_FAILED",
                    "message": "invalid",
                    "validationErrors": [{"field": "license"}],
                }
            },
        )
    )
    with pytest.raises(MetadataWriteRejected) as raised:
        _client(http).write_asset_metadata("a1", namespace="rights", value={"x": 1})
    assert raised.value.error_code == "ASSET_VALIDATION_FAILED"
    assert raised.value.is_namespace_refusal is False


def test_a_503_is_a_retryable_transient_error_with_its_code():
    from medialake_node_core.errors import NodeTransientError, classify_error
    from medialake_node_core.metadata_write import MetadataWriteUnavailable

    http = FakeHttp(_refusal(503, "SCHEMA_UNAVAILABLE"))
    with pytest.raises(MetadataWriteUnavailable) as raised:
        _client(http).write_asset_metadata("a1", namespace="rights", value={"x": 1})
    assert raised.value.error_code == "SCHEMA_UNAVAILABLE"
    assert isinstance(raised.value, NodeTransientError)
    assert raised.value.retryable is True
    assert classify_error(raised.value) == (NodeTransientError, True)


def test_the_entity_write_surfaces_the_same_refusals():
    from medialake_node_core.metadata_write import MetadataWriteUnavailable

    with pytest.raises(MetadataWriteRejected) as rejected:
        _client(FakeHttp(_refusal(422, _NAMESPACE_CODES[0]))).write_entity_metadata(
            "e1", namespace="rights", value={"x": 1}
        )
    assert rejected.value.is_namespace_refusal
    with pytest.raises(MetadataWriteUnavailable):
        _client(FakeHttp(_refusal(503, "SCHEMA_UNAVAILABLE"))).write_entity_metadata(
            "e1", namespace="rights", value={"x": 1}
        )


def test_the_segment_writes_surface_the_same_refusals():
    from medialake_node_core.metadata_write import MetadataWriteUnavailable

    items = [{"timeRange": {}, "payload": {}}]
    with pytest.raises(MetadataWriteRejected) as rejected:
        _client(FakeHttp(_refusal(422, _NAMESPACE_CODES[1], "ns"))).write_segments(
            "a1", namespace="ns", items=items
        )
    assert rejected.value.error_code == _NAMESPACE_CODES[1]
    with pytest.raises(MetadataWriteUnavailable):
        _client(FakeHttp(_refusal(503, "SCHEMA_UNAVAILABLE"))).write_segments(
            "a1", namespace="ns", items=items
        )
    with pytest.raises(MetadataWriteUnavailable):
        _client(FakeHttp(_refusal(503, "SCHEMA_UNAVAILABLE"))).commit_segments(
            "a1", namespace="ns", version=2
        )

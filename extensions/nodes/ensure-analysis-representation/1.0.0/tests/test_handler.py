"""ensure-analysis-representation 1.0.0 — the four exact checks, and the two outputs."""

from __future__ import annotations

import importlib.util
import logging
import os
import sys

import pytest
from node_middleware import NodeContext, NodeInput, rep_identity

_HANDLER_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "handler.py"))
_MODULE_NAME = "ensure_analysis_representation_handler_1_0_0"
_spec = importlib.util.spec_from_file_location(_MODULE_NAME, _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
h = importlib.util.module_from_spec(_spec)
sys.modules[_MODULE_NAME] = h
_spec.loader.exec_module(h)

TENANT = "t-1"
ASSET = "a-1"
ASR_ID = rep_identity.role_representation_id(TENANT, ASSET, rep_identity.ROLE_AUDIO_ASR_DERIVATIVE)
SOURCE_ID = "rep-src"


def _asr_rep(
    *,
    rep_id: str = ASR_ID,
    purposes=("analysis/speech",),
    profile: str = "wav-16000-1ch",
    derived_from: str | None = SOURCE_ID,
    uri: str = "s3://derived/tenants/t-1/derived/a-1/representations/rep/x/asr-16k-mono.wav",
    version_id: str = "ver-2",
) -> dict:
    rep = {
        "representationId": rep_id,
        "purposes": list(purposes),
        "structure": "single_file",
        "currentVersionId": version_id,
        "sizeBytes": 3_200_000,
        "technical": {
            "profile": profile,
            "sampleRate": 16000,
            "channels": 1,
            "durationSeconds": 100.0,
            "sha256": "sha-asr",
        },
        "components": [
            {
                "componentId": "comp-1",
                "kind": "audio",
                "contentHash": "sha-asr",
                "locations": [{"locationId": "loc-1", "provider": "s3", "uri": uri}],
            }
        ],
    }
    if derived_from:
        rep["derivedFrom"] = {"representationId": derived_from}
    return rep


def _source_rep() -> dict:
    return {
        "representationId": SOURCE_ID,
        "purposes": ["source/original"],
        "currentVersionId": "ver-3",
        "technical": {},
        "components": [
            {"componentId": "c", "locations": [{"provider": "s3", "uri": "s3://intake/master.mxf"}]}
        ],
    }


class _FakeAssets:
    def __init__(self, reps: list[dict]) -> None:
        self.reps = reps
        self.calls: list[str] = []

    def list_representations(self, asset_id: str) -> list[dict]:
        self.calls.append(asset_id)
        return self.reps


def _ctx(config: dict, assets: _FakeAssets) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id=TENANT,
        node_id="ensure-analysis-representation",
        instance_id="n_ensure01",
        version="1.1.0",
        config=config,
        assets=assets,
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )


def _run(config: dict, reps: list[dict], data: dict | None = None):
    assets = _FakeAssets(reps)
    payload = {"asset_id": ASSET} if data is None else data
    out = h.handler.__wrapped__(_ctx(config, assets), NodeInput(data=payload))
    return out, assets


# ---------------------------------------------------------------------------
# Hit
# ---------------------------------------------------------------------------


def test_existing_derivative_is_reused_with_its_identity():
    out, assets = _run({"sourceRepresentationId": SOURCE_ID}, [_source_rep(), _asr_rep()])

    assert assets.calls == [ASSET]
    assert out.data["status"] == "reused" and out.data["reused"] is True
    assert out.data["representation_id"] == ASR_ID
    assert out.data["uri"].endswith("asr-16k-mono.wav")
    assert out.data["bucket"] == "derived"
    assert out.data["version_id"] == "ver-2"
    assert "version" not in out.data
    assert out.data["content_hash"] == "sha-asr"
    assert out.data["derived_from_representation_id"] == SOURCE_ID
    assert out.data["size_bytes"] == 3_200_000
    assert out.data["duration_seconds"] == 100.0
    assert out.data["purpose"] == "analysis/speech"
    assert out.data["profile"] == "wav-16000-1ch"


def test_without_a_source_pin_any_lineage_is_accepted():
    out, _ = _run({}, [_asr_rep(derived_from="rep-older-master")])
    assert out.data["status"] == "reused"


def test_the_id_is_the_same_derivation_audio_normalize_publishes_under():
    """A hit is only possible if both sides derive the id identically."""
    out, _ = _run({}, [])
    assert out.data["representation_id"] == rep_identity.role_representation_id(
        TENANT, ASSET, "audio:asr-derivative"
    )


# ---------------------------------------------------------------------------
# Miss — each check, and the reason names it
# ---------------------------------------------------------------------------


def test_missing_representation_means_produce_with_the_id_to_publish_under():
    out, _ = _run({}, [_source_rep()])

    assert out.data["status"] == "produce" and out.data["reused"] is False
    assert out.data["representation_id"] == ASR_ID
    assert ASR_ID in out.data["reason"]
    assert "uri" not in out.data


def test_wrong_purpose_is_a_miss():
    out, _ = _run({}, [_asr_rep(purposes=["stem/audio"])])
    assert out.data["status"] == "produce"
    assert "lacks purpose 'analysis/speech'" in out.data["reason"]


def test_wrong_profile_is_a_miss():
    """A 44.1 kHz analysis master under the same id is not the speech input."""
    out, _ = _run({}, [_asr_rep(profile="wav-44100-2ch")])
    assert out.data["status"] == "produce"
    assert "wav-44100-2ch" in out.data["reason"] and "wav-16000-1ch" in out.data["reason"]


def test_lineage_from_another_source_version_is_a_miss_when_pinned():
    """The master was re-ingested (rep-src v4); the derivative names an older source."""
    out, _ = _run({"sourceRepresentationId": "rep-src-new"}, [_asr_rep(derived_from="rep-src-old")])
    assert out.data["status"] == "produce"
    assert "rep-src-old" in out.data["reason"] and "rep-src-new" in out.data["reason"]


def test_no_s3_location_is_a_miss():
    rep = _asr_rep()
    rep["components"][0]["locations"] = []
    out, _ = _run({}, [rep])
    assert out.data["status"] == "produce"
    assert "no s3 location" in out.data["reason"]


def test_unresolved_source_pin_literal_means_unpinned():
    out, _ = _run(
        {"sourceRepresentationId": "{{nodes.presign.output.representation_id}}"},
        [_asr_rep(derived_from="anything")],
    )
    assert out.data["status"] == "reused"
    assert out.data["source_representation_id"] is None


# ---------------------------------------------------------------------------
# Inputs and config
# ---------------------------------------------------------------------------


def test_asset_id_falls_back_to_detail_then_flat_payload():
    _, assets = _run({}, [], data={"detail": {"asset_id": "a-detail"}})
    assert assets.calls == ["a-detail"]
    _, assets2 = _run({}, [], data={"assetId": "a-flat"})
    assert assets2.calls == ["a-flat"]


def test_config_asset_id_wins():
    _, assets = _run({"assetId": "a-cfg"}, [], data={"asset_id": "a-flat"})
    assert assets.calls == ["a-cfg"]


def test_missing_asset_id_raises():
    with pytest.raises(ValueError, match="no asset id"):
        _run({}, [], data={})


def test_custom_profile_and_purpose_are_honoured():
    out, _ = _run(
        {"purpose": "analysis/speech", "profile": "wav-8000-1ch"},
        [_asr_rep(profile="wav-8000-1ch")],
    )
    assert out.data["status"] == "reused"
    assert out.data["profile"] == "wav-8000-1ch"


def test_evaluate_reads_snake_case_rows_too():
    """The pure decision accepts the persisted spelling as well as the wire one."""
    rep = {
        "representation_id": ASR_ID,
        "purposes": ["analysis/speech"],
        "technical": {"profile": "wav-16000-1ch"},
        "derived_from": {"representation_id": SOURCE_ID},
        "components": [{"locations": [{"uri": "s3://b/k.wav"}]}],
    }
    match, reason = h.evaluate(
        [rep],
        representation_id=ASR_ID,
        purpose="analysis/speech",
        profile="wav-16000-1ch",
        source_representation_id=SOURCE_ID,
    )
    assert match is rep and reason == ""

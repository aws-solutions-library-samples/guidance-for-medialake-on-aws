"""provenance — builders, read-side normalisation and the frozen canonical bytes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from shared_utilities import provenance as pv

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
FIXTURES = CONTRACTS / "provenance" / "fixtures"


def _fan_in_stamp() -> dict:
    model = pv.snapshot(
        "model",
        "mdl_01M3Q1G6H0J4K8L2M6N0P4Q8R2",
        name="Claude Sonnet 4.5",
        coordinate="bedrock/anthropic.claude-sonnet-4-5",
    )
    return pv.stamp(
        origin=pv.ORIGIN_PIPELINE,
        actor=pv.ref("pipeline", "pip_1"),
        written_at="2026-10-02T21:20:30.000Z",
        writer_run=pv.writer_run(
            execution_id="exec-1",
            node_run_id="nr-1",
            pipeline=pv.snapshot("pipeline", "pip_1", name="News Interview Lower Third", version=3),
            node=pv.snapshot(
                "node",
                "nod_1",
                name="Update Asset Metadata",
                version="3.0.0",
                coordinate="update-asset-metadata@3.0.0",
            ),
            node_instance_id="interview_segments",
        ),
        contributions=[
            pv.contribution(
                role="interview-extraction",
                invocation_id="inv-1",
                model=model,
                prompt=pv.snapshot(
                    "prompt", "01M3PPVAXFVHQ7FSFF63G1QP4R", name="Dialogue", version=1
                ),
                hops=2,
                source_node_run_id="nr-up1",
            ),
            pv.contribution(
                role="on-screen-text",
                invocation_id="inv-2",
                model=model,
                prompt=pv.snapshot(
                    "prompt", "01M3PPVAHXZKHSG8T28C3P53RG", name="Lower Third", version=1
                ),
                hops=3,
                source_node_run_id="nr-up2",
            ),
        ],
        derived_from=[
            pv.artifact("segment_version", "asset-1", version=4, namespace="audio.transcript")
        ],
        producer_label="transcript",
    )


def _validator(pointer: str):
    jsonschema = pytest.importorskip("jsonschema")
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    resources = []
    for path in (CONTRACTS / "events").glob("*.schema.json"):
        contents = json.loads(path.read_text())
        resources.append((contents["$id"], Resource(contents=contents, specification=DRAFT202012)))
    registry = Registry().with_resources(resources)
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$ref": f"https://example.com/contracts/events/provenance.defs.schema.json#/$defs/{pointer}",
    }
    return jsonschema.Draft202012Validator(schema, registry=registry)


def test_built_stamp_validates_against_contract() -> None:
    stamp = _fan_in_stamp()
    errors = [e.message for e in _validator("provenance").iter_errors(stamp)]
    assert not errors, errors
    assert stamp["contractVersion"] == pv.CONTRACT_VERSION
    assert [c["assurance"] for c in stamp["contributions"]] == ["asserted", "asserted"]


def test_user_stamp_validates_and_needs_no_writer_run() -> None:
    stamp = pv.stamp(
        origin=pv.ORIGIN_USER,
        actor=pv.ref("user", "u1"),
        written_at="2026-10-02T21:25:00.000Z",
        derived_from=[
            pv.artifact("segment_version", "a", version=2, namespace="editorial.stories")
        ],
    )
    assert _validator("provenance").is_valid(stamp)
    assert stamp["contributions"] == []


def test_pipeline_origin_requires_writer_run() -> None:
    with pytest.raises(ValueError):
        pv.stamp(origin=pv.ORIGIN_PIPELINE, actor=pv.ref("pipeline", "p"), written_at="t")


def test_unknown_origin_rejected() -> None:
    with pytest.raises(ValueError):
        pv.stamp(origin="robot", actor=pv.ref("user", "u"), written_at="t")


def test_snapshot_always_carries_a_name_field() -> None:
    assert pv.snapshot("prompt", "p", name="")["nameAtWrite"] == ""
    assert "version" not in pv.snapshot("prompt", "p", name="x")


def test_prompt_and_model_ids_of_fan_in() -> None:
    stamp = _fan_in_stamp()
    assert pv.prompt_ids_of(stamp) == ["01M3PPVAXFVHQ7FSFF63G1QP4R", "01M3PPVAHXZKHSG8T28C3P53RG"]
    assert pv.model_ids_of(stamp) == ["bedrock/anthropic.claude-sonnet-4-5"]


def test_normalize_downgrades_unverifiable_attestation() -> None:
    stamp = _fan_in_stamp()
    stamp["contributions"][0]["assurance"] = "attested"  # claimed, but no attestation attached
    stamp["contributions"][1]["attestation"] = {"scheme": "x"}  # malformed: no signature
    stamp["contributions"][1]["assurance"] = "attested"
    stamp["x_future"] = {"keep": True}
    out = pv.normalize_stamp(stamp)
    assert out is not None
    assert [c["assurance"] for c in out["contributions"]] == ["asserted", "asserted"]
    assert "attestation" not in out["contributions"][1]
    assert out["x_future"] == {"keep": True}, "open content is kept"


def test_normalize_keeps_well_formed_attestation() -> None:
    stamp = _fan_in_stamp()
    stamp["contributions"][0]["attestation"] = {
        "scheme": "kms-ecdsa-sha256-v1",
        "keyId": "k",
        "signature": "sig",
        "signedAt": "2026-10-02T21:20:11.000Z",
    }
    stamp["contributions"][0]["assurance"] = "attested"
    out = pv.normalize_stamp(stamp)
    assert out["contributions"][0]["assurance"] == "attested"


def test_normalize_rejects_non_stamps() -> None:
    assert pv.normalize_stamp(None) is None
    assert pv.normalize_stamp({"prompt_id": "legacy"}) is None


def test_contract_fixtures_round_trip_normalize() -> None:
    for path in FIXTURES.glob("provenance.*.valid.json"):
        raw = json.loads(path.read_text())
        out = pv.normalize_stamp(raw)
        assert out is not None, path.name
        assert _validator("provenance").is_valid(out), path.name


def test_canonical_bytes_match_frozen_golden() -> None:
    payload = json.loads((FIXTURES / "attestation-payload.json").read_text())
    golden = (FIXTURES / "attestation-payload.canonical.txt").read_bytes()
    assert pv.canonical_attestation_bytes(payload) == golden


def test_attestation_payload_builder_omits_optionals() -> None:
    payload = pv.attestation_payload(
        tenant_id="t",
        invocation_id="i",
        provider_id="bedrock",
        provider_model_id="m",
        invoked_at="2026-10-02T21:20:10.000Z",
    )
    assert set(payload) == {
        "tenantId",
        "invocationId",
        "providerId",
        "providerModelId",
        "invokedAt",
    }
    assert pv.canonical_attestation_bytes(payload).startswith(b'{"invocationId":"i"')


def test_canonical_bytes_refuse_unknown_null_and_float() -> None:
    base = pv.attestation_payload(
        tenant_id="t", invocation_id="i", provider_id="p", provider_model_id="m", invoked_at="x"
    )
    with pytest.raises(ValueError):
        pv.canonical_attestation_bytes({**base, "cost": 1})
    with pytest.raises(ValueError):
        pv.canonical_attestation_bytes({**base, "promptId": None})
    with pytest.raises(TypeError):
        pv.canonical_attestation_bytes({**base, "promptVersion": 1.0})
    with pytest.raises(ValueError):
        pv.canonical_attestation_bytes({"tenantId": "t"})


WRITER_RUN = {
    "executionId": "exec-1",
    "nodeRunId": "nr-1",
    "pipeline": {"kind": "pipeline", "id": "pip_1", "nameAtWrite": "News", "version": 3},
    "node": {
        "kind": "node",
        "id": "update-asset-metadata",
        "version": "3.0.0",
        "coordinate": "update-asset-metadata@3.0.0",
        "nameAtWrite": "update-asset-metadata",
    },
    "nodeInstanceId": "n_write",
    "manifestDigest": "sha256:" + "a" * 64,
    "isTest": False,
    "isDraft": False,
}
CONTRIBUTION = {
    "role": "segmentation",
    "invocationId": "inv-1",
    "model": {
        "kind": "model",
        "id": "m",
        "coordinate": "twelvelabs/pegasus1.5",
        "nameAtWrite": "P",
    },
    "prompt": {"kind": "prompt", "id": "01M3", "version": 4, "nameAtWrite": "News Segments"},
    "hops": 2,
}


class TestStampForWrite:
    def _stamp(self, **kw):
        base = dict(
            principal_type="service",
            principal_id="svc-pipelines",
            user_id="",
            run_id="nr-1",
            verified_writer_run=WRITER_RUN,
            contributions=[CONTRIBUTION],
            producer_label="pegasus",
            written_at="2026-10-02T21:20:30.000Z",
        )
        base.update(kw)
        return pv.stamp_for_write(**base)

    def test_verified_run_is_a_pipeline_stamp(self):
        out = self._stamp()
        assert out["origin"] == "pipeline"
        assert out["actor"] == {"kind": "pipeline", "id": "pip_1"}
        assert out["writerRun"]["nodeRunId"] == "nr-1"
        assert out["writerRun"]["pipeline"]["nameAtWrite"] == "News"
        assert out["writerRun"]["nodeInstanceId"] == "n_write"
        assert out["contributions"][0]["prompt"]["nameAtWrite"] == "News Segments"
        assert out["contributions"][0]["assurance"] == "asserted"
        assert out["producerLabel"] == "pegasus"
        assert _validator("provenance").is_valid(out)

    def test_unverified_run_is_attributed_to_the_principal_and_keeps_the_claim(self):
        out = self._stamp(verified_writer_run=None, principal_type="api_key", principal_id="key-1")
        assert out["origin"] == "user" and out["actor"] == {"kind": "api_key", "id": "key-1"}
        assert "writerRun" not in out
        assert out["unverifiedNodeRunId"] == "nr-1"
        assert _validator("provenance").is_valid(out)

    def test_an_unverified_run_cannot_claim_a_prompt_or_model(self):
        """With createdByRunId="anything" and a body generatedBy naming any
        prompt/model, the write was stored with that attribution and a NodeRun /
        prompt edge was projected. A contribution is a claim about what a VERIFIED
        run did; an unverified run id is the principal's own edit."""
        out = self._stamp(verified_writer_run=None, principal_type="user", user_id="u1")
        assert out["actor"]["kind"] == "user"
        assert out["contributions"] == []
        assert out["unverifiedNodeRunId"] == "nr-1"  # the claim itself is still kept

        legacy = self._stamp(
            verified_writer_run=None,
            principal_type="user",
            user_id="u1",
            contributions=None,
            legacy_generated_by={"promptId": "p-x", "modelId": "m-x"},
        )
        assert legacy["contributions"] == []

    def test_a_write_with_no_run_drops_contributions(self):
        """A person cannot label their own edit as a model's output."""
        out = self._stamp(
            run_id=None, verified_writer_run=None, principal_type="user", user_id="u1"
        )
        assert out["origin"] == "user" and out["actor"] == {"kind": "user", "id": "svc-pipelines"}
        assert out["contributions"] == []

    def test_user_actor_falls_back_to_user_id(self):
        out = self._stamp(
            run_id=None,
            verified_writer_run=None,
            principal_type="user",
            principal_id="",
            user_id="u1",
        )
        assert out["actor"] == {"kind": "user", "id": "u1"}

    def test_service_without_run_is_system(self):
        out = self._stamp(run_id=None, verified_writer_run=None)
        assert out["origin"] == "system" and out["actor"]["kind"] == "service"

    def test_connector_write(self):
        out = self._stamp(run_id=None, verified_writer_run=None, connector_id="con_1")
        assert out["origin"] == "connector" and out["actor"] == {"kind": "connector", "id": "con_1"}

    def test_legacy_generated_by_is_used_only_without_contributions(self):
        legacy = {
            "promptId": "p",
            "promptVersion": 2,
            "providerId": "bedrock",
            "modelId": "m",
            "invocationId": "inv-9",
            "hops": 1,
        }
        out = self._stamp(contributions=None, legacy_generated_by=legacy)
        [c] = out["contributions"]
        assert c["invocationId"] == "inv-9" and c["model"]["coordinate"] == "bedrock/m"
        assert c["prompt"] == {"kind": "prompt", "id": "p", "version": 2, "nameAtWrite": ""}
        both = self._stamp(legacy_generated_by=legacy)
        assert [c["invocationId"] for c in both["contributions"]] == ["inv-1"]

    def test_legacy_block_without_invocation_id_is_nothing(self):
        assert pv.contribution_from_generated_by({"promptId": "p", "modelId": "m"}) is None

    def test_contributions_are_deduplicated_by_invocation(self):
        out = self._stamp(contributions=[CONTRIBUTION, {**CONTRIBUTION, "hops": 5}])
        assert len(out["contributions"]) == 1


def test_search_projection_is_flat_identities_and_names_at_write():
    stamp = _fan_in_stamp()
    out = pv.search_projection(stamp)
    assert out["origin"] == "pipeline" and out["actor"] == "pipeline:pip_1"
    assert (out["execution_id"], out["run_id"]) == ("exec-1", "nr-1")
    assert (out["pipeline_id"], out["pipeline_name"]) == ("pip_1", "News Interview Lower Third")
    assert out["node"] == "update-asset-metadata@3.0.0"
    assert out["producer_label"] == "transcript"
    assert out["prompt_ids"] == ["01M3PPVAXFVHQ7FSFF63G1QP4R", "01M3PPVAHXZKHSG8T28C3P53RG"]
    assert out["prompt_names"] == ["Dialogue", "Lower Third"]
    assert out["model_ids"] == ["bedrock/anthropic.claude-sonnet-4-5"]
    assert out["invocation_ids"] == ["inv-1", "inv-2"]
    assert out["written_at"] == "2026-10-02T21:20:30.000Z"
    assert pv.search_projection(None) == {} and pv.search_projection({"junk": 1}) == {}


# ---------------------------------------------------------------------------
# Inline prompts, parameters, agent runs, model saves
# ---------------------------------------------------------------------------


def test_inline_prompt_is_content_identified_and_capped():
    import hashlib

    text = "é" * (pv.INLINE_PROMPT_MAX_CHARS + 3)
    p = pv.inline_prompt(text)
    assert p["id"] == "sha256:" + hashlib.sha256(text.encode()).hexdigest()
    assert (
        len(p["text"]) == pv.INLINE_PROMPT_MAX_CHARS and p["length"] == len(text) and p["truncated"]
    )
    assert pv.inline_prompt("  ") is None


def test_sanitize_parameters_drops_secrets_urls_media_and_the_prompt():
    out = pv.sanitize_parameters(
        {
            "aspect_ratio": "3:4",
            "seed": 1,
            "tags": ["a", "b"],
            "api_key": "x",
            "webhookToken": "y",
            "image_url": "https://b.s3.amazonaws.com/k?X-Amz-Signature=z",
            "ref": "data:image/png;base64,AA",
            "image": {"s3Key": "k"},
            "nested": [["a"]],
            "prompt": "p",
        }
    )
    assert out == {"aspect_ratio": "3:4", "seed": 1, "tags": ["a", "b"]}


def test_normalize_contribution_recomputes_an_untruncated_inline_prompt_id():
    c = pv.normalize_contribution(
        {
            "invocationId": "job-1",
            "model": {"id": "m"},
            "inlinePrompt": {"id": "sha256:" + "f" * 64, "text": "hello", "length": 5},
        }
    )
    assert c["inlinePrompt"] == pv.inline_prompt("hello")


def test_normalize_contribution_keeps_a_truncated_prompts_claimed_id():
    ident = "sha256:" + "c" * 64
    c = pv.normalize_contribution(
        {
            "invocationId": "job-1",
            "model": {"id": "m"},
            "inlinePrompt": {"id": ident, "text": "x" * 10, "length": 9000, "truncated": True},
        }
    )
    assert c["inlinePrompt"]["id"] == ident and c["inlinePrompt"]["length"] == 9000


_VERIFIED_AGENT = {
    "invocationId": "inv-1",
    "agent": {"id": "interface-agent", "version": "rev-3", "nameAtWrite": "Media Lake Assistant"},
    "sessionId": "sess-1",
    "kind": "interactive",
    "principalId": "u-1",
    "model": {
        "id": "anthropic.claude-sonnet-4-6",
        "coordinate": "bedrock/anthropic.claude-sonnet-4-6",
        "nameAtWrite": "",
    },
}


def test_a_verified_agent_write_is_stamped_as_the_agent_acting_for_the_user():
    stamp = pv.stamp_for_write(
        principal_type="service",
        principal_id="agents-runtime",
        user_id="u-1",
        run_id=None,
        verified_writer_run=None,
        contributions=[{"invocationId": "forged", "model": {"id": "gpt"}}],
        written_at="2026-10-03T20:40:00Z",
        verified_agent_run=_VERIFIED_AGENT,
    )
    assert stamp["origin"] == "agent"
    assert stamp["actor"] == {"kind": "agent", "id": "interface-agent"}
    assert stamp["agentRun"]["principal"] == {"kind": "user", "id": "u-1"}
    assert stamp["agentRun"]["agent"]["kind"] == "agent"
    # The body's contributions are the model's words, not a record: only the owner-built one stays.
    assert [c["invocationId"] for c in stamp["contributions"]] == ["inv-1"]
    assert stamp["contributions"][0]["role"] == "agent"
    assert not list(_validator("provenance").iter_errors(stamp))


def test_a_pipeline_run_outranks_an_agent_claim():
    stamp = pv.stamp_for_write(
        principal_type="service",
        principal_id="pipe",
        user_id=None,
        run_id="nr-1",
        verified_writer_run={
            "executionId": "e",
            "pipeline": {"id": "p", "nameAtWrite": "P"},
            "node": {"id": "n", "nameAtWrite": "n"},
        },
        written_at="t",
        verified_agent_run=_VERIFIED_AGENT,
    )
    assert stamp["origin"] == "pipeline" and "agentRun" not in stamp


def test_a_model_save_stamp_keeps_its_contributions_and_validates():
    stamp = pv.stamp_for_model_write(
        saved_by="u-1",
        contributions=[
            {
                "invocationId": "job-1",
                "role": "generation",
                "model": {
                    "id": "m",
                    "coordinate": "higgsfield/m",
                    "nameAtWrite": "Higgsfield SOUL V2",
                },
                "inlinePrompt": {"text": "a lighthouse", "id": "x", "length": 12},
                "parameters": {"seed": 1},
            }
        ],
        derived_from=[{"kind": "asset", "id": "src"}],
        written_at="2026-10-03T20:31:00.000Z",
    )
    assert stamp["origin"] == "model" and stamp["actor"] == {"kind": "user", "id": "u-1"}
    assert stamp["contributions"][0]["inlinePrompt"]["text"] == "a lighthouse"
    assert not list(_validator("provenance").iter_errors(stamp))


def test_search_projection_carries_provider_inline_prompt_and_agent_facets():
    model_stamp = pv.stamp_for_model_write(
        saved_by="u-1",
        contributions=[
            {
                "invocationId": "job-1",
                "model": {
                    "id": "m",
                    "coordinate": "higgsfield/higgsfield-ai/soul",
                    "nameAtWrite": "Higgsfield SOUL V2",
                },
                "inlinePrompt": {"text": "a lighthouse", "length": 12},
            }
        ],
        derived_from=[],
        written_at="t",
    )
    facets = pv.search_projection(model_stamp)
    assert facets["provider_ids"] == ["higgsfield"]
    assert facets["model_names"] == ["Higgsfield SOUL V2"]
    assert facets["inline_prompt_ids"] == [pv.inline_prompt("a lighthouse")["id"]]
    agent_stamp = pv.stamp_for_write(
        principal_type="service",
        principal_id="agents-runtime",
        user_id="u-1",
        run_id=None,
        verified_writer_run=None,
        written_at="t",
        verified_agent_run=_VERIFIED_AGENT,
    )
    facets = pv.search_projection(agent_stamp)
    assert facets["agent_id"] == "interface-agent" and facets["agent_invocation_id"] == "inv-1"

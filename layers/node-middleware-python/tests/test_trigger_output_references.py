"""``{{nodes.<trigger>.output.asset_id}}`` must resolve against a trigger-output/2 payload.

The regression, caught on a dev environment after the mediaconvert-submit fix let the
shot-detection pipeline get ten steps further:

* The trigger worker seeds ``{prefix}/trigger/payload.json`` as ``trigger-output/2``,
  which spells the subject **camelCase**: ``{"assetId": "..."}``.
* Every shipped template asks for **snake_case** ``{{nodes.manual_trigger.output
  .asset_id}}`` — 107 references across 28 template versions — the spelling the
  payload used before the envelope was standardized.
* ``_load_trigger_payload`` already tested for both spellings when deciding the
  payload was flat, but ``_resolve_path`` then looked up ``asset_id`` and missed.

The reference resolved to nothing and the resolver returns an unresolved reference
UNCHANGED, so the literal string travelled into handlers. Two observed consequences,
both silent at the point of failure:

* ``update-asset-metadata`` sent it as a path segment —
  ``POST /v1/assets/{{nodes.manual_trigger.output.asset_id}}/segments/append`` —
  and the Asset Service answered ``403 Access denied``, which reads as a
  permissions problem and is not one.
* ``frame-extract-plan`` used it as an S3 key segment and wrote a run's frames to
  ``.../frames/{{nodes.manual_trigger.output.asset_id}}/frame_000001.jpg``, with
  every step of the run reporting success.

The payload in ``TRIGGER_OUTPUT_V2`` below is copied verbatim from the failing run
(``manual-d120b377`` on a dev environment), asset id shortened.
"""

from __future__ import annotations

import os
import sys
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from medialake_node_core.node_variable_resolver import (
    UnresolvedReferenceError,
    resolve_node_variables,
)

ASSET = "0a1b2c3d4e5f_0123456789ab"

#: Verbatim shape the trigger worker writes today.
TRIGGER_OUTPUT_V2: dict[str, Any] = {
    "schema": "trigger-output/2",
    "subject": {"assetId": ASSET},
    "subjects": [{"assetId": ASSET}],
    "params": {},
    "origin": {"kind": "manual", "triggeredBy": "user-1"},
    "assetId": ASSET,
}

TRIGGER_URI = "s3://pipeline-data/executions/default/pipe-1/exec-1/trigger/payload.json"


class _FakeS3:
    """Answers the trigger payload URI and 404s every node output.json.

    A trigger runs no Lambda, so there IS no output.json for it — the resolver is
    supposed to fall back to the seeded payload, and that fallback is what these
    tests exercise.
    """

    def __init__(self, payload: dict[str, Any] | None, *, node_outputs: dict | None = None):
        self.payload = payload
        self.node_outputs = node_outputs or {}
        self.reads: list[str] = []

    def node_output_uri(self, instance_id: str) -> str:
        return (
            f"s3://pipeline-data/executions/default/pipe-1/exec-1/nodes/{instance_id}/output.json"
        )

    def get_json(self, uri: str) -> Any:
        self.reads.append(uri)
        if uri.endswith("trigger/payload.json"):
            if self.payload is None:
                raise FileNotFoundError(uri)
            return self.payload
        for instance_id, data in self.node_outputs.items():
            if f"/nodes/{instance_id}/" in uri:
                return data
        raise FileNotFoundError(uri)


def _resolve(config: dict[str, Any], s3: _FakeS3, aliases: dict[str, str] | None = None):
    return resolve_node_variables(
        config,
        aliases=aliases or {"manual_trigger": "n_trigger"},
        execution_prefix="executions/default/pipe-1/exec-1/",
        s3_helpers=s3,
        logger=None,
        # The SFN context names the trigger instances (sfn_generator).
        trigger_instances=["n_trigger"],
    )


class TestSnakeCaseReferenceAgainstCamelCasePayload:
    def test_asset_id_resolves(self):
        out = _resolve(
            {"assetId": "{{nodes.manual_trigger.output.asset_id}}"}, _FakeS3(TRIGGER_OUTPUT_V2)
        )
        assert out["assetId"] == ASSET

    def test_the_camelcase_spelling_also_resolves(self):
        out = _resolve(
            {"assetId": "{{nodes.manual_trigger.output.assetId}}"}, _FakeS3(TRIGGER_OUTPUT_V2)
        )
        assert out["assetId"] == ASSET

    def test_nothing_is_left_as_a_literal_template(self):
        # The specific harm: an unresolved reference is returned UNCHANGED, so a
        # handler puts it in a URL path or an S3 key.
        out = _resolve(
            {"assetId": "{{nodes.manual_trigger.output.asset_id}}"}, _FakeS3(TRIGGER_OUTPUT_V2)
        )
        assert "{{" not in str(out["assetId"])

    def test_an_embedded_reference_interpolates(self):
        out = _resolve(
            {"prefix": "frames/{{nodes.manual_trigger.output.asset_id}}/"},
            _FakeS3(TRIGGER_OUTPUT_V2),
        )
        assert out["prefix"] == f"frames/{ASSET}/"

    def test_the_subject_block_is_a_second_route_to_the_same_id(self):
        # Defence in depth: if the flat key is ever dropped from the envelope, a
        # single-subject run still resolves.
        payload = {k: v for k, v in TRIGGER_OUTPUT_V2.items() if k != "assetId"}
        out = _resolve({"assetId": "{{nodes.manual_trigger.output.asset_id}}"}, _FakeS3(payload))
        assert out["assetId"] == ASSET

    @pytest.mark.parametrize(
        ("ref", "expected"),
        [
            ("{{nodes.manual_trigger.output.subject.assetId}}", ASSET),
            ("{{nodes.manual_trigger.output.origin.kind}}", "manual"),
            ("{{nodes.manual_trigger.output.origin.triggeredBy}}", "user-1"),
            ("{{nodes.manual_trigger.output.origin.triggered_by}}", "user-1"),
        ],
    )
    def test_other_envelope_fields_resolve_in_both_spellings(self, ref, expected):
        out = _resolve({"v": ref}, _FakeS3(TRIGGER_OUTPUT_V2))
        assert out["v"] == expected


class TestTheEnvelopeArrivesAsANodeOutput:
    """The shape that actually defeated the first attempt at this fix.

    The resolver's own comment said the trigger node "produces no output.json", so
    the spelling shim was wired only into the ``trigger/payload.json`` fallback.
    The trigger worker DOES seed ``nodes/<trigger_instance>/output.json`` — verified
    on a dev environment — so ``_fetch_output`` succeeded on the normal path, the fallback
    never ran, and the shim never applied. The fix is keyed off the envelope's own
    ``schema`` instead, so it applies wherever the envelope arrives from.
    """

    #: Verbatim from s3://.../nodes/n_trigger/output.json on a dev environment.
    NODE_OUTPUT = {
        "data": dict(TRIGGER_OUTPUT_V2),
        "source_instance_id": "n_trigger",
        "source_handle": "trigger",
        "artifacts": {},
    }

    def test_snake_case_resolves_against_a_seeded_trigger_output_json(self):
        s3 = _FakeS3(None, node_outputs={"n_trigger": self.NODE_OUTPUT})
        out = _resolve({"assetId": "{{nodes.manual_trigger.output.asset_id}}"}, s3)
        assert out["assetId"] == ASSET

    def test_the_trigger_payload_fallback_is_not_needed(self):
        # payload=None makes the fallback raise, proving the node-output path alone
        # is enough now.
        s3 = _FakeS3(None, node_outputs={"n_trigger": self.NODE_OUTPUT})
        _resolve({"assetId": "{{nodes.manual_trigger.output.asset_id}}"}, s3)
        assert not any(r.endswith("trigger/payload.json") for r in s3.reads)

    def test_an_embedded_reference_resolves_too(self):
        # This is the one that wrote 30+ frames to a path made of template source.
        s3 = _FakeS3(None, node_outputs={"n_trigger": self.NODE_OUTPUT})
        out = _resolve({"prefix": "frames/{{nodes.manual_trigger.output.asset_id}}/"}, s3)
        assert out["prefix"] == f"frames/{ASSET}/"

    def test_a_plain_node_output_gets_no_spelling_tolerance(self):
        # No `schema: trigger-output/*`, so this is an ordinary node output and a
        # camelCase field must NOT satisfy a snake_case reference.
        s3 = _FakeS3(None, node_outputs={"n_detect": {"data": {"shotCount": 5}}})
        ref = "{{nodes.shot_detect.output.shot_count}}"
        with pytest.raises(UnresolvedReferenceError) as info:
            _resolve(
                {"v": ref}, s3, aliases={"manual_trigger": "n_trigger", "shot_detect": "n_detect"}
            )
        assert info.value.references[0][0] == ref


class TestUnchangedBehaviour:
    def test_a_real_node_output_still_wins_over_the_trigger_payload(self):
        s3 = _FakeS3(
            TRIGGER_OUTPUT_V2,
            node_outputs={"n_detect": {"data": {"shots": {"uri": "s3://b/s.json"}}}},
        )
        out = _resolve(
            {"itemsSourceUri": "{{nodes.shot_detect.output.shots.uri}}"},
            s3,
            aliases={"manual_trigger": "n_trigger", "shot_detect": "n_detect"},
        )
        assert out["itemsSourceUri"] == "s3://b/s.json"

    def test_a_genuine_typo_against_a_node_output_is_still_unresolved(self):
        # The snake/camel tolerance is scoped to the trigger payload on purpose: a
        # misspelled field on a NODE's output must not quietly resolve to something.
        s3 = _FakeS3(TRIGGER_OUTPUT_V2, node_outputs={"n_detect": {"data": {"shots": {}}}})
        ref = "{{nodes.shot_detect.output.shots.nope}}"
        with pytest.raises(UnresolvedReferenceError) as info:
            _resolve(
                {"v": ref}, s3, aliases={"manual_trigger": "n_trigger", "shot_detect": "n_detect"}
            )
        assert info.value.references[0][0] == ref

    def test_a_non_trigger_node_with_no_output_never_reads_the_trigger_payload(self):
        # shot_detect wrote no output.json (it did not run). Before, the resolver
        # substituted the trigger payload for ANY such node, so this reference
        # silently resolved to the trigger's asset id.
        s3 = _FakeS3(TRIGGER_OUTPUT_V2)
        ref = "{{nodes.shot_detect.output.asset_id}}"
        with pytest.raises(UnresolvedReferenceError, match="has no output"):
            _resolve(
                {"v": ref}, s3, aliases={"manual_trigger": "n_trigger", "shot_detect": "n_detect"}
            )

    def test_no_trigger_payload_fails_the_reference(self):
        ref = "{{nodes.manual_trigger.output.asset_id}}"
        with pytest.raises(UnresolvedReferenceError, match="has no output"):
            _resolve({"v": ref}, _FakeS3(None))

    def test_a_config_without_references_is_untouched(self):
        config = {"grain": "segments", "commit": True}
        assert _resolve(config, _FakeS3(TRIGGER_OUTPUT_V2)) == config

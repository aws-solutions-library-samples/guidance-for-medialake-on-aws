"""The input_template renderer against the standardized trigger envelope.

Every shipped ``input_template`` for this node asks for ``{{asset_id}}``, the
spelling the trigger payload used before it was standardized to
``trigger-output/2`` (which spells it ``assetId`` and also carries it at
``subject.assetId``). The renderer leaves an unresolved reference VERBATIM, so the
miss did not fail the node — the literal ``"{{asset_id}}"`` travelled on as data.

That is load-bearing rather than cosmetic: ``uuid`` in the template is what
``_stage_input_object`` uses for its ``stage_id`` and what the external machine's
output prefix is built from, so with the literal in place every asset and every
re-run staged to and wrote at the SAME key, each silently overwriting the last.
Reproduced from the real envelope observed on a connector ingest.
"""

from __future__ import annotations

from typing import Any

from handler import _render_input_template

#: A verbatim ``trigger-output/2`` envelope, as seeded by the connector trigger
#: worker (``nodes/<trigger>/output.json`` → the node's ``inputs.data``).
_ENVELOPE: dict[str, Any] = {
    "schema": "trigger-output/2",
    "subject": {"assetId": "01a04416524f_848552ebe9e5"},
    "subjects": [{"assetId": "01a04416524f_848552ebe9e5"}],
    "params": {"connectorId": "5f14ee32-ee58-46bb-bb56-90aedcbeda76"},
    "origin": {"kind": "connector", "triggeredBy": ""},
    "assetId": "01a04416524f_848552ebe9e5",
}

#: The shipped preset's shape, trimmed to the fields that matter here.
_TEMPLATE: dict[str, Any] = {
    "input": {"s3uri": "{{uri}}"},
    "data": {},
    "uuid": "{{asset_id}}",
    "output": {
        "s3uri": "s3://bucket/micro-workflow/speech-diarization/{{asset_id}}",
        "output_config": {"speaker_channels": False},
    },
}


def test_asset_id_resolves_against_the_camelcase_envelope() -> None:
    rendered = _render_input_template(_TEMPLATE, _ENVELOPE)

    assert rendered["uuid"] == "01a04416524f_848552ebe9e5"
    # The embedded reference is the one that produced a path made of template
    # source, so it is asserted separately from the full-string match above.
    assert rendered["output"]["s3uri"] == (
        "s3://bucket/micro-workflow/speech-diarization/01a04416524f_848552ebe9e5"
    )
    assert "{{asset_id}}" not in str(rendered)


def test_the_envelope_is_not_mutated() -> None:
    """The shim aliases a COPY: the node's input is shared with later steps."""
    before = dict(_ENVELOPE)
    _render_input_template(_TEMPLATE, _ENVELOPE)
    assert before == _ENVELOPE
    assert "asset_id" not in _ENVELOPE


def test_subject_asset_id_is_enough_when_the_flat_key_is_absent() -> None:
    """A single-subject run resolves even if the flat alias is ever dropped."""
    envelope = {k: v for k, v in _ENVELOPE.items() if k != "assetId"}
    rendered = _render_input_template({"uuid": "{{asset_id}}"}, envelope)
    assert rendered["uuid"] == "01a04416524f_848552ebe9e5"


def test_nested_camelcase_resolves_by_the_same_rule() -> None:
    rendered = _render_input_template({"who": "{{origin.triggered_by}}"}, _ENVELOPE)
    assert rendered["who"] == ""


def test_an_unresolvable_reference_is_still_left_verbatim() -> None:
    """The tolerance is for SPELLING, not for absence.

    A field the envelope genuinely does not carry must keep reading as unresolved
    rather than being quietly emptied — the same reason the resolver's own path
    lookup stays dumb.
    """
    rendered = _render_input_template({"nope": "{{no_such_field}}"}, _ENVELOPE)
    assert rendered["nope"] == "{{no_such_field}}"


def test_a_plain_node_output_gets_no_tolerance() -> None:
    """Only the trigger envelope is shimmed, keyed on its ``schema``.

    An ordinary upstream node output is snake_case already; aliasing it would
    invent keys a downstream template could come to depend on.
    """
    node_output = {"assetId": "abc123", "frames": []}
    rendered = _render_input_template({"uuid": "{{asset_id}}"}, node_output)
    assert rendered["uuid"] == "{{asset_id}}"

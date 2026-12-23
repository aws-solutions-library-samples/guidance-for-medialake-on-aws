"""Gate G16's rules each fail on the defect they exist for.

G16 (``scripts/extlint/gates_durable.py``) is the cross-pipeline join: what one shipped
pipeline writes to durable asset state, another reads back. It runs over the shipped tree
in the lint job, where it is clean — and a clean gate proves nothing about whether its
rules can fail. So each rule is driven here with synthetic bodies carrying exactly one
defect, through the gate's own ``check``, with the REAL case normaliser and the REAL
``trigger_conditions.snapshot``.

This replaces a pytest-only version of the same join, so the check now runs where every
other extension contract runs, and a failure names the body the way every gate does.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
_scripts = str(REPO_ROOT / "scripts")
if _scripts not in sys.path:
    # Appended, not prepended: nothing in scripts/ may shadow a real import.
    sys.path.append(_scripts)

from extlint import gates_durable as g16  # noqa: E402

_NORMALISE = g16.snake_to_camel_keys()
_BRIDGED = {"load-output/1.3.0": "metaVersion ... snake_to_camel_keys(value)"}


def _writer(namespace: str, *keys: str, version: str = "1.0.0", resource: str = "pipelines/p"):
    return (
        resource,
        version,
        {
            "nodes": [
                {
                    "nodeType": "update-asset-metadata",
                    "alias": "w",
                    "configuration": {
                        "grain": "asset",
                        "namespace": namespace,
                        "metadata": dict.fromkeys(keys, "{{nodes.x.output.y}}"),
                    },
                }
            ]
        },
    )


def _reader(namespace: str, key_field: str, *, version: str = "1.0.0", extra_nodes=()):
    return (
        "pipelines/c",
        version,
        {
            "nodes": [
                {
                    "nodeType": "load-output",
                    "alias": "r",
                    "configuration": {
                        "source": "asset_metadata",
                        "metadataNamespace": namespace,
                        "bucketField": "outputBucket",
                        "keyField": key_field,
                    },
                },
                *extra_nodes,
            ]
        },
    )


def _trigger(conditions: list[dict], reads: list[str]) -> dict:
    return {
        "nodeType": "asset-conditions-trigger",
        "alias": "ready",
        "configuration": {"conditions": conditions},
        "reads": [f"{{{{nodes.ready.output.{r}}}}}" for r in reads],
    }


_CONDITIONS = [
    {"id": "proxy", "kind": "representation", "purposes": ["proxy/viewing"]},
    {"id": "diar", "kind": "metadata", "namespace": "speech.diarization"},
]


def _findings(*bodies, sources=_BRIDGED) -> list[str]:
    return [
        msg
        for _where, msg in g16.check(
            list(bodies), normalise=_NORMALISE, load_output_sources=sources
        )
    ]


def test_a_consistent_seam_is_clean() -> None:
    body = _reader(
        "speech.diarization",
        "transcriptKey",
        extra_nodes=[
            _trigger(_CONDITIONS, ["conditions.diar.metaVersion", "conditions.proxy.versionId"])
        ],
    )
    assert _findings(_writer("speech.diarization", "transcript_key", "output_bucket"), body) == []


def test_a_read_of_a_key_nobody_writes() -> None:
    """The rename this gate exists for: producer writes transcript_key, reader wants another."""
    found = _findings(
        _writer("speech.diarization", "transcript_path", "output_bucket"),
        _reader("speech.diarization", "transcriptKey"),
    )
    assert any("keyField='transcriptKey'" in m and "either spelling" in m for m in found), found


def test_a_read_of_a_namespace_nobody_writes() -> None:
    found = _findings(_reader("speech.diarization", "transcriptKey"))
    assert any("which no shipped body writes" in m for m in found), found


def test_a_key_only_a_superseded_writer_still_writes() -> None:
    """Satisfied historically, broken in what ships now."""
    found = _findings(
        _writer("ns", "transcript_key", "output_bucket", version="1.0.0"),
        _writer("ns", "transcript_path", "output_bucket", version="2.0.0"),
        _reader("ns", "transcriptKey"),
    )
    assert any("only a SUPERSEDED version writes" in m for m in found), found


def test_a_pinned_reader_that_dropped_the_case_bridge() -> None:
    found = _findings(sources={"load-output/9.0.0": "metaVersion but no bridge"})
    assert found == ["does pinned (metaVersion) reads but dropped the snake->camel bridge"]


def test_a_trigger_waiting_on_a_namespace_nobody_writes() -> None:
    body = ("pipelines/c", "1.0.0", {"nodes": [_trigger(_CONDITIONS, [])]})
    found = _findings(body)
    assert any("would never fire" in m for m in found), found


def test_a_trigger_namespace_the_importer_supplies_is_left_to_the_importer() -> None:
    """A schema's block id is minted at import, so the body can only name a variable."""
    conditions = [
        *_CONDITIONS,
        {"id": "routing", "kind": "metadata", "namespace": "${content_routing_namespace_id}"},
    ]
    body = ("pipelines/c", "1.0.0", {"nodes": [_trigger(conditions, [])]})
    found = _findings(_writer("speech.diarization", "k"), body)
    assert found == [], found


def test_a_trigger_namespace_a_source_path_write_produces_is_real() -> None:
    """The Content Routing Pipeline writes ``{{ref:schema.content.routing}}`` from an
    upstream output (``sourcePath``), and the routed lower-third consumer waits on the same
    token, so both resolve to one block id at import."""
    token = "{{ref:schema.content.routing}}"
    producer = (
        "pipelines/p",
        "1.0.0",
        {
            "nodes": [
                {
                    "nodeType": "update-asset-metadata",
                    "alias": "w",
                    "configuration": {"grain": "asset", "namespace": token, "sourcePath": "x"},
                }
            ]
        },
    )
    conditions = [*_CONDITIONS, {"id": "routing", "kind": "metadata", "namespace": token}]
    body = ("pipelines/c", "1.0.0", {"nodes": [_trigger(conditions, [])]})
    assert _findings(_writer("speech.diarization", "k"), producer, body) == []
    found = _findings(_writer("speech.diarization", "k"), body)
    assert any(repr(token) in m and "would never fire" in m for m in found), found


def test_a_trigger_on_a_ref_namespace_a_whole_object_writer_names_is_clean() -> None:
    """Content Routing stores its whole decision (``sourcePath``) under the schema's ref, so
    its write names no keys; the trigger waits on the namespace, and that is written."""
    writer = (
        "pipelines/content-routing",
        "1.0.0",
        {
            "nodes": [
                {
                    "nodeType": "update-asset-metadata",
                    "alias": "w",
                    "configuration": {
                        "grain": "asset",
                        "namespace": "{{ref:schema.content.routing}}",
                        "sourcePath": "routing",
                    },
                }
            ]
        },
    )
    conditions = [
        *_CONDITIONS,
        {"id": "routing", "kind": "metadata", "namespace": "{{ref:schema.content.routing}}"},
    ]
    body = ("pipelines/c", "1.0.0", {"nodes": [_trigger(conditions, [])]})
    found = _findings(_writer("speech.diarization", "k"), writer, body)
    assert found == [], found


@pytest.mark.parametrize(
    "namespace",
    [
        "analysis.content-routing",
        "prefix.${content_routing_namespace_id}",
        "${}",
        "{{ref:schema.content.routing}}",
    ],
)
def test_a_literal_or_partial_trigger_namespace_is_still_checked(namespace: str) -> None:
    conditions = [*_CONDITIONS, {"id": "routing", "kind": "metadata", "namespace": namespace}]
    body = ("pipelines/c", "1.0.0", {"nodes": [_trigger(conditions, [])]})
    found = _findings(_writer("speech.diarization", "k"), body)
    assert any(repr(namespace) in m and "would never fire" in m for m in found), found


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("conditions.diarization.metaVersion", "declares no condition 'diarization'"),
        ("conditions.diar.representationId", "a metadata condition publishes only"),
        ("conditions.proxy.metaVersion", "a representation condition publishes only"),
    ],
)
def test_a_trigger_read_the_trigger_does_not_publish(ref: str, expected: str) -> None:
    body = ("pipelines/c", "1.0.0", {"nodes": [_trigger(_CONDITIONS, [ref])]})
    found = _findings(_writer("speech.diarization", "k"), body)
    assert any(expected in m for m in found), found


def test_published_fields_come_from_the_real_snapshot() -> None:
    assert g16.published_fields("metadata") == {"namespace", "metaVersion", "derivedFrom"}
    assert g16.published_fields("representation") == {
        "representationId",
        "versionId",
        "contentHash",
        "derivedFrom",
    }


def test_the_shipped_seam_is_visible_to_the_gate() -> None:
    """Non-vacuous on the real tree: the reads and triggers the gate exists for are found."""
    bodies = g16.shipped_bodies()
    namespaces = {ns for _w, ns, _k, _f in g16.reads(bodies)}
    # Only the async persona pipelines read diarization through load-output now; the
    # ``speech.diarization`` writer is still covered by the synthetic cases above.
    assert "speech.diarization-output" in namespaces, namespaces
    assert len(g16.compound_triggers(bodies)) >= 2

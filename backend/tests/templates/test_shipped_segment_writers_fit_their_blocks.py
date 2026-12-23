"""Every key a shipped node writes into a segment lane fits the lane's block.

A segment's ``payload`` is checked against the block that claims the lane's namespace. A
block is closed unless it says ``open``, and a closed block refuses a top-level key it does
not name: the whole batch is refused and nothing is stored. The nodes that write these lanes
were written when a block kept every key, so several of them write more than the block
names. On a deployed stack that failed twice: the diarization output's sentence trace on
``audio.speaker-turns``, then the face clusters' detail on ``appearances.people``.

``_WRITTEN`` is the audit of every shipped lane writer that writes a key beyond ``label``,
``confidence`` and ``notes``: the lane, the node that makes the rows, and the keys it can put
on a row (``timerange`` is the platform's and is not listed). Each key must be one the block
names, or the block must be open:

* the transcript and speaker-turn lanes of the schema catalog stay closed and name the
  keys, so they are typed;
* a lane whose producer writes its own detail beside the named fields is open, so the
  detail is kept as loose keys (stored and returned, not indexed). That is the template
  lanes below and ``appearances.people``, whose ``presenceIntervals`` is a list of number
  pairs that no catalog field type can name.

A node that starts writing a new key adds it here, and this test says which of the two the
lane needs.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_CATALOG = _REPO_ROOT / "backend" / "src" / "schema" / "domain" / "catalog"
_SCHEMAS = _REPO_ROOT / "extensions" / "templates" / "resources" / "schemas"
_NODES = _REPO_ROOT / "extensions" / "nodes"

#: What a loose key of an open block may be called (``block_compiler.LOOSE_KEY_PATTERN``).
_LOOSE_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$")

#: ``(lane namespace, producer node, keys the node can write on a row)``.
_WRITTEN: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "audio.speaker-turns",
        "build-diarization-output",
        ("speaker", "sourceSentenceCount", "sourceSentenceIds"),
    ),
    # Rows carried from `transcribe-audio` through `appearance-identify` (voice identity).
    (
        "audio.speaker-turns",
        "transcribe-audio",
        ("speaker", "language", "translated", "personId", "nameSource"),
    ),
    (
        "audio.speaker-turns",
        "assign-hour-speakers",
        (
            "speaker",
            "speakerName",
            "personId",
            "nameSource",
            "globalSpeakerId",
            "speakerAssignmentId",
        ),
    ),
    ("audio.transcript", "transcribe-audio", ("speaker", "language", "translated")),
    # `face-name` makes the rows; `assign-asset-faces` and `appearance-identify` carry them.
    (
        "appearances.people",
        "face-name",
        (
            "clusterId",
            "trackCount",
            "screenTimeMs",
            "recurring",
            "celebrityVote",
            "presenceIntervals",
            "personId",
            "nameSource",
            "globalFaceId",
            "hourFaceId",
            "faceAssignmentId",
        ),
    ),
    ("audio.lyrics", "audio-analysis-collect", ("language", "words")),
    (
        "audio.music-identification",
        "audio-analysis-collect",
        ("recordLabel", "releaseDate", "isrc"),
    ),
    ("audio.song-structure", "structure-collect", ("model", "modelVersion")),
    ("editorial.interviews", "normalize-partition", ("participants",)),
    (
        "editorial.interviews",
        "reconcile-live-partition",
        ("status", "interviewEntityId", "part", "parts", "kind"),
    ),
    ("editorial.stories", "reconcile-live-partition", ("kind", "storyEntityId", "partEntityId")),
    (
        "structure.scenes",
        "assemble-scenes",
        (
            "sceneIndex",
            "shotCount",
            "startShotIndex",
            "endShotIndex",
            "setting",
            "sentiment",
            "boundaryReason",
            "personIds",
            "brands",
            "notable",
            "textsOnScreen",
            "shotsGap",
            "absorbedBoundaries",
        ),
    ),
)

#: The platform lanes of ``_WRITTEN`` that are closed, with every written key named.
_PLATFORM_LANES = ("audio.speaker-turns", "audio.transcript")


def _blocks() -> dict[str, tuple[bool, set[str]]]:
    """``{namespace: (open, field names)}`` for every catalog and template block."""
    names = {
        field["field_id"]: field["name"]
        for field in json.loads((_CATALOG / "fields.json").read_text(encoding="utf-8"))["fields"]
    }
    out: dict[str, tuple[bool, set[str]]] = {}
    for block in json.loads((_CATALOG / "blocks.json").read_text(encoding="utf-8"))["blocks"]:
        out[block["namespace"]] = (
            bool(block.get("open")),
            {names[ref["field_id"]] for ref in block["field_refs"]},
        )
    for path in sorted(_SCHEMAS.glob("*/*/body.json")):
        body = json.loads(path.read_text(encoding="utf-8"))
        if body.get("namespace") and body.get("plane") == "segment":
            out[body["namespace"]] = (
                bool(body.get("open")),
                {str(field["name"]) for field in body.get("fields") or []},
            )
    return out


_BLOCKS = _blocks()
_IDS = [f"{namespace}<-{node}" for namespace, node, _keys in _WRITTEN]


def test_the_audit_names_real_lanes_and_nodes() -> None:
    for namespace, node, keys in _WRITTEN:
        assert namespace in _BLOCKS, f"no block claims {namespace!r}"
        assert (_NODES / node).is_dir(), f"no node {node!r}"
        assert keys, (namespace, node)


@pytest.mark.parametrize(("namespace", "node", "keys"), _WRITTEN, ids=_IDS)
def test_every_written_key_is_named_or_the_block_is_open(
    namespace: str, node: str, keys: tuple[str, ...]
) -> None:
    is_open, named = _BLOCKS[namespace]
    unnamed = sorted(key for key in keys if key not in named)
    assert is_open or not unnamed, (
        f"{node} writes {unnamed} into {namespace!r}, a closed block that does not name them: "
        "every row would be refused. Name the keys in the block (a platform lane: add the "
        "fields and raise the block's major) or declare the block open."
    )
    if is_open:
        bad = sorted(key for key in unnamed if not _LOOSE_KEY.match(key))
        assert not bad, f"{node} writes {bad} into {namespace!r}: not a valid loose key"


@pytest.mark.parametrize("namespace", _PLATFORM_LANES)
def test_a_platform_lane_is_closed_and_names_what_is_written(namespace: str) -> None:
    is_open, named = _BLOCKS[namespace]
    assert not is_open, f"{namespace!r} is a platform lane and stays closed"
    written = {key for lane, _node, keys in _WRITTEN if lane == namespace for key in keys}
    assert written <= named, sorted(written - named)


def test_a_closed_lane_would_refuse_an_unnamed_key() -> None:
    """The rule the table rests on, so a change to the block model is seen here."""
    is_open, named = _BLOCKS["audio.transcript"]
    assert not is_open
    assert "sourceSentenceIds" not in named

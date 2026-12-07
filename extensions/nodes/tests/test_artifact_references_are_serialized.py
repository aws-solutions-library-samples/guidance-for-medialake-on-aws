"""A node must never put a raw ``ArtifactReference`` on its output.

A node's output is written to S3 as JSON. ``ArtifactReference`` is a dataclass with no
serializer, so emitting the object writes its ``repr()`` — the literal string
``"ArtifactReference(uri='s3://…', schema_version=1, sha256='…')"``.

Nothing fails at that point, which is what makes this worth a scan. Every consumer resolves
a reference from "a dict, or a non-empty string treated as a manifest URI", so the repr is
accepted as a URI and the run dies later somewhere else, on
``Not an s3:// URI: "ArtifactReference(uri='s3://…')"`` — an error naming a repr, in a
different node from the one that produced it.

On a test deployment, ``identity-apply``'s fan-out fold did this and killed the review-gated
identity pipeline at its final step, after 23 reviews had been opened, decided and applied.
Its own single-decision path, ten lines away, emitted ``to_payload()["artifact"]``
correctly — which is exactly the kind of inconsistency a per-node test does not catch,
because the node that gets it wrong is the one nobody wrote the test for.

The contract: ``reference.to_payload()["artifact"]`` — the ``{uri, sha256, schema_version,
total_items, parts}`` block. Not the object, and not ``reference.uri`` alone: a consumer
verifies part checksums against the manifest, and a bare URI makes that impossible.

"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

NODES_DIR = Path(__file__).resolve().parents[1]

#: A dict entry whose value is a bare reference-ish local, with no attribute access after
#: it: ``"resolutions": reference,``. ``reference.to_payload()[...]`` has a ``.`` and does
#: not match; nor does a quoted string or a call.
#:
#: ``artifact`` is matched as well as ``reference``. The earlier pattern recognised only
#: names containing "reference", which is why it passed while `shot-plan` emitted
#: ``"plan": artifact`` — a bare `ArtifactReference` dataclass, not JSON-serializable, so
#: the step output failed at the Step Functions boundary. The bug this file exists to
#: catch was present in a node the file scanned, in a shape the regex could not see.
BARE_REFERENCE = re.compile(
    r'^\s*"(?P<key>\w+)"\s*:\s*(?P<value>[a-z_]*(?:reference|artifact)[a-z_]*)\s*,\s*$',
    re.IGNORECASE,
)

#: Keys that legitimately hold a URI STRING rather than the reference block. These are
#: named ``*_artifact`` / ``*_uri`` by convention and are log/journal fields.
URI_KEY = re.compile(r"(_artifact|_uri)$")

#: A local that plainly holds a URI string rather than a reference object.
URI_VALUE = re.compile(r"_uri$")

#: ``candidates_artifact = candidates_reference.to_payload()["artifact"]`` — a local that
#: ALREADY holds the payload block. Emitting it bare is correct, so the scan must not
#: flag it. Matched by assignment rather than by name: the name convention is exactly
#: what made the two shapes indistinguishable.
PAYLOAD_LOCAL = re.compile(
    r"^\s*(?P<name>\w+)\s*(?::[^=]+)?=\s*.*\.to_payload\(\)",
    re.MULTILINE,
)

#: A parameter annotated as a plain dict already holds the payload block — `face-suggest`
#: builds it once and threads it into its two fan-out builders.
PAYLOAD_PARAM = re.compile(r"^\s*(?P<name>\w+)\s*:\s*dict\[", re.MULTILINE)


def _payload_locals(text: str) -> set[str]:
    return {m.group("name") for m in PAYLOAD_LOCAL.finditer(text)} | {
        m.group("name") for m in PAYLOAD_PARAM.finditer(text)
    }


def _offences() -> list[tuple[Path, int, str, str]]:
    found: list[tuple[Path, int, str, str]] = []
    for source in sorted(NODES_DIR.glob("*/*/src/*.py")):
        text = source.read_text(encoding="utf-8")
        payload_locals = _payload_locals(text)
        for lineno, line in enumerate(text.splitlines(), 1):
            match = BARE_REFERENCE.match(line)
            if not match:
                continue
            if URI_KEY.search(match.group("key")):
                continue
            value = match.group("value")
            if value in payload_locals or URI_VALUE.search(value):
                continue
            found.append((source, lineno, match.group("key"), value))
    return found


def test_the_scan_reads_real_node_sources():
    """Guards the assertion below from passing because it scanned nothing."""
    assert NODES_DIR.is_dir()
    sources = list(NODES_DIR.glob("*/*/src/*.py"))
    assert len(sources) > 20, len(sources)


def test_the_pattern_recognises_the_shape_it_is_looking_for():
    """The regex is the whole test, so it gets its own check rather than being trusted."""
    assert BARE_REFERENCE.match('            "resolutions": reference,')
    assert BARE_REFERENCE.match('    "clusters": clusters_reference,')
    # The correct form, and other near-misses, must NOT match.
    assert not BARE_REFERENCE.match(
        '            "resolutions": reference.to_payload()["artifact"],'
    )
    assert not BARE_REFERENCE.match('            "resolutions_artifact": reference.uri,')
    assert not BARE_REFERENCE.match('            "resolutions": "reference",')


def test_no_node_emits_a_raw_artifact_reference():
    offences = _offences()
    assert not offences, "\n".join(
        f"{path.relative_to(NODES_DIR)}:{lineno} — {key!r} is set to the bare "
        f"{value!r}; use {value}.to_payload()['artifact'] so it survives JSON"
        for path, lineno, key, value in offences
    )


@pytest.mark.parametrize("node", ["identity-apply", "face-cluster", "face-suggest", "face-name"])
def test_the_identity_and_face_nodes_are_in_scope(node):
    """The nodes that emit artifact references — if the glob stops reaching them the scan
    is asleep and would report success over nothing."""
    assert list(NODES_DIR.glob(f"{node}/*/src/handler.py")), node

"""Packaging lint — metadata-node exclusivity.

Exactly TWO nodes are permitted to perform scope-owner metadata writes:
``update-asset-metadata`` and ``update-entity-metadata``. Every metadata
mutation in any pipeline must be visible in the DAG as one of those two
nodes, governed by the one server-side enforcement point in the scope owner.
That includes the segment plane (timeline-metadata-model R4): a producer node
(e.g. ``transcribe-audio``) emits write-ready items as OUTPUTS, and the
pipeline wires them into an ``update-asset-metadata`` step at
``grain=segments`` — the write is a node you can see, not a side effect.

This lint scans EVERY node source tree under ``extensions/nodes/`` for use of
the metadata-write surface and fails with a clear message when any other node
touches it:

* the sanctioned versioned client (``metadata_write`` /
  ``MetadataWriteClient``),
* the legacy straight-through accessor method
  (``assets.update_metadata(...)``),
* a hand-rolled HTTP call to a scope-owner metadata endpoint
  (``/metadata`` on an assets/entities path).

Run with:
    pytest extensions/nodes/tests/test_metadata_write_exclusivity.py -q
"""

from __future__ import annotations

import re
from pathlib import Path

NODES_DIR = Path(__file__).resolve().parent.parent

#: The ONLY nodes permitted to use the metadata-write surface.
ALLOWED_METADATA_WRITER_NODES = {
    "update-asset-metadata",
    "update-entity-metadata",
}

#: Interim exceptions to ONE pattern, per node: ``node_id -> the pattern's reason text``.
#: Each is a tracked exception, not a new writer class; delete it when its reason ends.
_INTERIM_SEGMENT_WRITERS: dict[str, str] = {
    # The streaming-transcript design's interim lane write ("Option B",
    # the design notes): a chunk's cues must be added
    # without replacing other chunks' slices, and update-asset-metadata cannot write a
    # slice yet. Remove this entry, and the node, once update-asset-metadata supports
    # slice writes and the streaming-transcript template uses it.
    "transcript-slice-append": "hand-rolls an HTTP call to the scope-owner segment plane",
}

#: Narrow exceptions: node -> (the one forbidden pattern it may match, why). Every other
#: pattern still fails.
#:
#: materialize-entity-graph applies a live hour's entity outbox: it mints an
#: interview by key and, when the interview already exists and its declared fields
#: moved (a later boundary, a forced close), replaces that one namespace through the
#: scope owner's versioned PATCH, stamped with createdByRunId. The write cannot be a
#: separate update-entity-metadata step: the outbox action is acknowledged by the
#: node that applies it, so splitting the write out would ack an action whose metadata
#: has not landed. The node is a visible DAG step and the scope owner's server-side
#: gate still decides the write.
METADATA_WRITE_EXCEPTIONS: dict[str, tuple[str, str]] = {
    "materialize-entity-graph": (
        "hand-rolls an HTTP call to a scope-owner metadata endpoint",
        "applies a live interview's metadata as part of its outbox action",
    ),
}


def _excepted(node_id: str, why: str) -> bool:
    exception = METADATA_WRITE_EXCEPTIONS.get(node_id)
    return bool(exception) and why == exception[0]


#: Source extensions scanned per node.
_SOURCE_SUFFIXES = {".py", ".js", ".mjs", ".ts"}

#: Patterns that constitute "metadata-write client usage".
_FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "imports the sanctioned metadata-write client (metadata_write / MetadataWriteClient)",
        re.compile(
            r"(metadata_write|MetadataWriteClient|MetadataWriteRejected)",
        ),
    ),
    (
        "calls the scope-owner metadata write via the asset accessor (update_metadata)",
        re.compile(r"\.\s*update_metadata\s*\("),
    ),
    (
        "hand-rolls an HTTP call to a scope-owner metadata endpoint",
        re.compile(r"""/(assets|entities)/[^"'\s]*/metadata"""),
    ),
    (
        "hand-rolls an HTTP call to the scope-owner segment plane",
        re.compile(r"""/(assets)/[^"'\s]*/segments"""),
    ),
]


def _is_build_artifact(path) -> bool:
    """A generated file, not authored source.

    Scanning these produces findings nobody can act on: an esbuild bundle inlines
    the whole node-middleware layer, so `handler.js` contains every service URL the
    middleware knows — including the scope-owner metadata endpoint this module
    forbids nodes from calling directly. A local test run leaves that bundle behind
    (`handler.test.mjs` builds it in `before()`), and the check then reports
    `video-media-info` "hand-rolls an HTTP call to a scope-owner metadata endpoint"
    pointing at line 366 of a file no human wrote.

    `handler.js` is gitignored, so this never fired in CI — it fired locally, for
    anyone who ran the JS suite before the Python one, which is exactly when a
    contributor is least able to tell a real finding from an artifact.
    """
    if ".generated." in path.name:
        return True
    # An esbuild bundle sits beside the TypeScript it was built from.
    return path.name == "handler.js" and (path.parent / "handler.ts").is_file()


def _iter_node_source_files():
    """Yield ``(node_id, file)`` for every node source/handler file shipped."""
    for node_dir in sorted(NODES_DIR.iterdir()):
        if not node_dir.is_dir() or node_dir.name == "tests":
            continue
        node_id = node_dir.name
        for version_dir in sorted(node_dir.iterdir()):
            src = version_dir / "src"
            if not src.is_dir():
                continue
            for path in sorted(src.rglob("*")):
                if not path.is_file() or path.suffix not in _SOURCE_SUFFIXES:
                    continue
                # Skip vendored dependencies.
                if "node_modules" in path.parts:
                    continue
                if _is_build_artifact(path):
                    continue
                yield node_id, path


def test_no_metadata_client_outside_dedicated_nodes():
    """Metadata-write usage in any node other than the two dedicated
    metadata nodes fails the packaging lint."""
    violations: list[str] = []

    for node_id, path in _iter_node_source_files():
        if node_id in ALLOWED_METADATA_WRITER_NODES:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith(("#", "//", "*")):
                continue  # comments may mention the rule without violating it
            for why, pattern in _FORBIDDEN_PATTERNS:
                if _INTERIM_SEGMENT_WRITERS.get(node_id) == why:
                    continue
                if pattern.search(line) and not _excepted(node_id, why):
                    violations.append(
                        f"{path.relative_to(NODES_DIR)}:{lineno}: node '{node_id}' {why}: "
                        f"{stripped[:120]}"
                    )

    assert not violations, (
        "Metadata-node exclusivity violated. Scope-owner metadata writes "
        "are permitted ONLY in the dedicated nodes "
        f"{sorted(ALLOWED_METADATA_WRITER_NODES)} so every metadata mutation is "
        "visible in the pipeline DAG and governed by the scope owner's gate. A "
        "producer node emits write-ready items as outputs and the pipeline "
        "wires them into update-asset-metadata (grain=segments).\n\n" + "\n".join(violations)
    )


def test_interim_exceptions_are_still_needed():
    """An interim exception names a real pattern and a node that still uses it."""
    reasons = {why for why, _ in _FORBIDDEN_PATTERNS}
    patterns = dict(_FORBIDDEN_PATTERNS)
    for node_id, why in _INTERIM_SEGMENT_WRITERS.items():
        assert why in reasons, f"{node_id}: no forbidden pattern reads {why!r}"
        used = any(
            patterns[why].search(line)
            for nid, path in _iter_node_source_files()
            if nid == node_id
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
            if not line.strip().startswith(("#", "//", "*"))
        )
        assert used, f"{node_id} no longer {why}; delete its _INTERIM_SEGMENT_WRITERS entry"


def test_dedicated_nodes_use_the_sanctioned_client():
    """The two dedicated nodes must write through the sanctioned client —
    never a hand-rolled PATCH — so the createdByRunId stamping cannot drift."""
    client_re = re.compile(r"MetadataWriteClient")
    for node_id in sorted(ALLOWED_METADATA_WRITER_NODES):
        handler_files = list((NODES_DIR / node_id).rglob("src/handler.py"))
        assert handler_files, f"{node_id}: no src/handler.py found"
        assert any(client_re.search(f.read_text(encoding="utf-8")) for f in handler_files), (
            f"{node_id}: handler does not use the sanctioned MetadataWriteClient"
        )


def test_dedicated_nodes_never_carry_execution_mode():
    """Adversarial F1 closure: the dedicated nodes must not send any
    execution-mode claim — the scope owner verifies the true mode from the
    run record and ignores body-supplied fields entirely."""
    mode_re = re.compile(r"""["']executionMode["']|execution_mode\s*=""")
    for node_id in sorted(ALLOWED_METADATA_WRITER_NODES):
        for f in (NODES_DIR / node_id).rglob("src/handler.py"):
            text = f.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), start=1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                assert not mode_re.search(line), (
                    f"{node_id}/src/handler.py:{lineno}: dedicated metadata node "
                    f"must not carry an execution-mode claim: {stripped[:120]}"
                )

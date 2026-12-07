"""Every component role a node emits must exist in the Asset Service's vocabulary.

``ComponentSlot`` is a CLOSED enum and ``SLOTS_BY_STRUCTURE`` narrows it further per
representation structure. A node that invents a role gets a 400 from the Asset
Service — and until ``AssetAccessor.register_representation`` started checking the
response status, that 400 was swallowed and the node reported success. The Default
Video Pipeline's filmstrip was never registered at all; ``register_scrub`` went green
for months while the Asset Service rejected every attempt with::

    unknown component slot 'thumbnails' in role 'thumbnails'

s3-copy's prefix mode emitted ``role="thumbnails"`` for the scrub VTT and
``role="media"`` for the frame sequence. Neither string is a slot. The correct ones
are ``index`` (the cue-to-frame addressing track) and ``frames`` (the sequence
descriptor).

This test exists because the vocabulary lives in the BACKEND and the strings live in
NODE source, with an HTTP boundary between them that had been silently absorbing the
disagreement. Nothing else compares the two.

Only literal role strings are checked. A computed role (``f"variant.{long_edge}"``)
has its slot prefix checked when that prefix is a literal.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
NODES = REPO / "extensions/nodes"
ROLES_PY = REPO / "backend/src/assets/domain/roles.py"


def _component_slots() -> set[str]:
    """Read ``ComponentSlot``'s members straight out of the backend source.

    Parsed rather than imported: ``domain.roles`` transitively imports
    ``shared_utilities``, which is not on the path in the node test environment. AST
    keeps this test honest about its single source of truth without dragging the
    Asset Service's runtime dependencies into a node suite.
    """
    tree = ast.parse(ROLES_PY.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "ComponentSlot":
            values = {
                stmt.value.value
                for stmt in node.body
                if isinstance(stmt, ast.Assign)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
            }
            if values:
                return values
    raise AssertionError(
        f"could not parse ComponentSlot members from {ROLES_PY} — if the enum moved or "
        "changed shape, this audit would otherwise pass vacuously"
    )


SLOTS = _component_slots()

#: Keys named "role" that are NOT component roles. Asset REFERENCES use
#: ``{"assetId": ..., "role": "primary"}`` and several analysis nodes carry a
#: person's role ("Director"). Those are different vocabularies that happen to share
#: a key name, and conflating them would make this test noise.
NON_COMPONENT_ROLE_FILES = {
    "human-review",
    "identity-review",
    "merge-onscreen-names",
    "read-lower-thirds",
    "select-interview",
}

#: ``mediaconvert-submit``'s registration path used to be excluded here. The exclusion
#: was self-invalidating by design and it expired: the file was modernised to the
#: canonical purposes (``proxy/viewing``, ``stem/audio``, ``still/filmstrip``), which
#: removed the evidence the exclusion rested on, and its ``role="media"`` components
#: have now been given real slots (``primary`` for the two ``single_file`` renditions,
#: ``frames`` for the ``frame_sequence``). All three versions are audited like every
#: other node.
#:
#: One thing deliberately NOT changed: those components are still built in the older
#: ``uri``/``type``/``contentType`` shape rather than ``kind``/``locations``. The roles
#: were wrong in a way the Asset Service would reject outright, so they had to be
#: fixed; the shape is a separate question, no shipped pipeline exercises this path,
#: and rewriting an unexercisable code path is how you introduce a bug you cannot see.


def _module_string_constants(tree: ast.Module) -> dict[str, str]:
    """Module-level ``NAME = "literal"`` assignments, so a role referenced by constant
    is checked too.

    This is not hypothetical tidiness: ``generate-webvtt`` wrote
    ``"role": TRACK_KIND_THUMBNAILS``, and a literal-only sweep skipped it — the same
    invalid slot that broke the filmstrip, hidden behind a name.
    """
    constants: dict[str, str] = {}
    for stmt in tree.body:
        if not isinstance(stmt, ast.Assign):
            continue
        if not (isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)):
            continue
        for target in stmt.targets:
            if isinstance(target, ast.Name):
                constants[target.id] = stmt.value.value
    return constants


def _component_role_literals() -> list[tuple[Path, int, str]]:
    """Every ``"role": <str>`` inside a dict that also declares a component.

    A component dict is identified by carrying ``kind`` or ``locations`` alongside
    ``role`` — that is what distinguishes it from an asset reference or a credit.
    """
    found: list[tuple[Path, int, str]] = []
    for path in sorted(NODES.glob("*/*/src/**/*.py")):
        if path.parts[len(NODES.parts)] in NON_COMPONENT_ROLE_FILES:
            continue
        try:
            tree = ast.parse(path.read_text())
        except SyntaxError:  # pragma: no cover
            continue
        constants = _module_string_constants(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            keys = {
                k.value
                for k in node.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            }
            if "role" not in keys or not ({"kind", "locations"} & keys):
                continue
            for key, value in zip(node.keys, node.values, strict=False):
                if not (isinstance(key, ast.Constant) and key.value == "role"):
                    continue
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    found.append((path, value.lineno, value.value))
                elif isinstance(value, ast.Name) and value.id in constants:
                    found.append((path, value.lineno, constants[value.id]))
                elif isinstance(value, ast.JoinedStr):
                    # f"variant.{x}" — check the literal prefix before the first '.'
                    head = value.values[0]
                    if isinstance(head, ast.Constant) and isinstance(head.value, str):
                        found.append((path, value.lineno, head.value))
    return found


LITERALS = _component_role_literals()


def test_the_sweep_found_component_roles() -> None:
    """Guard against the AST shape changing and this passing vacuously."""
    assert LITERALS, (
        "no component role literals found — if node component dicts changed shape, "
        "this audit is silently passing"
    )


@pytest.mark.parametrize(
    "path,lineno,role",
    LITERALS,
    ids=[f"{p.parts[-4]}/{p.parts[-3]}:{n}" for p, n, _r in LITERALS],
)
def test_role_slot_is_in_the_vocabulary(path: Path, lineno: int, role: str) -> None:
    slot = role.split(".", 1)[0]
    assert slot in SLOTS, (
        f"{path.relative_to(REPO)}:{lineno} emits role {role!r}, whose slot {slot!r} is "
        f"not a ComponentSlot.\n"
        f"Valid slots: {sorted(SLOTS)}\n"
        "The Asset Service answers 400 for this. If registration appears to succeed, "
        "the status is being ignored somewhere — that is how the filmstrip went "
        "unregistered while its node reported success."
    )


def test_the_scrub_vtt_and_frames_use_index_and_frames() -> None:
    """The specific pair that was wrong, named, so a regression is unambiguous.

    Also load-bearing beyond validity: FRAME_SEQUENCE's PRIMARY_SLOT_ORDER is
    ``(INDEX,)``, so tagging the VTT ``index`` is what makes the resolver hand back the
    playable track instead of one frame out of thousands. s3-copy's docstring claimed
    that behavior via list ORDER; the role is what actually delivers it.
    """
    handler = (NODES / "s3-copy/1.0.0/src/handler.py").read_text()
    assert '"role": "index"' in handler, "scrub VTT is not tagged as the index slot"
    assert '"role": "frames"' in handler, "frame sequence is not tagged as the frames slot"
    assert '"role": "thumbnails"' not in handler, "invalid 'thumbnails' role is back"
    assert '"role": "media"' not in handler, "invalid 'media' role is back"


def test_mediaconvert_submit_registration_uses_real_slots() -> None:
    """``mediaconvert-submit``'s registration path names real ``ComponentSlot``s.

    This file used to be excluded from the sweep below on the grounds that it was dead
    code, evidenced by pre-migration flat purpose spellings. That exclusion expired
    when the purposes were modernised, which is what it was designed to do, and the
    ``role="media"`` components it was hiding have been given real slots.

    Kept as its own test rather than leaning on the sweep because the sweep matches
    components by ``kind``/``locations`` and these are still built in the older
    ``uri``/``type``/``contentType`` shape — so the sweep would not see them, and
    deleting this test would silently drop the only coverage they have.
    """
    files = sorted((NODES / "mediaconvert-submit").glob("*/src/registration.py"))
    assert files, (
        "mediaconvert-submit/*/src/registration.py is gone — audit whatever replaced it "
        "and delete this test."
    )
    for path in files:
        source = path.read_text()
        where = path.relative_to(REPO)
        assert '"role": "media"' not in source, (
            f"{where} is back to role='media', which is not a ComponentSlot and will be "
            "rejected by the Asset Service."
        )
        # The slot each structure actually allows: SINGLE_FILE -> {primary},
        # FRAME_SEQUENCE -> {index, frames}.
        assert '"role": "primary"' in source, (
            f"{where} registers single_file renditions (proxy video, audio stem), whose "
            "only legal slot is 'primary'."
        )
        assert '"role": "frames"' in source, (
            f"{where} registers a frame_sequence, which must use 'frames' (the sequence "
            "as a descriptor) — 'index' is the cue track, which this node does not write."
        )


def test_component_shapes_that_the_sweep_can_see() -> None:
    """The sweep identifies components by ``kind``/``locations``, which is the shape the
    Asset Service accepts. Record that limitation explicitly.

    A dict using ``type``/``uri`` instead is invisible to the sweep — that is how
    ``mediaconvert-submit``'s components escaped it. The exclusion above covers the one
    known instance; this test fails if another node adopts that shape, so the blind spot
    cannot silently widen.
    """
    offenders: list[str] = []
    for path in sorted(NODES.glob("*/*/src/**/*.py")):
        if path.parts[len(NODES.parts)] in NON_COMPONENT_ROLE_FILES:
            continue
        try:
            tree = ast.parse(path.read_text())
        except SyntaxError:  # pragma: no cover
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            keys = {
                k.value
                for k in node.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            }
            if {"role", "type", "uri"} <= keys and not ({"kind", "locations"} & keys):
                offenders.append(f"{path.relative_to(REPO)}:{node.lineno}")

    assert not offenders, (
        "component dicts using the old type/uri shape, which this sweep cannot "
        f"validate: {offenders}. Use kind/format/locations — the shape the Asset "
        "Service actually accepts — so the role is checked."
    )

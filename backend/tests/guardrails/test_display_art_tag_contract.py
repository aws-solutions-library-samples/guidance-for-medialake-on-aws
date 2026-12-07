"""Guardrail: the presentation-art storage contract has ONE meaning, in two files.

The Display bucket's lifecycle rule reclaims a superseded object by matching an
S3 **object tag**. The rule is declared at synth time in
``infra/constants/_infrastructure.py`` (``S3.DisplayArt``); the tag is written at
runtime by ``shared_utilities.display_art``. A Lambda layer cannot import the
infra package, so the contract is necessarily duplicated.

Why that duplication needs a guardrail rather than a comment: the failure is
**silent and slow**. If the two tag values drift, every supersede call still
succeeds, the API still returns 200, the UI still shows the new art — and the
lifecycle rule simply never matches anything. Superseded objects accumulate
forever in a bucket that looks correctly configured, and nothing surfaces it
until someone reads a storage bill or wonders why a 30-day retention window never
expires anything. There is no error to grep for.

The slot vocabulary is included for a related reason: the slot is a key segment,
so a slot the frontend/API writes but infra does not know about produces art that
is stored and served but whose aspect contract exists in only one place.

This test parses both files with :mod:`ast` rather than importing them. Importing
the infra copy would pull in the CDK, and importing the layer copy would pull in
boto3 — neither is needed to compare two literals, and a guardrail that can fail
for an unrelated import error is worse than no guardrail.

"""

from __future__ import annotations

import ast
import pathlib
from typing import Any

# This file lives at backend/tests/guardrails/test_display_art_tag_contract.py,
# so parents[3] is the repository root.
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

_INFRA_COPY = REPO_ROOT / "infra/constants/_infrastructure.py"
_LAYER_COPY = REPO_ROOT / "layers/shared-utilities/python/shared_utilities/display_art.py"

#: The infra copy nests the contract at ``S3.DisplayArt``.
_INFRA_CLASS_PATH = ("S3", "DisplayArt")

#: Every name that must mean the same thing on both sides.
_CONTRACT_NAMES: tuple[str, ...] = (
    # The tag pair — a mismatch here is the silent lifecycle failure.
    "SUPERSEDED_TAG_KEY",
    "SUPERSEDED_TAG_VALUE",
    # The retention window. Infra enforces it; the layer only documents it, so a
    # drift is cosmetic — but a cosmetic drift in a number two teams reason about
    # is how the real one starts.
    "SUPERSEDED_EXPIRATION_DAYS",
    # The slot vocabulary and the shape each slot promises.
    "SLOT_POSTER",
    "SLOT_BANNER",
    "SLOT_SQUARE",
    "SLOTS",
    "SLOT_ASPECTS",
)


def _module_ast(path: pathlib.Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _find_class(body: list[ast.stmt], name: str) -> ast.ClassDef:
    for node in body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    raise AssertionError(f"class {name!r} not found")


def _literal_assignments(body: list[ast.stmt]) -> dict[str, Any]:
    """Collect ``NAME = <literal>`` assignments, including annotated ones.

    ``ast.literal_eval`` is what makes the comparison meaningful: it evaluates the
    literal without executing the module, so a tuple or dict is compared by value
    rather than by source text. Source-text comparison would report a false
    mismatch on a reformat, and a guardrail that cries wolf gets deleted.

    Names assigned from anything other than a literal are skipped rather than
    treated as missing, so a future computed value fails the explicit
    "is it present" assertion below with a readable message instead of a
    ``ValueError`` from inside this helper.
    """
    collected: dict[str, Any] = {}
    for node in body:
        target: ast.expr | None = None
        value: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        if not isinstance(target, ast.Name) or value is None:
            continue
        # ``Final`` in the layer copy renders as a Call/Subscript around the
        # annotation, not the value, so the value node is still a bare literal.
        try:
            collected[target.id] = ast.literal_eval(value)
        except ValueError:
            continue
    return collected


def _resolve_names(body: list[ast.stmt], collected: dict[str, Any]) -> dict[str, Any]:
    """Substitute bare-name references inside collected containers.

    Both copies define ``SLOTS = (SLOT_POSTER, ...)``, which ``literal_eval``
    cannot evaluate because the elements are names. Rather than require the two
    files to spell the tuple out redundantly, re-read those containers from the
    AST and resolve each element against the literals already collected.

    Handles annotated assignments as well as plain ones: the layer copy writes
    ``SLOTS: Final = (...)`` while the infra copy writes ``SLOTS = (...)``, and a
    resolver that only understood one form would report drift where the values
    are in fact identical.
    """
    resolved = dict(collected)
    for node in body:
        target: ast.expr | None = None
        value: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        if not isinstance(target, ast.Name) or value is None:
            continue
        if isinstance(value, ast.Tuple):
            values = [
                collected.get(el.id) if isinstance(el, ast.Name) else _maybe_literal(el)
                for el in value.elts
            ]
            if all(v is not None for v in values):
                resolved[target.id] = tuple(values)
        elif isinstance(value, ast.Dict):
            pairs: dict[Any, Any] = {}
            ok = True
            for key_node, val_node in zip(value.keys, value.values, strict=True):
                key = collected.get(key_node.id) if isinstance(key_node, ast.Name) else None
                if key is None:
                    key = _maybe_literal(key_node) if key_node is not None else None
                val = _maybe_literal(val_node)
                if key is None or val is None:
                    ok = False
                    break
                pairs[key] = val
            if ok and pairs:
                resolved[target.id] = pairs
    return resolved


def _maybe_literal(node: ast.expr) -> Any:
    try:
        return ast.literal_eval(node)
    except ValueError:
        return None


def _infra_contract() -> dict[str, Any]:
    module = _module_ast(_INFRA_COPY)
    body: list[ast.stmt] = module.body
    for class_name in _INFRA_CLASS_PATH:
        body = _find_class(body, class_name).body
    literals = _literal_assignments(body)
    return _resolve_names(body, literals)


def _layer_contract() -> dict[str, Any]:
    module = _module_ast(_LAYER_COPY)
    literals = _literal_assignments(module.body)
    return _resolve_names(module.body, literals)


def test_both_copies_exist() -> None:
    """Catch a rename or move that would quietly void this guardrail."""
    assert _INFRA_COPY.is_file(), f"infra contract missing: {_INFRA_COPY}"
    assert _LAYER_COPY.is_file(), f"layer contract missing: {_LAYER_COPY}"


def test_every_contract_name_is_defined_on_both_sides() -> None:
    infra = _infra_contract()
    layer = _layer_contract()
    missing = [
        f"  {name}: infra={'yes' if name in infra else 'MISSING'} "
        f"layer={'yes' if name in layer else 'MISSING'}"
        for name in _CONTRACT_NAMES
        if name not in infra or name not in layer
    ]
    assert not missing, (
        "The presentation-art contract is incomplete on one side. Define it in both:\n"
        f"  infra: {_INFRA_COPY.relative_to(REPO_ROOT)} (S3.DisplayArt)\n"
        f"  layer: {_LAYER_COPY.relative_to(REPO_ROOT)}\n" + "\n".join(missing)
    )


def test_contract_values_agree() -> None:
    """The two copies must carry identical values.

    A drift in the tag pair specifically means the Display bucket's lifecycle rule
    stops matching what the runtime writes: supersede keeps reporting success and
    nothing is ever reclaimed.
    """
    infra = _infra_contract()
    layer = _layer_contract()
    mismatches = [
        f"  {name}: infra={infra.get(name)!r} layer={layer.get(name)!r}"
        for name in _CONTRACT_NAMES
        if infra.get(name) != layer.get(name)
    ]
    assert not mismatches, (
        "Presentation-art contract drift between infra and the shared layer. The "
        "lifecycle rule is declared from the infra copy and the object tag is "
        "written from the layer copy, so a mismatch silently stops superseded art "
        "from ever being reclaimed. Change BOTH:\n"
        f"  infra: {_INFRA_COPY.relative_to(REPO_ROOT)} (S3.DisplayArt)\n"
        f"  layer: {_LAYER_COPY.relative_to(REPO_ROOT)}\n" + "\n".join(mismatches)
    )


def test_every_slot_has_an_aspect_on_both_sides() -> None:
    """A slot with no declared aspect cannot be cropped to a consistent shape."""
    for source, contract in (("infra", _infra_contract()), ("layer", _layer_contract())):
        slots = set(contract["SLOTS"])
        aspects = set(contract["SLOT_ASPECTS"])
        assert slots == aspects, (
            f"{source}: SLOTS and SLOT_ASPECTS disagree — "
            f"slots without an aspect: {sorted(slots - aspects)}, "
            f"aspects without a slot: {sorted(aspects - slots)}"
        )


def test_display_key_layout_agrees() -> None:
    """Both copies build the same key, so producer and lifecycle address one object.

    ``S3.KeyLayouts.display_key`` (synth-time, also the documented contract) and
    ``display_art.display_key`` (what actually writes) are separate
    implementations. Compared as source rather than by calling them, because
    importing either side would drag in the CDK or boto3.
    """
    infra_src = _INFRA_COPY.read_text(encoding="utf-8")
    layer_src = _LAYER_COPY.read_text(encoding="utf-8")
    template = "{owner_type}/{owner_id}/{slot}/"
    assert template in infra_src, f"infra display_key no longer contains {template!r}"
    assert template in layer_src, f"layer display_key no longer contains {template!r}"
    assert 'f"tenant/{tenant_id}/' in infra_src
    assert 'f"tenant/{tenant_id}/' in layer_src

"""The ``nameSource`` vocabulary is spelled in five places; they must agree.

Where it lives, and why that is a risk:

1. **Canonical** — ``NAME_SOURCES`` in the schema type seeder. The lane compiles it into a
   hard enum, so a value outside it is UNWRITABLE.
2. **The layer** — ``voices.NAME_SOURCE_TRANSCRIPT``.
3. **A node-local constant** — ``identity-apply.NAME_SOURCE_HUMAN``.
4. **Bare literals** — ``face-suggest`` and ``face-resolve`` write ``"collection_match"`` /
   ``"machine_recurrence"`` inline.
5. **The ordering policy** — ``appearance-identify.NAME_SOURCE_RANK``, which decides WHICH
   overlay wins when two name one cluster.

A Lambda cannot import ``backend/src``, so the duplication is forced. What is not forced is
leaving it unchecked. The failure mode is specific and silent: ``_merge_overlays`` ranks an
unrecognised source at ``UNKNOWN_RANK = 0``, *below* every named source — so an overlay
carrying a source the rank map has never heard of loses to a weaker one, and a face gets
attributed to the wrong person with no error anywhere.

Today the rank map is exactly complete for its input domain. That is worth pinning
precisely because it is invisible: ``face-resolve`` names a minted identity from the
celebrity vote, so ``celebrity_vote`` travels on an overlay and must be ranked; a source the
rank map has never heard of would be a silent mis-merge rather than a failure.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_NODES = _REPO / "extensions" / "nodes"
_LAYER = _REPO / "layers" / "node-middleware-python" / "python"
_FIELDS = _REPO / "backend/src/schema/domain/catalog/fields.json"

#: Nodes that emit an identity overlay. Each maps a cluster/speaker key to a personId, so
#: each writes a ``name_source`` that ``appearance-identify`` must be able to rank.
_OVERLAY_PRODUCERS = (
    "face-suggest",
    "face-resolve",
    "identity-apply",
    "speaker-identify",
)

#: Canonical values that are deliberately NOT ranked, with the reason each is excluded.
#: Spelled out so an exclusion is a decision rather than an oversight.
_UNRANKED_BY_DESIGN = {
    # "no identity was bound". An overlay row with no personId is dropped before ranking,
    # so `none` cannot reach the rank map by any path.
    "none",
    # written only on `audio.speaker-turns` rows by assign-hour-speakers'
    # `turns` step (the speaker's own name card, a person recognised by voice). No overlay
    # producer carries them, so they never reach appearance-identify's rank map.
    "name_card",
    "voice_match",
    # person-faces written only on rows by assign-asset-faces (the `appearances.people`
    # lane and its speaker evidence) and by reconcile-live-partition's own precedence table.
    # Neither is an overlay producer, so they never reach appearance-identify's rank map.
    "face_match",
    "voice_face_match",
    # how a participant's name was found, as the participant LINK records it
    # (``has-participant`` declares ``nameSource`` on the edge, so the value must be in this
    # vocabulary): the on-screen name card, a web search that confirmed it, a reviewer's
    # confirmation, the speaker's own turn, a name said in the transcript. They label
    # links, not identity overlays, so no overlay producer carries them.
    "lower_third",
    "web_search",
    "confirmed",
    "own_turn",
    "transcript",
}


def _canonical_name_sources() -> set[str]:
    """The ``nameSource`` field's values, read from the schema catalog manifest.

    The catalog is data (``schema/domain/catalog/fields.json``), so a node test reads it
    directly instead of importing the schema domain, which is not importable here.
    """
    fields = json.loads(_FIELDS.read_text(encoding="utf-8"))["fields"]
    for field in fields:
        if field["name"] == "nameSource":
            return set(field["allowed_values"])
    raise AssertionError(f"nameSource not found in {_FIELDS}")


def _load(name: str, path: Path):
    if str(_LAYER) not in sys.path:
        sys.path.insert(0, str(_LAYER))
    src = path.parent
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _rank_map() -> dict[str, int]:
    handler = _NODES / "appearance-identify/1.0.0/src/handler.py"
    return dict(_load("_vocab_appearance_identify", handler).NAME_SOURCE_RANK)


def _layer_constants() -> dict[str, str]:
    """String constants the layer exports, so a producer importing one still resolves.

    ``speaker-identify`` takes ``NAME_SOURCE_TRANSCRIPT`` from ``voices``, so a resolver
    that only understood module-local assignments would refuse it — and refusing is the
    right default, but only if the resolvable cases are actually resolved.
    """
    if str(_LAYER) not in sys.path:
        sys.path.insert(0, str(_LAYER))
    found: dict[str, str] = {}
    for module_name in ("voices", "faces", "shots"):
        try:
            module = importlib.import_module(f"medialake_node_core.{module_name}")
        except ImportError:  # pragma: no cover - a layer module may not exist
            continue
        for attribute in dir(module):
            if not attribute.startswith("NAME_SOURCE"):
                continue
            value = getattr(module, attribute)
            if isinstance(value, str):
                found[attribute] = value
    return found


def _emitted_name_sources(node_name: str) -> set[str]:
    """Every value a producer assigns to a ``name_source`` key, resolved statically.

    Walks the AST for ``"name_source": <value>`` inside a dict and resolves the value when
    it is a literal, a module-level constant, a layer constant, or an ``if/else`` over any
    of those. Anything it cannot resolve is reported rather than skipped — a silently
    unresolved producer would make this whole file pass vacuously.
    """
    path = _NODES / node_name / "1.0.0/src/handler.py"
    tree = ast.parse(path.read_text())

    constants: dict[str, str] = _layer_constants()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    constants[target.id] = node.value.value

    def resolve(value: ast.AST) -> set[str]:
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return {value.value}
        if isinstance(value, ast.Name):
            if value.id in constants:
                return {constants[value.id]}
            raise AssertionError(
                f"{node_name}: cannot resolve name_source constant {value.id!r}; this test "
                "would otherwise pass without checking it"
            )
        if isinstance(value, ast.IfExp):
            return resolve(value.body) | resolve(value.orelse)
        raise AssertionError(
            f"{node_name}: unresolvable name_source expression "
            f"({type(value).__name__}); extend this resolver rather than ignoring it"
        )

    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=False):
            if isinstance(key, ast.Constant) and key.value in ("name_source", "nameSource"):
                found |= resolve(value)
    return found


class TestTheCanonicalVocabulary:
    def test_the_rank_map_invents_nothing(self):
        """Every ranked source must be a real lane value.

        A typo here does not fail loudly: the misspelled key simply never matches, and every
        overlay carrying the real value silently drops to UNKNOWN_RANK.
        """
        unknown = set(_rank_map()) - _canonical_name_sources()
        assert unknown == set(), (
            f"appearance-identify ranks values the lane does not define: {sorted(unknown)}"
        )

    def test_every_canonical_value_is_either_ranked_or_excluded_on_purpose(self):
        """No canonical value may be merely forgotten."""
        canonical = _canonical_name_sources()
        accounted = set(_rank_map()) | _UNRANKED_BY_DESIGN
        assert canonical - accounted == set(), (
            f"canonical nameSource values neither ranked nor listed as excluded: "
            f"{sorted(canonical - accounted)}"
        )

    def test_the_exclusions_are_themselves_real_values(self):
        """Guards the guard: an exclusion for a value that no longer exists is dead weight."""
        assert _canonical_name_sources() >= _UNRANKED_BY_DESIGN


class TestEveryOverlayProducerIsRankable:
    @pytest.mark.parametrize("node_name", _OVERLAY_PRODUCERS)
    def test_the_producer_emits_at_least_one_name_source(self, node_name: str):
        """Catches this file silently checking nothing if a producer is refactored."""
        assert _emitted_name_sources(node_name), (
            f"{node_name} emits no resolvable name_source; if it stopped producing "
            "overlays, remove it from _OVERLAY_PRODUCERS deliberately"
        )

    @pytest.mark.parametrize("node_name", _OVERLAY_PRODUCERS)
    def test_everything_it_emits_is_canonical(self, node_name: str):
        """An unwritable value: the lane compiles allowedValues into a hard enum."""
        emitted = _emitted_name_sources(node_name)
        assert emitted <= _canonical_name_sources(), (
            f"{node_name} emits non-canonical nameSource "
            f"{sorted(emitted - _canonical_name_sources())}"
        )

    @pytest.mark.parametrize("node_name", _OVERLAY_PRODUCERS)
    def test_everything_it_emits_is_ranked(self, node_name: str):
        """THE test. An unranked source ranks 0 and loses to every named one.

        The result is not an error but a wrong person on a face, so this is asserted per
        producer rather than as one aggregate — the failure names who broke it.
        """
        emitted = _emitted_name_sources(node_name)
        unranked = emitted - set(_rank_map())
        assert unranked == set(), (
            f"{node_name} emits nameSource {sorted(unranked)}, which "
            "appearance-identify.NAME_SOURCE_RANK does not rank. It would score "
            "UNKNOWN_RANK=0 and lose every merge to a weaker source, silently."
        )


class TestTheOrderingItself:
    def test_a_human_decision_outranks_every_machine_source(self):
        """The whole premise of the ranking. If a machine source could outrank a human decision, a
        re-run would overwrite the thing a reviewer was asked to decide."""
        ranks = _rank_map()
        human = ranks["human"]
        assert human == max(ranks.values())
        assert [s for s, r in ranks.items() if r == human] == ["human"]

    def test_ranks_are_distinct_so_no_merge_is_decided_by_input_order(self):
        """Ties keep the FIRST row, so two sources sharing a rank make the winner depend on
        which artifact happened to be listed first."""
        ranks = _rank_map()
        assert len(set(ranks.values())) == len(ranks)

    def test_no_source_is_ranked_at_the_unknown_sentinel(self):
        """A source ranked 0 is indistinguishable from one the map has never heard of."""
        module = _load(
            "_vocab_appearance_identify_2",
            _NODES / "appearance-identify/1.0.0/src/handler.py",
        )
        assert module.UNKNOWN_RANK not in set(_rank_map().values())

    def test_evidence_outranks_recurrence(self):
        """A name inferred from someone saying it beats a machine binding on recurrence
        alone, which determined nothing about who the person is."""
        ranks = _rank_map()
        assert ranks["transcript_inference"] > ranks["machine_recurrence"]

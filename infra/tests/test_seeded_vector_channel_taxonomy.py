"""The seeded semantic channels must describe the vector indexes they actually read.

Each semantic channel in the seeded search profile pins a vector index by ROUTE ALIAS and
restates that index's ``modality`` and ``representation``. Those two values are not
decoration: ``domain.modality_mapping.channel_modalities`` resolves the ROUTER modality —
which decides the channel's fusion weight — from the pair, because neither half identifies a
vector space alone. ``video`` + ``text`` is a transcript of a video; ``text`` + ``text`` is a
text document's own content; same representation, opposite router modality.

The seed handler cannot import the registry. It runs as a Lambda with no domain layer, and
``SYSTEM_VECTOR_INDEXES`` lives in ``backend/src/indexes/infra/vector_mappings.py`` — another
deployment unit, owned by a sibling domain stack this one is forbidden to depend on. So the
values are restated, and a restated value drifts. This test reads BOTH sources and compares
them, which is the same arrangement ``ROUTER_MODALITIES`` uses across the CDK / layer /
container split.

**What drift would actually cost.** Nothing visible. A channel whose taxonomy no longer
matches its index does not error, return less, or log a failure — it silently resolves to the
wrong router modality (or to none, degrading to the neutral weight) and the search stays
ranked, just not by the router's answer. That was the shipped state before these fields were
populated at all: three vector lanes, all reporting ``channelModalityUnknown``, all fusing
neutral, with the router ordering only the two lexical channels.

"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_HANDLER = REPO_ROOT / "infra" / "custom_resources" / "seed_search_profile" / "handler.py"
VECTOR_MAPPINGS = REPO_ROOT / "backend" / "src" / "indexes" / "infra" / "vector_mappings.py"

#: The search side's representation → router-modality resolution, restated as DATA so this
#: test can assert the seeded pairs actually resolve to something. Kept deliberately small
#: and dumb: it mirrors ``modality_mapping.channel_modalities``, and the point is to catch a
#: seeded pair that resolves to NOTHING, not to re-test that function's own logic.
_TRANSCRIBED_SOURCES = frozenset({"video", "audio"})
_RESOLVABLE_REPRESENTATIONS = frozenset({"visual", "audio", "speech", "text", "multimodal"})


def _module_constant(path: Path, name: str) -> ast.expr:
    """The AST node for one module-level assignment, without importing the module.

    Neither file is importable from this test: the seed handler expects a Lambda
    environment, and ``vector_mappings`` belongs to a different package root. Parsing is
    also the stronger check — it reads what the source SAYS rather than what an import-time
    side effect might have produced.

    Returns the NODE rather than a value because the registry's declarations are not pure
    literals: geometry is ``dict(_COSINE_GEOMETRY)`` and the tenant is a name, so
    ``ast.literal_eval`` on the whole structure raises. The callers below pull out only the
    string fields they compare, which is all this test is entitled to read anyway.
    """
    tree = ast.parse(path.read_text(), filename=str(path))
    for node in tree.body:
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
            if isinstance(node, ast.AnnAssign)
            else []
        )
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name and node.value is not None:
                return node.value
    raise AssertionError(f"{name} not found in {path}")


def _string_fields(node: ast.expr) -> dict[str, str]:
    """Every ``"key": "literal string"`` pair in a dict node, ignoring everything else."""
    assert isinstance(node, ast.Dict), f"expected a dict literal, got {type(node).__name__}"
    fields: dict[str, str] = {}
    for key, value in zip(node.keys, node.values, strict=True):
        if (
            isinstance(key, ast.Constant)
            and isinstance(key.value, str)
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        ):
            fields[key.value] = value.value
    return fields


def _declaration_dicts(path: Path, name: str) -> list[dict[str, str]]:
    node = _module_constant(path, name)
    assert isinstance(node, ast.Tuple | ast.List), type(node).__name__
    return [_string_fields(element) for element in node.elts]


def _registry_by_alias() -> dict[str, dict[str, str]]:
    """Every system vector index, keyed by the route alias a channel pins it with.

    ``slug`` IS the route alias — the seed writes ``route_alias: "video-visual-segment"`` and
    the registry declares ``slug: "video-visual-segment"`` for the same index. Asserted
    rather than assumed, below.
    """
    return {d["slug"]: d for d in _declaration_dicts(VECTOR_MAPPINGS, "SYSTEM_VECTOR_INDEXES")}


@pytest.fixture(scope="module")
def seeded() -> tuple[tuple[str, str, str, str], ...]:
    """The seed's ``(family, alias, modality, representation)`` rows.

    This one IS a pure literal, so it is read as a value rather than picked apart.
    """
    node = _module_constant(SEED_HANDLER, "_SEMANTIC_CHANNEL_DECLARATIONS")
    declarations = ast.literal_eval(node)
    assert isinstance(declarations, tuple | list), type(declarations)
    return tuple(tuple(d) for d in declarations)  # type: ignore[misc]


@pytest.fixture(scope="module")
def registry() -> dict[str, dict[str, str]]:
    return _registry_by_alias()


class TestEverySeededChannelPointsAtARealIndex:
    def test_the_route_alias_exists_in_the_registry(self, seeded, registry) -> None:
        """A channel pinning an alias no index declares retrieves nothing, and reports it as
        an empty lane rather than as a misconfiguration."""
        unknown = [alias for _, alias, _, _ in seeded if alias not in registry]
        assert not unknown, (
            f"seeded channels pin route aliases with no vector index declaration: {unknown}; "
            f"known aliases are {sorted(registry)}"
        )

    def test_there_is_one_channel_per_marengo_family(self, seeded) -> None:
        """Three, and the reason is in the seed's own docstring: Marengo returns three
        families per video into three indexes. Two would make "semantic search" mean
        "whatever two thirds of it happens to cover"."""
        families = [family for family, _, _, _ in seeded]
        assert families == ["visual", "audio", "text"], families


class TestTheRestatedTaxonomyMatchesTheRegistry:
    """The core of this file. Each assertion names the field, so a failure says which
    number drifted rather than that a tuple changed."""

    def test_modality_matches(self, seeded, registry) -> None:
        drift = {
            alias: (modality, registry[alias]["modality"])
            for _, alias, modality, _ in seeded
            if alias in registry and modality != registry[alias]["modality"]
        }
        assert not drift, f"seeded modality != registry modality (seed, registry): {drift}"

    def test_representation_matches(self, seeded, registry) -> None:
        drift = {
            alias: (representation, registry[alias]["representation"])
            for _, alias, _, representation in seeded
            if alias in registry and representation != registry[alias]["representation"]
        }
        assert not drift, (
            f"seeded representation != registry representation (seed, registry): {drift}"
        )

    def test_the_family_name_is_the_representation(self, seeded) -> None:
        """``channel_id`` is built as ``video-{family}``, so the family is what an operator
        reads in a search plan. It matching the representation is what makes ``video-text``
        legible as "the text vectors of a video" rather than as an arbitrary third lane."""
        mismatched = [
            (family, representation)
            for family, _, _, representation in seeded
            if family != representation
        ]
        assert not mismatched, mismatched


class TestEverySeededPairResolvesToARouterModality:
    def test_no_seeded_channel_is_unmappable(self, seeded) -> None:
        """The regression this file was written for. An unmappable pair does not fail — it
        degrades to the neutral weight with ``channelModalityUnknown`` and takes the
        router's influence over that lane with it, silently."""
        unresolvable = [
            (alias, representation)
            for _, alias, _, representation in seeded
            if representation not in _RESOLVABLE_REPRESENTATIONS
        ]
        assert not unresolvable, (
            f"these seeded representations resolve to no router modality: {unresolvable}"
        )

    def test_the_transcript_lane_is_transcription_not_metadata(self, seeded) -> None:
        """Pins the specific bug the pair-based mapping exists to fix.

        The registry names this index "Video · Transcript · Segment" and declares it
        ``modality: video, representation: text``. Resolved on representation ALONE, ``text``
        means metadata — so a query the router scored as transcription-heavy weighted the
        spoken-word lane as though it were titles and tags. The modality is the only thing
        that distinguishes it from ``vidx-text-asset``, which is genuinely metadata.
        """
        text_lanes = [(alias, modality) for _, alias, modality, rep in seeded if rep == "text"]
        assert text_lanes, "expected a text/transcript lane among the seeded channels"
        for alias, modality in text_lanes:
            assert modality in _TRANSCRIBED_SOURCES, (
                f"{alias} declares representation 'text' on modality {modality!r}, which "
                "resolves to METADATA rather than TRANSCRIPTION"
            )


class TestTheAliasIsTheSlug:
    def test_registry_slugs_are_unique(self, registry) -> None:
        """The alias→index lookup above is only well-defined if slugs are unique. Two
        indexes sharing one would make a channel's target depend on declaration order."""
        slugs = [d["slug"] for d in _declaration_dicts(VECTOR_MAPPINGS, "SYSTEM_VECTOR_INDEXES")]
        assert len(slugs) == len(set(slugs)), (
            f"duplicate slugs: {sorted({s for s in slugs if slugs.count(s) > 1})}"
        )

"""Cedar entity types derived from route nouns must be PARSEABLE.

Only a deployment catches this.

`/entity-views` is the first hyphenated route noun in the system — 30
nouns, exactly one hyphen. `_resolve_resource_entity_type` had no entry for it, so it
fell through to ``f"MediaLake::{resource_type.capitalize()}"`` and produced
``MediaLake::Entity-views``. A Cedar entity type is an *identifier*, so AVP answered:

    ValidationException: Failed to parse entity ID: unexpected token `-`

The authorizer fails closed on an AVP error, so the caller saw a bare
``403 FORBIDDEN / "Access denied"`` — and **every write to /entity-views was denied on
a real deployment** while the whole unit suite stayed green, because every unit suite
mocks the authorizer and every route test asserts the permission STRING rather than
the Cedar type derived from it.

Two properties are locked here:

1. the known noun maps to a declared, legal type;
2. the FALLBACK cannot emit an unparseable type for a noun nobody has mapped yet —
   which is the general form of the bug, and the reason the next hyphenated namespace
   will not repeat it.
"""

import re

from avp_client import _RESOURCE_ENTITY_TYPES, _resolve_resource_entity_type

#: A Cedar entity type is ``Namespace::Identifier``; the identifier accepts letters,
#: digits and underscores and may not begin with a digit. Anything else is a PARSE
#: error at AVP, not a policy decision.
CEDAR_ENTITY_TYPE = re.compile(r"^MediaLake::[A-Za-z_][A-Za-z0-9_]*$")


class TestTheEntityViewsNounResolves:
    def test_entity_views_maps_to_a_declared_singular_type(self) -> None:
        assert _resolve_resource_entity_type("entity-views") == "MediaLake::EntityView"

    def test_the_singular_spelling_maps_to_the_same_type(self) -> None:
        """Route nouns are plural, but the map carries both spellings for every other
        resource (``assets``/``asset``) and this one is no different."""
        assert _resolve_resource_entity_type("entity-view") == "MediaLake::EntityView"

    def test_it_is_case_insensitive_like_every_other_noun(self) -> None:
        assert _resolve_resource_entity_type("Entity-Views") == "MediaLake::EntityView"

    def test_it_no_longer_produces_the_unparseable_form(self) -> None:
        """The exact string AVP rejected. Named so a regression is unmistakable."""
        assert _resolve_resource_entity_type("entity-views") != "MediaLake::Entity-views"


class TestEveryMappedTypeIsParseable:
    def test_all_declared_mappings_are_legal_cedar_types(self) -> None:
        for noun, entity_type in _RESOURCE_ENTITY_TYPES.items():
            assert CEDAR_ENTITY_TYPE.match(entity_type), (
                f"{noun!r} maps to {entity_type!r}, which Cedar cannot parse — AVP will "
                f"answer ValidationException and the authorizer will fail closed, so "
                f"every request to that surface returns 403 with an unrelated-looking "
                f"'Access denied'."
            )


class TestTheFallbackCannotEmitAnUnparseableType:
    """The general form of the defect.

    An unmodelled noun should degrade to a legal-but-unknown entity type — which the
    policy store tolerates, as ``MediaLake::Templates`` already demonstrates in
    production — never to one that cannot be parsed.
    """

    def test_a_hyphenated_unmapped_noun_becomes_pascal_case(self) -> None:
        assert _resolve_resource_entity_type("saved-searches") == "MediaLake::SavedSearches"

    def test_an_underscored_unmapped_noun_becomes_pascal_case(self) -> None:
        assert _resolve_resource_entity_type("saved_searches") == "MediaLake::SavedSearches"

    def test_a_noun_starting_with_a_digit_is_prefixed(self) -> None:
        """A Cedar identifier cannot begin with a digit."""
        resolved = _resolve_resource_entity_type("3d-assets")
        assert CEDAR_ENTITY_TYPE.match(resolved), resolved

    def test_a_noun_that_is_entirely_punctuation_is_named_explicitly(self) -> None:
        """``MediaLake::`` is also unparseable, so the empty case needs a name."""
        assert _resolve_resource_entity_type("---") == "MediaLake::Unknown"

    def test_an_ordinary_unmapped_noun_is_unchanged_in_meaning(self) -> None:
        """The fix must not move the nouns that already worked — `templates` resolves
        to the same type it did before, which is what the deployed policy store has
        been accepting."""
        assert _resolve_resource_entity_type("templates") == "MediaLake::Templates"

    def test_every_real_route_noun_resolves_to_a_parseable_type(self) -> None:
        """The property that would have caught this at the source.

        Walks the REAL route table rather than a sample, so the next hyphenated
        namespace fails here — in a fast unit run — instead of in a deploy.
        """
        from route_permissions import ROUTE_PERMISSIONS

        nouns = {route.split("/")[0] for _method, route in ROUTE_PERMISSIONS}
        assert len(nouns) > 20, f"only {len(nouns)} nouns found — the walk is not working"
        for noun in sorted(nouns):
            resolved = _resolve_resource_entity_type(noun)
            assert CEDAR_ENTITY_TYPE.match(resolved), (
                f"route noun {noun!r} resolves to {resolved!r}, which AVP cannot parse. "
                f"Add it to _RESOURCE_ENTITY_TYPES with a declared singular type."
            )

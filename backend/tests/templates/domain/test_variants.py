"""Variant resolution, now dormant — and pinned that way.

## The mechanism and why it existed

A schema was one *kind* to a user browsing the catalog, but the Schema service addressed **seven**
sub-collections and derived a schema's scope and grain from the URL alone: `SchemaCreateRequest`
carried neither and forbade extras, so the route was the only channel that recorded what the
schema was.

With one hardcoded route, six of the seven schema types imported **silently mis-filed** — a 201,
stored as `asset/segment`, then 404 at the route the author meant, forever, because every read
re-checks the pair and there is no re-file operation. The fix had two halves: a variant was
*required* at publish while the author was present, and *never guessed* from an unknown value.

## Why it is dormant

V2 has ONE create route, `POST /schemas/blocks`, and a block carries `scope` and `plane` in its
BODY. There is no route to choose, so there is nothing for a variant to record — and the question
it answered is now answered where it is read rather than in a URL.

`VARIANTS_BY_KIND` and `LEGACY_VARIANT_BY_KIND` are therefore **empty**, not deleted. A kind whose
destination grows a second create route can opt back in, and until one does the machinery must
refuse rather than quietly pass anything through. That is what this file asserts: the original
164 lines exercised seven schema variants that no longer exist, so keeping them green would have
meant asserting a vocabulary nothing uses.

Validates: destination routing, and its retirement
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src" / "templates")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.errors import InvalidManifestError  # noqa: E402
from domain.import_plan import (  # noqa: E402
    LEGACY_VARIANT_BY_KIND,
    VARIANTS_BY_KIND,
    kind_has_variants,
    resolve_variant,
)
from domain.validation import validate_variant_declaration  # noqa: E402


class TestTheVocabularyIsEmpty:
    def test_no_kind_declares_variants(self):
        assert VARIANTS_BY_KIND == {}, (
            f"{sorted(VARIANTS_BY_KIND)} declare variants again. If a destination genuinely grew "
            "a second create route, say so here and restore the required-at-publish half — the "
            "failure this machinery exists for is a SILENT mis-file, not an error."
        )

    def test_there_is_no_legacy_default_either(self):
        """A legacy default only makes sense where a variant-bearing kind exists. Left non-empty
        it would map a pre-V2 schema to a sub-collection that no longer has a route."""
        assert LEGACY_VARIANT_BY_KIND == {}

    @pytest.mark.parametrize("kind", ["schema", "prompt", "pipeline", "agent", "entity-view"])
    def test_no_kind_reports_having_variants(self, kind):
        assert kind_has_variants(kind) is False


class TestItStillRefusesRatherThanPassingThrough:
    """Dormant is not the same as removed. A manifest carrying a stale variant must fail."""

    def test_a_declared_variant_on_a_variantless_kind_is_refused(self):
        """The check that now matters. Every schema manifest shed `metadata.variant` in story
        12.4; one that kept it is declaring something no route reads, and silently ignoring it
        would hide a manifest that thinks it is routing."""
        with pytest.raises(InvalidManifestError, match="single create route"):
            validate_variant_declaration(
                kind="schema", variant="entity-types", ref="standalone resource 'x'"
            )

    def test_no_variant_on_a_variantless_kind_is_accepted(self):
        validate_variant_declaration(kind="schema", variant=None, ref="standalone resource 'x'")
        validate_variant_declaration(kind="schema", variant="", ref="standalone resource 'x'")

    def test_resolution_yields_nothing_to_route_with(self):
        """`None` is what the schemas destination now expects: its route templates carry no
        `{variant}` placeholder, so a resolved value would have nowhere to go."""
        assert resolve_variant("schema", None) is None
        assert resolve_variant("schema", "") is None

    def test_a_stale_declared_variant_is_refused_at_resolution_too(self):
        """Stronger than the publish-time refusal, and worth stating separately.

        `resolve_variant` runs on the PLAN path, where the author is already gone — the place
        V1 deliberately kept lenient, mapping a pre-field release onto the one route it could
        have been created as. With no variant-bearing kinds left there is no such route, so
        leniency would mean resolving to nothing and routing anyway. It raises instead.
        """
        with pytest.raises(InvalidManifestError, match="single create route"):
            resolve_variant("schema", "entity-types")

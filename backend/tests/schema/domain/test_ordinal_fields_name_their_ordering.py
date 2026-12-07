"""An ordinal number field says what the actual ordering is.

`seasonNumber` and `episodeNumber` are ordinals, and an ordinal reads like a sequence. It is
not one: the sequence is the `nextInSequence` relationship, and a renumbered run does not
re-order anything. A reader who takes the number as the ordering writes a query that is right
until someone renumbers.

## Why this lives here and not with the episodic package

It used to be asserted in `tests/templates/test_episodic_package.py`, against a per-declaration
`description` on the shipped entity-type body. V2 bodies carry no per-declaration description —
they reference a catalog field by id — so the prose moved to the catalog field, which is a
stronger place for it: **one description serves every block that mounts the field**, where V1
let the same field be described differently in each schema and the note that mattered was
whichever one the reader happened to open.

The episodic test keeps the structural half (the ordinal is declared, and the package ships the
contract that is the ordering). This keeps the wording half, where `CANONICAL_FIELDS` is
importable.

Validates: the ordinal/sequence distinction; its move to the catalog
"""

from __future__ import annotations

import pytest
from domain.catalog import CANONICAL_FIELDS

_BY_NAME = {f.name: f for f in CANONICAL_FIELDS}


@pytest.mark.parametrize("name", ["seasonNumber", "episodeNumber"])
class TestAnOrdinalNamesTheContractThatOrders:
    def test_the_field_is_in_the_catalog(self, name):
        assert name in _BY_NAME, (
            f"{name} is not a catalog field. If the ordinal was renamed, rename it here too — "
            "do not delete the row, because the confusion it prevents did not go away."
        )

    def test_it_names_next_in_sequence(self, name):
        description = _BY_NAME[name].description
        assert "nextInSequence" in description, (
            f"{name} must say that nextInSequence is the ordering, so the next author does not "
            f"read the number as one. Current description: {description!r}"
        )

    def test_it_is_not_itself_described_as_the_sequence(self, name):
        """Asserted as the positive claim above plus this narrow negative: the description must
        not call the NUMBER the sequence. A fuzzy "the word sequence must not appear" check was
        tried first and failed on a description that said exactly the right thing."""
        description = _BY_NAME[name].description.lower()
        assert "expressed by" in description or "not by this number" in description, (
            f"{name}'s description mentions nextInSequence but does not make clear which of the "
            "two IS the ordering."
        )


class TestTheDescriptionReachesTheSeededField:
    """A description the seeder drops is a description nobody reads.

    The seeder hardcoded ``description=""`` when minting a ``Field`` from a ``CatalogField``, so
    before the catalog move a catalog field could not carry prose at all — which is why the note lived
    on the shipped body in the first place.
    """

    def test_the_seeder_reads_the_catalog_field_description(self):
        from pathlib import Path

        handler = Path(__file__).resolve().parents[3] / "src/schema/workers/seed_catalog/handler.py"
        source = handler.read_text(encoding="utf-8")
        assert "description=catalog_field.description" in source, (
            "the catalog seeder no longer carries the field description onto the Field record; "
            "every catalog description is then silently dropped at seed time"
        )
        # Scoped to the FIELD mint. The block mint a few lines below legitimately passes
        # `description=""` — a catalog block carries no prose — so a blanket search here would
        # fail on correct code, which is how this assertion first went wrong.
        field_mint = source.split("def _seed_blocks")[0]
        assert 'description=""' not in field_mint, (
            "the field seeder is back to hardcoding an empty description"
        )

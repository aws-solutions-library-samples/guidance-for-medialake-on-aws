"""The frontend's field vocabulary matches the contract.

**Rewritten 2026-08-28, when the V1 frontend was deleted.** This file used to read
`frontend/src/features/schema-builder`, which no longer exists: the V1 typed-schema builder was
removed with the rest of the V1 schema surface and `/metadata/schema` now renders the V2 Fields
page. The guard itself is still worth having — a frontend that offers a type the backend cannot
map, or omits one it can, is a live drift with no other detector — so it is repointed at
`features/schema` rather than deleted with the code it used to read.

**What was dropped, and why it is not a gap.** The old file's largest class,
`TestTheObservationGrainIsGone`, guarded a V1-only concept: the frontend mapped
`(asset, observation)` to `observation-schemas`, a route the backend never had, so anything
classified that way was listed and then 404'd on open. There is no grain any more — it split into
`Block.plane` and `Block.scope` — and there is no typed sub-collection to mis-route to.
The failure mode is structurally impossible now, so the rows that pinned it are gone rather than
adapted.

**What was dropped and IS a gap**, recorded rather than quietly lost: the old palette tests
pinned that every contract field type had a *localized label*, because `FieldBlockEditor` fell
back to the raw token and `openMap` would render as "openMap". The V2 create dialog has no label
palette — it offers `FIELD_TYPES` verbatim — so it renders exactly that raw token today. That is
a real regression in polish, not something to assert against, and it is listed as
known polish.

Checked from the backend suite because the contract is the backend's, and read as **text** rather
than imported — TypeScript is not importable here, and a regex over the shipped file is what
makes the assertion about the code that actually runs.
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
_TYPES_TS = _REPO / "frontend/src/features/schema/types/index.ts"
_SPEC = _REPO / "docs/api/schema.yaml"


def _contract_field_types() -> set[str]:
    text = _SPEC.read_text(encoding="utf-8")
    block = re.search(
        r"^    FieldType:\n\s+type: string\n\s+enum:\n(.*?)\n\s+description:",
        text,
        re.MULTILINE | re.DOTALL,
    )
    assert block, "FieldType enum not found in docs/api/schema.yaml"
    return set(re.findall(r"[A-Za-z][A-Za-z0-9]*", block.group(1)))


def _frontend_field_types() -> set[str]:
    text = _TYPES_TS.read_text(encoding="utf-8")
    block = re.search(r"export const FIELD_TYPES = \[(.*?)\] as const;", text, re.DOTALL)
    assert block, f"FIELD_TYPES not found in {_TYPES_TS.relative_to(_REPO)}"
    return set(re.findall(r"'([A-Za-z][A-Za-z0-9]*)'", block.group(1)))


class TestTheFrontendVocabularyEqualsTheContract:
    """One set, asserted both directions.

    A type the frontend offers but the backend cannot map is a field an author can create and
    the mapping generator then refuses — the field is stored, declared, and permanently
    unqueryable. A type the backend maps but the frontend omits is a capability nobody can
    reach. Neither direction has another detector, which is why both are asserted rather than
    just the intersection being non-empty.
    """

    def test_the_frontend_offers_every_contract_type(self) -> None:
        missing = sorted(_contract_field_types() - _frontend_field_types())
        assert not missing, (
            f"the contract declares {missing} but FIELD_TYPES does not offer them — an author "
            "cannot create a field of a type the platform supports"
        )

    def test_the_frontend_offers_nothing_the_contract_lacks(self) -> None:
        extra = sorted(_frontend_field_types() - _contract_field_types())
        assert not extra, (
            f"FIELD_TYPES offers {extra}, which the contract does not declare — a field created "
            "as one of these is stored and then unmappable, so it is silently unqueryable"
        )

    def test_the_v2_types_are_present(self) -> None:
        """The types V2 added over V1, spot-checked so a truncated regex cannot pass vacuously.

        `openMap` is the one worth naming: it is the flat-rung type, so it is the type whose
        presence in the palette most changes what an author can express.
        """
        offered = _frontend_field_types()
        for field_type in ("openMap", "reference", "timecode", "timerange", "boundingBox"):
            assert field_type in offered, f"{field_type} is not offered to an author"

    def test_the_vocabulary_is_not_empty(self) -> None:
        """Guards the regexes themselves.

        Both sides are parsed out of shipped text, so a rename that broke either pattern would
        make every assertion above compare two empty sets and pass.
        """
        assert len(_contract_field_types()) >= 10
        assert len(_frontend_field_types()) >= 10


class TestTheObservationGrainStaysGone:
    """The V1 grain that named a route the backend never had.

    Kept as a single row rather than a class of them: V2 has no grain, so the only way this
    could come back is a frontend reintroducing the token, and one assertion covers that.
    """

    def test_observation_is_not_a_field_type(self) -> None:
        assert "observation" not in _frontend_field_types()

    def test_no_v2_source_file_mentions_an_observation_collection(self) -> None:
        feature = _REPO / "frontend/src/features/schema"
        offenders = [
            path.relative_to(_REPO).as_posix()
            for path in feature.rglob("*.ts*")
            if "observation-schemas" in path.read_text(encoding="utf-8")
        ]
        assert not offenders, (
            f"{offenders} name `observation-schemas`, a route the backend has never had — "
            "anything classified into it is listed and then 404s on open"
        )

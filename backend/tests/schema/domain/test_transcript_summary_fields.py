"""The transcript-summary contract's fields are machine facts, asserted in the catalog.

`transcript-summary` is a run's report of what it did. If a human can edit the record, it can
claim an outcome the run never produced — which is worse than no record, because it still reads
as authoritative.

## Why here

`tests/templates/test_withdrawn_type_templates.py` used to assert `systemDefined` and the closed
`allowedValues` off the shipped body. A V2 body's field entry is a REFERENCE — `fieldId`, `name`,
optional `required` — and type, capabilities and vocabulary are one fact each in the platform
catalog. That file now asserts a reference declares only addressing; this asserts what the
referenced fields are. The catalog cannot be imported in a templates session (bare `domain.*`
binds to `templates.domain` there).

Validates: SCHEMA-007 floor on machine facts (its move to the catalog)
"""

from __future__ import annotations

import pytest
from domain.catalog import CANONICAL_FIELDS

_BY_NAME = {f.name: f for f in CANONICAL_FIELDS}

#: The nine the contract declares. Listed rather than read from the body so this file does not
#: depend on the templates tree — if the body drops one, the templates-side test says so.
_TRANSCRIPT_FIELDS = (
    "transcriptStatus",
    "transcriptLanguage",
    "transcriptModel",
    "transcriptLayer",
    "transcriptCueCount",
    "transcriptCharacterCount",
    "transcriptDurationSeconds",
    "transcriptClampedCount",
    "transcriptDroppedCount",
)


@pytest.mark.parametrize("name", _TRANSCRIPT_FIELDS)
class TestEveryTranscriptFieldIsAMachineFact:
    def test_it_is_in_the_platform_catalog(self, name):
        assert name in _BY_NAME, f"{name} is not a catalog field"

    def test_it_is_not_client_editable(self, name):
        """The SCHEMA-007 floor, expressed as a capability. It must hold across all nine: one
        editable field is enough for a human to contradict the run."""
        assert _BY_NAME[name].editable is False, (
            f"{name} is editable. A run's own report of what it did must not be human-writable."
        )


class TestTheStatusEnumIsClosed:
    def test_the_status_is_an_enum(self):
        assert _BY_NAME["transcriptStatus"].field_type == "enum"

    def test_it_is_filterable(self):
        """ "Show me everything that was skipped" is the question a status exists for."""
        assert _BY_NAME["transcriptStatus"].filterable is True

    def test_the_vocabulary_is_the_three_outcomes_and_no_more(self):
        """An OPEN enum would let a producer invent a fourth outcome no reader knows how to
        bucket. The compiler turns `allowed_values` into a hard JSON Schema `enum`, so a value
        missing from the tuple is literally unwritable — which is the enforcement, not a hint.
        """
        assert _BY_NAME["transcriptStatus"].allowed_values == ("completed", "empty", "skipped")

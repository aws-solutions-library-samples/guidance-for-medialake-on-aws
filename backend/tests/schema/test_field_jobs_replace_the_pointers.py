"""The six stored pointer keys are gone from source, and what replaces them reads the jobs.

Greenfield: no reader for an old key. The four pointer keys the events and the entity type read
still carry are derived in ``Presentation.event_dict`` and nowhere else.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

from domain.field_summary import summary_of_resolved

_SRC = Path(__file__).resolve().parents[2] / "src"

#: Names that only the removed block settings used. ``colorBy`` is also the marker-bar record's
#: key (the resolver derives it from the ``color_key`` job), so it is allowed outside the schema
#: service and checked there.
_GONE_IN_SCHEMA = re.compile(r"confidence_field|confidenceField|color_by|colorBy")
_POINTER_ATTRIBUTE_READ = re.compile(
    r"\.(?:title_field|subtitle_field|thumbnail_field|geo_field)\b(?!\s*=)"
)


def _schema_sources() -> list[Path]:
    return list((_SRC / "schema").rglob("*.py"))


def test_no_schema_source_names_a_removed_setting() -> None:
    offenders = [
        f"{p.relative_to(_SRC)}:{n}"
        for p in _schema_sources()
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if _GONE_IN_SCHEMA.search(line) and not line.lstrip().startswith("#")
    ]
    assert offenders == []


def test_no_schema_source_reads_a_pointer_attribute_off_the_presentation() -> None:
    offenders = [
        f"{p.relative_to(_SRC)}:{n}"
        for p in _schema_sources()
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if _POINTER_ATTRIBUTE_READ.search(line)
    ]
    assert offenders == []


def test_the_pointer_keys_are_built_in_one_place() -> None:
    builders = [
        p.relative_to(_SRC).as_posix()
        for p in _schema_sources()
        if '"title_field"' in p.read_text(encoding="utf-8")
    ]
    # `capabilities.py` reads the derived key off an event dict; only presentation.py builds it.
    assert [b for b in builders if b != "schema/domain/capabilities.py"] == [
        "schema/domain/presentation.py"
    ]


def test_the_field_summary_carries_the_unit() -> None:
    field = SimpleNamespace(
        name="weight",
        display_name="Weight",
        field_type="integer",
        unit="bytes",
        constraints={},
        required=False,
        capability=None,
    )
    assert summary_of_resolved(field)["unit"] == "bytes"
    field.unit = None
    assert summary_of_resolved(field)["unit"] is None

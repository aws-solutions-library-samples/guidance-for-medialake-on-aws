"""Every domain event has a deliberate EventsV2 event group.

On EventsV2 each event carries an ``EventGroupId``: a FIFO subscriber keeps order
within a group, and one undeliverable event holds back only its own group.
The group comes
from ``shared_utilities.event_groups``: an ``event_group_by`` on the event class,
else the source's aggregate fields, else a group of one.

"Else a group of one" is the silent default this test refuses. An event whose class
names no group and whose fields match none of its source's aggregates gets no
ordering at all, and nobody decided that. So every event dataclass in
``backend/src/*/domain/*events*.py`` must resolve to an aggregate group, or declare
``event_group_by: ClassVar[str | None] = None`` with a comment saying why order does
not matter for it.

It also guards the table: an aggregate key that is not one of the class's fields
(``event_group_by = "colection_id"``) is a typo that would quietly ungroup the event.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import sys
from pathlib import Path

import pytest

from shared_utilities.event_groups import NOT_DECLARED, resolve_event_group

SRC = Path(__file__).resolve().parents[2] / "src"
EVENT_MODULES = sorted(set(SRC.glob("*/domain/events.py")) | set(SRC.glob("*/domain/*events*.py")))


def _load(path: Path):
    """Import one domain events module under its own ``domain`` package."""
    domain_root = path.parent.parent
    saved_path = list(sys.path)
    saved = {k: v for k, v in sys.modules.items() if k == "domain" or k.startswith("domain.")}
    for k in saved:
        del sys.modules[k]
    sys.path.insert(0, str(domain_root))
    try:
        name = f"domain.{path.stem}"
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path[:] = saved_path
        for k in [k for k in sys.modules if k == "domain" or k.startswith("domain.")]:
            del sys.modules[k]
        sys.modules.update(saved)


def _event_classes():
    for path in EVENT_MODULES:
        module = _load(path)
        for name, cls in vars(module).items():
            if not (isinstance(cls, type) and dataclasses.is_dataclass(cls)):
                continue
            if cls.__module__ != module.__name__:
                continue
            fields = {f.name: f for f in dataclasses.fields(cls)}
            if "source" not in fields or "detail_type" not in fields:
                continue
            source = fields["source"].default
            if source is dataclasses.MISSING:
                continue  # source supplied by the caller: grouped at publish time
            yield f"{path.relative_to(SRC)}::{name}", cls, source, fields


EVENTS = list(_event_classes())


def test_the_scan_finds_the_events():
    assert len(EVENTS) > 200, len(EVENTS)


@pytest.mark.parametrize(("label", "cls", "source", "fields"), EVENTS, ids=[e[0] for e in EVENTS])
def test_event_has_a_deliberate_group(label, cls, source, fields):
    declared = getattr(cls, "event_group_by", NOT_DECLARED)
    if declared is None:
        return  # explicitly ungrouped, with a reason next to the declaration
    if declared is not NOT_DECLARED:
        assert declared in fields, f"{label}: event_group_by={declared!r} is not a field"
        return
    detail = {name: "x" for name in fields if name not in ("source", "detail_type")}
    group = resolve_event_group(source, detail, event_id="EVENT-ID")
    assert not group.endswith(":event:EVENT-ID"), (
        f"{label} ({source}) resolves to a group of one: none of its fields is an aggregate "
        "in shared_utilities.event_groups.AGGREGATE_FIELDS_BY_SOURCE. Add the aggregate "
        "there, set event_group_by to a field, or declare event_group_by = None and say "
        "why order does not matter."
    )

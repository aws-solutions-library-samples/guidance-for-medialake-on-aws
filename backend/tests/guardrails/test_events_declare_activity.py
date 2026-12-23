"""Every domain event declares its semantic activity, or opts out with a reason.

The activity log is only as good as what emitters declare: the audit service
no longer guesses actors from ``*_by`` fields or actions from event-name
suffixes (that machinery produced ``user:<uuid>`` actors and ``unknown``
resources). Instead each event dataclass carries a class-level ``activity``
declaration (``shared_utilities.activity``)::

    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "team",
        "resource_id": "team_id",       # field NAME holding the resource id
        "resource_label": "name",       # field NAME holding the human label
    }

or declares itself deliberately not user-visible::

    activity: ClassVar[None] = None  # internal projection fact, not user activity

This test refuses the silent third option — an event with no declaration at
all — and guards the declaration itself: unknown keys, an invalid action or
resource type, a bad severity, and field references that name no field are
all typos that would quietly drop the event from the activity log.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import sys
from pathlib import Path

import pytest

from shared_utilities.activity import NAME_PATTERN, SEVERITIES, SPEC_KEYS

SRC = Path(__file__).resolve().parents[2] / "src"
EVENT_MODULES = sorted(set(SRC.glob("*/domain/events.py")) | set(SRC.glob("*/domain/*events*.py")))

#: Field-name-valued spec keys, checked against the event's own fields.
FIELD_KEYS = ("resource_id", "resource_label", "actor_id", "actor_label")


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
            fields = {f.name for f in dataclasses.fields(cls)}
            if "source" not in fields or "detail_type" not in fields:
                continue
            yield f"{path.relative_to(SRC)}::{name}", cls, fields


EVENTS = list(_event_classes())


def test_the_scan_finds_the_events():
    assert len(EVENTS) > 200, len(EVENTS)


@pytest.mark.parametrize(("label", "cls", "fields"), EVENTS, ids=[e[0] for e in EVENTS])
def test_event_declares_its_activity(label, cls, fields):
    assert "activity" in vars(cls) or any("activity" in vars(base) for base in cls.__mro__[1:-1]), (
        f"{label}: declare `activity: ClassVar[dict]` (shared_utilities.activity) "
        "or opt out with `activity: ClassVar[None] = None` and a comment saying why"
    )
    spec = cls.activity
    if spec is None:
        return  # deliberately not user-visible, with the reason next to the declaration
    assert isinstance(spec, dict), f"{label}: activity must be a dict or None"

    unknown = set(spec) - SPEC_KEYS
    assert not unknown, f"{label}: unknown activity keys {sorted(unknown)}"

    action = spec.get("action", "")
    assert isinstance(action, str) and NAME_PATTERN.match(action), (
        f"{label}: action {action!r} must be lowercase snake_case"
    )
    resource_type = spec.get("resource_type", "")
    assert isinstance(resource_type, str) and NAME_PATTERN.match(resource_type), (
        f"{label}: resource_type {resource_type!r} must be lowercase snake_case"
    )
    severity = spec.get("severity", "info")
    assert severity in SEVERITIES, f"{label}: severity {severity!r} is not one of {SEVERITIES}"

    for key in FIELD_KEYS:
        declared = spec.get(key)
        if declared is not None:
            assert declared in fields, (
                f"{label}: activity[{key!r}]={declared!r} names no field of the event"
            )

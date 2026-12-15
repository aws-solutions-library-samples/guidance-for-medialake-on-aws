"""Validation of a type's action slots — pure Python, no AWS imports.

An action is configuration, not code: a button the UI draws in one of three slots and the run
endpoint (T3.13) executes. The shape is checked once, here, when a type is written, so a stored
type never holds an action the run endpoint would have to second-guess.

Rules (design: Types, Actions):

* three slots, ``toolbar``, ``item_menu`` and ``bulk_bar``, at most ``MAX_ACTIONS_PER_SLOT`` each;
* ``id`` is a lowercase slug and unique across the whole type (the run route addresses it);
* a label: ``label_key`` (an i18n key) or ``label`` (plain text), at least one;
* ``requires`` is a permission name, ``<resource>:<action>``;
* ``target.kind`` is ``pipeline`` (needs ``pipeline_id``, ``input`` defaults to ``collection``) or
  ``link`` (needs ``route``, an in-app absolute path; no scheme, no host).
"""

from __future__ import annotations

import re
from typing import Any

from domain.errors import CollectionValidationError
from domain.models import MAX_ACTIONS_PER_SLOT, ActionTarget, TypeAction, TypeActions

SLOTS = ("toolbar", "item_menu", "bulk_bar")

_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_ICON = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_PERMISSION = re.compile(r"^[a-z][a-z0-9.-]{0,63}:[a-z][a-z0-9-]{0,63}$")
_ROUTE = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/{}?#-]*$")

MAX_LABEL_LENGTH = 100
MAX_LABEL_KEY_LENGTH = 200
MAX_ROUTE_LENGTH = 512
MAX_PIPELINE_ID_LENGTH = 128

_ACTION_KEYS = {"id", "label_key", "label", "icon", "requires", "target"}
_TARGET_KEYS = {"kind", "pipeline_id", "route", "input"}
_INPUTS = ("collection", "items")


def _fail(path: str, message: str) -> CollectionValidationError:
    where = f"actions.{path}" if path else "actions"
    return CollectionValidationError(
        f"{where}: {message}", error_code="INVALID_ACTION", field=where
    )


def _text(value: Any, path: str, *, max_length: int, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise _fail(path, "is required")
        return None
    if not isinstance(value, str) or not value.strip():
        raise _fail(path, "must be a non-empty string")
    if len(value) > max_length:
        raise _fail(path, f"must be at most {max_length} characters")
    return value


def _target(raw: Any, path: str) -> ActionTarget:
    if not isinstance(raw, dict):
        raise _fail(f"{path}.target", "is required and must be an object")
    unknown = set(raw) - _TARGET_KEYS
    if unknown:
        raise _fail(f"{path}.target", f"unknown field(s): {sorted(unknown)}")
    kind = raw.get("kind")
    if kind == "pipeline":
        if raw.get("route") is not None:
            raise _fail(f"{path}.target.route", "is not allowed for a pipeline target")
        pipeline_id = _text(
            raw.get("pipeline_id"),
            f"{path}.target.pipeline_id",
            max_length=MAX_PIPELINE_ID_LENGTH,
            required=True,
        )
        run_input = raw.get("input", "collection")
        if run_input not in _INPUTS:
            raise _fail(f"{path}.target.input", f"must be one of {list(_INPUTS)}")
        return ActionTarget(kind="pipeline", pipeline_id=pipeline_id, input=run_input)
    if kind == "link":
        if raw.get("pipeline_id") is not None or raw.get("input") is not None:
            raise _fail(f"{path}.target", "a link target takes only a route")
        route = _text(
            raw.get("route"), f"{path}.target.route", max_length=MAX_ROUTE_LENGTH, required=True
        )
        assert route is not None
        if route.startswith("//") or not _ROUTE.match(route):
            raise _fail(
                f"{path}.target.route", "must be an in-app path that starts with a single /"
            )
        return ActionTarget(kind="link", route=route)
    raise _fail(f"{path}.target.kind", "must be 'pipeline' or 'link'")


def _action(raw: Any, path: str) -> TypeAction:
    if not isinstance(raw, dict):
        raise _fail(path, "must be an object")
    unknown = set(raw) - _ACTION_KEYS
    if unknown:
        raise _fail(path, f"unknown field(s): {sorted(unknown)}")
    action_id = raw.get("id")
    if not isinstance(action_id, str) or not _ID.match(action_id):
        raise _fail(f"{path}.id", "must be a lowercase slug of at most 64 characters")
    label_key = _text(raw.get("label_key"), f"{path}.label_key", max_length=MAX_LABEL_KEY_LENGTH)
    label = _text(raw.get("label"), f"{path}.label", max_length=MAX_LABEL_LENGTH)
    if label_key is None and label is None:
        raise _fail(path, "needs a label_key or a label")
    icon = raw.get("icon")
    if icon is not None and (not isinstance(icon, str) or not _ICON.match(icon)):
        raise _fail(f"{path}.icon", "must be a lowercase icon name")
    requires = raw.get("requires")
    if not isinstance(requires, str) or not _PERMISSION.match(requires):
        raise _fail(f"{path}.requires", "must be a permission such as collections:read")
    return TypeAction(
        id=action_id,
        label_key=label_key,
        label=label,
        icon=icon,
        requires=requires,
        target=_target(raw.get("target"), path),
    )


def validate_actions(raw: Any) -> TypeActions:
    """The validated slots of ``raw`` (snake_case). ``None`` is no actions.

    Raises ``CollectionValidationError`` (``INVALID_ACTION``) naming the offending path.
    """
    if raw is None:
        return TypeActions()
    if not isinstance(raw, dict):
        raise _fail("", "must be an object with toolbar, item_menu and bulk_bar")
    unknown = set(raw) - set(SLOTS)
    if unknown:
        raise _fail("", f"unknown slot(s): {sorted(unknown)}")
    slots: dict[str, list[TypeAction]] = {}
    seen: set[str] = set()
    for slot in SLOTS:
        entries = raw.get(slot, [])
        if not isinstance(entries, list):
            raise _fail(slot, "must be a list")
        if len(entries) > MAX_ACTIONS_PER_SLOT:
            raise _fail(slot, f"holds at most {MAX_ACTIONS_PER_SLOT} actions")
        actions = []
        for position, entry in enumerate(entries):
            action = _action(entry, f"{slot}[{position}]")
            if action.id in seen:
                raise _fail(f"{slot}[{position}].id", f"{action.id!r} is used more than once")
            seen.add(action.id)
            actions.append(action)
        slots[slot] = actions
    return TypeActions(**slots)

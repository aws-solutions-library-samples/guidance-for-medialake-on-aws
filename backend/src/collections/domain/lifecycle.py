"""The events the lifecycle consumer reacts to, parsed — pure Python, no AWS imports.

The queue carries the whole EventBridge envelope (``detail-type``, ``source``, ``detail``).
:func:`parse` turns one into a command and rejects what the schemas in ``contracts/events/``
would: a missing tenant or id fails the record (it retries, then reaches the dead-letter queue),
and a detail type this consumer does not handle is acknowledged, because nothing can ever make
it succeed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: Actor recorded on a write the consumer makes when the event names nobody.
SYSTEM_ACTOR = "system:collections-lifecycle"


class MalformedEventError(ValueError):
    """The event lacks a field the schema requires. Retrying cannot fix it."""


@dataclass(frozen=True)
class Command:
    tenant_id: str
    actor: str


@dataclass(frozen=True)
class AssetGone(Command):
    """``AssetPermanentlyDeleted`` or ``ObjectDeleted``: remove every item of the asset."""

    asset_id: str = ""


@dataclass(frozen=True)
class EntityGone(Command):
    entity_id: str = ""


@dataclass(frozen=True)
class EntityMerged(Command):
    canonical_entity_id: str = ""
    merged_entity_id: str = ""


@dataclass(frozen=True)
class MemberRemoved(Command):
    user_id: str = ""
    #: Who receives the user's collections: ``transfer_to`` when the event has one, else the
    #: remover. Empty when neither is usable (the collections become tenant-owned).
    new_owner_id: str = ""


@dataclass(frozen=True)
class UserDeleted(Command):
    user_id: str = ""


@dataclass(frozen=True)
class TeamDeleted(Command):
    team_id: str = ""


def _text(detail: dict[str, Any], *names: str) -> str:
    for name in names:
        value = detail.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _require(value: str, what: str, detail_type: str) -> str:
    if not value:
        raise MalformedEventError(f"{detail_type} has no {what}")
    return value


def parse(envelope: dict[str, Any]) -> Command | None:
    """The command an event stands for, or ``None`` for a detail type nobody here handles."""
    detail_type = str(envelope.get("detail-type") or envelope.get("detailType") or "")
    detail = envelope.get("detail")
    if not isinstance(detail, dict):
        raise MalformedEventError(f"{detail_type or 'event'} has no detail")
    tenant = _require(_text(detail, "tenant_id"), "tenant_id", detail_type)
    actor = _text(detail, "performed_by", "removed_by", "deleted_by") or SYSTEM_ACTOR

    if detail_type == "AssetPermanentlyDeleted":
        asset = _require(_text(detail, "asset_id"), "asset_id", detail_type)
        return AssetGone(tenant, actor, asset)
    if detail_type == "ObjectDeleted":
        asset = _require(_text(detail, "inventory_id", "asset_id"), "asset id", detail_type)
        return AssetGone(tenant, actor, asset)
    if detail_type == "EntityDeleted":
        return EntityGone(
            tenant, actor, _require(_text(detail, "entity_id"), "entity_id", detail_type)
        )
    if detail_type == "EntityMerged":
        return EntityMerged(
            tenant,
            actor,
            _require(_text(detail, "canonical_entity_id"), "canonical_entity_id", detail_type),
            _require(_text(detail, "merged_entity_id"), "merged_entity_id", detail_type),
        )
    if detail_type == "MemberRemoved":
        user = _require(_text(detail, "user_id"), "user_id", detail_type)
        return MemberRemoved(
            tenant, actor, user, _text(detail, "transfer_to") or _text(detail, "removed_by")
        )
    if detail_type == "UserDeleted":
        return UserDeleted(
            tenant, actor, _require(_text(detail, "user_id"), "user_id", detail_type)
        )
    if detail_type == "TeamDeleted":
        return TeamDeleted(
            tenant, actor, _require(_text(detail, "team_id"), "team_id", detail_type)
        )
    return None

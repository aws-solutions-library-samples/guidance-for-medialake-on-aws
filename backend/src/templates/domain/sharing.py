"""How a catalog resource is shared between the installations that use it. Pure Python.

A catalog resource (``resource_ref``) exists **at most once per tenant and partition**,
however many packages or standalone imports reference it. Two packages that both ship
``interview-entity-type`` are asking for the same thing; installing the second must adopt
the first's copy rather than collide with it.

Kinds split into two classes, held here as a table so that "can this kind have a private
copy" is a row lookup and never a branch in the planner or the executor:

* **Identity-bearing** — the destination's identity is authored in the body (a schema's
  namespace, an entity view's ``entityTypeId``, a node id, a skill name). A second copy
  cannot exist, so these are always shared.
* **Instance-capable** — the destination mints the id and the tenant-unique part is a name
  the installer can choose. Shared by default; a package may declare ``instance: private``
  on its reference to get its own configured copy, keyed to that installation.

"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum

__all__ = [
    "IDENTITY_RETAINED_ON_REMOVAL",
    "SHARING_BY_KIND",
    "SharingClass",
    "allows_private_instance",
    "installation_key",
    "resource_key",
    "sharing_class",
    "split_installation_key",
]


class SharingClass(StrEnum):
    """Whether a kind can ever exist more than once in a tenant."""

    IDENTITY = "identity"
    INSTANCE = "instance"


#: Closed: a kind with no row is a kind the engine does not know how to share, and
#: guessing would either collide (treating an instance kind as identity) or duplicate
#: (the reverse). ``sharing_class`` refuses an unmapped kind.
SHARING_BY_KIND: Mapping[str, SharingClass] = {
    "schema": SharingClass.IDENTITY,
    "entity-view": SharingClass.IDENTITY,
    "node": SharingClass.IDENTITY,
    "skill": SharingClass.IDENTITY,
    "pipeline": SharingClass.INSTANCE,
    "prompt": SharingClass.INSTANCE,
    "agent": SharingClass.INSTANCE,
}


#: Kinds whose destination **archives** rather than deletes and keeps the tenant-unique
#: identity held while archived — a prompt's name marker survives its archive, and a
#: schema block's namespace claim is held for good — so creating it again collides with
#: the archived copy. For every other kind removal frees the identity: pipelines, agents,
#: skills and nodes delete, and an entity view's archive clears its published pointer
#: while a create conflicts only with an open draft (``ENTITYVIEW-004``).
IDENTITY_RETAINED_ON_REMOVAL: frozenset[str] = frozenset({"prompt", "schema"})


def sharing_class(kind: str) -> SharingClass:
    """The sharing class of ``kind``.

    Raises:
        ValueError: for a kind with no row in :data:`SHARING_BY_KIND`.
    """
    try:
        return SHARING_BY_KIND[str(kind)]
    except KeyError:
        raise ValueError(
            f"resource kind {kind!r} has no sharing class; expected one of {sorted(SHARING_BY_KIND)}"
        ) from None


def allows_private_instance(kind: str) -> bool:
    """Whether a package may declare its own private copy of a resource of ``kind``."""
    return sharing_class(kind) is SharingClass.INSTANCE


def installation_key(plane: str, entry_id: str) -> str:
    """The tenant-unique key of one installed catalog entry: ``{plane}:{entry_id}``.

    Plane-qualified because entry ids are only unique within a plane — a package and a
    standalone resource may share a slug.
    """
    if not plane or not entry_id:
        raise ValueError("an installation key needs both a plane and an entry id")
    return f"{plane}:{entry_id}"


def split_installation_key(key: str) -> tuple[str, str]:
    """Inverse of :func:`installation_key`."""
    plane, sep, entry_id = str(key).partition(":")
    if not sep or not plane or not entry_id:
        raise ValueError(f"not an installation key: {key!r}")
    return plane, entry_id


def resource_key(kind: str, resource_ref: str, *, instance: str | None = None) -> str:
    """The tenant-unique key of one installed resource.

    ``{kind}:{resource_ref}`` for a shared resource, ``{kind}:{resource_ref}#{instance}``
    for a private instance, where ``instance`` is the owning installation's key.

    Raises:
        ValueError: for a private instance of an identity-bearing kind — the destination
            cannot hold a second copy, so a key for one would name something that can
            never exist.
    """
    if not resource_ref:
        raise ValueError("a resource key needs a resource_ref")
    klass = sharing_class(kind)  # validates the kind
    base = f"{kind}:{resource_ref}"
    if instance is None:
        return base
    if klass is not SharingClass.INSTANCE:
        raise ValueError(f"{kind!r} resources are identity-bearing and cannot be private")
    return f"{base}#{instance}"

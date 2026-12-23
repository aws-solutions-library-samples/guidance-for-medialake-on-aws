"""A pipeline's run-as: the user or team its collections nodes act as when nobody started
the run (design: pipeline-run-as). Pure: no AWS imports.

The run-as is stored on the pipeline's row and nowhere else. The custom authorizer reads
it from that row on every collections call a node makes, so a node cannot choose its
actor and a set or cleared run-as applies on the next call.

Who may set it
--------------
A run-as lends the named person's or team's access to the pipeline, so only someone who
holds that access may lend it:

* a user may name themselves;
* a team's admin may name the team;
* a tenant admin may name anyone.

While it is set, the same rule governs every change to what the pipeline does and every
deploy by a person: otherwise editing the steps, or deploying somebody else's edit, would
borrow the named actor's access. Anyone who may edit the pipeline may CLEAR the run-as;
that only ever removes access.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

__all__ = [
    "COLLECTION_WRITE_NODE_TYPES",
    "RUN_AS_KINDS",
    "RUN_AS_TEAM",
    "RUN_AS_USER",
    "RunAs",
    "RunAsDenied",
    "RunAsInvalid",
    "authorize_run_as",
    "changes_collections",
    "parse_run_as",
    "run_as_of",
]

RUN_AS_USER = "user"
RUN_AS_TEAM = "team"
RUN_AS_KINDS = (RUN_AS_USER, RUN_AS_TEAM)

#: Node types that CHANGE collections or their items. A run a person starts acts as that
#: person on collections routes, so a pipeline holding one of these can change any
#: collection its runner can; the run dialog says so before the run starts. Kept equal to
#: the ``collections`` nodes that are not read-only by
#: ``tests/pipelines/domain/test_run_as.py``.
COLLECTION_WRITE_NODE_TYPES = frozenset(
    {
        "create-collection",
        "update-collection",
        "delete-collection",
        "add-collection-items",
        "update-collection-item",
        "remove-collection-items",
    }
)

#: A user or team id. Kept equal to what the authorizer accepts.
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,255}$")


class RunAsInvalid(ValueError):
    """The value is not a run-as."""


class RunAsDenied(PermissionError):
    """The caller may not lend this actor's access to the pipeline."""


@dataclass(frozen=True)
class RunAs:
    """The user or team a pipeline acts as when nobody started the run."""

    kind: str
    id: str

    def as_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "id": self.id}


def changes_collections(node_types: object) -> bool:
    """Whether a pipeline with these node types can change collections or their items."""
    try:
        return any(node_type in COLLECTION_WRITE_NODE_TYPES for node_type in node_types)  # type: ignore[union-attr]
    except TypeError:
        return False


def parse_run_as(kind: object, ident: object) -> RunAs | None:
    """A run-as from its two stored parts; ``None`` when both are empty.

    Raises:
        RunAsInvalid: one part without the other, an unknown kind, or an id that is not one.
    """
    kind_text = str(kind or "").strip()
    id_text = str(ident or "").strip()
    if not kind_text and not id_text:
        return None
    if kind_text not in RUN_AS_KINDS:
        raise RunAsInvalid("runAs.kind must be user or team")
    if not _ID.match(id_text):
        raise RunAsInvalid("runAs.id is not a valid user or team id")
    return RunAs(kind=kind_text, id=id_text)


def run_as_of(pipeline: object) -> RunAs | None:
    """The pipeline's run-as, or ``None``. A stored pair that is not valid is ``RunAsInvalid``."""
    return parse_run_as(
        getattr(pipeline, "run_as_kind", None), getattr(pipeline, "run_as_id", None)
    )


def authorize_run_as(
    run_as: RunAs | None,
    *,
    user_id: str,
    is_tenant_admin: bool,
    is_team_admin: Callable[[str], bool | None],
) -> None:
    """Refuse unless the caller may lend ``run_as``'s access to a pipeline.

    Args:
        run_as: The run-as in question; ``None`` is always allowed.
        user_id: The calling person. Empty (a service or key with nobody behind it) may
            set no run-as.
        is_tenant_admin: The caller is a tenant admin.
        is_team_admin: ``team_id -> True | False | None``; ``None`` when the Teams service
            could not answer, which refuses (never a guess).

    Raises:
        RunAsDenied: the caller may not.
    """
    if run_as is None or is_tenant_admin:
        return
    if not user_id:
        raise RunAsDenied("Only a signed-in person can set or keep a pipeline's run-as")
    if run_as.kind == RUN_AS_USER:
        if run_as.id != user_id:
            raise RunAsDenied("A pipeline can run as you, or a tenant admin can name another user")
        return
    answer = is_team_admin(run_as.id)
    if answer is None:
        raise RunAsDenied("Could not confirm that you are an admin of the run-as team; try again")
    if answer is not True:
        raise RunAsDenied("Only an admin of the team, or a tenant admin, can run a pipeline as it")

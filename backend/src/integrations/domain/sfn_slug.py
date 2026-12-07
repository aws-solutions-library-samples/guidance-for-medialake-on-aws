"""Deriving a stable registration id from a state machine name — pure, no AWS.

WHY A NAME AND NOT AN ARN, AND WHY A DERIVED ID AND NOT A UUID

A node stores its target as ``target_registration_id``. If that id is a uuid4
minted at registration time, then nothing authored *before* an environment exists
can name it: a shipped preset or a template body has to be re-pointed by hand on
every installation, which is exactly the manual step this feature removes.

A state machine **name** is unique per account and region, so ``name -> ARN`` is
total within an installation and the name is portable across installations in a way
an ARN (account-bearing) and a uuid (environment-bearing) are not. Deriving the id
from the name therefore makes an authored default satisfiable everywhere, while the
id itself stays a slug — short, URL-safe, and usable as the last segment of the
partition key.

AMBIGUITY IS REFUSED, NOT RESOLVED

Slugging is lossy: ``My_Machine`` and ``My-Machine`` are two distinct state machines
that both slug to ``my-machine``. Choosing one of them would mean the platform
silently granted itself ``StartExecution`` on a machine the author did not pick and
then sent this tenant's media to it. :func:`resolve_unique` names the collision and
resolves nothing.

"""

from __future__ import annotations

import re

__all__ = [
    "AmbiguousStateMachineNameError",
    "resolve_unique",
    "slugify_state_machine_name",
]

#: Any run of characters that cannot appear in a slug becomes a single hyphen.
_NON_SLUG = re.compile(r"[^a-z0-9]+")


class AmbiguousStateMachineNameError(Exception):
    """Two or more state machines in the account slug to the same id."""

    def __init__(self, target_id: str, names: list[str]) -> None:
        self.target_id = target_id
        self.names = sorted(names)
        super().__init__(
            f"{len(self.names)} state machines share the registration id "
            f"{target_id!r}: {', '.join(self.names)}. Rename one, or register the "
            "target explicitly with an id of your choosing."
        )


def slugify_state_machine_name(name: str) -> str:
    """Derive a registration id from a state machine name.

    Lowercased, every run of non-alphanumerics collapsed to a single hyphen, and no
    leading or trailing hyphen — matching the ``target_id`` slug grammar the
    registration route enforces, so a derived id is always accepted by it.

    Returns an empty string when the name yields no slug characters at all (a name
    made only of separators). Callers treat that as "not derivable" rather than
    registering under an empty id.
    """
    return _NON_SLUG.sub("-", name.strip().lower()).strip("-")


def resolve_unique(target_id: str, names: list[str]) -> str:
    """Return the one name in ``names`` whose slug is ``target_id``.

    Args:
        target_id: The registration id being resolved.
        names: State machine names available in the account.

    Returns:
        The matching name, or ``""`` when nothing matches — an absent machine is a
        normal outcome (an id may name a target registered explicitly, or a machine
        that has since been deleted) and is reported by the caller with context it
        has and this function does not.

    Raises:
        AmbiguousStateMachineNameError: more than one name slugs to ``target_id``.
    """
    matches = [name for name in names if slugify_state_machine_name(name) == target_id]
    if len(matches) > 1:
        raise AmbiguousStateMachineNameError(target_id, matches)
    return matches[0] if matches else ""

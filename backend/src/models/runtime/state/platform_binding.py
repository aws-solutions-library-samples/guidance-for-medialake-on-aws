"""The singleton platform binding.

A package's closed first-party ``platform_binding`` reserves a deterministic name whose
ARN CDK already knows. Its only value, ``search-intent-router``, is valid for exactly one
source and one placement:

* sourceKey ``package:qwen25-05b-search-intent#default`` — never another variant, and
  never an ``hf:`` (Hub or admin) import, which cannot declare a binding at all;
* strategy ``single`` with one member at ``home`` on ``lambda-container``.

Anything else is ``PLATFORM_BINDING_REFUSED``. :func:`validate_platform_binding` is pure
and runs during preview evaluation, before the generic placement rules, so a preview
records this refusal rather than a less specific one.

Pure Python: no AWS, no I/O.
"""

from __future__ import annotations

from collections.abc import Sequence

from ..errors import ErrorCode, PlacementError
from .entities import HOME_LOCATION_ID
from .enums import PlacementStrategy
from .identity import package_source_key
from .placement import PlacementMember, PlacementPolicy

__all__ = ["PLATFORM_BINDINGS", "BindingRule", "validate_platform_binding"]


class BindingRule:
    """The one source and placement a binding allows."""

    __slots__ = ("driver", "location_id", "source_key")

    def __init__(self, source_key: str, location_id: str, driver: str) -> None:
        self.source_key = source_key
        self.location_id = location_id
        self.driver = driver


#: binding → its rule. Widening this is a design change, not configuration.
PLATFORM_BINDINGS: dict[str, BindingRule] = {
    "search-intent-router": BindingRule(
        source_key=package_source_key("qwen25-05b-search-intent"),
        location_id=HOME_LOCATION_ID,
        driver="lambda-container",
    ),
}


def _refused(message: str) -> PlacementError:
    return PlacementError(ErrorCode.PLATFORM_BINDING_REFUSED, message)


def validate_platform_binding(
    binding: str | None,
    source_key: str,
    policy: PlacementPolicy,
    members: Sequence[PlacementMember],
) -> None:
    """Refuse a binding outside its one source and placement. No binding: nothing to check."""
    if binding is None:
        return
    rule = PLATFORM_BINDINGS.get(binding)
    if rule is None:
        raise _refused(f"platform binding {binding!r} is not a known binding")
    if source_key != rule.source_key:
        raise _refused(
            f"platform binding {binding!r} is reserved for {rule.source_key}, not {source_key}"
        )
    if policy.strategy != PlacementStrategy.SINGLE or len(members) != 1:
        raise _refused(f"platform binding {binding!r} allows one single-strategy member")
    member = members[0]
    if member.location_id != rule.location_id or member.driver != rule.driver:
        raise _refused(
            f"platform binding {binding!r} is placed only at {rule.location_id} on {rule.driver}, "
            f"not {member.location_id} on {member.driver}"
        )

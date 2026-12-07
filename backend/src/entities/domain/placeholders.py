"""Template body placeholders — the ``${name}`` spelling, resolved. Pure.

Templates owns ``substitute()``. This module does NOT re-implement it: it resolves
exactly the placeholders whose values the ENTITIES domain is authoritative for, and
reports the ones it cannot fill so a caller can refuse rather than guess.

Two callers need the same thing for opposite reasons, which is why it lives here
rather than in either of them:

* :mod:`domain.view_readopt` resolves a release body so the drift diff
  compares like with like — the tenant's stored definition was written from a
  SUBSTITUTED import body, so diffing it against the authored one reports phantom
  changes in raw template tokens.
* :mod:`domain.wizard_rules` resolves an archetype body so the plan it
  produces is a definition a publish gate can actually judge — ``${entity_type_id}``
  is not an entity type id, and every field and relationship rule keyed off it would
  otherwise skip.

One owner, because a partial-vs-whole substitution divergence between the two would
put the diff back on the wrong side of the comparison it exists to make honest.

"""

from __future__ import annotations

import re
from typing import Any

__all__ = [
    "ENTITY_TYPE_PLACEHOLDER",
    "PLACEHOLDER_PATTERN",
    "placeholder_names",
    "substitute_placeholders",
]

#: ``${name}`` — the Templates body-variable spelling.
PLACEHOLDER_PATTERN = re.compile(r"\$\{([a-zA-Z_][a-zA-Z0-9_]*)\}")

#: The one placeholder this domain is authoritative for: the entity type a body is
#: being bound to. Named here so a second one is a deliberate addition rather than a
#: string appearing in a substitution loop.
ENTITY_TYPE_PLACEHOLDER = "entity_type_id"


def placeholder_names(value: Any) -> set[str]:
    """Every ``${name}`` appearing anywhere in a document — values AND keys.

    Keys are scanned because the Templates engine substitutes into them too, so a body
    whose only placeholder is a key would otherwise report as fully resolved here and be
    offered as a re-adopt that fails ``TEMPLATE-013`` at import time.
    """
    names: set[str] = set()
    if isinstance(value, str):
        names.update(PLACEHOLDER_PATTERN.findall(value))
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                names.update(PLACEHOLDER_PATTERN.findall(key))
            names.update(placeholder_names(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            names.update(placeholder_names(item))
    return names


def substitute_placeholders(value: Any, variables: dict[str, str]) -> Any:
    """Replace the named placeholders throughout a document.

    Whole-string replacement is deliberate: ``${x}`` inside a longer string is
    substituted in place (``"${entity_type_id}-hero"``), because that is what the
    Templates engine does. An unnamed placeholder is left exactly as it was — this
    function never invents a value, and its callers refuse rather than ship a
    document with a token still in it.
    """
    if not variables:
        return value
    if isinstance(value, str):
        return PLACEHOLDER_PATTERN.sub(
            lambda match: variables.get(match.group(1), match.group(0)), value
        )
    if isinstance(value, dict):
        return {
            substitute_placeholders(key, variables): substitute_placeholders(item, variables)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [substitute_placeholders(item, variables) for item in value]
    return value

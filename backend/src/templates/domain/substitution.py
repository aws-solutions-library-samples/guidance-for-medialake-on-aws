"""Variable substitution into resource bodies — pure Python, total by construction.

``${name}`` placeholders are replaced throughout a resource body: values, display
names, and target references (the three substitution surfaces).

**Substitution is total.** Every declared reference must resolve, and an unresolved
``${...}`` token **fails the plan and never reaches a destination**. Without
totality, three compliant implementations produce three different runtime outcomes
past the boundary — empty string, omit the key, leave the token — and the resource
that lands in a tenant depends on which one shipped.

Two substitution shapes, deliberately distinguished:

* **Whole-value** — a string that is *exactly* ``${name}`` becomes the value's real
  type. ``{"retries": "${retry_count}"}`` with ``retry_count = 3`` must yield the
  integer ``3``, not the string ``"3"``, or a destination's schema validation
  rejects a body that was substituted correctly.
* **Embedded** — ``"prefix-${name}-suffix"`` interpolates as text.

Keys are substituted too, because a manifest may key a map by a variable. Keys are
never case-transformed — they are user-authored identifiers.

"""

from __future__ import annotations

import re
from typing import Any

from domain.errors import UnresolvedVariableError

__all__ = [
    "PLACEHOLDER_PATTERN",
    "find_placeholders",
    "substitute",
]

#: ``${name}`` where ``name`` matches the declared-variable grammar. Deliberately
#: strict: a loose pattern would treat shell-ish or template-engine syntax in a
#: resource body as a Media Lake variable and mangle it.
PLACEHOLDER_PATTERN = re.compile(r"\$\{([a-zA-Z_][a-zA-Z0-9_]*)\}")

_WHOLE_VALUE = re.compile(r"^\$\{([a-zA-Z_][a-zA-Z0-9_]*)\}$")


def find_placeholders(value: Any) -> set[str]:
    """Every variable name referenced anywhere in ``value``, keys included."""
    found: set[str] = set()
    _walk(value, found)
    return found


def _walk(value: Any, found: set[str]) -> None:
    if isinstance(value, str):
        found.update(PLACEHOLDER_PATTERN.findall(value))
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                found.update(PLACEHOLDER_PATTERN.findall(key))
            _walk(item, found)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _walk(item, found)


def substitute(body: Any, values: dict[str, Any]) -> Any:
    """Substitute ``values`` into ``body``, or raise on any unresolved reference.

    Args:
        body: The resource body (any JSON-shaped structure).
        values: Resolved variable values, keyed verbatim by name.

    Returns:
        A new structure with every placeholder replaced. The input is not mutated —
        the plan is re-read by every task and must not be consumed by substituting
        into it.

    Raises:
        UnresolvedVariableError: (``TEMPLATE-013``) one or more references have no
            value. **All** of them are named at once, because fixing them one
            round trip at a time is the difference between one correction and five.
    """
    referenced = find_placeholders(body)
    missing = sorted(referenced - set(values))
    if missing:
        raise UnresolvedVariableError(
            "cannot substitute: no value for " + ", ".join(f"${{{name}}}" for name in missing)
        )
    return _apply(body, values)


def _apply(value: Any, values: dict[str, Any]) -> Any:
    if isinstance(value, str):
        return _apply_string(value, values)
    if isinstance(value, dict):
        return {
            (_apply_string(key, values) if isinstance(key, str) else key): _apply(item, values)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_apply(item, values) for item in value]
    if isinstance(value, tuple):
        return tuple(_apply(item, values) for item in value)
    return value


def _apply_string(text: str, values: dict[str, Any]) -> Any:
    """Whole-value substitution preserves type; embedded substitution interpolates."""
    whole = _WHOLE_VALUE.match(text)
    if whole is not None:
        # Type-preserving: a numeric or boolean variable must not become a string,
        # or the destination's own schema validation rejects a correct body.
        return values[whole.group(1)]

    def replace(match: re.Match[str]) -> str:
        substituted = values[match.group(1)]
        # An embedded structure has no sensible text form; refuse rather than
        # emitting a Python repr into a resource body.
        if isinstance(substituted, (dict, list)):
            raise UnresolvedVariableError(
                f"variable ${{{match.group(1)}}} holds a structure and cannot be "
                "interpolated into a string; reference it as the whole value instead"
            )
        if substituted is None:
            return ""
        if isinstance(substituted, bool):
            # JSON-shaped, not Python-shaped: "true", never "True".
            return "true" if substituted else "false"
        return str(substituted)

    return PLACEHOLDER_PATTERN.sub(replace, text)

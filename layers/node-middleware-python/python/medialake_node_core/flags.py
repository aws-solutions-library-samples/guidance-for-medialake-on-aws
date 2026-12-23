"""One strict reader for boolean node settings.

A setting can arrive as a JSON boolean or as text (``"true"`` from a ``{{...}}`` expression).
``bool("false")`` is ``True``, so a plain ``bool(config.get(...))`` would turn the text
``"false"`` into on. ``read_flag`` accepts only ``true`` and ``false`` (a boolean, or that
text in any case, with surrounding spaces) and fails the step on anything else.
"""

from __future__ import annotations

from typing import Any

from medialake_node_core.errors import NodePermanentError

__all__ = ["read_flag"]


def read_flag(config: dict[str, Any], name: str, default: bool = False) -> bool:
    """The boolean setting ``name``. Missing, ``None`` or blank text gives ``default``.

    Raises:
        NodePermanentError: the value is neither a boolean nor the text ``true`` / ``false``.
            The message says nothing was changed only where the caller adds that.
    """
    value = config.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "true":
            return True
        if text == "false":
            return False
    raise NodePermanentError(f"{name} must be true or false, not {value!r}.")

"""The configuration a node's handler receives — no dependencies.

Shared by the settings check (PIPE_035), the config hash and the compiler, so the three
agree on what is a node parameter. Kept apart from ``node_settings`` so the deploy
worker and the diff can import it without ``jsonschema``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def runtime_configuration(configuration: Mapping[str, Any] | None) -> dict[str, Any]:
    """The configuration a node's handler receives: its parameters, nothing else.

    Drops anything starting with ``__``. A step's name is the node's ``label``, so a
    ``label`` key here is an ordinary parameter (contact-sheet's, for one).
    """
    return {k: v for k, v in (configuration or {}).items() if not str(k).startswith("__")}

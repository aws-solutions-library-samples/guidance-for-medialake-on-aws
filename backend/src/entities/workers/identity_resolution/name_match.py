"""Name similarity for identity resolution: re-exported from ``domain.name_match``.

Person-faces moved the measure to the domain layer, so the post-fusion automatic merge
(``domain.auto_merge``, called from the API) scores a pair with the same code the
name-variant scan uses. This module keeps the worker's imports (``from . import
name_match``) and the tests that import it here unchanged.
"""

from __future__ import annotations

from domain.name_match import (  # noqa: F401 - the re-export is the module's purpose
    _tokens,
    best_name_similarity,
    name_similarity,
    tokens,
)

__all__ = ["best_name_similarity", "name_similarity", "tokens"]

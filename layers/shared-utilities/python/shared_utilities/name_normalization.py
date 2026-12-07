"""One rule for initials in names: ``J.D.`` and ``JD`` are the same token.

Applied in three places that must agree, or a name typed one way misses a name written the
other:

* the search analyzers — an OpenSearch ``pattern_replace`` char filter
  (:data:`INITIALS_PATTERN_JAVA`, mirrored in ``search/infra/search_mappings.py``, which is
  stdlib-only and cannot import this module);
* identity resolution's name similarity, so ``RT Kessler`` and ``R.T. Kessler`` read as one name;
* the frontend's name → entity lookup (``features/search/entityNames.ts``).

THE RULE: a run of two or more single letters each followed by a period, starting at a word
boundary, loses its periods. ``J.D.`` → ``JD``, ``U.S.A.`` → ``USA``, ``e.g.`` → ``eg``. A
lone initial (``J. Smith``), decimals (``3.5``), domains (``aws.com``) and file names
(``clip073024.mp4``) are unchanged. One table of cases
(``backend/tests/shared_utilities/initials_normalization_cases.json``) is asserted against every
implementation.
"""

from __future__ import annotations

import re

#: The Java form, for OpenSearch. Removes each period of a qualifying run in place.
INITIALS_PATTERN_JAVA = (
    r"(?<=(?:^|[^\p{L}\p{N}.])(?:\p{L}\.){0,8}\p{L})\.(?=\p{L}\.)"
    r"|(?<=(?:^|[^\p{L}\p{N}.])(?:\p{L}\.){1,8}\p{L})\."
)

# Python's lookbehind must be fixed-width, so the same rule is a run match plus a rewrite.
_RUN = re.compile(r"(?<![^\W_])(?<!\.)((?:[^\W\d_]\.){2,})")


def normalize_initials(text: str) -> str:
    """``text`` with the periods of every initials run removed (see the module docstring)."""
    if not text or "." not in text:
        return text or ""
    return _RUN.sub(lambda m: m.group(1).replace(".", ""), text)


__all__ = ["INITIALS_PATTERN_JAVA", "normalize_initials"]

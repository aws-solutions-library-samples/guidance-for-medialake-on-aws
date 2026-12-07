"""Which repository paths the public export leaves out.

The GitHub publish stages the release bundle (the packaging script named by
``BUNDLE_SCRIPT``, which removes its ``INTERNAL_PATHS``) and then removes every entry of
``.public-export-exclude``. The knowledge tooling uses this module so that what it generates
and checks for published pages is the same in this repository and in the public tree:

- indexes do not list a page the public tree does not have;
- a published page may not link to, or name, a path the public tree does not have.

In the public tree neither list exists and the excluded paths are absent, so every function
here degrades to "nothing is excluded", which gives the same result.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EXCLUDE_FILE = ".public-export-exclude"
BUNDLE_SCRIPT = "scripts/generate-presigned-url.sh"


def _exclude_entries(repo: Path) -> list[str]:
    path = repo / EXCLUDE_FILE
    if not path.is_file():
        return []
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        entry = raw.strip()
        if entry and not entry.startswith("#"):
            out.append(entry.rstrip("/"))
    return out


def _bundle_entries(repo: Path) -> list[str]:
    path = repo / BUNDLE_SCRIPT
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    m = re.search(r"(?ms)^INTERNAL_PATHS=\((.*?)^\)", text)
    if not m:
        return []
    return [e.rstrip("/") for e in re.findall(r'^\s*"([^"]+)"', m.group(1), re.M)]


@lru_cache(maxsize=4)
def unpublished(repo: Path = REPO) -> tuple[str, ...]:
    """Repo-relative path prefixes the public tree does not contain."""
    entries = {*_bundle_entries(repo), *_exclude_entries(repo)}
    return tuple(sorted(e for e in entries if e))


def is_published(rel: str, repo: Path = REPO) -> bool:
    """True when the repo-relative path REL is in the public tree."""
    rel = rel.strip("/")
    return not any(rel == e or rel.startswith(e + "/") for e in unpublished(repo))

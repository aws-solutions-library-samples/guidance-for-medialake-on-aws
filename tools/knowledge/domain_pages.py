"""Where each generated region of a domain's documentation lives.

A domain is documented either in the standard layout (``domains/<d>/overview.md`` plus
``api.md``, ``events.md`` and ``architecture.md``; see ``openwiki/SCHEMA.md``) or, until it is
migrated, in the single-page layout (``domains/<d>/concept.md``). Every generator asks this
module for the page that owns a region, so both layouts regenerate without special cases.
"""

from __future__ import annotations

import pathlib

#: Region kind -> the standard-layout page that owns it.
STANDARD_PAGE = {
    "api": "api.md",
    "event-example": "events.md",
    "facts": "architecture.md",
}

LEGACY_PAGE = "concept.md"
OVERVIEW_PAGE = "overview.md"


def is_standard(domain_dir: pathlib.Path) -> bool:
    """True when the domain uses the standard layout."""
    return (domain_dir / OVERVIEW_PAGE).exists()


def page_for(domain_dir: pathlib.Path, kind: str) -> pathlib.Path | None:
    """The page that owns ``kind`` regions for this domain, or None if it has none.

    A standard-layout domain owns a region only if the page for it exists, so a domain
    without HTTP routes simply has no ``api.md``.
    """
    if is_standard(domain_dir):
        page = domain_dir / STANDARD_PAGE[kind]
        return page if page.exists() else None
    page = domain_dir / LEGACY_PAGE
    return page if page.exists() else None


def api_packages(service_src: pathlib.Path, domain_dir: pathlib.Path) -> list[pathlib.Path]:
    """The service's HTTP API packages that its documentation covers.

    Every service documents ``api/``. A domain in the standard layout documents every API
    package of its service, including any ``<name>_api/`` package deployed as its own function
    (for example ``assets/downloads_api``).
    """
    packages = [service_src / "api"] if (service_src / "api").is_dir() else []
    if is_standard(domain_dir):
        packages += sorted(p for p in service_src.glob("*_api") if p.is_dir())
    return packages


def domain_pages(okf: pathlib.Path, kind: str) -> list[tuple[str, pathlib.Path]]:
    """``(domain, page)`` for every domain that owns ``kind`` regions, sorted by domain."""
    out = []
    for domain_dir in sorted((okf / "domains").iterdir()):
        if not domain_dir.is_dir():
            continue
        page = page_for(domain_dir, kind)
        if page is not None:
            out.append((domain_dir.name, page))
    return out

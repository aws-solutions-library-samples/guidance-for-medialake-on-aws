"""The image sources, in the order they are tried.

The report's implementation order is Wikidata/Commons, then Openverse, then the
domain sources. This order departs from it in one respect, deliberately: sources
whose RIGHTS are first-party and whose IDENTITY can be asserted by an authority come
before aggregators whose licence claims have to be checked against someone else's
page. The report's own ranking section says so — "Smithsonian CC0 and directly
verified Commons files should generally outrank an aggregator record whose source
has not yet been checked". Order only decides which acceptable image wins; it never
admits one that would otherwise be refused.

1. ``commons``      — Wikidata P18, a curated depiction. The primary source.
2. ``congress``     — exact lookup by Bioguide id. No name matching at all.
3. ``smithsonian``  — CC0 by the holder; Sitter role as authority.
4. ``loc``          — first-party rights advisory; LC subject heading as authority.
5. ``nasa``         — US government work unless a third party is named.
6. ``europeana``    — the holding institution's ``edm:rights``.
7. ``openverse``    — aggregator; landing page must confirm the licence.
8. ``dpla``         — aggregator; landing page must confirm the licence.
9. ``flickr``       — first-party licence, noisiest identity, noncommercial API terms.

TMDB is deliberately absent: its images are governed by TMDB's API terms, not a
per-image open licence, so it is a separate commercial decision.

"""

from __future__ import annotations

from providers.base import Provider
from providers.commons import CommonsProvider
from providers.congress import CongressProvider
from providers.dpla import DplaProvider
from providers.europeana import EuropeanaProvider
from providers.flickr import FlickrProvider
from providers.loc import LibraryOfCongressProvider
from providers.nasa import NasaProvider
from providers.openverse import OpenverseProvider
from providers.smithsonian import SmithsonianProvider

__all__ = ["PROVIDER_ORDER", "all_providers"]


def all_providers() -> dict[str, Provider]:
    """Every provider, keyed by id, in the order they are tried."""
    instances = (
        CommonsProvider(),
        CongressProvider(),
        SmithsonianProvider(),
        LibraryOfCongressProvider(),
        NasaProvider(),
        EuropeanaProvider(),
        OpenverseProvider(),
        DplaProvider(),
        FlickrProvider(),
    )
    return {p.id: p for p in instances}


PROVIDER_ORDER: tuple[str, ...] = tuple(all_providers())

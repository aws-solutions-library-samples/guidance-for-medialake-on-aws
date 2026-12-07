"""What every image source hands back, and what it is given to work with.

A provider's job is deliberately narrow: turn a :class:`matching.Subject` into
:class:`ImageCandidate` records, with the provider's rights vocabulary already
normalized onto this node's licence codes. It does NOT decide whether a candidate
depicts the person, whether its licence is acceptable, or whether the bytes can be
stored — the orchestrator applies those gates identically to every source, so no
provider can admit an image under a softer rule than another.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from matching import CandidateText, Subject

__all__ = [
    "VERIFY_FIRST_PARTY",
    "VERIFY_LANDING",
    "ImageCandidate",
    "Provider",
    "ProviderAuthError",
    "ProviderContext",
]

#: The provider IS the rights holder's own record (Smithsonian, LOC, NASA, Flickr,
#: Europeana's edm:rights, Congress). Nothing further to check against.
VERIFY_FIRST_PARTY = "first-party"
#: An aggregator's claim about someone else's licence (Openverse, DPLA). Must be
#: confirmed against the original page before use.
VERIFY_LANDING = "landing-page"


class ProviderAuthError(RuntimeError):
    """The provider refused the credential (401/403). A configuration fault."""


@dataclass(frozen=True)
class ImageCandidate:
    """One image a provider offers as a picture of the subject."""

    provider: str
    provider_asset_id: str
    title: str
    #: Fetch in order; the first that clears the byte policy is used. Several are
    #: offered because providers serve fixed sizes and the right one depends on
    #: bytes this node has not seen yet.
    image_urls: tuple[str, ...]
    source_page_url: str
    description: str = ""
    tags: tuple[str, ...] = ()
    date_year: int | None = None
    creator_name: str | None = None
    creator_url: str | None = None
    credit_line: str | None = None
    license_code: str | None = None
    license_url: str | None = None
    #: The verbatim rights text the decision rests on, stored as provenance.
    rights_statement: str | None = None
    #: Anything that names a rights holder other than the provider, or a subject's
    #: rights. Non-empty is a refusal — see ``rights._decide``.
    restrictions: str = ""
    verification: str = VERIFY_FIRST_PARTY
    #: Set when the provider matched the person through an authority, not a name.
    authority_match: bool = False
    authority_evidence: str = ""
    #: Commons ``P18`` only: a curated depiction statement, so the text gates that
    #: exist to catch search false positives do not apply.
    curated_depiction: bool = False
    #: Commons only: its rights come from ``extmetadata`` and are decided upstream.
    precomputed_rights: Any = None

    def text(self) -> CandidateText:
        return CandidateText(
            title=self.title,
            description=self.description,
            tags=self.tags,
            date_year=self.date_year,
            authority_match=self.authority_match,
            authority_evidence=self.authority_evidence,
        )


@dataclass
class ProviderContext:
    """Everything a provider may use. Nothing else reaches it."""

    #: ``ctx.external_http`` (with the run's search budget) — the only client, and the
    #: only way a key leaves the node.
    fetcher: Any
    #: Where this provider's key goes on a request (``Credential.as_header`` /
    #: ``as_query``), bound to the hosts its manifest field declares. ``None`` for a
    #: keyless provider. Pass it as ``auth=``; the value itself is never handled here.
    auth: Any = None
    max_results: int = 20
    allowed_licenses: tuple[str, ...] = ()
    #: Commons needs the Wikidata client and the chosen item's P18 filename.
    wiki: Any = None
    image_filename: str | None = None
    thumb_width: int = 800
    extras: dict[str, Any] = field(default_factory=dict)


class Provider:
    """Base class. Subclasses set the class attributes and implement ``search``."""

    #: Stable id — the config value, the credit's ``provider``, the report key.
    id: str = ""
    label: str = ""
    #: The integration field holding this provider's API key, or ``None`` if keyless.
    key_field: str | None = None
    #: How the provider's API takes the key: a header name, or a query parameter
    #: (only where the API accepts nothing else). Exactly one is set when
    #: ``key_field`` is.
    key_header: str | None = None
    key_query: str | None = None

    def auth_for(self, credential: Any) -> Any:
        """Place ``credential`` the way this provider's API expects it."""
        if self.key_header:
            return credential.as_header(self.key_header)
        if self.key_query:
            return credential.as_query(self.key_query)
        raise TypeError(f"{self.id} declares a key field but no key placement")

    def applicable(self, subject: Subject, ctx: ProviderContext) -> bool:  # noqa: ARG002 — the Provider interface
        """Whether this provider can say anything about ``subject`` at all."""
        return True

    def search(self, subject: Subject, ctx: ProviderContext) -> list[ImageCandidate]:
        raise NotImplementedError

    def fetch_image(self, url: str, ctx: ProviderContext, max_bytes: int) -> bytes:
        """The bytes at ``url``, through the policy-enforcing fetcher.

        Returns ``b""`` on a non-2xx so the orchestrator moves to the next URL; only
        a policy violation or an exhausted retry raises.
        """
        result = ctx.fetcher.get(url, accept="image/*,*/*;q=0.8", max_bytes=max_bytes)
        return result.body if result.ok else b""

    @staticmethod
    def check_auth(status: int, provider_label: str) -> None:
        if status in (401, 403):
            raise ProviderAuthError(f"{provider_label} refused the API key (HTTP {status})")

"""Wikimedia Commons through Wikidata ``P18`` — the report's primary source.

Unchanged in behaviour from the node's first version; only moved behind the
provider interface. It is the one source whose image is a CURATED depiction (a
person decided "this file represents this item"), so it is exempt from the text
gates that exist to catch search false positives, and its rights come from the
file's own ``extmetadata`` rather than a normalized claim.

"""

from __future__ import annotations

from matching import Subject
from provider_errors import ProviderNoResult
from rights import evaluate_rights

from providers.base import VERIFY_FIRST_PARTY, ImageCandidate, Provider, ProviderContext

__all__ = ["CommonsProvider", "MODIFICATIONS"]

#: What the node does to a Commons original: it asks for a scaled derivative and
#: strips embedded metadata. It does not crop or re-encode, and must not claim to.
MODIFICATIONS = ("scaled", "metadata removed")


class CommonsProvider(Provider):
    id = "commons"
    label = "Wikimedia Commons"
    key_field = None

    def applicable(self, subject: Subject, ctx: ProviderContext) -> bool:  # noqa: ARG002 — the Provider interface
        return bool(ctx.image_filename)

    def search(self, subject: Subject, ctx: ProviderContext) -> list[ImageCandidate]:  # noqa: ARG002 — the Provider interface
        info = ctx.wiki.file_info(ctx.image_filename or "", thumb_width=ctx.thumb_width)
        if info is None:
            # Wikidata named a file Commons does not have: a stale claim, not a
            # fault, and worth naming rather than reporting as "no candidates".
            raise ProviderNoResult("file_missing")
        decision = evaluate_rights(
            info.extmetadata,
            source_page_url=info.description_url,
            allowed_licenses=ctx.allowed_licenses,
            modifications=MODIFICATIONS,
        )
        return [
            ImageCandidate(
                provider=self.id,
                provider_asset_id=f"File:{info.filename}",
                title=info.filename,
                image_urls=(info.thumb_url,),
                source_page_url=info.description_url,
                license_code=decision.license_code or None,
                verification=VERIFY_FIRST_PARTY,
                curated_depiction=True,
                precomputed_rights=decision,
            )
        ]

    def fetch_image(self, url: str, ctx: ProviderContext, max_bytes: int) -> bytes:  # noqa: ARG002 — the Provider interface
        # Through the Wikimedia client, which also pins the host to Wikimedia's two
        # image hosts — a tighter rule than the generic fetcher's.
        return ctx.wiki.fetch_image(url)

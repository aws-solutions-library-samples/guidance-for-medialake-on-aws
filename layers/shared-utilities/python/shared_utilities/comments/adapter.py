"""Subject adapter protocol for the comment core.

A hosting domain (assets now, entities later) provides this small adapter to
onboard a subject kind. It is the ENTIRE domain-specific surface: where comments
are stored (partition + table), whether the caller may read the subject, and how
to deep-link a comment for notifications. The comment engine
(``shared_utilities.comments.service``) depends only on this protocol, so it
carries no asset/entity import.

A subject is a platform ``Ref``. The adapter sees the whole ref: an asset adapter
accepts ``asset`` and ``asset_segment`` refs (both live in the owning asset's
partition and are read-gated on the owning asset) and refuses a ref that names
another kind.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from shared_utilities.refs import Ref


@runtime_checkable
class SubjectAdapter(Protocol):
    """Domain-provided hooks that parameterize the comment core for one owner kind."""

    #: Ref kinds this adapter serves, e.g. ``("asset", "asset_segment")`` / ``("entity",)``.
    subject_kinds: tuple[str, ...]

    def owner_id(self, subject: Ref) -> str:
        """The owning aggregate's id for ``subject`` (the asset for a segment)."""
        ...

    def partition_key(self, tenant_id: str, owner_id: str) -> str:
        """Return the owning aggregate's DynamoDB PK (must begin ``TENANT#{t}#``)."""
        ...

    def table_name(self) -> str:
        """Return the host domain's DynamoDB table name."""
        ...

    def can_read(self, ctx, subject: Ref) -> bool:
        """Return True if ``ctx``'s principal may read the subject (authoritative)."""
        ...

    def deep_link(self, subject: Ref, comment_id: str) -> str:
        """Return the notification ``action_url`` deep-linking to the comment."""
        ...

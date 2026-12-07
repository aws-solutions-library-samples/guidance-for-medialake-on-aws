"""Server-authoritative destination resolution.

Given an upload context spec and the authenticated caller, resolve the concrete
S3 key plus the registration/retention policy. The client never supplies a raw
bucket/prefix; the key is derived from the authenticated identity so a caller
cannot write outside their own tenant/user prefix.

This generalizes the shipped server-authoritative-``s3Key`` guard from "the key
is minted server-side" to "the whole destination (prefix + tenant/user scoping +
registrant + retention) is minted server-side from the context".
"""

from __future__ import annotations

from dataclasses import dataclass

from contexts import ContextSpec, KeyScope, Registrant
from utils.s3 import generate_s3_key, generate_shared_s3_key, generate_tenant_s3_key


@dataclass(frozen=True)
class Destination:
    """A resolved upload destination + policy.

    Attributes:
        s3_key: server-minted object key (never client-supplied).
        mints_asset: whether completion should produce a library asset.
        registrant: who registers the asset (core / connector / none).
        retention_ttl: session/object TTL in seconds for this context.
    """

    s3_key: str
    mints_asset: bool
    registrant: Registrant
    retention_ttl: int


def resolve_destination(
    spec: ContextSpec,
    *,
    user_id: str,
    tenant_id: str,
    file_name: str,
) -> Destination:
    """Resolve the destination for a context, keyed on the authenticated identity.

    Args:
        spec: the context spec (from ``contexts.get_context_spec``).
        user_id: authenticated user id.
        tenant_id: authenticated tenant id.
        file_name: original file name (sanitized inside the key generator).

    Returns:
        A ``Destination`` with a server-authoritative key and the context policy.
    """
    # Ownership decides the layout, not merely partitioning. A SHARED destination
    # omits the user segment on purpose: the uploader is attribution, and a key
    # carrying {userId} would assert personal ownership of tenant content.
    #
    # Compared by VALUE, not identity. These modules are importable both as
    # top-level (`contexts`) and packaged (`uploads.contexts`), which yields two
    # distinct enum classes at runtime — an `is` check then silently fails every
    # branch and falls through to the legacy layout.
    scope = spec.resolved_key_scope
    if scope == KeyScope.SHARED:
        s3_key = generate_shared_s3_key(spec.key_prefix, tenant_id, file_name)
    elif scope == KeyScope.USER:
        s3_key = generate_tenant_s3_key(spec.key_prefix, tenant_id, user_id, file_name)
    else:
        s3_key = generate_s3_key(spec.key_prefix, user_id, file_name)

    return Destination(
        s3_key=s3_key,
        mints_asset=spec.mints_asset,
        registrant=spec.registrant,
        retention_ttl=spec.retention_ttl,
    )

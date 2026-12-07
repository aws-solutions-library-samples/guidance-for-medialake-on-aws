"""Representation authorization seam for resolve and download: an intentional pass-through.

The resolver and download selection call this on the chosen representation before
minting a URL. It returns True. Access is decided before it is reached: the API edge
checks ``assets:read`` (resolve) or ``assets:download`` (downloads), and the asset
lookup is tenant-scoped. Nothing is decided per representation.

By design there is no per-representation policy, delivery policy or sensitivity level:
every representation of an asset the
caller may read or download is resolvable, originals included.

Keep the call sites and this signature. If per-representation authorization is ever
added it belongs here, and callers already pass the representation and the action
(``asset:resolve`` or ``asset:download``).
"""

from __future__ import annotations


def authorize_resolution(ctx, representation: dict, *, action: str = "asset:resolve") -> bool:  # noqa: ARG001
    """Return True: `ctx`'s principal may resolve `representation` via `action`.

    The edge permission and the tenant-scoped lookup are the real checks; see the
    module docstring for why no per-representation decision is made here.
    """
    return True

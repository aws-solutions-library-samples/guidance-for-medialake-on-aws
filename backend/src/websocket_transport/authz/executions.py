"""Executions subscribe-authorizer hook.

Registers the ``executions`` domain hook with the shared realtime authorizer so
the WS ``$default`` subscribe route authorizes ``executions:*`` channels (it
fails closed for any domain without a registered hook).

Tenant isolation is enforced structurally: the channel registry keys every
subscription by the AUTHENTICATED connection's tenant (``channel_query_pk``), and
the fanout consumer reads connections by the event's tenant — so a subscription
can only ever receive its own tenant's events regardless of this hook. The hook
therefore authorizes a well-formed ``executions:{execution|pipeline|asset}:*``
channel for any authenticated (tenant-bearing) connection.

Per-resource two-lens gating (resolve the execution/asset and require
pipeline-read vs subject-asset-read) lives in
``pipelines.domain.authorization.authorize_subscribe`` and depends on the
feature-flagged AVP gateway, which this transport Lambda cannot call. Until it
can, this hook is tenant-scoped, not a per-resource ACL: any member of the
tenant may subscribe to any of these channels.
"""

from __future__ import annotations

from transport.authorizer import register_subscribe_authorizer
from transport.channels import parse_channel

_EXECUTIONS_DOMAIN = "executions"
# ``rungroup``: live per-status counts for a bin launch —
# full-lens like the pipeline scope (subscription carries pipeline view).
# ``correlation`` (news-persona decomposition, E-5): every run in one story —
# full-lens like ``pipeline``; the correlation view subscribes once per story.
_ALLOWED_SCOPES = frozenset({"execution", "pipeline", "asset", "tenant", "rungroup", "correlation"})


def _authorize_executions(channel: str, connection_tenant: str, _connection_user: str) -> bool:
    """Authorize a well-formed executions channel for an authenticated tenant."""
    if not connection_tenant:
        return False
    parsed = parse_channel(channel)
    if parsed is None or parsed.domain != _EXECUTIONS_DOMAIN:
        return False
    return parsed.scope in _ALLOWED_SCOPES


def register() -> None:
    """Register the executions subscribe-authorizer hook (idempotent)."""
    register_subscribe_authorizer(_EXECUTIONS_DOMAIN, _authorize_executions)

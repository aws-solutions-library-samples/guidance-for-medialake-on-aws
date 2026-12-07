"""Platform operations domain layer — pure logic, no AWS imports.

Packaged into the ``domain-platform_ops`` Lambda layer and mounted at
``/opt/python/domain``, so handlers import it as ``from domain import …``.

Modules:
    tenant_attribution: Resolve the owning tenant of a dead-lettered message.
    escalation: Parse a dead-lettered record into a storable failure.
    inbox: Filter, group and bulk-action logic for the failed-message inbox.
    timeline: Score per-domain health bands over a shared time axis.
"""

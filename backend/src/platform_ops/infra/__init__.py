"""Platform operations infrastructure adapters.

Packaged into the ``domain-platform_ops`` Lambda layer and mounted at
``/opt/python/infra``, so handlers import it as ``from infra import …``.

Modules:
    dlq_events_repository: DynamoDB persistence for the failed-message store.
    queue_metadata: Resolve one dead-letter queue's identity from its tags.
    queue_discovery: Find every managed queue in the account by tag.
"""

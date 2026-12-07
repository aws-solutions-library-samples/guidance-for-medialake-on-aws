"""Runtime-model state: the ``models-runtime`` table's entities and pure rules.

Items, identity, removal, locations and placement.
Everything here is domain: no AWS SDK and no I/O. The DynamoDB adapter is
``models.runtime.infra.runtime_table``.
"""

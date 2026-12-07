"""Entity Views API Lambda (``/v1/entity-views``).

The definition plane's own API-profile Lambda inside the entities domain:
entry ``handler.handler``, routes under ``routes/``, pure logic in the shared
``domain/`` package, DynamoDB adapter in ``infra/views_repository.py`` (both
packaged by the domain-entities layer).
"""

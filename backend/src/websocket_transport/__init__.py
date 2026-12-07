"""websocket-transport — the shared, domain-agnostic realtime WebSocket transport.

Extracted from the notifications package (was ``notifications/realtime`` + the
WS route handlers). ANY domain publishes a ``RealtimePublishRequested``
EventBridge envelope via ``shared_utilities.publish_realtime``; this transport
fans it out to the WebSocket connections subscribed to each typed, tenant-scoped
channel ``{domain}:{scope}:{id}``. Notifications is now just one consumer of this
transport (the ``notifications:user:{id}`` channel).

Layout:
- ``transport/`` — domain-agnostic core: channels, registry, authorizer,
  envelope, fanout. No per-domain mapper code.
- ``ws/`` — API Gateway WebSocket route handlers (connect/disconnect/default)
  and the single envelope fanout consumer.
- ``authz/`` — per-domain subscribe-authorizer hooks (executions, dashboard,
  collections, comments, notifications). Domain logic lives here, not in core.

The Lambda asset root is THIS directory, so runtime imports are rooted here
(``transport.*``, ``ws.*``, ``authz.*``) rather than under a ``websocket_transport.``
prefix. Tests mirror that via ``conftest.py``.
"""

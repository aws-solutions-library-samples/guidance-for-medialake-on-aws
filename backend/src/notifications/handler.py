"""Notifications Service — backward-compatible entry point.

The canonical handler is now at api/handler.py.
This file re-exports handler() so existing CDK Code.from_asset("backend/src/notifications")
with handler="handler.handler" continues to work.
"""

from api.handler import handler  # noqa: F401

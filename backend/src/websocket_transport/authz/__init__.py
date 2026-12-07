"""Per-domain subscribe-authorizer hooks for the shared realtime transport.

Each module registers a hook keyed by its channel ``domain`` so the WS
``$default`` subscribe route can authorize that domain's resource-scoped
channels. The shared authorizer fails closed for any domain without a registered
hook, so a channel is unsubscribable until its domain registers here.

``register_all()`` is called once at handler import time (see ``ws.handlers``) so
every hook is present before the first subscribe is authorized.
"""

from __future__ import annotations

from . import collections, comments, dashboard, executions, notifications


def register_all() -> None:
    """Register every per-domain subscribe-authorizer hook (idempotent)."""
    executions.register()
    dashboard.register()
    collections.register()
    comments.register()
    notifications.register()


__all__ = [
    "collections",
    "comments",
    "dashboard",
    "executions",
    "notifications",
    "register_all",
]

"""Registered connection probes for ``POST /integrations/{id}/test``.

To add a provider's probe: write ``infra/probes/<provider>.py`` with a class that
satisfies :class:`domain.probes.ConnectionProbe`, and add one instance to
:data:`PROBES`. The route, the service and the default probe do not change.

The list is explicit on purpose (no import-time discovery): it is reviewable, it does
not depend on import order, and a broken module fails loudly instead of silently
falling back to the default probe.
"""

from __future__ import annotations

from domain.probes import ConnectionProbe, ProbeRegistry
from infra.probes.box import BoxProbe
from infra.probes.tams import TamsProbe

PROBES: tuple[ConnectionProbe, ...] = (TamsProbe(), BoxProbe())


def build_registry() -> ProbeRegistry:
    """The default probe plus every probe in :data:`PROBES`."""
    registry = ProbeRegistry()
    for probe in PROBES:
        registry.register(probe)
    return registry

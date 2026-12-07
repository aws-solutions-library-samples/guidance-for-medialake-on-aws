"""Does the integration a connector's settings name fit what its declaration asks for?

A connector template's ``integration_reference`` parameter may narrow the integrations
it accepts — ``provider`` (the integration's provider must be this), ``auth_methods``
(its auth method must be one of these) and ``integration_type``. The wizard uses the
same fields to narrow its picker; this is the service-side check, so a settings write
that bypasses the wizard is refused the same way. What a connector then does with the
credential (which fields it reads, how it authenticates) is the connector's business:
the platform knows nothing about any store.

The connectors service learns the integration's provider, auth method and status
through the integrations service's resolve route (never the secret); this module only
compares. Pure functions — no AWS imports (domain-layer rule).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from shared_utilities.parameters import Parameter, ParameterType

__all__ = ["IntegrationFit", "IntegrationRequirement", "integration_requirements", "misfit"]


@dataclass(frozen=True)
class IntegrationRequirement:
    """One ``integration_reference`` setting's value and what the declaration asks of it."""

    field: str
    integration_id: str
    provider: str | None = None
    auth_methods: tuple[str, ...] = ()
    integration_type: str | None = None


@dataclass(frozen=True)
class IntegrationFit:
    """What the integrations service says about an integration (metadata, never a value)."""

    provider: str | None = None
    auth_method: str | None = None
    integration_type: str | None = None


def integration_requirements(
    parameters: Mapping[str, Parameter] | list[Parameter] | tuple[Parameter, ...],
    config: Mapping[str, Any],
) -> list[IntegrationRequirement]:
    """Every top-level ``integration_reference`` setting that names an integration."""
    params = list(parameters.values()) if isinstance(parameters, Mapping) else list(parameters)
    out: list[IntegrationRequirement] = []
    for p in params:
        if p.type is not ParameterType.INTEGRATION_REFERENCE:
            continue
        value = config.get(p.name)
        values = value if isinstance(value, list) else [value]
        for item in values:
            if not isinstance(item, str) or not item.strip():
                continue
            out.append(
                IntegrationRequirement(
                    field=p.name,
                    integration_id=item.strip(),
                    provider=p.provider,
                    auth_methods=tuple(p.auth_methods or ()),
                    integration_type=p.integration_type,
                )
            )
    return out


def misfit(requirement: IntegrationRequirement, fit: IntegrationFit) -> str | None:
    """Why ``fit`` does not satisfy ``requirement``, or ``None`` when it does.

    A constraint the declaration does not state is not checked; a value the
    integrations service does not report is not checked either (it is the service's
    to know, not this one's to guess).
    """
    if (
        requirement.provider
        and fit.provider
        and fit.provider.casefold() != requirement.provider.casefold()
    ):
        return f"must be a {requirement.provider!r} integration (it is {fit.provider!r})"
    if requirement.auth_methods and fit.auth_method:
        accepted = {m.casefold() for m in requirement.auth_methods}
        if fit.auth_method.casefold() not in accepted:
            return (
                f"must authenticate with {' or '.join(requirement.auth_methods)}"
                f" (it uses {fit.auth_method!r})"
            )
    if (
        requirement.integration_type
        and fit.integration_type
        and fit.integration_type.casefold() != requirement.integration_type.casefold()
    ):
        return (
            f"must be a {requirement.integration_type!r} integration"
            f" (it is {fit.integration_type!r})"
        )
    return None

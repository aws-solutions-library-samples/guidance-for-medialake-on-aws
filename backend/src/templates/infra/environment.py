"""The one place a request's deployment environment is resolved.

The availability specification evaluates environment gates — region,
capabilities, required integrations, minimum platform version — against a
:class:`RequestEnv`. Somebody has to build that, and building it ad hoc at each
call site is how two routes come to answer the same eligibility question
differently. So it is built here, once, and every eligibility answer in the
service comes through :func:`request_env`.

**Undeclared is not empty.** Each fact is ``None`` when the deployment did not
declare it, and the specification treats that as "cannot be verified" rather than
"you do not have it" — the difference between an honest refusal and a false one.
That is why this module never substitutes a default: an empty capability set here
would tell a tenant its platform lacks pipelines.

``integrations`` is deliberately always unknown at this layer. A tenant's
integration inventory is a cross-domain read, and resolving it per *node
requirement* is the binding resolver's job; answering it approximately here would
give the catalog a second, weaker copy of that resolution.

"""

from __future__ import annotations

import os

from domain.availability import RequestEnv

__all__ = [
    "deployment_capabilities",
    "deployment_platform_version",
    "deployment_region",
    "request_env",
]

#: Comma-separated capability list, set by the templates stack from the
#: authoritative deployed-domain list. Absent → undeclared, never empty.
CAPABILITIES_VAR = "PLATFORM_CAPABILITIES"

#: Semantic version of the deployed platform, set by the templates stack.
PLATFORM_VERSION_VAR = "PLATFORM_VERSION"


def deployment_region() -> str | None:
    """The region this deployment runs in, or ``None`` if the runtime withheld it."""
    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or None


def deployment_capabilities() -> frozenset[str] | None:
    """Capabilities this deployment declares, or ``None`` when undeclared.

    An empty or whitespace-only value is treated as undeclared rather than as an
    empty set: a blank environment variable is far more likely to be a wiring
    mistake than a deployment genuinely asserting it can do nothing.
    """
    raw = os.environ.get(CAPABILITIES_VAR, "")
    values = frozenset(part.strip() for part in raw.split(",") if part.strip())
    return values or None


def deployment_platform_version() -> str | None:
    """Platform version this deployment declares, or ``None`` when undeclared."""
    return os.environ.get(PLATFORM_VERSION_VAR, "").strip() or None


def request_env(tenant_id: str) -> RequestEnv:
    """Build the :class:`RequestEnv` for one request."""
    return RequestEnv(
        tenant_id=tenant_id,
        region=deployment_region(),
        capabilities=deployment_capabilities(),
        # Unknown by design — see the module docstring.
        integrations=None,
        platform_version=deployment_platform_version(),
    )

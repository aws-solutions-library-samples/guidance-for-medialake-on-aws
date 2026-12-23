"""The provisioning scope ceiling for auto-enabled skills — pure Python.

Imported skills arrive **disabled**; the starter skill pack is the single
documented exception, and this module is what bounds that exception. A skill
that lands enabled is exercised with nobody in the tenant having reviewed it,
so the scopes it may carry are declared by the platform, here, as a closed set
of read-and-invoke surfaces — never a write, never an admin scope.

The Agents service owns this check because it owns enablement: registration is
the moment a skill becomes real in a tenant, so registration is where the
ceiling binds. The Templates publisher runs the same check at publish
(``templates/domain/validation.py::STARTER_SKILL_SCOPE_CEILING``) so a violating
pack is refused before it can be partially applied — the two constants cannot
import each other (separate Lambda packages), and a parity test holds them
identical.

Deliberately dependency-free so any test can load it by file path without
dragging in the package.

"""

from __future__ import annotations

from collections.abc import Iterable

__all__ = ["PROVISIONING_SCOPE_CEILING", "scope_ceiling_excess"]

PROVISIONING_SCOPE_CEILING = frozenset(
    {
        "assets:read",
        "assets:search",
        "collections:read",
        "pipelines:read",
        "prompts:read",
        # ``use_prompt``: compile for Apply, record the execution.
        "prompts:execute",
        "models:invoke",
    }
)


def scope_ceiling_excess(required_scopes: Iterable[str]) -> list[str]:
    """The scopes in ``required_scopes`` the ceiling does not admit (sorted).

    Empty means the skill may be enabled at provisioning. Non-empty is a refusal,
    never a trim: silently registering the skill with fewer scopes than it
    declared would ship a skill that fails at first use, in the tenant, with no
    hint that provisioning is what narrowed it.
    """
    return sorted({str(scope) for scope in required_scopes or ()} - PROVISIONING_SCOPE_CEILING)

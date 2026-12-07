"""Pipeline promotion — guard evaluation + server-composed preview.

Pure Python, no AWS imports. The promotion **guard** (is `source → target`
an allowed promotion path?) is evaluated HERE, server-side, and enforced on
the alias-move operation itself — the UI only *renders* the result, it never
computes it. The promotion **preview** is server-composed: one response that
combines the definition diff, the environment variable-override before/after,
and blast-radius facts.

Error codes:
    ENV_001 — Environment not found
    ENV_002 — Promotion not allowed (source not in target's promotion_source)
    ENV_003 — No source environment (nothing serves the candidate version)

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from domain.environment import EnvironmentError, EnvironmentManager

# NOTE: authorization is NOT re-implemented here. The alias-move
# and promotion-preview routes call the single decision point —
# ``infra.authorization.authorize("promote", pipeline)`` — on the operation
# itself. This module owns only the guard/diff composition logic.

# ---------------------------------------------------------------------------
# Guard evaluation
# ---------------------------------------------------------------------------


@dataclass
class PromotionGuardResult:
    """Server-evaluated promotion guard outcome.

    The UI shows this verbatim (green satisfied banner / blocking
    explanation); it never re-computes the decision client-side.
    """

    allowed: bool
    code: str | None  # None when allowed; ENV_00x when blocked
    reason: str
    source_environment: str | None
    target_environment: str
    promotion_sources: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe dict (snake_case; camelCased at the API boundary)."""
        return {
            "allowed": self.allowed,
            "code": self.code,
            "reason": self.reason,
            "source_environment": self.source_environment,
            "target_environment": self.target_environment,
            "promotion_sources": list(self.promotion_sources),
        }


def evaluate_promotion_guard(
    manager: EnvironmentManager,
    *,
    source_env: str | None,
    target_env: str,
) -> PromotionGuardResult:
    """Evaluate the ``promotionSource`` guard for a promotion into ``target_env``.

    Never raises for a *blocked* promotion — a blocked path is a valid guard
    result the caller renders/enforces. Raises ``EnvironmentError`` (ENV_001)
    only when the target environment itself does not exist.
    """
    target = manager.get_environment(target_env)  # ENV_001 propagates
    sources = list(target.promotion_source)

    if not sources:
        # Entry environment (e.g. development): no promotion guard configured,
        # any version may be assigned directly.
        return PromotionGuardResult(
            allowed=True,
            code=None,
            reason=f"'{target_env}' has no promotion guard; direct assignment is allowed",
            source_environment=source_env,
            target_environment=target_env,
            promotion_sources=sources,
        )

    if source_env is None:
        return PromotionGuardResult(
            allowed=False,
            code="ENV_003",
            reason=(
                f"No source environment serves the candidate version; promotion into "
                f"'{target_env}' requires a source in {sources}"
            ),
            source_environment=None,
            target_environment=target_env,
            promotion_sources=sources,
        )

    try:
        manager.validate_promotion(source_env, target_env)
    except EnvironmentError as exc:
        return PromotionGuardResult(
            allowed=False,
            code=exc.code,
            reason=exc.message,
            source_environment=source_env,
            target_environment=target_env,
            promotion_sources=sources,
        )

    return PromotionGuardResult(
        allowed=True,
        code=None,
        reason=f"Promotion from '{source_env}' to '{target_env}' is allowed",
        source_environment=source_env,
        target_environment=target_env,
        promotion_sources=sources,
    )


# ---------------------------------------------------------------------------
# Alias / environment truth helpers
# ---------------------------------------------------------------------------


def alias_for_environment(
    aliases: dict[str, dict[str, Any]],
    env_slug: str,
) -> tuple[str, dict[str, Any]] | None:
    """Find the alias serving an environment.

    An alias serves an environment when its ``environment`` field matches the
    slug; falls back to an alias *named* after the environment. Returns
    ``(alias_name, alias_info)`` or ``None``.
    """
    for name, info in aliases.items():
        if info.get("environment") == env_slug:
            return name, info
    info = aliases.get(env_slug)
    if info is not None:
        return env_slug, info
    return None


def derive_source_environment(
    aliases: dict[str, dict[str, Any]],
    *,
    candidate_version: int,
    target_env: str,
) -> str | None:
    """Derive the promotion source: the environment currently serving the candidate.

    Scans aliases for one (other than the target's) whose version equals the
    candidate. Returns the environment slug or ``None`` when nothing serves it.
    """
    for info in aliases.values():
        env = info.get("environment")
        if env and env != target_env and info.get("version") == candidate_version:
            return env
    return None


def versions_behind(alias_version: int | None, latest_version: int) -> int:
    """How many versions an alias trails the newest ("N behind" nudge)."""
    if alias_version is None:
        return latest_version
    return max(latest_version - alias_version, 0)


# ---------------------------------------------------------------------------
# Variable-override before/after
# ---------------------------------------------------------------------------


def compose_override_delta(
    definitions: list[dict[str, Any]],
    env_overrides: dict[str, dict[str, Any]],
    *,
    source_env: str | None,
    target_env: str,
) -> list[dict[str, Any]]:
    """Compose the per-variable before/after for a promotion.

    ``before`` is what the variable resolves to where the candidate was
    validated (the source environment); ``after`` is what it WILL resolve to
    in the target environment once promoted. Resolution here is the 2-layer
    design-time view (env override > default) — runtime/workspace layers are
    execution-time concerns.
    """
    source_overrides = env_overrides.get(source_env, {}) if source_env else {}
    target_overrides = env_overrides.get(target_env, {})

    # Preserve definition order; include override-only names afterwards so a
    # stale override (no definition) is still visible in the preview.
    names: list[str] = [d.get("name", "") for d in definitions if d.get("name")]
    for extra in list(source_overrides) + list(target_overrides):
        if extra not in names:
            names.append(extra)

    defaults = {d.get("name"): d.get("default") for d in definitions}

    delta: list[dict[str, Any]] = []
    for name in names:
        default = defaults.get(name)
        before = source_overrides.get(name, default)
        after = target_overrides.get(name, default)
        delta.append(
            {
                "name": name,
                "before": before,
                "before_layer": "override" if name in source_overrides else "default",
                "after": after,
                "after_layer": "override" if name in target_overrides else "default",
                "changed": before != after,
            }
        )
    return delta


# ---------------------------------------------------------------------------
# Blast radius
# ---------------------------------------------------------------------------


def compose_blast_radius(
    pipeline_data: dict[str, Any],
    *,
    buffered_event_count: int | None,
) -> dict[str, Any]:
    """Compose blast-radius facts for a promotion preview.

    Facts only (server-known), no speculation: is the pipeline live, how many
    triggers/lambdas the deployment fans out to, and the buffered backlog that
    will replay through the promoted version.
    """
    manifest = pipeline_data.get("resource_manifest") or {}
    return {
        "active": bool(pipeline_data.get("active", False)),
        "status": pipeline_data.get("status"),
        "trigger_count": len(manifest.get("triggers", {}) or {}),
        "lambda_count": len(manifest.get("lambdas", {}) or {}),
        "buffered_event_count": buffered_event_count,
    }

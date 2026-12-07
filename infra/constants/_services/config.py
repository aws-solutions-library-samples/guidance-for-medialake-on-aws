"""Configuration Service constants.

Mirrors the event detail-types the Config service emits so CDK can build
EventBridge patterns. CDK cannot import the Lambda layer, so the layer's
``shared_utilities.event_constants.EventTypes`` and this class are two copies of
the same vocabulary — the same arrangement the schema service already uses. Tests
assert they stay in sync; a drift here silently produces a rule that matches
nothing, which is invisible until a projection goes stale.
"""

from __future__ import annotations


class ConfigService:
    """Configuration Service naming + event vocabulary."""

    #: EventBridge source for everything Config publishes.
    EVENT_SOURCE = "media-lake.config"

    #: Per-domain Lambda layer name.
    DOMAIN_LAYER = "domain-config"

    # -- Satellite runtime roles -----------------
    #: Boundary template, repo-root relative, beside the code that creates the role.
    SATELLITE_ROLE_BOUNDARY_TEMPLATE = (
        "backend/src/config/workers/satellite_manager/role_boundary.json"
    )
    #: Env var carrying the boundary ARN to the satellite worker Lambdas.
    SATELLITE_ROLE_BOUNDARY_ENV = "SATELLITE_ROLE_BOUNDARY_ARN"

    @staticmethod
    def satellite_role_boundary_name(resource_prefix: str, environment: str) -> str:
        """Managed-policy name of the satellite runtime role boundary."""
        return f"{resource_prefix}-{environment}-satellite-role-boundary"

    @staticmethod
    def satellite_redrive_role_name(resource_prefix: str, environment: str) -> str:
        """The one same-account role the satellite manager creates (shared by every region)."""
        return f"{resource_prefix}-{environment}-satellite-redrive-role"

    #: Env var carrying the same-account forwarding rule's target role ARN.
    SATELLITE_FORWARDING_ROLE_ENV = "SATELLITE_FORWARDING_ROLE_ARN"

    @staticmethod
    def satellite_forwarding_role_name(resource_prefix: str, environment: str) -> str:
        """CDK-owned role EventBridge assumes to forward same-account satellite events."""
        return f"{resource_prefix}-{environment}-satellite-event-forwarding"

    class EventTypes:
        """Config Service event detail-types (PascalCase).

        The Search Profile family is the Config→Search boundary: profiles are
        AUTHORED here (Config owns tenant settings) and EXECUTED by Search, which
        projects them into its own read model from these events rather than
        calling Config on the query path.
        """

        SEARCH_PROFILE_PUBLISHED = "SearchProfilePublished"
        SEARCH_PROFILE_DEGRADED = "SearchProfileDegraded"
        SEARCH_PROFILE_BLOCKED = "SearchProfileBlocked"
        SEARCH_PROFILE_ARCHIVED = "SearchProfileArchived"
        SEARCH_PROFILE_DELETED = "SearchProfileDeleted"
        SEARCH_DEFAULT_PROFILE_CHANGED = "SearchDefaultProfileChanged"

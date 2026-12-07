"""Notification preferences routes."""

from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import Metrics, MetricUnit
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event

from api.handler import app, require_end_user, tracer
from api.models import UpdatePreferencesRequest
from domain.events import NotificationPreferencesUpdated
from models import NotificationType
from utils.dynamodb import PreferencesRepository

logger = Logger(child=True)
metrics = Metrics()
preferences_repo = PreferencesRepository()


def _preferences_payload(preferences: Any) -> dict[str, Any]:
    """Serialize preferences to the wire shape.

    ``json_response()`` auto-converts snake_case keys to camelCase at the
    API boundary, so the repository can return the snake_case dump
    directly.
    """
    return preferences.model_dump(mode="json")


@app.get("/notifications/preferences")
@tracer.capture_method
def get_preferences():
    """Get user notification preferences."""
    ctx = get_current_context()
    require_end_user(ctx)
    user_id = ctx.user_id

    logger.info("Getting preferences", extra={"user_id": user_id})
    metrics.add_metric(name="GetPreferences", unit=MetricUnit.Count, value=1)

    preferences = preferences_repo.get_preferences(ctx.tenant_id, user_id)
    return json_response(_preferences_payload(preferences))


@app.patch("/notifications/preferences")
@tracer.capture_method
def update_preferences():
    """Update user notification preferences."""
    ctx = get_current_context()
    require_end_user(ctx)
    user_id = ctx.user_id

    logger.info("Updating preferences", extra={"user_id": user_id})
    metrics.add_metric(name="UpdatePreferences", unit=MetricUnit.Count, value=1)

    # Parse the camelCase wire payload via the BaseRequest subclass so
    # every field arrives on the handler in snake_case.
    body = parse_request_body(app, UpdatePreferencesRequest)

    preferences = preferences_repo.get_preferences(ctx.tenant_id, user_id)

    if body.disabled_types is not None:
        preferences.disabled_types = [NotificationType(t) for t in body.disabled_types]
    if body.realtime_enabled is not None:
        preferences.realtime_enabled = body.realtime_enabled
    if body.toast_enabled is not None:
        preferences.toast_enabled = body.toast_enabled
    if body.toast_disabled_types is not None:
        preferences.toast_disabled_types = [NotificationType(t) for t in body.toast_disabled_types]
    if body.email_enabled is not None:
        preferences.email_enabled = body.email_enabled
    if body.push_enabled is not None:
        preferences.push_enabled = body.push_enabled

    preferences_repo.save_preferences(preferences)

    publish_event(NotificationPreferencesUpdated(user_id=user_id))

    return json_response(_preferences_payload(preferences))

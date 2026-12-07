"""Notification subscription routes.

Subscriptions opt a user into broadcast topics — for the pipeline
lifecycle today: ``pipeline.created``, ``pipeline.deployed``,
``pipeline.failed``. The pipeline-notifications bridge fans events out
to subscribers on every relevant publish.

The wire shape is camelCase via the standard ``BaseRequest`` /
``json_response`` boundary; all internal handling is snake_case.

"""

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from aws_lambda_powertools.metrics import Metrics, MetricUnit
from pydantic import Field
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.models import BaseRequest

from api.handler import app, tracer
from models import SubscriptionTopic
from utils.dynamodb import SubscriptionRepository

logger = Logger(child=True)
metrics = Metrics()
subscription_repo = SubscriptionRepository()


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class CreateSubscriptionRequest(BaseRequest):
    """Body for ``POST /notifications/subscriptions``."""

    topic: SubscriptionTopic = Field(
        ..., description="Topic to subscribe to (e.g. pipeline.deployed)"
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _coerce_topic(raw: str) -> SubscriptionTopic:
    """Validate a topic path parameter against the supported catalog."""
    try:
        return SubscriptionTopic(raw)
    except ValueError as exc:
        raise BadRequestError(
            str(
                [
                    {
                        "code": "NOTIF_SUBSCRIPTION_INVALID_TOPIC",
                        "message": f"Unknown subscription topic: {raw!r}",
                    }
                ]
            )
        ) from exc


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/notifications/subscriptions")
@tracer.capture_method
def list_subscriptions():
    """Return every subscription belonging to the caller."""
    ctx = get_current_context()
    metrics.add_metric(name="ListSubscriptions", unit=MetricUnit.Count, value=1)
    logger.info("Listing subscriptions", extra={"user_id": ctx.user_id})

    subs = subscription_repo.list_for_user(ctx.tenant_id, ctx.user_id)
    return json_response(
        {
            "items": [s.model_dump(mode="json") for s in subs],
        }
    )


@app.post("/notifications/subscriptions")
@tracer.capture_method
def create_subscription():
    """Subscribe the caller to a topic. Idempotent."""
    ctx = get_current_context()
    body = parse_request_body(app, CreateSubscriptionRequest)
    metrics.add_metric(name="CreateSubscription", unit=MetricUnit.Count, value=1)
    logger.info(
        "Subscribing user",
        extra={"user_id": ctx.user_id, "topic": body.topic.value},
    )

    sub = subscription_repo.subscribe(
        user_id=ctx.user_id,
        tenant_id=ctx.tenant_id,
        topic=body.topic,
    )
    return json_response(sub.model_dump(mode="json"), status_code=201)


@app.delete("/notifications/subscriptions/<topic>")
@tracer.capture_method
def delete_subscription(topic: str):
    """Unsubscribe the caller from a topic.

    Raises 404 when the user wasn't subscribed — this matches the rest
    of the resource-style endpoints in the service and gives clients a
    clear signal that the operation was a no-op.
    """
    ctx = get_current_context()
    parsed_topic = _coerce_topic(topic)
    metrics.add_metric(name="DeleteSubscription", unit=MetricUnit.Count, value=1)
    logger.info(
        "Unsubscribing user",
        extra={"user_id": ctx.user_id, "topic": parsed_topic.value},
    )

    deleted = subscription_repo.unsubscribe(ctx.tenant_id, ctx.user_id, parsed_topic)
    if not deleted:
        raise NotFoundError(f"Subscription to {parsed_topic.value!r} not found for user")
    return json_response({"topic": parsed_topic.value, "unsubscribed": True})

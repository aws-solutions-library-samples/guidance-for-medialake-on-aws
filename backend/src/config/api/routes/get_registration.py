"""GET /settings/regions/registrations/<account_id> — Get registration by target account ID."""

import os

from handler import app, tracer
from satellite_owner import satellite_owner
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from models import RegistrationResponse
from infra.satellite_repository import SatelliteRepository
from shared_utilities import get_current_context, json_response

logger = Logger(child=True)
metrics = Metrics()

_repository = SatelliteRepository(os.environ.get("CONFIG_TABLE_NAME", ""))


@app.get("/config/settings/regions/registrations/<account_id>")
@tracer.capture_method
def get_registration_by_account(account_id: str):
    """Return the cross-account registration for a given target account ID."""
    metrics.add_metric(name="GetRegistration", unit=MetricUnit.Count, value=1)

    ctx = get_current_context()
    tenant_id = satellite_owner(ctx, app)

    registration = _repository.get_registration_by_account(tenant_id, account_id)
    if not registration:
        raise NotFoundError(f"No registration found for account '{account_id}'")

    logger.info(
        "Retrieved registration",
        extra={
            "tenant_id": tenant_id,
            "account_id": account_id,
            "registration_id": registration.registration_id,
        },
    )

    return json_response(
        data=RegistrationResponse.from_domain(registration).model_dump(mode="json", by_alias=True)
    )

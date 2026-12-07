"""A moto ``models-runtime`` table for the checks that cross into the data layer.

The partial-delete check must show that a driver's ``DeleteResult`` keeps the
Deployment ``cleanup_pending`` with its ``DEPLOYKEY`` held, which is a property of the
driver result *and* the final transaction together.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

import boto3
from moto import mock_aws

from models.runtime.infra.runtime_table import InstallRequest, RuntimeTable
from models.runtime.infra.table_schema import create_table_kwargs
from models.runtime.state.entities import Deployment, Model
from models.runtime.state.identity import new_id

from .. import state_builders as b

if TYPE_CHECKING:
    from .harness import ConformanceHarness

__all__ = ["runtime_table", "seed_deployment"]

TABLE = "ml-dev-models-runtime"
REGION = "eu-west-1"


@contextmanager
def runtime_table() -> Iterator[RuntimeTable]:
    with mock_aws():
        client = boto3.client("dynamodb", region_name=REGION)
        client.create_table(**create_table_kwargs(TABLE))
        repo = RuntimeTable(TABLE, client=client)
        repo.put_location(b.home(), expected_record_version=None)
        yield repo


def seed_deployment(table: RuntimeTable, h: ConformanceHarness) -> tuple[Model, Deployment]:
    """A ``ready`` Deployment of ``h``'s driver at home, installed with its ``DEPLOYKEY``."""
    image_key = f"{h.image_key.contract}#{h.image_key.architecture}"
    model = b.model()
    deployment = b.deployment(model, driver_id=h.driver_id, image_key=image_key)
    table.install(
        InstallRequest(
            idempotency_key=f"conformance-{h.driver_id}",
            payload_digest="conformance",
            model=model,
            version=b.version(model.installation_id),
            artifact_sets=[b.artifact_set(model.installation_id, image_key)],
            deployments=[deployment],
            rollout=b.rollout(model, preview_id=new_id(at=b.NOW)),
            now=b.NOW,
        )
    )
    return model, deployment

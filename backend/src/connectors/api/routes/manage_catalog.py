"""The connector catalog: every connector type this deployment can create.

``GET /connectors/catalog`` reads the newest available version of each type from the
version catalog and serves what that version declares about its settings
(:mod:`domain.declaration`). The create wizard's tiles and its settings form come from
here: a connector type is content (its artifact is in the catalog), not a list in the
frontend.
"""

from __future__ import annotations

from aws_lambda_powertools.metrics import MetricUnit
from domain.declaration import declaration_of
from shared_utilities import get_current_context, json_response

from handler import app, metrics, repository, tracer
from models import ConnectorTypeCatalogResponse, ConnectorTypeEntry, VersionCatalogEntry

#: Values the catalog serves verbatim: generated JSON Schemas (whose property names are
#: the declared setting names) and declared defaults. Everything else is camelCased, so
#: a parameter reaches the wizard in the same shape a node manifest's does.
DECLARATION_PRESERVE_KEYS = frozenset(
    {"configSchema", "sourceConfigSchema", "valueSchema", "default", "defaults", "sourceDefaults"}
)


def type_entry(entry: VersionCatalogEntry) -> ConnectorTypeEntry:
    """One catalog version as the wizard reads it."""
    template = entry.template or {}
    return ConnectorTypeEntry(
        connectorType=entry.connector_type,
        version=entry.version,
        name=str(template.get("name") or entry.connector_type),
        displayName=str(
            template.get("display_name") or template.get("name") or entry.connector_type
        ),
        description=str(template.get("description") or ""),
        releaseDate=entry.release_date,
        **declaration_of(entry.template).as_wire(),
    )


@app.get("/connectors/catalog")
@tracer.capture_method
def list_connector_types():
    """Every connector type the deployment can create, newest version of each."""
    get_current_context()
    metrics.add_metric(name="ListConnectorTypes", unit=MetricUnit.Count, value=1)
    entries = [type_entry(entry) for entry in repository.list_latest_versions()]
    return json_response(
        ConnectorTypeCatalogResponse(items=entries).model_dump(mode="json", by_alias=True),
        preserve_keys=DECLARATION_PRESERVE_KEYS,
    )

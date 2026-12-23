"""GET /indexes/content-indexes/<family>/paths — per-path readiness of one namespace.

Reads the caller's ``CONTENTINDEX`` row for the family (the reconciler's own record) and
reports, for each path of ``?namespace=`` the reconciler has seen, whether it is ``applied``,
``pending`` or ``failed`` (with the reason the reconcile recorded). The block screen joins it
with the Schema service's flagged paths. The tenant is the caller's own; nothing here reads
the search cluster.
"""

import os

from aws_lambda_powertools import Logger
from handler import app, tracer
from infra.content_index_paths import path_readiness

from shared_utilities import get_current_context, json_response
from shared_utilities.content_mapping import Family
from shared_utilities.exceptions import NotFoundError, ValidationError

logger = Logger(child=True)
_TABLE = os.environ.get("CONFIG_TABLE_NAME", "")

#: The families whose rows track block namespaces. ``vectors`` has no owning block.
_NAMESPACED = (Family.ASSETS, Family.ENTITIES)


@app.get("/indexes/content-indexes/<family>/paths")
@tracer.capture_method
def get_content_index_paths(family: str):
    """The readiness of one namespace's paths in the caller's ``family`` content index."""
    ctx = get_current_context()
    resolved = next((f for f in _NAMESPACED if f.value == family), None)
    if resolved is None:
        raise NotFoundError(f"No block-mapped content index family {family!r}")

    namespace = ((app.current_event.query_string_parameters or {}).get("namespace") or "").strip()
    if not namespace:
        raise ValidationError("The namespace query parameter is required", field="namespace")

    readiness = path_readiness(_TABLE, ctx.tenant_id, resolved, namespace)
    if readiness is None:
        raise NotFoundError(f"The tenant has no {family} content index yet")
    return json_response(readiness, convert_case=False, app=app)

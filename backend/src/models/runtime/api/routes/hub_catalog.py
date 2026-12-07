"""The Hugging Face import catalog.

    GET /models/runtime/hub-catalog   platform.models:read

The reviewed ``import:`` entries bundled with this function, each with what the install
confirmation shows (task, license, trust and evidence, profile, instance type, selected
size), and, when the entry is installed, its installation and whether the catalog now pins a
newer commit than the one served ("upgrade available"). ``adminImportEnabled`` tells the UI
whether "Import from Hugging Face" may be offered at all.
"""

from __future__ import annotations

from shared_utilities import json_response

from ...hub_catalog import catalog
from ...state.identity import hf_source_key
from .. import deps, service
from ..handler import app, tracer
from ..models import HubCatalogEntryResponse, HubCatalogResponse
from ..rbac import MODELS_READ, require_permission


def _prefer_offered(items: list[HubCatalogEntryResponse], offering) -> None:
    """Show each entry's instance as one the home region offers.

    The fitted instance is the cheapest the weights fit, but a region may not offer it (eu-west-1
    has no ``ml.g6e.xlarge``). When it is not offered and another choice is, the entry names that
    one, so the catalog row and the install confirmation agree with what can actually run.
    ``instanceOffered`` is ``None`` when the quota check is unavailable.
    """
    if offering is None:
        return
    wanted = sorted({c for i in items for c in i.instance_choices})
    if not wanted:
        return
    try:
        offered = offering.offered(wanted)
    except Exception:  # noqa: BLE001 - a read-only hint; never fail the catalog on it
        return
    for item in items:
        if not item.instance_type:
            continue
        item.instance_offered = offered.get(item.instance_type)
        if item.instance_offered is False:
            alt = next((c for c in item.instance_choices if offered.get(c) is True), None)
            if alt:
                item.instance_type, item.instance_offered = alt, True


@app.get("/models/runtime/hub-catalog")
@tracer.capture_method
def list_hub_catalog():
    require_permission(MODELS_READ)
    rt = service.runtime()
    installed = {
        p.model.source_key: p for p in service.list_installations(rt) if p.model is not None
    }
    items = [
        HubCatalogEntryResponse.from_entry(e, installed.get(hf_source_key(e.repo, e.variant)))
        for e in catalog().import_
    ]
    _prefer_offered(items, rt.offering)
    hub = deps.hub()
    return json_response(
        HubCatalogResponse(items=items, admin_import_enabled=bool(hub and hub.admin_import)),
        app=app,
    )

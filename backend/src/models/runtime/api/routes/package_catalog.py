"""The built-in model packages the platform ships (the Self-hosted tab's first section).

    GET /models/runtime/packages   platform.models:read

Every package under ``extensions/models`` that is a real model: the audio, ONNX, embedding,
transcription and intent-router models Media Lake has always run. The echo stubs (source
``first-party``) exist to test the runtime and are left out. Each entry carries the newest
shipped release, what it runs on, and its installation when it is installed. Installing one
is the same two calls as any other model: a placement preview, then ``POST /install`` with
``{type: package, modelId, version}``.
"""

from __future__ import annotations

from shared_utilities import json_response

from ...packages import list_shipped_packages
from ...state.identity import package_source_key
from .. import deps, service
from ..handler import app, tracer
from ..models import (
    HubCatalogInstallation,
    PackageCatalogEntryResponse,
    PackageCatalogResponse,
    license_info_response,
)
from ..rbac import MODELS_READ, require_permission
from .hub_catalog import _prefer_offered


def _serving(package) -> tuple[dict | None, list[str]]:
    """The first driver's runtime: how the placement preview names it, and its instances."""
    drivers = package.package.spec.runtime.drivers
    if not drivers:
        return None, []
    ref = drivers[0]
    image_key = f"{ref.image_contract}#{ref.architectures[0]}"
    config = ref.config or {}
    billing = package.package.spec.billing.basis
    if ref.driver == "lambda-container":
        return (
            {
                "kind": "lambda",
                "driver": ref.driver,
                "imageKey": image_key,
                "billing": billing,
                "memoryMb": config.get("memory_mb"),
                "timeoutSeconds": config.get("timeout_seconds"),
            },
            [],
        )
    instances = [str(i) for i in config.get("instance_types") or []]
    return (
        {
            "kind": "endpoint",
            "driver": ref.driver,
            "imageKey": image_key,
            "billing": billing,
            "instanceType": instances[0] if instances else None,
        },
        instances,
    )


@app.get("/models/runtime/packages")
@tracer.capture_method
def list_package_catalog():
    require_permission(MODELS_READ)
    rt = service.runtime()
    installed = {
        p.model.source_key: p for p in service.list_installations(rt) if p.model is not None
    }
    items: list[PackageCatalogEntryResponse] = []
    for pkg in list_shipped_packages(deps.packages()):
        if pkg.package.spec.platform_binding is not None:
            continue  # the platform installs it itself; nobody picks it from a list
        meta = pkg.package.metadata
        variants = pkg.package.spec.variants
        variant = variants[0]
        part = installed.get(package_source_key(meta.model_id, variant))
        installation = None
        if part is not None and part.model is not None:
            m = part.model
            installation = HubCatalogInstallation(
                installation_id=m.installation_id,
                status=m.aggregate_status.value,
                version=m.desired_version,
                upgrade_available=m.desired_version != meta.version,
            )
        serving, instances = _serving(pkg)
        items.append(
            PackageCatalogEntryResponse(
                model_id=meta.model_id,
                version=meta.version,
                name=meta.name,
                description=meta.description,
                capability=str(getattr(meta.capability, "value", meta.capability)),
                license=str(getattr(meta.license, "value", meta.license)),
                license_info=license_info_response(
                    str(getattr(meta.license, "value", meta.license))
                ),
                variant=None if variant == "default" else variant,
                serving=serving,
                instance_type=(serving or {}).get("instanceType"),
                instance_choices=instances,
                installation=installation,
            )
        )
    _prefer_offered(items, rt.offering)
    items.sort(key=lambda i: (i.capability, i.name.lower()))
    return json_response(PackageCatalogResponse(items=items), app=app)

"""IAM-only publish routes — compile source manifests into immutable releases.

``POST /templates/packages/publish`` and ``POST /templates/resources/publish``
are restricted to the IAM service principal (the ``TemplateCatalogSeeder`` / CI),
never JWT users. Each delegates to the shared publish pipeline
(``infra.publisher``) used by deploy-time seeding.

"""

from __future__ import annotations

import base64

import deps
import rbac
from aws_lambda_powertools import Logger
from domain.manifests import (
    StandaloneResourceSource,
    TemplatePackageSource,
    parse_source_manifest,
)
from handler import app, tracer

from models import PublishPackageRequest, PublishResourceRequest
from shared_utilities import json_response, parse_request_body

logger = Logger(child=True)


@app.post("/templates/packages/publish")
@tracer.capture_method
def publish_package():
    """Publish an immutable package release (service principal only)."""
    ctx = rbac.require_iam()
    body = parse_request_body(app, PublishPackageRequest)

    manifest = parse_source_manifest(body.manifest)
    if not isinstance(manifest, TemplatePackageSource):
        raise _wrong_kind("TemplatePackage", manifest)

    available = {ref: set(versions) for ref, versions in body.available_resources.items()}
    release = deps.publisher().publish_package(
        manifest,
        version=body.version,
        available_resources=available,
        release=body.release.to_record(),
        source_commit_sha=body.source_commit_sha,
        readme_markdown=body.readme_markdown,
    )
    rbac.audit(
        "package_published",
        ctx,
        package_id=release.package_id,
        version=release.package_release_version,
    )
    return json_response(release.to_api_response(), status_code=201)


@app.post("/templates/resources/publish")
@tracer.capture_method
def publish_resource():
    """Publish an immutable standalone-resource release (service principal only)."""
    ctx = rbac.require_iam()
    body = parse_request_body(app, PublishResourceRequest)

    manifest = parse_source_manifest(body.manifest)
    if not isinstance(manifest, StandaloneResourceSource):
        raise _wrong_kind("StandaloneResource", manifest)

    resource_body = base64.b64decode(body.body_b64)
    record = deps.publisher().publish_standalone_resource(
        manifest,
        resource_body,
        release=body.release.to_record(),
        readme_markdown=body.readme_markdown,
    )
    rbac.audit(
        "standalone_resource_published",
        ctx,
        standalone_resource_id=record.standalone_resource_id,
        version=record.resource_version,
    )
    return json_response(record.to_api_response(), status_code=201)


def _wrong_kind(expected: str, manifest: object):
    from domain.errors import InvalidManifestError

    return InvalidManifestError(
        f"expected a {expected} manifest, got {type(manifest).__name__}", field="kind"
    )

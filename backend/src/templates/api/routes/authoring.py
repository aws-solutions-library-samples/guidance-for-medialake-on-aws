"""Internal template authoring + SemVer versioning routes.

Tenant/platform-admin authoring plane and immutable SemVer versions:

    POST   /templates                         create a draft (name-unique per tenant+domain)
    PUT    /templates/<template_id>           edit draft body / metadata / variables
    DELETE /templates/<template_id>           soft-delete (platform scope needs templates:admin)
    POST   /templates/<template_id>/versions  freeze the draft into an immutable version
    GET    /templates/<template_id>/versions          list versions (newest-first)
    GET    /templates/<template_id>/versions/<version> get one version body

"""

from __future__ import annotations

from typing import Any

import deps
import rbac
from aws_lambda_powertools import Logger
from domain.errors import (
    ReleaseNotFoundError,
    TemplateNameConflictError,
    TemplateNotFoundError,
)
from domain.import_plan import declared_variable_surface
from domain.models import InternalTemplate, TemplateVersion
from domain.partitions import PLATFORM_TENANT_ID
from domain.semver import Version
from handler import app, tracer

from models import (
    PRESERVE_OPAQUE_KEYS,
    CreateInternalTemplateRequest,
    PublishVersionRequest,
    UpdateInternalTemplateRequest,
)
from shared_utilities import (
    json_response,
    new_prefixed_id,
    no_content_response,
    paginated_response,
    parse_request_body,
    slugify,
    utc_iso,
)

logger = Logger(child=True)


def _load_visible(template_id: str, ctx) -> tuple[str, InternalTemplate]:
    """Resolve a non-deleted template visible to the caller, else raise 404.

    Returns ``(owner_tenant_id, template)``. Visibility is the three-partition
    union — the caller's own partition, ``PLATFORM`` (readable across the
    deployment) and ``SYSTEM`` (the shipped library, world-readable). A template
    belonging to another tenant is not merely refused, it is unreachable by key
    shape, so there is no cross-tenant existence to leak.
    """
    resolved = deps.repo().resolve_internal_template(template_id, tenant_id=ctx.tenant_id)
    if resolved is None or resolved[1].is_deleted:
        raise TemplateNotFoundError(f"internal template {template_id} not found")
    return resolved


def _load_writable(template_id: str, ctx) -> tuple[str, InternalTemplate]:
    """Load a non-deleted template the caller may mutate, else raise 404/403."""
    owner_tenant_id, template = _load_visible(template_id, ctx)
    rbac.require_partition_write(owner_tenant_id, ctx)
    return owner_tenant_id, template


def _version_response(record: Any) -> dict[str, Any]:
    """One template version, with the DERIVED variable surface.

    ``TemplateVersion.to_api_response`` already turns the stored name-keyed map into a
    list, so the API's camelCasing cannot rewrite an author's ``pipeline_name`` into
    ``pipelineName``. This adds the other half: ``required`` as the planner derives it
    (:func:`domain.manifests.effective_required`), not as the field happens to be stored.
    A no-default variable is required, and reporting it "Optional" here while an import
    of the same version parks is one row with two answers.
    """
    data = record.to_api_response()
    variables, _warnings = declared_variable_surface(
        record.variables, declared_by=record.template_id
    )
    data["variables"] = [v.to_api_response() for v in variables]
    return data


def _highest_published(versions: list[TemplateVersion]) -> Version | None:
    """The highest published version, by SemVer order rather than write order."""
    parsed: list[Version] = []
    for record in versions:
        try:
            parsed.append(Version.parse(record.version))
        except Exception:  # pragma: no cover — stored versions are always valid
            continue
    return max(parsed) if parsed else None


def _utc_today_instant() -> str:
    """The release date for an in-app publish: today, widened to the API instant."""
    from datetime import UTC, datetime

    return datetime.now(UTC).strftime("%Y-%m-%dT00:00:00Z")


def _predecessor(versions: list[TemplateVersion], new_version: Version) -> Version | None:
    """The highest published version *below* ``new_version`` — what this release supersedes.

    Not the overall highest: publishing ``1.2.1`` after ``2.0.0`` exists is a fix to
    the 1.x line, and comparing it with ``2.0.0`` would call it breaking.
    """
    lower: list[Version] = []
    for record in versions:
        try:
            v = Version.parse(record.version)
        except Exception:  # pragma: no cover — stored versions are always valid
            continue
        if v < new_version:
            lower.append(v)
    return max(lower) if lower else None


def _derive_change_kind(predecessor: Version | None, new_version: Version) -> str:
    """``change_kind`` from the delta to the version this one supersedes (the G9 rule)."""
    if predecessor is None:
        return "feature"
    if new_version.major != predecessor.major:
        return "breaking"
    if new_version.minor != predecessor.minor:
        return "feature"
    return "fix"


def _derive_is_breaking(highest: Version | None, new_version: Version) -> bool:
    """A MAJOR bump over the highest published version is breaking.

    Compared against the highest version rather than the most recently written one,
    because those are not the same thing: publishing ``1.1.0`` as a back-port after
    ``2.0.0`` exists is a patch to an older line, not a breaking change, and it
    would be flagged breaking by any rule that reads "the last one published".

    The flag is always **derived**, never accepted from the caller — a
    caller-supplied breaking flag is a claim, and the version number is already the
    evidence.
    """
    if highest is None:
        return False  # first version breaks nothing
    return new_version.major > highest.major


@app.post("/templates")
@tracer.capture_method
def create_internal_template():
    """Create an internal template draft for exactly one domain."""
    ctx = rbac.require_permission("templates:create")
    body = parse_request_body(app, CreateInternalTemplateRequest)

    # The requested scope selects the *partition*; it is never written as a
    # field. ``require_partition_write`` is what enforces templates:admin
    # for the platform partition.
    owner_tenant_id = PLATFORM_TENANT_ID if body.scope == "platform" else ctx.tenant_id
    rbac.require_partition_write(owner_tenant_id, ctx)

    repo = deps.repo()
    if repo.find_internal_template_by_name(owner_tenant_id, body.domain.value, body.name):
        raise TemplateNameConflictError(
            f"template name {body.name!r} already exists in {body.domain.value} scope"
        )

    now = utc_iso()
    template = InternalTemplate(
        template_id=new_prefixed_id("tmpl"),
        name=body.name,
        slug=slugify(body.name),
        description=body.description,
        domain=body.domain,
        category=body.category,
        tags=body.tags,
        owner_tenant_id=owner_tenant_id,
        # Who authored it, as opposed to which partition governs it. For a
        # platform-scope draft these differ and the partition cannot recover the
        # authoring tenant, so it is recorded here or it is lost.
        authoring_tenant_id=ctx.tenant_id,
        draft_present=True,
        created_at=now,
        created_by=ctx.user_id,
        updated_at=now,
        updated_by=ctx.user_id,
    )
    repo.put_internal_template(owner_tenant_id, template)
    repo.put_draft(
        owner_tenant_id,
        template.template_id,
        {"body": {}, "variables": {}, "node_requirements": []},
    )
    rbac.audit(
        "internal_template_created",
        ctx,
        template_id=template.template_id,
        scope=body.scope,
        authoring_tenant_id=ctx.tenant_id,
    )
    return json_response(template.to_api_response(), status_code=201)


@app.put("/templates/<template_id>")
@tracer.capture_method
def update_internal_template(template_id: str):
    """Update draft body/metadata, variables, and node requirements."""
    ctx = rbac.require_permission("templates:update")
    owner_tenant_id, _ = _load_writable(template_id, ctx)
    body = parse_request_body(app, UpdateInternalTemplateRequest)
    repo = deps.repo()

    changes: dict = {"updated_at": utc_iso(), "updated_by": ctx.user_id}
    if body.name is not None:
        changes["name"] = body.name
        changes["slug"] = slugify(body.name)
    if body.description is not None:
        changes["description"] = body.description
    if body.category is not None:
        changes["category"] = body.category
    if body.tags is not None:
        changes["tags"] = body.tags
    updated = repo.update_internal_template(owner_tenant_id, template_id, changes)

    # The draft is the *only* mutable copy. Editing it never reaches a
    # published version: publishing copies the draft into an immutable version
    # record and a separate S3 body key, so there is no shared mutable state for an
    # edit to reach backwards into.
    draft = repo.get_draft(owner_tenant_id, template_id) or {}
    if body.body is not None:
        draft["body"] = body.body
    if body.variables is not None:
        # Stored normalized, with the map key stamped as ``name`` — the draft is
        # snapshotted verbatim at publish, so a declaration that is ambiguous here
        # stays ambiguous in the immutable version forever.
        draft["variables"] = {
            name: {"name": name, **decl.model_dump(mode="json", exclude_none=True)}
            for name, decl in body.variables.items()
        }
    if body.node_requirements is not None:
        draft["node_requirements"] = [
            req.model_dump(mode="json", exclude_none=True) for req in body.node_requirements
        ]
    repo.put_draft(owner_tenant_id, template_id, draft)

    rbac.audit("internal_template_updated", ctx, template_id=template_id)
    return json_response(updated.to_api_response())


@app.delete("/templates/<template_id>")
@tracer.capture_method
def delete_internal_template(template_id: str):
    """Retire an internal template — out of circulation, retained for audit.

    The record and every published version survive, so an import already made from
    it still resolves to its exact source version. What changes is reachability:
    the projector drops it from browse, ``_load_visible`` turns every read into a
    404, and ``plan_loader`` refuses to import it — one flag, three enforcement
    points, none of which needs to know about the others.
    """
    ctx = rbac.require_permission("templates:delete")
    owner_tenant_id, _ = _load_writable(template_id, ctx)
    deleted_at = utc_iso()
    deps.repo().soft_delete_internal_template(
        owner_tenant_id, template_id, actor=ctx.user_id, at=deleted_at
    )
    rbac.audit("internal_template_deleted", ctx, template_id=template_id, deleted_at=deleted_at)
    return no_content_response()


@app.post("/templates/<template_id>/versions")
@tracer.capture_method
def create_template_version(template_id: str):
    """Freeze the draft into an immutable SemVer version."""
    ctx = rbac.require_permission("templates:update")
    owner_tenant_id, template = _load_writable(template_id, ctx)
    body = parse_request_body(app, PublishVersionRequest)

    new_version = Version.parse(body.version)  # TEMPLATE-004 on malformed

    repo = deps.repo()
    existing_versions = repo.list_template_versions(owner_tenant_id, template_id)
    highest = _highest_published(existing_versions)
    is_breaking = _derive_is_breaking(highest, new_version)

    draft = repo.get_draft(owner_tenant_id, template_id) or {}
    store = deps.artifact_store()
    body_key = store.internal_body_key(owner_tenant_id, template_id, str(new_version))
    store.put_json(body_key, draft.get("body", {}))

    version = TemplateVersion(
        template_id=template_id,
        version=str(new_version),
        domain=template.domain,
        body_s3_key=body_key,
        variables=draft.get("variables", {}),
        node_requirements=draft.get("node_requirements", []),
        dependencies=draft.get("dependencies", []),
        is_breaking=is_breaking,
        release_notes=body.release_notes,
        released_at=_utc_today_instant(),
        change_kind=_derive_change_kind(_predecessor(existing_versions, new_version), new_version),
        created_by=ctx.user_id,
        created_at=utc_iso(),
    )
    repo.put_template_version(owner_tenant_id, version)  # conditional → TEMPLATE-019

    # ``latest`` means highest, not most-recently-written. Writing the new version
    # unconditionally walks the pointer *backwards* whenever an older line is
    # patched after a newer one ships — and everything downstream that asks "is my
    # import current?" then compares against a version that is not the newest.
    latest = str(max(new_version, highest)) if highest else str(new_version)
    repo.update_internal_template(
        owner_tenant_id,
        template_id,
        {
            "current_version": latest,
            "latest_version": latest,
            "updated_at": utc_iso(),
            "updated_by": ctx.user_id,
        },
    )
    rbac.audit(
        "internal_template_version_published",
        ctx,
        template_id=template_id,
        version=str(new_version),
        is_breaking=is_breaking,
    )
    return json_response(
        _version_response(version), status_code=201, preserve_keys=PRESERVE_OPAQUE_KEYS
    )


@app.get("/templates/<template_id>/versions")
@tracer.capture_method
def list_template_versions(template_id: str):
    """List a template's versions newest-first with change summary + breaking flag."""
    ctx = rbac.require_permission("templates:read")
    owner_tenant_id, _ = _load_visible(template_id, ctx)
    versions = deps.repo().list_template_versions(owner_tenant_id, template_id)
    items = [_version_response(v) for v in versions]
    return paginated_response(
        items=items,
        next_cursor=None,
        has_more=False,
        page_size=len(items),
        preserve_keys=PRESERVE_OPAQUE_KEYS,
    )


@app.get("/templates/<template_id>/versions/<version>")
@tracer.capture_method
def get_template_version(template_id: str, version: str):
    """Return a single internal template version body (TEMPLATE-002 if absent)."""
    ctx = rbac.require_permission("templates:read")
    owner_tenant_id, _ = _load_visible(template_id, ctx)
    record = deps.repo().get_template_version(owner_tenant_id, template_id, version)
    if record is None:
        raise ReleaseNotFoundError(f"version {version} of template {template_id} not found")
    return json_response(_version_response(record), preserve_keys=PRESERVE_OPAQUE_KEYS)

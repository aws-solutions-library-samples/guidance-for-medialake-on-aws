"""Catalog browse, search, and discovery routes (OpenSearch read + DDB hydrate).

Browse lists come from the ``ml-templates`` read model with cursor pagination and
per-requesting-tenant visibility filtering; detail reads hydrate canonical
records from DynamoDB and re-check tenant visibility so a hidden entry is excluded.
Missing releases raise ``TEMPLATE-002``.

    GET /templates/packages
    GET /templates/packages/<package_id>
    GET /templates/packages/<package_id>/releases/<version>
    GET /templates/packages/<package_id>/dependencies
    GET /templates/resources
    GET /templates/resources/<resource_id>/releases/<version>
    GET /templates/resources/<resource_id>/releases/<version>/body
    GET /templates
    GET /templates/categories

"""

from __future__ import annotations

import deps
import rbac
from aws_lambda_powertools import Logger
from domain.availability import (
    EntryState,
    entry_state_for_release,
    entry_state_from_root,
    entry_visible_to_tenant,
    evaluate,
    resolve_importability,
)
from domain.errors import ReleaseNotFoundError, TemplateNotFoundError
from domain.import_plan import PlanResourceInput, declared_variable_surface, variable_surface
from domain.lineage import entry_key, entry_ref_for_doc
from domain.manifests import decode_resource_body
from handler import app, tracer
from infra.degraded_listing import list_degraded_multi
from infra.environment import request_env
from opensearchpy.exceptions import OpenSearchException

from models import CatalogQuery
from shared_utilities import json_response, paginated_response

logger = Logger(child=True)


def _query_params() -> dict:
    return app.current_event.query_string_parameters or {}


def _catalog_query() -> CatalogQuery:
    """Validate the request into the one accepted listing shape.

    Replaces three routes' worth of hand-rolled query-string parsing, which
    spelled the same facet differently per route (``resource_kind`` here, ``kind``
    there) — the drift the closed axis enum exists to stop.
    """
    return CatalogQuery.from_query_string(app.current_event.query_string_parameters)


#: The external catalog: packages and standalone resources as
#: one list, with ``content_type`` distinguishing them as a facet rather than as a
#: second route or a tab. Internal templates are out of the browse list for V1 and
#: arrive later through the reserved ``origin`` axis, which is why this is a tuple
#: rather than a hardcoded pair of terms.
EXTERNAL_CATALOG_DOC_TYPES: tuple[str, ...] = ("package", "resource")


def _is_narrowed(query: CatalogQuery) -> bool:
    """Whether this listing is narrower than the tenant's whole visible catalog."""
    return bool(query.q or query.facets)


def _stamp_imported(items: list[dict], tenant_id: str) -> list[dict]:
    """Stamp each row with the tenant's standing relationship to that entry.

    **One bounded batch read keyed by the entry ids on this page**. The two
    alternatives are both wrong in ways that do not announce themselves:

    * A join over the tenant's import jobs is unbounded and, worse, is wrong for every
      provisioned tenant — hydration jobs always exist, so half the catalog would come
      back marked.
    * Projecting jobs into the browse index would put a mutable per-tenant fact into a
      shared index, and then the badge would be as stale as the projector's lag.

    An absent aggregate is ``imported: false`` — we asked, and the answer is no. A row
    the server could **not** ask about carries no ``imported`` key at all: an
    unrecognised doc type, the degraded listing (which issues no imports read), or a
    failed read. The frontend reads that absence as "not answered", and keeping the two
    distinct is what stops a failed lookup from rendering as a confident "you do not
    have this".
    """
    keyed = [(item, entry_ref_for_doc(item)) for item in items]
    lookups = [ref for _, ref in keyed if ref is not None]
    if not lookups:
        return items

    try:
        aggregates = deps.installations_repo().installations_for(tenant_id, lookups)
    except Exception:  # noqa: BLE001 — a badge must not be able to take down browse
        # This read introduced the catalog's only dependency on the imports table. A
        # badge is a convenience and the catalog is the product, so an imports-table
        # problem costs the marking and nothing else — the same trade the degraded
        # listing makes with the search projection.
        logger.warning(
            "Could not resolve imported state for this page; serving it unmarked",
            extra={"tenant_id": tenant_id, "entries": len(lookups)},
            exc_info=True,
        )
        return items

    for item, ref in keyed:
        if ref is None:
            continue
        aggregate = aggregates.get(entry_key(*ref))
        item["imported"] = aggregate.installed if aggregate else False
        if aggregate is not None:
            # The path to the live resources: which destinations they live in, and the
            # job whose row-by-row table enumerates them. The runtime ids themselves
            # stay off the listing — up to 100 entries × up to 100 ids, to render one
            # badge.
            item["imported_entry"] = aggregate.to_badge()
    return items


def _listing(doc_types: tuple[str, ...], ctx) -> dict:
    """Run one catalog listing, degrading to a base-table read if search is down."""
    query = _catalog_query()
    search = deps.search()
    try:
        items, cursor, facets, total = search.search_catalog(
            doc_types=doc_types, query=query, requesting_tenant_id=ctx.tenant_id
        )
        # Only pay for the second count when the listing is actually narrowed —
        # unnarrowed, the matched count *is* the unfiltered total, and asking
        # twice would report the same number from two round trips.
        unfiltered_total = (
            search.count_visible(doc_types=doc_types, requesting_tenant_id=ctx.tenant_id)
            if _is_narrowed(query)
            else total
        )
    except OpenSearchException:
        # The single declared degraded path. Same partition union and
        # the same availability specification — degradation costs features, not
        # visibility — and the response names what was withdrawn.
        #
        # `exception` not `warning`: this used to log the message alone, so a
        # permanently degraded environment gave no clue WHY. Diagnosing it meant
        # reaching a VPC-only, FGAC-gated domain from outside, which is not
        # possible — the stack trace is the only evidence there is, and dropping
        # it turned a five-minute answer into an investigation.
        logger.exception(
            "Search projection unavailable — serving degraded listing",
            extra={"doc_types": list(doc_types), "tenant_id": ctx.tenant_id},
        )
        page = list_degraded_multi(
            deps.repo(),
            doc_types=doc_types,
            tenant_id=ctx.tenant_id,
            page_size=query.page_size,
            cursor=query.cursor,
        )
        return paginated_response(
            items=page.items,
            next_cursor=page.cursor,
            has_more=page.cursor is not None,
            page_size=query.page_size,
            summary=page.to_summary(),
        )

    return paginated_response(
        items=_stamp_imported(items, ctx.tenant_id),
        next_cursor=cursor,
        has_more=cursor is not None,
        page_size=query.page_size,
        summary={
            "facets": facets,
            "sort": query.sort.value,
            # The primary path is never degraded; a later change flips this and names
            # what was withdrawn. Always present so the UI reads one shape.
            "degraded": False,
            # Both counts are server-derived: the surface renders
            # "N of TOTAL · filtered from UNFILTERED" and computes neither.
            "total": total,
            "unfiltered_total": unfiltered_total,
        },
        # Facet axis names must be byte-identical between the query string, the
        # projection, the i18n keys and the frontend query builder.
        # Case-converting them here would emit `contentType` against a
        # `content_type` query parameter — the exact drift the closed enum exists
        # to prevent.
        preserve_keys=frozenset({"facets"}),
    )


# ---------------------------------------------------------------------------
# Browse lists (OpenSearch)
# ---------------------------------------------------------------------------


@app.get("/templates/catalog")
@tracer.capture_method
def list_catalog():
    """The external catalog as **one list** — packages and resources together.

    ``content_type`` is a facet on this listing, not a route: the catalog is one
    list and puts the package/resource distinction in the rail with the other
    axes. Splitting it back into two endpoints would make the ``content_type``
    counts degenerate (each endpoint can only ever report its own type) and would
    give the surface two cursors to reconcile.
    """
    ctx = rbac.require_permission("templates:list")
    return _listing(EXTERNAL_CATALOG_DOC_TYPES, ctx)


@app.get("/templates/packages")
@tracer.capture_method
def list_packages():
    """Paginated, faceted, full-text package browse from the read model."""
    ctx = rbac.require_permission("templates:list")
    return _listing(("package",), ctx)


@app.get("/templates/resources")
@tracer.capture_method
def list_resources():
    """List standalone resources filterable by kind and tags."""
    ctx = rbac.require_permission("templates:list")
    return _listing(("resource",), ctx)


@app.get("/templates")
@tracer.capture_method
def list_internal_templates():
    """List internal templates visible to the tenant (own + platform scope)."""
    ctx = rbac.require_permission("templates:list")
    return _listing(("internal_template",), ctx)


@app.get("/templates/categories")
@tracer.capture_method
def list_categories():
    """Return the category hierarchy with counts across all doc types."""
    rbac.require_permission("templates:list")
    counts = deps.search().count_by_category()
    items = [{"category": name, "count": count} for name, count in sorted(counts.items())]
    return json_response({"categories": items})


# ---------------------------------------------------------------------------
# Eligibility — computed on the server, never in the client
# ---------------------------------------------------------------------------


def _release_summaries(releases: list) -> list[dict]:
    """Version-picker rows: newest first, no artifact keys.

    Newest-first is the order the picker needs and sorting it here keeps the
    client from inventing a SemVer comparison. Only the fields the picker shows
    are returned — a release's full contents are a separate, addressable read, and
    embedding every release's resolved resources would make a package's root read
    grow with its history.
    """
    rows = [
        {
            "version": getattr(r, "package_release_version", None)
            or getattr(r, "resource_version", ""),
            # Provenance: from release.yaml, one vocabulary across families.
            "releasedAt": getattr(r, "released_at", ""),
            "releaseNotes": getattr(r, "release_notes", ""),
            "changeKind": getattr(r, "change_kind", ""),
            "breaking": bool(getattr(r, "breaking", False)),
            "publicationState": getattr(r, "publication_state", "published"),
        }
        for r in releases
    ]
    return sorted(rows, key=lambda row: _version_key(row["version"]), reverse=True)


def _version_key(version: str) -> tuple[int, ...]:
    """SemVer-ish sort key. Lexicographic ordering puts 1.10.0 before 1.9.0."""
    parts: list[int] = []
    for chunk in str(version).split("."):
        digits = "".join(c for c in chunk if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _imported_block(plane: str, entry_id: str, tenant_id: str) -> dict:
    """The entry's import record for this tenant, or the "none" answer.

    On the **root** read only, because the fact is per entry rather than per release
    and the detail page reads the root. Putting it on the release read as well would
    mean two reads answering one question, and one of them would eventually be asked
    about a version the tenant never imported and answer about a version they did.
    """
    aggregate = deps.installations_repo().get_installation(tenant_id, plane, entry_id)
    if aggregate is None:
        return {"imported": False}
    return aggregate.to_badge()


def _eligibility(
    state: EntryState, tenant_id: str, importability_state: str = "importable"
) -> dict:
    """The tenant's import eligibility for an entry, from the availability specification.

    The **`import` verb**, not `detail`: detail visibility is already settled by
    the 404 above this call, and the question the surface asks is "can this be
    imported here". The gate name and the reason are both returned because the
    name is what the UI can label and translate, while the reason carries the
    specifics (which region, which capability) that make the refusal actionable.

    The client renders this verbatim. A second implementation in TypeScript would
    be a copy of the gate list that drifts, and its failure mode is a page that
    offers an import the server will refuse.
    """
    decision = evaluate("import", state, request_env(tenant_id))
    governed = resolve_importability(decision, importability_state)
    return {
        "importable": governed.clean,
        # Whether an import would be *accepted*, which is not the same as clean: a
        # `warning_only` entry is importable-with-a-gap, and a banner that showed it as
        # ineligible would withhold an action the server will happily take.
        "proceeds": governed.proceeds,
        "outcome": governed.resolution,
        "gate": governed.gate,
        "reason": governed.reason,
    }


# ---------------------------------------------------------------------------
# Detail reads (DynamoDB hydrate + visibility re-check)
# ---------------------------------------------------------------------------


@app.get("/templates/packages/<package_id>")
@tracer.capture_method
def get_package(package_id: str):
    """Return a package root, excluded if not available to the tenant."""
    ctx = rbac.require_permission("templates:read")
    repo = deps.repo()
    package = repo.get_package(package_id)
    if package is None or not entry_visible_to_tenant(package, ctx.tenant_id):
        raise TemplateNotFoundError(f"package {package_id} not found")

    data = package.to_api_response()
    data["eligibility"] = _eligibility(entry_state_from_root(package), ctx.tenant_id)
    imported = _imported_block("package", package_id, ctx.tenant_id)
    # `imported` is duplicated out of the block so the badge reads **one** field name
    # on both the listing and the detail read. Two names for the same boolean is how a
    # badge ends up working on one surface and silently not on the other.
    data["imported"] = imported["imported"]
    data["imported_entry"] = imported
    # The release list is what the detail page's version picker offers; without it
    # the surface can only ever show `latest_release_version` and the version
    # history has nowhere to come from.
    data["releases"] = _release_summaries(repo.list_package_releases(package_id))
    return json_response(data)


@app.get("/templates/resources/<resource_id>")
@tracer.capture_method
def get_standalone_resource(resource_id: str):
    """Return a standalone resource root — the equivalent single-resource view.

    A resource referenced by a package is reachable as its own catalog entry, and
    the catalog lists resources alongside packages, so the root read has to exist
    for both. It did not.
    """
    ctx = rbac.require_permission("templates:read")
    repo = deps.repo()
    root = repo.get_standalone_root(resource_id)
    if root is None or not entry_visible_to_tenant(root, ctx.tenant_id):
        raise TemplateNotFoundError(f"resource {resource_id} not found")

    data = root.to_api_response()
    data["eligibility"] = _eligibility(entry_state_from_root(root), ctx.tenant_id)
    imported = _imported_block("resource", resource_id, ctx.tenant_id)
    data["imported"] = imported["imported"]
    data["imported_entry"] = imported
    data["releases"] = _release_summaries(repo.list_standalone_releases(resource_id))
    return json_response(data)


def _referenced_resources(repo, release) -> list[PlanResourceInput]:
    """The referenced standalone releases, as planner inputs.

    Read off the RESOURCE, never off the package's reference to it: variable
    declarations are a property of what the resource *is*, and the package carries
    only the pointer. Mirrors what the import plan loader does for the same release.

    A reference whose release is absent is skipped rather than raised: this is a
    read of a whole record, and losing the entire detail page over one dangling ref
    tells the user less than showing the rest. The dangling ref is still visible in
    the resolved-resources card, and an import of the same release fails loudly.
    """
    inputs: list[PlanResourceInput] = []
    for resolved in release.resolved_resources:
        record = repo.get_standalone_release(
            resolved.standalone_resource_id, resolved.resource_version
        )
        if record is None:
            logger.warning(
                "package release references a missing standalone release",
                extra={
                    "resource_ref": resolved.standalone_resource_id,
                    "resource_version": resolved.resource_version,
                },
            )
            continue
        inputs.append(
            PlanResourceInput(
                resource_logical_id=resolved.resource_logical_id,
                kind=str(resolved.kind),
                source_resource_id=resolved.standalone_resource_id,
                resolved_version=resolved.resource_version,
                declared_version_range=resolved.declared_version_range,
                variant=record.variant,
                variables=record.variables,
            )
        )
    return inputs


@app.get("/templates/packages/<package_id>/releases/<version>")
@tracer.capture_method
def get_package_release(package_id: str, version: str):
    """Return resolved refs, edges, node requirements, and availability."""
    ctx = rbac.require_permission("templates:read")
    repo = deps.repo()
    package = repo.get_package(package_id)
    if package is None or not entry_visible_to_tenant(package, ctx.tenant_id):
        raise TemplateNotFoundError(f"package {package_id} not found")
    release = repo.get_package_release(package_id, version)
    if release is None:
        raise ReleaseNotFoundError(f"release {version} of package {package_id} not found")

    data = release.to_api_response()
    data["dependency_edges"] = repo.list_dependency_edges(package_id, version)
    # A package declares no variables of its own — only refs — so serving the release
    # record verbatim reported an empty variable surface for every suite ever
    # published. Read live off the referenced releases, which is where the
    # declarations live and what an import will read: a pipeline that turns three
    # values into REQUIRED, default-less variables must be visible as three questions
    # on the detail page, not only after a preview.
    variables, variable_warnings = variable_surface(_referenced_resources(repo, release))
    data["variables"] = [v.to_api_response() for v in variables]
    if variable_warnings:
        # A conflict here is a publishing defect in the package (two resources
        # declaring one name incompatibly). Surfaced rather than swallowed, on the
        # same field name the preview uses.
        data["warnings"] = list(variable_warnings)
    data["tenant_availability"] = package.tenant_availability.model_dump(mode="json")
    data["availability_state"] = package.availability_state
    # Composed from both records: targeting lives on the root, environment
    # requirements on the release. Either alone answers the wrong question.
    data["eligibility"] = _eligibility(
        entry_state_for_release(package, release),
        ctx.tenant_id,
        release.importability_state,
    )
    data["name"] = package.name
    data["description"] = package.description
    return json_response(data)


@app.get("/templates/packages/<package_id>/dependencies")
@tracer.capture_method
def get_package_dependencies(package_id: str):
    """Return the dependency graph for a package release (latest or ?version=)."""
    ctx = rbac.require_permission("templates:read")
    repo = deps.repo()
    package = repo.get_package(package_id)
    if package is None or not entry_visible_to_tenant(package, ctx.tenant_id):
        raise TemplateNotFoundError(f"package {package_id} not found")
    version = _query_params().get("version") or package.latest_release_version
    if not version:
        raise ReleaseNotFoundError(f"package {package_id} has no published release")
    edges = repo.list_dependency_edges(package_id, version)
    return json_response({"package_id": package_id, "version": version, "edges": edges})


@app.get("/templates/resources/<resource_id>/releases/<version>")
@tracer.capture_method
def get_resource_release(resource_id: str, version: str):
    """Return a standalone resource release, excluded if not available."""
    ctx = rbac.require_permission("templates:read")
    repo = deps.repo()
    root = repo.get_standalone_root(resource_id)
    if root is None or not entry_visible_to_tenant(root, ctx.tenant_id):
        raise TemplateNotFoundError(f"resource {resource_id} not found")
    record = repo.get_standalone_release(resource_id, version)
    if record is None:
        raise ReleaseNotFoundError(f"release {version} of resource {resource_id} not found")

    data = record.to_api_response()
    # The DERIVED surface, not the stored `required` field — see
    # `declared_variable_surface`. The package read next door already served derived
    # requiredness, so leaving this one raw meant the same declaration read "Required"
    # through a suite and "Optional" on its own page.
    variables, variable_warnings = declared_variable_surface(
        record.variables, declared_by=resource_id
    )
    data["variables"] = [v.to_api_response() for v in variables]
    if variable_warnings:
        data["warnings"] = list(variable_warnings)
    data["eligibility"] = _eligibility(entry_state_for_release(root, record), ctx.tenant_id)
    return json_response(data)


@app.get("/templates/resources/<resource_id>/releases/<version>/body")
@tracer.capture_method
def get_resource_release_body(resource_id: str, version: str):
    """Return a release's authored document body, inline.

    Every other release read serves the body's S3 **key**, which is unusable to
    any caller outside this service: the artifacts bucket is not cross-domain
    readable and must not become so. So a consumer that has to compare shipped
    content against what a tenant is actually running — the entity-views drift
    diff — had no way to obtain the content at all. The metadata read names the
    key; the import *preview* returns a plan whose ``PlannedResource`` rows carry
    version coordinates and no body; only the import task, inside this service,
    ever dereferences it.

    The body is a **sub-resource** rather than a mode flag on the release read for
    two reasons: a published body is immutable and therefore cacheable on terms
    the mutable catalog metadata around it cannot share, and the browse UI that
    reads that metadata should not pay for a payload it never renders.

    Visibility is the release read's gate exactly, so an entry this tenant cannot
    see is not-found here too, with the same non-disclosure shape.
    Decoding goes through :func:`decode_resource_body` — the one decoder — so this
    route and the import task cannot disagree about what a body IS: a JSON body
    returns a structure, a ``text/markdown`` prompt body returns a string.
    """
    ctx = rbac.require_permission("templates:read")
    repo = deps.repo()
    root = repo.get_standalone_root(resource_id)
    if root is None or not entry_visible_to_tenant(root, ctx.tenant_id):
        raise TemplateNotFoundError(f"resource {resource_id} not found")
    record = repo.get_standalone_release(resource_id, version)
    if record is None:
        raise ReleaseNotFoundError(f"release {version} of resource {resource_id} not found")
    if not record.snapshot_s3_key:
        # No stored snapshot. Not-found rather than a 200 carrying ``null``: a
        # differ reading a null body would render "the upstream release is empty"
        # and invite a user to adopt nothing over their own work.
        raise ReleaseNotFoundError(
            f"release {version} of resource {resource_id} has no stored body"
        )

    body = decode_resource_body(
        deps.artifact_store().get_bytes(record.snapshot_s3_key), record.content_type or None
    )
    return json_response(
        {
            "standalone_resource_id": resource_id,
            "resource_version": version,
            "content_type": record.content_type,
            "checksum_sha256": record.checksum_sha256,
            "body": body,
        },
        # The body is an AUTHORED document: its keys ARE the content. Case-
        # converting them would silently rewrite the very thing the caller asked
        # for, and a differ would then report every key as changed.
        preserve_keys=frozenset({"body"}),
    )

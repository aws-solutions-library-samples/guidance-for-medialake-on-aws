"""Shared design-time catalog resolution for pipeline save/validate routes.

Single choke point through which POST /pipelines, PATCH /pipelines/{id},
and POST /pipelines/validate resolve node truth from the live Nodes
catalog (catalog-driven deploy).

Fail-closed: an unreachable catalog raises ``CircuitBreakerOpenError``
(503 SERVICE_UNAVAILABLE via the shared exception handlers) — a pipeline
is never saved or validated without catalog truth.

"""

from __future__ import annotations

from aws_lambda_powertools import Logger

from shared_utilities.exceptions import CircuitBreakerOpenError

logger = Logger(child=True)

__all__ = ["resolve_catalog_definitions", "resolve_node_version_ranges"]


def resolve_catalog_definitions(
    node_types: set[str],
    node_versions: dict[str, str] | None = None,
) -> tuple[dict, set[str]]:
    """Resolve node definitions from the Nodes catalog (fail closed).

    Returns ``(definitions, known_node_types)`` for
    ``domain.validation.validate_pipeline_configuration``.

    Raises:
        CircuitBreakerOpenError: When the catalog is unreachable, so the
            request fails closed with 503 instead of silently passing.
    """
    from infra.catalog_client import (  # noqa: PLC0415 — lazy import (test seams)
        CatalogUnavailableError,
        resolve_definitions_for_validation,
    )

    try:
        return resolve_definitions_for_validation(node_types, node_versions)
    except CatalogUnavailableError as exc:
        logger.error(
            "Nodes catalog unreachable during pipeline save/validate",
            extra={"error": str(exc), "node_types": sorted(node_types)},
        )
        raise CircuitBreakerOpenError("nodes-catalog") from exc


def pin_node_versions(nodes: list, definitions: dict) -> None:
    """Pin each node's as-ran version from the resolved catalog definitions.

    Mutates ``nodes`` in place, filling ``version`` ONLY where the author left
    it empty — an explicitly requested version is never overridden.

    Why this exists (as-ran versioning): only the canvas sends a version
    (as ``__version``), so every programmatic author — agents, templates, the
    API directly — persisted ``version: null``. That leaves the deployed
    definition unpinned, and it also dead-ended the canvas, whose node-settings
    dialog requires a version and therefore refused to open for any node in
    such a pipeline (found live). The version comes from the same catalog
    answer the graph was just validated against, so it can never disagree with
    the definition used for validation.
    """
    for node in nodes:
        if getattr(node, "version", None):
            continue
        resolved = definitions.get(node.node_type) or {}
        pinned = resolved.get("version") or resolved.get("latest_version")
        if pinned:
            node.version = str(pinned)


def _retired_pin_error(catalog, nodes: list, node_type: str) -> str | None:
    """PIPE_036 text when ``node_type``'s range failed because its pinned version is retired.

    Every version a range admits can be retired (``collect-entities ~1.1.2`` once 1.1.x
    is), which would otherwise surface as a bare "no version satisfies" error. Naming
    the replacement tells the author what to change. Best effort: any lookup failure
    falls back to the generic error.
    """
    from domain.validation import retired_pin_message  # noqa: PLC0415

    for node in nodes:
        version = getattr(node, "version", None)
        if node.node_type != node_type or not version:
            continue
        try:
            record = catalog.get_node(node_type, version)
        except Exception:  # noqa: BLE001 — fall back to the generic error
            return None
        if not isinstance(record, dict):
            continue
        replaced_by = record.get("replaced_by")
        if record.get("deprecated") and replaced_by:
            return retired_pin_message(
                node_type,
                version,
                replaced_by,
                record.get("deprecation_message") or "",
                getattr(node, "alias", "") or "",
            )
        return None
    return None


def resolve_node_version_ranges(nodes: list, *, retain_pins: bool = False) -> dict[str, str]:
    """Resolve each node type's ``version_range`` against the catalog and pin it.

    ``retain_pins`` (the update path): the versions the body already pins stay
    candidates even when the catalog has since deprecated them — editing a pipeline
    must not fail because a version it already runs was retired. Create/import
    leaves it off: nothing new starts on a deprecated version.

    For every node: a missing ``version_range`` defaults to ``~<version>`` when a
    version is given (hand-placed canvas nodes keep taking patches) or is left
    unresolved when neither is given (the legacy path — ``pin_node_versions`` then
    pins the catalog's latest). All instances of a node type resolve together, so a
    pipeline never mixes versions of one type by construction.

    Raises ``BadRequestError`` (400) in the routes' ``[{"code", "message"}]`` shape:
    ``PIPE_NODE_RANGE_UNRESOLVABLE`` names the node type, the range and what the
    catalog has; ``PIPE_NODE_RANGE_MIXED`` names the conflicting ranges.
    """
    from aws_lambda_powertools.event_handler.exceptions import BadRequestError  # noqa: PLC0415
    from domain.node_ranges import (  # noqa: PLC0415 — lazy import (test seams)
        MixedRangeError,
        UnresolvableNodeRangeError,
        default_range_for,
        resolve_node_ranges,
        validate_range,
    )
    from infra.catalog_client import (  # noqa: PLC0415
        CatalogUnavailableError,
        NodeNotFoundError,
        get_catalog_client,
    )

    def _invalid(node_type: str, exc: ValueError) -> BadRequestError:
        return BadRequestError(
            str(
                [
                    {
                        "code": "PIPE_NODE_RANGE_INVALID",
                        "message": f"node type {node_type!r}: {exc}",
                    }
                ]
            )
        )

    ranges_by_type: dict[str, list[str]] = {}
    for node in nodes:
        rng = getattr(node, "version_range", None)
        if not rng and getattr(node, "version", None):
            try:
                rng = default_range_for(node.version)
            except ValueError as exc:
                raise _invalid(node.node_type, exc) from exc
            node.version_range = rng
        if rng:
            try:
                validate_range(rng)
            except ValueError as exc:
                raise _invalid(node.node_type, exc) from exc
            ranges_by_type.setdefault(node.node_type, []).append(rng)
    if not ranges_by_type:
        return {}

    catalog = get_catalog_client()
    available: dict[str, list[str]] = {}
    for node_type in ranges_by_type:
        try:
            available[node_type] = catalog.list_versions(node_type)
        except NodeNotFoundError:
            available[node_type] = []  # PIPE_014 is raised by graph validation
        except CatalogUnavailableError as exc:
            raise CircuitBreakerOpenError("nodes-catalog") from exc
    if retain_pins:
        for node in nodes:
            pinned = getattr(node, "version", None)
            if pinned and node.node_type in available and pinned not in available[node.node_type]:
                available[node.node_type].append(pinned)

    try:
        resolved = resolve_node_ranges(ranges_by_type, available)
    except MixedRangeError as exc:
        raise BadRequestError(
            str([{"code": "PIPE_NODE_RANGE_MIXED", "message": str(exc)}])
        ) from exc
    except UnresolvableNodeRangeError as exc:
        retired = _retired_pin_error(catalog, nodes, exc.node_type)
        if retired:
            raise BadRequestError(str([{"code": "PIPE_036", "message": retired}])) from exc
        # Names the node type, the range and what the catalog has — the failure the
        # person-identity-suite manifest asked for in prose (import-time, with a name)
        # instead of PIPE_014 at deploy.
        raise BadRequestError(
            str([{"code": "PIPE_NODE_RANGE_UNRESOLVABLE", "message": str(exc)}])
        ) from exc

    for node in nodes:
        pinned = resolved.get(node.node_type)
        if pinned:
            node.version = pinned
    return resolved

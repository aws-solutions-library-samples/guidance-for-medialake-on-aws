"""Execution-time batch resolution for ``{{assets.*}}`` config references.

This is for a **reference asset** — a watermark, a comparison frame, a fixed logo —
named by a literal id at authoring time. For the asset the run was launched on, use
``{{subject.*}}`` (see :mod:`medialake_node_core.subject_refs`): the subject's
requirements are declared once in the manifest's ``consumes`` block, so a template
does not restate them.

Syntax::

    {{assets.<assetId>.resolve(accepts=proxy/viewing).url}}
    {{assets.<assetId>.resolve(accepts=proxy/viewing|source/original).uri}}
    {{assets.<assetId>.resolve(accepts=proxy, maxHeight=720).url}}
    {{assets.<assetId>.resolve(accepts=still/thumbnail)}}          (bare -> object)

``accepts`` is an ordered, ``|``-separated preference list of ``type/subtype``
purposes, or a bare ``type`` standing for all of its subtypes. Accessors: ``url``,
``uri``, ``purpose`` (which entry matched), ``representationId``, ``componentId``.

Contract
--------
* The input config is **not mutated**; a new deep copy is returned.
* Identical references are de-duplicated so each unique target is resolved once.
* References sharing an ``accepts`` list are resolved in **one** batch call, because
  ``accepts`` is a property of the batch request.
* **An unresolvable reference RAISES.** This module used to substitute ``None`` for a
  ``pending`` result and continue, on the assumption that the pipeline had a wait
  branch — an assumption nothing validated. A node handed ``None`` where it expected a
  URL fails deeper, later, and with a message about something else.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["AssetRefError", "collect_asset_refs", "preflight_resolve_assets"]

#: ``{{assets.<assetId>.resolve(<args>)[.<accessor>]}}``
_ASSET_REF_RE = re.compile(
    r"\{\{\s*"
    r"assets\.([A-Za-z0-9_\-]+)"
    r"\.resolve\(([^)]*)\)"
    r"(?:\.([A-Za-z]+))?"
    r"\s*\}\}"
)

#: ``key=value`` inside ``resolve(...)``. The value charset admits ``/`` and ``|`` so a
#: purpose list survives; the old charset silently dropped them, which would have made
#: every accepts list unparseable.
_PARAM_RE = re.compile(r"([A-Za-z0-9_]+)\s*=\s*([A-Za-z0-9_\-/|]+)")

_ACCESSORS = frozenset({"url", "uri", "purpose", "representationId", "componentId"})


class AssetRefError(ValueError):
    """An ``{{assets.*}}`` reference is malformed, or names an unresolvable asset."""


def _parse_args(raw_args: str) -> tuple[tuple[str, ...], dict[str, Any]]:
    """Parse ``resolve(...)`` args into ``(accepts, constraints)``.

    Raises:
        AssetRefError: ``accepts`` is missing. Required rather than defaulted: a
            default would silently pick a purpose the author did not choose, and the
            resulting node would process the wrong representation successfully.
    """
    params: dict[str, Any] = {}
    for match in _PARAM_RE.finditer(raw_args):
        key, value = match.group(1), match.group(2)
        try:
            params[key] = int(value)
        except ValueError:
            params[key] = value

    raw_accepts = params.pop("accepts", None)
    if raw_accepts is None:
        raise AssetRefError(
            f"missing 'accepts' in asset resolve() call: {raw_args!r} — "
            "name the purposes you will take, most preferred first "
            "(e.g. accepts=proxy/viewing|source/original)"
        )
    accepts = tuple(part for part in str(raw_accepts).split("|") if part)
    if not accepts:
        raise AssetRefError(f"empty 'accepts' in asset resolve() call: {raw_args!r}")
    return accepts, params


def _ref_key(asset_id: str, accepts: tuple[str, ...], constraints: dict[str, Any]) -> tuple:
    return (asset_id, accepts, tuple(sorted(constraints.items())))


def _accessor_value(item: dict[str, Any], accessor: str | None) -> Any:
    """Read one accessor off a resolved batch item."""
    components = item.get("components") or []
    primary_id = item.get("primaryComponentId")
    component = next(
        (c for c in components if c.get("component_id") == primary_id),
        components[0] if components else {},
    )
    location = component.get("location") or {}

    if accessor is None:
        return {
            "assetId": item.get("assetId"),
            "representationId": item.get("representationId"),
            "purpose": item.get("purpose"),
            "componentId": component.get("component_id"),
            "uri": location.get("uri"),
            "url": location.get("signed_url") or location.get("uri"),
        }
    if accessor == "url":
        return location.get("signed_url") or location.get("uri")
    if accessor == "uri":
        return location.get("uri")
    if accessor == "purpose":
        return item.get("purpose")
    if accessor == "representationId":
        return item.get("representationId")
    if accessor == "componentId":
        return component.get("component_id")
    raise AssetRefError(
        f"unknown asset accessor {accessor!r}; expected one of {', '.join(sorted(_ACCESSORS))}"
    )


def collect_asset_refs(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect the unique ``{{assets.*}}`` references in ``config``.

    Feeds the ``consumed`` inputs on the ``NodeRunStarted`` / ``NodeRunCompleted``
    lineage events. Malformed refs are skipped here — lineage collection must never be
    the thing that fails an execution; :func:`preflight_resolve_assets` is where a
    malformed ref is refused.
    """
    refs: list[dict[str, Any]] = []
    seen: set[tuple] = set()

    def _walk(node: Any) -> None:
        if isinstance(node, str):
            for match in _ASSET_REF_RE.finditer(node):
                asset_id = match.group(1)
                try:
                    accepts, constraints = _parse_args(match.group(2))
                except AssetRefError:
                    continue
                key = _ref_key(asset_id, accepts, constraints)
                if key not in seen:
                    seen.add(key)
                    refs.append({"kind": "asset", "id": asset_id, "accepts": list(accepts)})
        elif isinstance(node, dict):
            for value in node.values():
                _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(config)
    return refs


def _collect_targets(config: dict[str, Any]) -> list[tuple[str, tuple[str, ...], dict[str, Any]]]:
    targets: list[tuple[str, tuple[str, ...], dict[str, Any]]] = []
    seen: set[tuple] = set()

    def _walk(node: Any) -> None:
        if isinstance(node, str):
            for match in _ASSET_REF_RE.finditer(node):
                asset_id = match.group(1)
                accepts, constraints = _parse_args(match.group(2))
                key = _ref_key(asset_id, accepts, constraints)
                if key not in seen:
                    seen.add(key)
                    targets.append((asset_id, accepts, constraints))
        elif isinstance(node, dict):
            for value in node.values():
                _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(config)
    return targets


def preflight_resolve_assets(
    config: dict[str, Any],
    *,
    http_client: Any,
    asset_service_url: str | None,
) -> dict[str, Any]:
    """Resolve every ``{{assets.*}}`` reference in ``config``.

    One batch call per distinct ``accepts`` list (``accepts`` is batch-level, so
    references wanting different purposes cannot share a request). In the common case
    that is exactly one call.

    Raises:
        AssetRefError: A reference is malformed, or its asset could not be resolved.
        RuntimeError: ``http_client`` / ``asset_service_url`` missing while references
            are present.
    """
    targets = _collect_targets(config)
    if not targets:
        return _deep_copy(config)

    if http_client is None:
        raise RuntimeError(
            "preflight_resolve_assets requires an http_client; "
            "pass one via http_client= or ensure the decorator wires it in."
        )
    if not asset_service_url:
        raise RuntimeError(
            "preflight_resolve_assets requires an asset_service_url; "
            "pass one via asset_service_url= or set the ASSET_SERVICE_URL environment variable."
        )

    endpoint = f"{asset_service_url.rstrip('/')}/v1/assets/resolve"
    resolved: dict[tuple, dict[str, Any]] = {}

    # Group by accepts: the batch request declares one accepts list for all of its
    # items, so two references wanting different purposes are two calls.
    groups: dict[tuple[str, ...], list[tuple[str, dict[str, Any]]]] = {}
    for asset_id, accepts, constraints in targets:
        groups.setdefault(accepts, []).append((asset_id, constraints))

    for accepts, items in groups.items():
        body = {
            "accepts": list(accepts),
            # Signing happens here rather than lazily: a config template is a string
            # the handler receives already substituted, so there is no later moment at
            # which to sign it.
            "sign": True,
            "requests": [
                {"assetId": asset_id, "constraints": constraints} for asset_id, constraints in items
            ],
        }
        response = http_client.post(endpoint, json=body)
        payload = response.json() if hasattr(response, "json") else {}
        results = ((payload or {}).get("data") or {}).get("results") or []

        # Positional: results[i] corresponds to requests[i].
        for (asset_id, constraints), item in zip(items, results, strict=False):
            item = item if isinstance(item, dict) else {}
            if item.get("decision") != "resolved":
                error = item.get("error") or {}
                raise AssetRefError(
                    f"asset {asset_id!r} could not be resolved for accepts={list(accepts)!r}: "
                    f"{error.get('code', item.get('decision', 'unknown'))} "
                    f"({error.get('reason', 'no reason given')})"
                )
            resolved[_ref_key(asset_id, accepts, constraints)] = item

        if len(results) != len(items):
            raise AssetRefError(
                f"batch resolve returned {len(results)} results for {len(items)} requests; "
                "refusing to match them up by guesswork"
            )

    def _substitute(value: str) -> Any:
        whole = _ASSET_REF_RE.fullmatch(value.strip())
        if whole is not None:
            return _value_for(whole)

        def _sub(match: re.Match[str]) -> str:
            return str(_value_for(match))

        return _ASSET_REF_RE.sub(_sub, value)

    def _value_for(match: re.Match[str]) -> Any:
        asset_id = match.group(1)
        accepts, constraints = _parse_args(match.group(2))
        item = resolved[_ref_key(asset_id, accepts, constraints)]
        return _accessor_value(item, match.group(3))

    def _walk(node: Any) -> Any:
        if isinstance(node, str):
            return _substitute(node) if "{{" in node else node
        if isinstance(node, dict):
            return {key: _walk(value) for key, value in node.items()}
        if isinstance(node, list):
            return [_walk(item) for item in node]
        return node

    return _walk(config)


def _deep_copy(node: Any) -> Any:
    if isinstance(node, dict):
        return {key: _deep_copy(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_deep_copy(item) for item in node]
    return node

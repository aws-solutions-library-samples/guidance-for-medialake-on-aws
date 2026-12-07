"""Schema Service gateway — resolves a prompt's pinned schema references.

Resolves ``GET /v1/schemas/blocks/{blockId}/versions/{major}/artifact`` to a compiled
JSON Schema (Draft 2020-12). The response envelope is
``{"data": {"compiledSchema": …, "contentHash", "schemaId", "major",
"schemaStatus"}}`` (see ``backend/src/schema/api/routes/block_versions.py``);
this gateway unwraps ``compiledSchema`` — returning the wrapper as if it were
the schema made every schema_service output contract silently vacuous (a
constraint-free document validates anything).

``schemaStatus`` rides the resolve response so consumers can enforce the
SCHEMA-017 status semantics without a second call: **archived** refs are
rejected outright, and **deprecated** refs are rejected for *new* bindings
(publish) while existing published prompts keep compiling with a warning.

Caching is **bounded-TTL** keyed on ``(block_id, major)``.

A published major's compiled document is immutable, but its status is not: a deprecate
or archive must be enforced without waiting for the execution environment to recycle.
The TTL bounds how long a status change can go unenforced.

Both v2 schema mechanisms resolve through here: the
``output_contract.schema_ref`` conformance edge and the
``content_type=schema_ref`` reference-in-prompt segment. Resolution failures
fail the compile **closed** — no unvalidated contract is ever emitted.

"""

from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger
from domain.errors import OutputContractError
from infra.sigv4 import signed_request

from shared_utilities.service_urls import base_url_configured, get_base_url

logger = Logger(child=True)

# Endpoint resolution lives in shared_utilities.service_urls.

#: How long a resolved schema may be served from cache. The document under a
#: published major is immutable but its status can change; five minutes bounds
#: how long a deprecate or archive goes unenforced without calling the Schema
#: Service on every compile.
_CACHE_TTL_SECONDS = 300.0


class SchemaGateway:
    """Resolves managed output-schema references from the Schema Service."""

    def __init__(self, endpoint: str | None = None) -> None:
        # The base URL carries the ``/v1`` stage and paths below are bare, so an
        # explicit override keeps its stage — only the trailing slash is trimmed.
        self._endpoint = (endpoint or "").strip().rstrip("/") or (
            get_base_url() if base_url_configured() else ""
        )
        # Process-wide bounded-TTL cache: key -> (expires_at, compiled, status).
        self._cache: dict[tuple[str, str, int], tuple[float, dict[str, Any], str | None]] = {}
        self._fields_cache: dict[
            tuple[str, str, int], tuple[float, list[dict[str, Any]], str | None]
        ] = {}

    def resolve(
        self,
        *,
        block_id: str,
        major: int,
        allow_deprecated: bool = True,
    ) -> dict[str, Any]:
        """Return the compiled JSON Schema for a pinned ``(schemaId, MAJOR)``.

        Args:
            block_id: The pinned block id.
            major: The pinned MAJOR.
            allow_deprecated: SCHEMA-017 "reject-new" switch — pass ``False``
                on the publish path so a *new* binding to a deprecated schema
                is rejected, while existing published prompts keep compiling.

        Raises :class:`OutputContractError` (PROMPTS-018) when the schema
        cannot be resolved or its status forbids use (fail closed).
        """
        cache_key = (block_id, major)
        cached = self._cache.get(cache_key)
        if cached is not None and cached[0] > time.monotonic():
            _, compiled, status = cached
        else:
            compiled, status = self._fetch(block_id, major)
            self._cache[cache_key] = (time.monotonic() + _CACHE_TTL_SECONDS, compiled, status)

        self._enforce_status(
            block_id=block_id, major=major, status=status, allow_deprecated=allow_deprecated
        )
        return compiled

    def resolve_block_fields(
        self,
        *,
        namespace: str,
        major: int | None = None,
        allow_deprecated: bool = True,
    ) -> tuple[str, int, list[dict[str, Any]]]:
        """``(block_id, major, described fields)`` for the block at ``namespace``.

        The segment-binding counterpart of :meth:`resolve`: a bound Pegasus definition
        names its lane's block by namespace (identical in every tenant) and builds its
        fields from what each member MEANS — the artifact response's ``fields``.

        ``major=None`` pins the newest major that is ACTIVE (a draft has no artifact, a
        deprecated or archived one is not a new binding's to take). Fails closed with
        :class:`OutputContractError` like every other resolution here.
        """
        block = self._get_json(
            f"/schemas/blocks/by-namespace/{quote(namespace, safe='')}",
            what=f"block '{namespace}'",
        )
        block_id = str(block.get("blockId") or block.get("block_id") or "")
        latest = block.get("latestMajor", block.get("latest_major"))
        if not block_id or not isinstance(latest, int):
            raise OutputContractError(f"Block '{namespace}' did not resolve to an id and a major")

        candidates = [major] if major is not None else list(range(latest, 0, -1))
        for candidate in candidates:
            cache_key = ("fields", block_id, candidate)
            cached = self._fields_cache.get(cache_key)
            if cached is not None and cached[0] > time.monotonic():
                _, fields, status = cached
            else:
                try:
                    data = self._get_json(
                        f"/schemas/blocks/{quote(block_id, safe='')}/versions/{candidate}/artifact",
                        what=f"block '{namespace}' major {candidate}",
                    )
                except OutputContractError:
                    if major is None:
                        continue  # a draft (422) or a gap: look further down
                    raise
                fields = data.get("fields")
                status = data.get("schemaStatus")
                if not isinstance(fields, list) or not fields:
                    raise OutputContractError(
                        f"Block '{namespace}' major {candidate} describes no fields; the "
                        "Schema Service may predate field descriptions"
                    )
                self._fields_cache[cache_key] = (
                    time.monotonic() + _CACHE_TTL_SECONDS,
                    fields,
                    status if isinstance(status, str) else None,
                )
            if major is None and status != "active":
                continue
            self._enforce_status(
                block_id=block_id,
                major=candidate,
                status=status,
                allow_deprecated=allow_deprecated,
            )
            return block_id, candidate, fields
        raise OutputContractError(f"Block '{namespace}' has no active major to bind")

    # ------------------------------------------------------------------ impl
    def _get_json(self, path: str, *, what: str) -> dict[str, Any]:
        if not self._endpoint:
            raise OutputContractError(
                "Schema Service endpoint is not configured; cannot resolve " + what
            )
        try:
            response = signed_request("GET", f"{self._endpoint}{path}", timeout=5.0)
        except Exception as exc:  # network/timeout — fail closed
            raise OutputContractError(f"Failed to resolve {what}: {exc}") from exc
        if response.status_code != 200:
            raise OutputContractError(f"{what} did not resolve (HTTP {response.status_code})")
        try:
            payload = json.loads(response.text)
        except ValueError as exc:
            raise OutputContractError("Schema Service returned a non-JSON response") from exc
        data = payload.get("data", payload) if isinstance(payload, dict) else payload
        if not isinstance(data, dict) or not data:
            raise OutputContractError(f"Schema Service returned nothing for {what}")
        return data

    def _fetch(self, block_id: str, major: int) -> tuple[dict[str, Any], str | None]:
        data = self._get_json(
            f"/schemas/blocks/{quote(block_id, safe='')}/versions/{major}/artifact",
            what=f"Block '{block_id}' major {major}",
        )

        # The artifact route wraps the schema: {"compiledSchema": …, "contentHash",
        # "schemaStatus", …}. Tolerate a bare schema (test fakes).
        compiled = data.get("compiledSchema", data)
        status = data.get("schemaStatus") if "compiledSchema" in data else None
        if not isinstance(compiled, dict) or not compiled:
            raise OutputContractError("Schema Service returned an empty schema")
        return _with_field_prose(compiled, data.get("fields")), (
            status if isinstance(status, str) else None
        )

    @staticmethod
    def _enforce_status(
        *, block_id: str, major: int, status: str | None, allow_deprecated: bool
    ) -> None:
        """SCHEMA-017: archived is unusable; deprecated rejects new bindings."""
        if status == "archived":
            raise OutputContractError(
                f"Block '{block_id}' major {major} is archived and cannot be used"
            )
        if status == "deprecated":
            if not allow_deprecated:
                raise OutputContractError(
                    f"Block '{block_id}' major {major} is deprecated; new bindings "
                    "are rejected — pin a current schema"
                )
            logger.warning(
                "Compiling against a deprecated schema",
                extra={"block_id": block_id, "major": major},
            )


def _with_field_prose(compiled: dict[str, Any], fields: Any) -> dict[str, Any]:
    """The compiled schema with each property's catalog title and description.

    The artifact is a validator's view and carries no prose, so a ``schema_ref`` rendered
    into a prompt as a natural-language summary (or handed to a model as its output
    schema) described every field by name and type only. The artifact route also returns
    what each field MEANS; this folds the display name and description in as JSON Schema
    ``title``/``description`` — annotations, which no validator acts on — without
    overwriting either where the compiled schema already has one.
    """
    if not isinstance(fields, list) or not isinstance(compiled.get("properties"), dict):
        return compiled
    properties = dict(compiled["properties"])
    for field in fields:
        if not isinstance(field, dict):
            continue
        spec = properties.get(str(field.get("name")))
        if not isinstance(spec, dict):
            continue
        enriched = dict(spec)
        if field.get("displayName") and "title" not in enriched:
            enriched["title"] = field["displayName"]
        if field.get("description") and "description" not in enriched:
            enriched["description"] = field["description"]
        properties[str(field.get("name"))] = enriched
    return {**compiled, "properties": properties}

"""DynamoDB repository for the Nodes Service.

Handles CRUD operations on the dedicated Nodes table using
PK: SYSTEM#NODES with sort key patterns for definitions and versions.

All business-attribute keys are stored in snake_case. Structural keys
(``PK``, ``SK``, ``GSI{1..5}{PK,SK}``) remain UPPERCASE per the
single-table design convention.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.models import (
    CreateNodeRequest,
    CreateNodeVersionRequest,
    NodeDefinition,
    NodeVersion,
    NodeVersionDefinition,
    UpdateNodeRequest,
    list_translations,
)

from shared_utilities.dynamo_utils import (
    build_update_expression,
    floats_to_decimal,
    strip_dynamo_keys,
)
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)


_dynamodb = boto3.resource("dynamodb")

# ---------------------------------------------------------------------------
# Key helpers
# ---------------------------------------------------------------------------

_PK = "SYSTEM#NODES"


def _node_sk(node_id: str) -> str:
    return f"NODE#{node_id}"


def _version_sk(node_id: str, version: str) -> str:
    return f"NODE#{node_id}#VERSION#{version}"


def _dump_compute(compute: Any) -> dict | None:
    """A ``compute`` block as stored: the manifest keys, ``None`` when there is none."""
    if compute is None:
        return None
    return compute.model_dump(mode="json", exclude_none=True)


class PipelineUsageUnknownError(RuntimeError):
    """The deployed-pipeline usage of a node could not be determined.

    Raised instead of returning 0 so a normal DELETE never treats "unknown" as
    "unused". ``force=true`` remains the only explicit bypass.
    """


class NodeRepository:
    """DynamoDB repository for node definitions and versions.

    Key patterns:
        - NodeDefinition: PK=SYSTEM#NODES, SK=NODE#{nodeId}
        - NodeVersion:    PK=SYSTEM#NODES, SK=NODE#{nodeId}#VERSION#{semver}

    All methods return typed domain models (``NodeDefinition``,
    ``NodeVersion``), never raw dicts. Hydration uses
    ``Model.model_validate(item)`` — the ``InternalModel.extra="ignore"``
    config drops ``PK``/``SK``/``GSI*`` attributes automatically.
    """

    def __init__(self, table_name: str | None = None) -> None:
        self._table_name = table_name or os.environ["NODES_TABLE_NAME"]
        self._table = _dynamodb.Table(self._table_name)

    # ------------------------------------------------------------------
    # Read — single items
    # ------------------------------------------------------------------

    def get_node(self, node_id: str) -> NodeDefinition | None:
        """Get a NodeDefinition (latest pointer) by node_id.

        Returns None if the node does not exist.
        """
        resp = self._table.get_item(
            Key={"PK": _PK, "SK": _node_sk(node_id)},
        )
        item = resp.get("Item")
        if not item:
            return None
        return NodeDefinition.model_validate(strip_dynamo_keys(item))

    def get_version(self, node_id: str, version: str) -> NodeVersion | None:
        """Get a specific NodeVersion record.

        Returns None if the version does not exist.
        """
        resp = self._table.get_item(
            Key={"PK": _PK, "SK": _version_sk(node_id, version)},
        )
        item = resp.get("Item")
        if not item:
            return None
        return NodeVersion.model_validate(strip_dynamo_keys(item))

    # ------------------------------------------------------------------
    # Read — queries
    # ------------------------------------------------------------------

    def list_versions(self, node_id: str) -> list[NodeVersion]:
        """List all versions for a node, sorted newest first.

        Uses a begins_with query on the sort key to find all version records.
        """
        resp = self._table.query(
            KeyConditionExpression="PK = :pk AND begins_with(SK, :sk_prefix)",
            ExpressionAttributeValues={
                ":pk": _PK,
                ":sk_prefix": f"NODE#{node_id}#VERSION#",
            },
            ScanIndexForward=False,
        )
        items = resp.get("Items", [])
        return [NodeVersion.model_validate(strip_dynamo_keys(item)) for item in items]

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------

    def create_node(self, request: CreateNodeRequest) -> NodeDefinition:
        """Create a new node with its first version.

        Creates both a NodeDefinition (latest pointer) and a NodeVersion
        record. Uses conditional put to prevent duplicate node_ids.

        Returns:
            The created NodeDefinition domain model.

        Raises:
            ClientError: With ConditionalCheckFailedException if node_id
                already exists.
        """
        now = utc_iso()

        # Build the NodeDefinition domain model from business fields
        definition = NodeDefinition(
            node_id=request.node_id,
            category=request.category.value,
            title=request.title,
            description=request.description,
            icon=request.icon,
            latest_version=request.version,
            deprecated=False,
            deprecation_message=None,
            execution_pattern=request.execution_pattern.value,
            tags=request.tags,
            updated_at=now,
        )

        # Serialize connections for DynamoDB storage
        connections_dict = (
            request.connections.model_dump()
            if hasattr(request.connections, "model_dump")
            else request.connections
        )

        # DynamoDB item for the definition record (includes internal keys)
        definition_item: dict[str, Any] = {
            "PK": _PK,
            "SK": _node_sk(request.node_id),
            "entity_type": "NodeDefinition",
            "node_id": request.node_id,
            "category": request.category.value,
            "title": request.title,
            "description": request.description,
            "icon": request.icon,
            "latest_version": request.version,
            "deprecated": False,
            "execution_pattern": request.execution_pattern.value,
            "tags": request.tags,
            "updated_at": now,
        }

        # DynamoDB item for the version record
        version_item: dict[str, Any] = {
            "PK": _PK,
            "SK": _version_sk(request.node_id, request.version),
            "entity_type": "NodeVersion",
            "node_id": request.node_id,
            "version": request.version,
            "runtime": request.runtime,
            "category": request.category.value,
            "title": request.title,
            "description": request.description,
            "icon": request.icon,
            "execution_pattern": request.execution_pattern.value,
            "compute": _dump_compute(request.compute),
            "max_retries": request.max_retries,
            "artifact_path": request.artifact_path,
            "connections": connections_dict,
            "parameters": [
                p.model_dump(mode="json", exclude_none=True) for p in request.parameters
            ],
            "config_schema": request.config_schema,
            "deprecated": False,
            "created_at": now,
        }
        if request.iam_policy is not None:
            version_item["iam_policy"] = request.iam_policy.model_dump()

        # Conditional put — fail if node already exists. Parameter defaults can be
        # fractional (a threshold of 0.8); boto3 refuses a Python float.
        self._table.put_item(
            Item=floats_to_decimal(definition_item),
            ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
        )
        self._table.put_item(Item=floats_to_decimal(version_item))

        return definition

    # ------------------------------------------------------------------
    # Update
    # ------------------------------------------------------------------

    def update_node(self, node_id: str, request: UpdateNodeRequest) -> NodeDefinition | None:
        """Update a NodeDefinition with non-None fields from the request.

        Builds a dynamic UpdateExpression from only the fields that are
        provided (not None). Returns None if the node does not exist.

        Returns:
            The updated NodeDefinition domain model, or None.
        """
        # Collect non-None fields for the update (using snake_case DynamoDB keys)
        updates: dict[str, Any] = {}
        if request.title is not None:
            updates["title"] = request.title
        if request.description is not None:
            updates["description"] = request.description
        if request.icon is not None:
            updates["icon"] = request.icon
        if request.deprecated is not None:
            updates["deprecated"] = request.deprecated
        if request.deprecation_message is not None:
            updates["deprecation_message"] = request.deprecation_message
        if request.tags is not None:
            updates["tags"] = request.tags

        if not updates:
            # Nothing to update — return current state
            return self.get_node(node_id)

        expr, names, values = build_update_expression(updates, timestamp_field="updated_at")

        try:
            resp = self._table.update_item(
                Key={"PK": _PK, "SK": _node_sk(node_id)},
                UpdateExpression=expr,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise

        return NodeDefinition.model_validate(strip_dynamo_keys(resp["Attributes"]))

    def update_latest_pointer(self, node_id: str, version: str) -> None:
        """Update the latest_version field on a NodeDefinition record."""
        now = utc_iso()
        self._table.update_item(
            Key={"PK": _PK, "SK": _node_sk(node_id)},
            UpdateExpression="SET #lv = :lv, #ua = :ua",
            ExpressionAttributeNames={
                "#lv": "latest_version",
                "#ua": "updated_at",
            },
            ExpressionAttributeValues={
                ":lv": version,
                ":ua": now,
            },
        )

    # ------------------------------------------------------------------
    # Create version
    # ------------------------------------------------------------------

    def create_version(self, node_id: str, request: CreateNodeVersionRequest) -> NodeVersion:
        """Create a new NodeVersion record with conflict check.

        Returns:
            The created NodeVersion domain model.

        Raises:
            ClientError: With ConditionalCheckFailedException if the
                version already exists.
        """
        now = utc_iso()

        connections_dict = (
            request.connections.model_dump()
            if hasattr(request.connections, "model_dump")
            else request.connections
        )

        # Build the domain model from business fields
        version = NodeVersion(
            node_id=node_id,
            version=request.version,
            runtime=request.runtime,
            execution_pattern=request.execution_pattern.value,
            compute=_dump_compute(request.compute),
            max_retries=request.max_retries,
            artifact_path=request.artifact_path,
            connections=connections_dict,
            parameters=[p.model_dump(mode="json", exclude_none=True) for p in request.parameters],
            config_schema=request.config_schema,
            deprecated=False,
            created_at=now,
        )
        if request.iam_policy is not None:
            version.iam_policy = request.iam_policy.model_dump()
        if request.migration_from is not None:
            version.migration_from = request.migration_from.model_dump()

        # DynamoDB item with internal keys
        item: dict[str, Any] = {
            "PK": _PK,
            "SK": _version_sk(node_id, request.version),
            "entity_type": "NodeVersion",
            "node_id": node_id,
            "version": request.version,
            "runtime": request.runtime,
            "execution_pattern": request.execution_pattern.value,
            "compute": _dump_compute(request.compute),
            "max_retries": request.max_retries,
            "artifact_path": request.artifact_path,
            "connections": connections_dict,
            "parameters": [
                p.model_dump(mode="json", exclude_none=True) for p in request.parameters
            ],
            "config_schema": request.config_schema,
            "deprecated": False,
            "created_at": now,
        }
        if request.iam_policy is not None:
            item["iam_policy"] = request.iam_policy.model_dump()
        if request.migration_from is not None:
            item["migration_from"] = request.migration_from.model_dump()

        # Conditional put — fail if version already exists
        self._table.put_item(
            Item=floats_to_decimal(item),
            ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
        )

        return version

    # ------------------------------------------------------------------
    # Seeder upserts (overwrite, no condition)
    # ------------------------------------------------------------------

    def seed_version(self, definition: NodeVersionDefinition) -> bool:
        """Write a NodeVersion record once. Returns True if written, False if it existed.

        A version row is immutable: its provenance (``released_at`` etc.) comes from
        the version's release record and its ``created_at`` is the first time this
        environment saw it. The seeder used to overwrite the row on every run, which
        rewrote ``created_at`` every deploy — the node path was the one family whose
        "created" meant "last deployed". ``attribute_not_exists`` is the same guard
        the templates release rows already use. Mutable operational flags go through
        :meth:`update_version_governance`.
        """
        now = utc_iso()

        connections_dict = (
            definition.connections.model_dump()
            if hasattr(definition.connections, "model_dump")
            else definition.connections
        )

        item: dict[str, Any] = {
            "PK": _PK,
            "SK": _version_sk(definition.node_id, definition.version),
            "entity_type": "NodeVersion",
            "node_id": definition.node_id,
            "version": definition.version,
            "runtime": definition.runtime,
            "category": definition.category.value,
            "title": definition.title,
            "summary": definition.summary or "",
            "description": definition.description,
            "sections": [s.model_dump(mode="json") for s in definition.sections or []],
            # Authored text in every locale, from the version's locales/*.json.
            "translations": definition.translations,
            "icon": definition.icon,
            "execution_pattern": definition.execution_pattern.value,
            "compute": _dump_compute(definition.compute),
            "max_retries": definition.max_retries,
            "artifact_path": definition.artifact_path,
            "connections": connections_dict,
            # Declared once: the parameters as authored, plus the schema generated
            # from them. Nothing else about configuration is persisted.
            "parameters": [
                p.model_dump(mode="json", exclude_none=True) for p in definition.parameters
            ],
            "config_schema": definition.config_schema,
            "deprecated": False,
            "created_at": now,
            # Provenance: from release.yaml — the day the version was released
            # and what changed. created_at above is when THIS environment first saw it.
            "released_at": definition.released_at,
            "release_notes": definition.release_notes,
            "change_kind": definition.change_kind,
            "breaking": definition.breaking,
            # Seed-time reuse identity
            "code_package_digest": definition.code_package_digest,
            "allow_reuse": definition.allow_reuse,
            "deterministic": definition.deterministic,
            # Map processor eligibility — the deploy
            # worker reads these to fail-close ineligible processors.
            "write_scope": definition.write_scope,
            # Provenance contract declarations (read by the middleware from the shipped
            # manifest; stored so the catalog can show and lint them).
            "lineage": (
                definition.lineage.model_dump(mode="json", by_alias=True)
                if definition.lineage
                else None
            ),
            "map_compatible": definition.map_compatible,
            # Layer names the node needs attached. Stored
            # as declared NAMES; the deploy worker resolves each to an ARN through
            # SSM at provision time, because an ARN is deployment-specific.
            "layers": list(definition.layers or []),
            # The asset contract. This version item is the ONLY place ``consumes``
            # is authored, so omitting it does not degrade gracefully — it silently
            # disables the whole reference-based subject mechanism. Every reader
            # treats a missing value as "declares nothing": the deploy worker's
            # consumes map comes back empty, the compiled ASL carries
            # ``"consumes": {}`` for every state, the middleware's
            # ``_resolve_declared_subject`` returns None so ``ctx.subject`` is never
            # populated, and ``assert_subject_satisfiable`` can never fire. Nothing
            # errors; nodes just stop receiving the asset they declared they need.
            # ``mode="json"`` because SubjectRequirement/ComponentsMode are enums and
            # boto3 cannot serialize an enum member (floats_to_decimal won't fix it).
            "consumes": definition.consumes.model_dump(mode="json"),
            # Prompt variables the node fills itself; the pipelines save check
            # reads them off the catalog response.
            "supplied_variables": [
                v.model_dump(mode="json") for v in definition.supplied_variables
            ],
        }
        # Per-version, read by the deploy worker off THIS item only (never the
        # summary): which pipeline roles act as live-source-node.
        if definition.service_identity is not None:
            item["service_identity"] = definition.service_identity
        # Declaration-only today (no runtime reader), but it is authored on manifests
        # and dropping it here is what hid ``consumes`` for so long — persist it so a
        # future reader finds the value the author wrote instead of silent emptiness.
        if definition.produces is not None:
            item["produces"] = definition.produces.model_dump(mode="json")
        # Per-version, read by the deploy worker off THIS item: the compiler bakes it
        # into each state node's context and the IAM/validation gates read it.
        if definition.state is not None:
            item["state"] = definition.state.model_dump(mode="json", exclude_none=True)
        if definition.iam_policy is not None:
            item["iam_policy"] = definition.iam_policy.model_dump()
        if definition.migration_from is not None:
            item["migration_from"] = definition.migration_from.model_dump()
        # How the artifact is built. Presence is what makes a version buildable;
        # the catalog keeps it so "why does this node have no artifact" is answerable
        # from the row, not only from the repo.
        if definition.build is not None:
            item["build"] = definition.build.model_dump(mode="json", exclude_none=True)

        # Manifest-sourced structures (parameters / config_schema / migration_from)
        # can carry fractional defaults straight from JSON, and boto3 refuses to
        # serialize a Python float — one such default silently cost the whole node
        # version its catalog entry.
        try:
            self._table.put_item(
                Item=floats_to_decimal(item),
                ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                # The row exists. Its provenance and created_at stay exactly as they
                # are — but the DERIVED mirrors must track the manifest, or the
                # catalog serves a representation the repo no longer uses. That is
                # not hypothetical: the handle contract (kinds/shape/output_schema)
                # landed and every already-seeded version kept serving the old
                # `types`-only shape, so the canvas had no kinds to draw and no
                # output fields to offer. Content meaning is still immutable — G9
                # forbids changing a published version, and G4/G15 prove these
                # mirrors say the same thing as the manifest they come from.
                self.refresh_version_derived(definition)
                return False
            raise
        return True

    #: Version-row fields that are DERIVED mirrors of the manifest — the three the
    #: contract generates and a gate proves equivalent (`config_schema` from
    #: `parameters` per G4; `connections.types` from kinds + shape per G15). Only
    #: these are refreshed. Authored prose (title, description, icon) and anything
    #: recorded about this environment (created_at) or the release (released_at,
    #: change_kind, breaking) stay exactly as first written: a published version's
    #: CONTENT is immutable, and only its representation may catch up.
    _DERIVED_VERSION_FIELDS = ("connections", "parameters", "config_schema")

    def refresh_version_derived(self, definition: NodeVersionDefinition) -> None:
        """Re-write only the manifest-derived mirrors on an existing version row."""
        connections_dict = (
            definition.connections.model_dump()
            if hasattr(definition.connections, "model_dump")
            else definition.connections
        )
        payload: dict[str, Any] = {
            "connections": connections_dict,
            "parameters": [
                p.model_dump(mode="json", exclude_none=True) for p in definition.parameters
            ],
            "config_schema": definition.config_schema,
        }
        names = {f"#f{i}": key for i, key in enumerate(payload)}
        values = {f":v{i}": value for i, value in enumerate(payload.values())}
        sets = [f"{n} = :v{i}" for i, n in enumerate(names)]
        names["#u"] = "updated_at"
        values[":u"] = utc_iso()
        sets.append("#u = :u")
        self._table.update_item(
            Key={"PK": _PK, "SK": _version_sk(definition.node_id, definition.version)},
            UpdateExpression="SET " + ", ".join(sets),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=floats_to_decimal(values),
            ConditionExpression="attribute_exists(PK) AND attribute_exists(SK)",
        )

    def update_version_governance(
        self,
        node_id: str,
        version: str,
        *,
        deprecated: bool,
        deprecation_message: str | None = None,
        replaced_by: str | None = None,
    ) -> None:
        """Change the mutable operational flags on a version row; never its content or provenance.

        ``deprecated`` (with its message and replacement) is the only per-version knob.
        Anything else about a version is either content (immutable) or provenance (from
        the release record). A ``None`` message or replacement removes the attribute.
        """
        names: dict[str, str] = {
            "#u": "updated_at",
            "#d": "deprecated",
            "#m": "deprecation_message",
            "#r": "replaced_by",
        }
        values: dict[str, Any] = {":u": utc_iso(), ":d": deprecated}
        sets = ["#u = :u", "#d = :d"]
        removes: list[str] = []
        for placeholder, value in (("#m", deprecation_message), ("#r", replaced_by)):
            if value:
                values[f":{placeholder[1:]}"] = value
                sets.append(f"{placeholder} = :{placeholder[1:]}")
            else:
                removes.append(placeholder)
        expression = "SET " + ", ".join(sets) + (" REMOVE " + ", ".join(removes) if removes else "")
        self._table.update_item(
            Key={"PK": _PK, "SK": _version_sk(node_id, version)},
            UpdateExpression=expression,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
            ConditionExpression="attribute_exists(PK) AND attribute_exists(SK)",
        )

    def upsert_definition(self, definition: NodeVersionDefinition) -> None:
        """Upsert a NodeDefinition (latest pointer) from a seeder manifest.

        Used by the catalog seeder — unconditional PutItem.
        """
        now = utc_iso()

        connections_dict = (
            definition.connections.model_dump()
            if hasattr(definition.connections, "model_dump")
            else definition.connections
        )

        item: dict[str, Any] = {
            "PK": _PK,
            "SK": _node_sk(definition.node_id),
            "entity_type": "NodeDefinition",
            "node_id": definition.node_id,
            "category": definition.category.value,
            "title": definition.title,
            "summary": definition.summary or "",
            "description": definition.description,
            # Long-form documentation: the artifact-root README, seeder-stamped,
            # and its README.<locale>.md translations.
            "readme_markdown": definition.readme_markdown,
            "readme_translations": definition.readme_translations,
            # What the list shows, in every locale: the GET /nodes list reads it.
            "summary_translations": list_translations(definition.translations),
            "icon": definition.icon,
            "latest_version": definition.version,
            "deprecated": False,
            "execution_pattern": definition.execution_pattern.value,
            # The newest version's sizing. The deploy worker sizes a step from its
            # PINNED version's item and falls back to this one.
            "compute": _dump_compute(definition.compute),
            # Map processor eligibility — the deploy
            # worker reads the summary item, so eligibility MUST live here
            # too (same reasoning as compute above).
            "write_scope": definition.write_scope,
            # Provenance contract declarations (read by the middleware from the shipped
            # manifest; stored so the catalog can show and lint them).
            "lineage": (
                definition.lineage.model_dump(mode="json", by_alias=True)
                if definition.lineage
                else None
            ),
            "map_compatible": definition.map_compatible,
            # Same reasoning as write_scope/compute: the deploy worker reads
            # the SUMMARY item, so a node's declared layers must live here too or
            # the resolution step would find nothing to attach.
            "layers": list(definition.layers or []),
            "tags": definition.tags,
            "connections": connections_dict,
            "updated_at": now,
        }

        self._table.put_item(Item=floats_to_decimal(item))

    # ------------------------------------------------------------------
    # Deletion
    # ------------------------------------------------------------------

    def delete_node(self, node_id: str) -> None:
        """Delete a node definition and all its versions from the catalog.

        Removes the definition item (``SK=NODE#{nodeId}``) and every version
        item (``SK=NODE#{nodeId}#VERSION#*``). Idempotent — missing items
        are silently skipped.
        """
        versions = self.list_versions(node_id)
        with self._table.batch_writer() as batch:
            batch.delete_item(Key={"PK": _PK, "SK": _node_sk(node_id)})
            for v in versions:
                batch.delete_item(Key={"PK": _PK, "SK": _version_sk(node_id, v.version)})

    def count_pipeline_usage(self, node_id: str) -> int:
        """Count how many deployed pipelines reference this node type.

        Scans the pipelines table (ALL pages) for deployed definitions whose
        configuration contains the node_id. Returns the count; 0 means safe
        to delete without force.

        Fails CLOSED: a missing ``PIPELINES_TABLE_NAME`` or any DynamoDB
        error raises :class:`PipelineUsageUnknownError` instead of returning 0.
        The old behaviour deleted in-use nodes exactly when the evidence source
        was unavailable (throttle / IAM / env regression), and only looked at
        the first 1 MB page so in-use pipelines beyond it were invisible.

        NOTE: The scan is eventually consistent — the force-delete path exists
        for callers who accept the risk of orphaned references.
        """
        pipelines_table_name = os.environ.get("PIPELINES_TABLE_NAME", "")
        if not pipelines_table_name:
            raise PipelineUsageUnknownError("PIPELINES_TABLE_NAME is not configured")

        try:
            pipelines_table = _dynamodb.Table(pipelines_table_name)
            params: dict[str, Any] = {
                "FilterExpression": "contains(configuration, :nid) AND #s = :deployed",
                "ExpressionAttributeNames": {"#s": "status"},
                "ExpressionAttributeValues": {":nid": node_id, ":deployed": "deployed"},
                "Select": "COUNT",
            }
            total = 0
            while True:
                resp = pipelines_table.scan(**params)
                total += int(resp.get("Count", 0) or 0)
                last_key = resp.get("LastEvaluatedKey")
                if not last_key:
                    return total
                params["ExclusiveStartKey"] = last_key
        except Exception as exc:
            logger.exception(
                "Could not determine pipeline usage for node; refusing to assume zero",
                extra={"node_id": node_id},
            )
            raise PipelineUsageUnknownError(str(exc)) from exc

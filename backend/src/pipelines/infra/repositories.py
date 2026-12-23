"""DynamoDB adapters for pipeline and execution records — single-table design."""

from __future__ import annotations

import json
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from domain.model_cost import ModelCostRecord
from domain.models import (
    DeploymentStatus,
    Execution,
    ExecutionStatus,
    NodeStatus,
    Pipeline,
    PipelineConfiguration,
    StepExecution,
    lifecycle_rank,
)
from domain.pipeline_name import pipeline_name_key
from domain.produced_ref import ProducedAssetRef, refs_from_items, upsert_ref

from shared_utilities import name_history
from shared_utilities.dynamo_utils import strip_dynamo_keys
from shared_utilities.pagination import decode_cursor, encode_cursor
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

#: Step lifecycle attributes where the FIRST observation wins. These record when
#: a moment happened rather than what the current state is, so they are written
#: through ``if_not_exists`` and are backfilled even when the status guard
#: rejects the write that carried them (see ``advance_step_lifecycle``).
_FILL_ONCE_ATTRS = frozenset({"start_time", "end_time"})


# Module-level singleton — reused across warm invocations
def _get_dynamodb():
    """Build the DynamoDB resource at repository construction, never at import.

    A module-level ``boto3.resource`` binds botocore to whatever context exists
    at first import — in tests that is the UNMOCKED real client whenever any
    module imports this one before moto starts, the source of
    ResourceNotFoundException flakes under pytest-xdist worker reuse. Repos are
    module-level singletons in every Lambda, so this costs one construction per
    repo per cold start.
    """
    return boto3.resource("dynamodb")


def _serialize_configuration(config: PipelineConfiguration) -> str:
    """Serialize PipelineConfiguration to JSON string for DynamoDB storage."""
    return config.model_dump_json()


def _deserialize_configuration(raw: str | dict) -> PipelineConfiguration:
    """Deserialize PipelineConfiguration from JSON string or dict."""
    data = json.loads(raw) if isinstance(raw, str) else raw
    return PipelineConfiguration.model_validate(data)


def _pipeline_from_item(item: dict[str, Any]) -> Pipeline:
    """Convert a DynamoDB item to a Pipeline domain object.

        Delegates to :meth:`Pipeline.from_dynamo_item` so the case-mapping
        logic stays co-located with the domain model (Complex_Domain pattern
    : Pipelines ``resource_manifest`` and
        ``error_history``).
    """
    return Pipeline.from_dynamo_item(item)


#: Attributes :meth:`PipelineRepository.update` writes — the pipeline's
#: definition, which users (and the patch-adoption worker) edit. Always SET.
_DEFINITION_ATTRS: tuple[str, ...] = (
    "name",
    "description",
    "active",
    "configuration",
    "current_version",
    "edit_revision",
    "tags",
    "auto_adopt_patches",
    "updated_by",
)

#: Nullable definition attributes: SET when present, REMOVEd when ``None`` so
#: clearing one (e.g. dropping team scope) sticks, as the old full-item Put did.
_NULLABLE_DEFINITION_ATTRS: tuple[str, ...] = (
    "team_id",
    "project_id",
    "owner_id",
    "source_template_id",
    "source_template_version",
    # The pipeline's run-as (``domain.run_as``). REMOVEd when cleared: the custom
    # authorizer reads these two attributes on every collections call a node makes.
    "run_as_kind",
    "run_as_id",
    "run_as_set_by",
)

#: Attributes :meth:`PipelineRepository.update` must NEVER write. The Deploy
#: Lambda owns them through targeted writes (``conditional_update_status``,
#: ``finalize_deployment``, ``clear_deployment``, ``ensure_resource_slug``).
#: Writing them back from a copy read before a deploy finished erased the
#: deployment — state machine ARN, manifest, frozen slug — orphaning every live
#: resource and resetting the status the deploy lock depends on. Kept as an
#: explicit list so a new field has to be classified (guarded by a test).
DEPLOY_OWNED_ATTRS: frozenset[str] = frozenset(
    {
        "status",
        "version_token",
        "state_machine_arn",
        "lambda_arns",
        "lambda_role_arns",
        "eventbridge_rule_arns",
        "sqs_queue_arns",
        "scheduler_arns",
        "sfn_role_arn",
        "deployed_version",
        "deployment_error",
        "resource_manifest",
        "resource_slug",
        "error_history",
    }
)


def _definition_update(pipeline: Pipeline, now: str) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Build the SET/REMOVE clauses for a definition-only update.

    Returns ``(update_expression, attribute_names, attribute_values)`` with native
    values (both ``Table`` and ``Table.meta.client`` marshal them).
    """
    values: dict[str, Any] = {
        "name": pipeline.name,
        "description": pipeline.description,
        "active": pipeline.active,
        "configuration": _serialize_configuration(pipeline.configuration),
        "current_version": pipeline.current_version,
        "edit_revision": int(pipeline.edit_revision or 1),
        "tags": list(pipeline.tags),
        "auto_adopt_patches": bool(pipeline.auto_adopt_patches),
        "updated_by": pipeline.updated_by,
        "updated_at": now,
        # GSI2 name-uniqueness key follows the name (case-folded; see check_name_unique).
        "GSI2SK": pipeline_name_key(pipeline.name),
    }
    removes: list[str] = []
    for attr in _NULLABLE_DEFINITION_ATTRS:
        value = getattr(pipeline, attr)
        if value:
            values[attr] = value
        else:
            removes.append(attr)

    names = {f"#{attr}": attr for attr in [*values, *removes]}
    expr = "SET " + ", ".join(f"#{attr} = :{attr}" for attr in values)
    if removes:
        expr += " REMOVE " + ", ".join(f"#{attr}" for attr in removes)
    return expr, names, {f":{attr}": value for attr, value in values.items()}


def _pipeline_to_item(tenant_id: str, pipeline: Pipeline) -> dict[str, Any]:
    """Convert a Pipeline domain object to a DynamoDB item."""
    now = utc_iso()
    item: dict[str, Any] = {
        "PK": f"TENANT#{tenant_id}",
        "SK": f"PIPELINE#{pipeline.pipeline_id}",
        "type": "PIPELINE",
        "pipeline_id": pipeline.pipeline_id,
        "tenant_id": tenant_id,
        "name": pipeline.name,
        "description": pipeline.description,
        "active": pipeline.active,
        "status": pipeline.status.value,
        "configuration": _serialize_configuration(pipeline.configuration),
        "current_version": pipeline.current_version,
        "edit_revision": int(pipeline.edit_revision or 1),
        name_history.NAME_REVISION_ATTR: int(pipeline.name_revision or 1),
        "previous_names": list(pipeline.previous_names or []),
        "created_by": pipeline.created_by,
        "created_at": pipeline.created_at or now,
        "updated_by": pipeline.updated_by,
        "updated_at": now,
        # GSI2 for name uniqueness
        "GSI2PK": f"TENANT#{tenant_id}#NAME",
        "GSI2SK": pipeline_name_key(pipeline.name),
    }

    # Optional fields — only set if present
    if pipeline.resource_slug is not None:
        # Written even when "" — an empty frozen slug (id-only names) is a
        # decision, not an absence, and must survive full-item rewrites.
        item["resource_slug"] = pipeline.resource_slug
    if pipeline.state_machine_arn:
        item["state_machine_arn"] = pipeline.state_machine_arn
    if pipeline.lambda_arns:
        item["lambda_arns"] = pipeline.lambda_arns
    if pipeline.lambda_role_arns:
        item["lambda_role_arns"] = pipeline.lambda_role_arns
    if pipeline.eventbridge_rule_arns:
        item["eventbridge_rule_arns"] = pipeline.eventbridge_rule_arns
    if pipeline.sqs_queue_arns:
        item["sqs_queue_arns"] = pipeline.sqs_queue_arns
    if pipeline.sfn_role_arn:
        item["sfn_role_arn"] = pipeline.sfn_role_arn
    if pipeline.source_template_id:
        item["source_template_id"] = pipeline.source_template_id
    if pipeline.source_template_version:
        item["source_template_version"] = pipeline.source_template_version
    if pipeline.team_id:
        item["team_id"] = pipeline.team_id
    if pipeline.project_id:
        item["project_id"] = pipeline.project_id
    if pipeline.owner_id:
        item["owner_id"] = pipeline.owner_id
    for run_as_attr in ("run_as_kind", "run_as_id", "run_as_set_by"):
        if getattr(pipeline, run_as_attr):
            item[run_as_attr] = getattr(pipeline, run_as_attr)

    # Governance tags. Always emitted, so the stored list is
    # exactly the model's (an empty list included).
    item["tags"] = list(pipeline.tags)
    # Automatic patch adoption opt-out. Stored explicitly so the worker reads the
    # declared value rather than the model default.
    item["auto_adopt_patches"] = bool(pipeline.auto_adopt_patches)

    # Deployed version (the current_version snapshot that is live). Emitted only
    # when set so an undeployed pipeline stays absent rather than 0.
    if pipeline.deployed_version is not None:
        item["deployed_version"] = pipeline.deployed_version

    # Deployment-system fields.
    # Only emitted when set so we do not clobber omitted values on write.
    if pipeline.version_token:
        item["version_token"] = pipeline.version_token
    if pipeline.deployment_error is not None:
        item["deployment_error"] = json.dumps(pipeline.deployment_error, default=str)
    if pipeline.resource_manifest is not None:
        item["resource_manifest"] = json.dumps(pipeline.resource_manifest, default=str)

    return item


class PipelineRepository:
    """DynamoDB repository for pipeline records.

    Key patterns (pipelines table):
      PK: TENANT#{tenant_id}  SK: PIPELINE#{pipeline_id}        — Pipeline record
      PK: TENANT#{tenant_id}  SK: PIPELINE#{id}#VERSION#{n}    — Version snapshot
      PK: TENANT#{tenant_id}  SK: PIPELINE#{id}#DRAFT#{draftId} — Draft snapshot
      PK: TENANT#{tenant_id}  SK: DLQ#{message_id}              — DLQ message

    The DRAFT# family is deliberately disjoint from VERSION#: a
    ``begins_with(PIPELINE#{id}#VERSION#)`` query — the one every versioning
    surface uses — structurally cannot match a draft row, so promotion
    candidates and version history exclude drafts by key family, not by
    filtering. Draft visibility is a second explicit query (list_drafts).

    GSI2: Name uniqueness (GSI2PK: TENANT#{tenant_id}#NAME, GSI2SK: pipeline_name_key(name)).
          Shared with the user's run list (``TENANT#{t}#USER#{u}#RUNGROUPS``, see
          ``infra.run_group_repository``); the partitions cannot collide.
    NOTE: GSI1 REMOVED — OpenSearch replaces all list/filter queries from day one.
    """

    class ConditionalCheckFailed(Exception):
        """Raised when an optimistic-lock conditional write fails.

        The Deploy Lambda catches this to recognise that another
        invocation already won the race and exits silently with the
        ``PIPE_LOCK_CONFLICT`` error code.
        """

    def __init__(self, table_name: str) -> None:
        self._table = _get_dynamodb().Table(table_name)

    # ------------------------------------------------------------------
    # Key helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _pk(tenant_id: str) -> str:
        return f"TENANT#{tenant_id}"

    @staticmethod
    def _pipeline_sk(pipeline_id: str) -> str:
        return f"PIPELINE#{pipeline_id}"

    # ------------------------------------------------------------------
    # Pipeline CRUD
    # ------------------------------------------------------------------

    _EVENT_SOURCE = "media-lake.pipelines"

    @staticmethod
    def _marshal(item: dict[str, Any]) -> dict[str, Any]:
        """Identity: ``Table.meta.client`` carries boto3's resource-level transformer,
        which marshals native values on ``TransactWriteItems`` itself."""
        return item

    def _name_revision_item(
        self,
        tenant_id: str,
        pipeline: Pipeline,
        *,
        revision: int,
        name: str,
        previous_name: str | None,
        changed_at: str,
        changed_by: str | None,
        reason: str,
    ) -> dict[str, Any]:
        return name_history.name_revision_item(
            pk=self._pk(tenant_id),
            tenant_id=tenant_id,
            kind="pipeline",
            resource_id=pipeline.pipeline_id,
            revision=revision,
            name=name,
            previous_name=previous_name,
            changed_at=changed_at,
            changed_by=changed_by,
            reason=reason,
            event_source=self._EVENT_SOURCE,
        )

    def create(self, tenant_id: str, pipeline: Pipeline) -> Pipeline:
        """Put the pipeline (must not exist) and revision 1 of its name timeline, atomically."""
        pipeline.name_revision = 1
        item = _pipeline_to_item(tenant_id, pipeline)
        history = self._name_revision_item(
            tenant_id,
            pipeline,
            revision=1,
            name=pipeline.name,
            previous_name=None,
            changed_at=item["created_at"],
            changed_by=pipeline.created_by,
            reason=name_history.REASON_CREATED,
        )
        try:
            self._table.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table.table_name,
                            "Item": self._marshal(item),
                            "ConditionExpression": (
                                "attribute_not_exists(PK) AND attribute_not_exists(SK)"
                            ),
                        }
                    },
                    name_history.transact_put(self._table.table_name, history, self._marshal),
                ]
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] in (
                "ConditionalCheckFailedException",
                "TransactionCanceledException",
            ):
                raise ValueError(f"Pipeline {pipeline.pipeline_id} already exists") from exc
            raise

        pipeline.created_at = item["created_at"]
        pipeline.updated_at = item["updated_at"]
        return pipeline

    def list_full(self, tenant_id: str) -> list[Pipeline]:
        """Every pipeline row of the tenant, whole (graph + resource manifest).

        Version-snapshot rows (``PIPELINE#{id}#VERSION#{n}``) are filtered out by
        their ``type`` attribute. For readers that need the full configuration —
        the Bin's runnable query, the batch downstream-permission check — which the
        search projection does not carry. Malformed rows are skipped, not fatal.
        """
        pipelines: list[Pipeline] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(self._pk(tenant_id))
            & Key("SK").begins_with("PIPELINE#"),
        }
        while True:
            resp = self._table.query(**kwargs)
            for item in resp.get("Items", []):
                if item.get("type") != "PIPELINE":
                    continue
                try:
                    pipelines.append(Pipeline.from_dynamo_item(item))
                except Exception:  # noqa: BLE001 — skip malformed rows, keep the query alive
                    logger.warning(
                        "Skipping malformed pipeline row", extra={"sk": item.get("SK", "")}
                    )
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                return pipelines
            kwargs["ExclusiveStartKey"] = last_key

    def get(self, tenant_id: str, pipeline_id: str) -> Pipeline | None:
        """GetItem scoped to tenant partition."""
        resp = self._table.get_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._pipeline_sk(pipeline_id),
            }
        )
        item = resp.get("Item")
        if not item:
            return None
        return _pipeline_from_item(item)

    def update(
        self,
        tenant_id: str,
        pipeline: Pipeline,
        *,
        renamed_from: str | None = None,
        changed_by: str | None = None,
        new_version_token: str | None = None,
    ) -> Pipeline:
        """Write the pipeline's DEFINITION back, guarded against stale reads.

        Not a full replacement. Only the definition attributes are written
        (``_DEFINITION_ATTRS`` / ``_NULLABLE_DEFINITION_ATTRS``); the deploy-owned
        ones (:data:`DEPLOY_OWNED_ATTRS` — status, token, ARNs, manifest, slug) are
        left exactly as stored, whatever the in-memory copy holds. Set those
        through the targeted deployment writes instead.

        The write is conditioned on ``version_token`` still being the one this
        copy was read with (``pipeline.version_token``). A deploy that finished
        in between rotated it, so a copy read before the deploy can no longer
        silently revert anything — it raises :class:`ConditionalCheckFailed`
        and the caller reloads and retries. ``new_version_token`` rotates the
        token in the same write (compare-and-swap), for callers that must
        invalidate in-flight deploys.

        When the display name changed, pass the name it HAD as ``renamed_from``:
        the update and the ``NAMEREV#`` history row then commit in one
        transaction, additionally conditioned on the stored ``name_revision``, so a
        rename that committed always has its history row and two concurrent
        renames cannot both claim the same revision.

        Raises:
            ValueError: The pipeline does not exist.
            ConditionalCheckFailed: The record changed since it was read.
        """
        renaming = renamed_from is not None and renamed_from != pipeline.name
        current_revision = int(pipeline.name_revision or 1)
        if renaming:
            pipeline.name_revision = current_revision + 1
            if renamed_from not in pipeline.previous_names:
                pipeline.previous_names = [*pipeline.previous_names, renamed_from]

        now = utc_iso()
        expr, names, values = _definition_update(pipeline, now)
        expr = expr.replace("SET ", "SET #rev = :rev, #prev = :prev, ", 1)
        names["#rev"] = name_history.NAME_REVISION_ATTR
        names["#prev"] = "previous_names"
        values[":rev"] = int(pipeline.name_revision or 1)
        values[":prev"] = list(pipeline.previous_names or [])

        names["#tok"] = "version_token"
        condition = "attribute_exists(PK) AND attribute_exists(SK) AND "
        if pipeline.version_token:
            condition += "#tok = :read_tok"
            values[":read_tok"] = pipeline.version_token
        else:
            condition += "attribute_not_exists(#tok)"
        if new_version_token is not None:
            expr = expr.replace("SET ", "SET #tok = :new_tok, ", 1)
            values[":new_tok"] = new_version_token
        if renaming:
            condition += " AND (attribute_not_exists(#rev) OR #rev = :cur_rev)"
            values[":cur_rev"] = current_revision

        pipeline_id = pipeline.pipeline_id
        key = {"PK": self._pk(tenant_id), "SK": self._pipeline_sk(pipeline_id)}
        try:
            if renaming:
                history = self._name_revision_item(
                    tenant_id,
                    pipeline,
                    revision=pipeline.name_revision,
                    name=pipeline.name,
                    previous_name=renamed_from,
                    changed_at=now,
                    changed_by=changed_by or pipeline.updated_by,
                    reason=name_history.REASON_RENAMED,
                )
                self._table.meta.client.transact_write_items(
                    TransactItems=[
                        {
                            "Update": {
                                "TableName": self._table.table_name,
                                "Key": self._marshal(key),
                                "UpdateExpression": expr,
                                "ConditionExpression": condition,
                                "ExpressionAttributeNames": names,
                                "ExpressionAttributeValues": self._marshal(values),
                            }
                        },
                        name_history.transact_put(self._table.table_name, history, self._marshal),
                    ]
                )
            else:
                self._table.update_item(
                    Key=key,
                    UpdateExpression=expr,
                    ConditionExpression=condition,
                    ExpressionAttributeNames=names,
                    ExpressionAttributeValues=values,
                )
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in (
                "ConditionalCheckFailedException",
                "TransactionCanceledException",
            ):
                raise
            if renaming:
                pipeline.name_revision = current_revision
            if self.get(tenant_id, pipeline_id) is None:
                raise ValueError(f"Pipeline {pipeline_id} not found") from exc
            raise self.ConditionalCheckFailed(
                f"Pipeline {pipeline_id} changed since it was read (deployed, renamed, "
                "or edited concurrently)"
            ) from exc

        if new_version_token is not None:
            pipeline.version_token = new_version_token
        pipeline.updated_at = now
        return pipeline

    def delete(self, tenant_id: str, pipeline_id: str, *, deleted_by: str | None = None) -> None:
        """Delete the pipeline record, leaving a tombstone that keeps its last name.

        Provenance stamps written by this pipeline's runs still cite its id; the
        tombstone is what lets ``GET .../name-history`` and the lineage graph
        answer "what was this" after the record is gone.
        """
        existing = self.get(tenant_id, pipeline_id)
        key = {"PK": self._pk(tenant_id), "SK": self._pipeline_sk(pipeline_id)}
        if existing is None:
            self._table.delete_item(Key=key)
            return
        tombstone = name_history.tombstone_item(
            pk=self._pk(tenant_id),
            tenant_id=tenant_id,
            kind="pipeline",
            resource_id=pipeline_id,
            last_name=existing.name,
            deleted_at=utc_iso(),
            deleted_by=deleted_by,
            event_source=self._EVENT_SOURCE,
        )
        self._table.meta.client.transact_write_items(
            TransactItems=[
                {"Delete": {"TableName": self._table.table_name, "Key": self._marshal(key)}},
                {"Put": {"TableName": self._table.table_name, "Item": self._marshal(tombstone)}},
            ]
        )

    def list_name_history(self, tenant_id: str, pipeline_id: str) -> list[dict[str, Any]]:
        """Every display name the pipeline has had, oldest first (contract ``nameRevision``)."""
        return name_history.list_name_history(
            self._table, self._pk(tenant_id), "pipeline", pipeline_id
        )

    def get_tombstone(self, tenant_id: str, pipeline_id: str) -> dict[str, Any] | None:
        return name_history.get_tombstone(self._table, self._pk(tenant_id), "pipeline", pipeline_id)

    # ------------------------------------------------------------------
    # Environment aliases — durable env→version bindings.
    #   PK: TENANT#{tenant_id}  SK: PIPELINE#{id}#ALIAS#{name}
    # Replaces the former in-memory ``_alias_store`` stub so aliases survive
    # Lambda cold starts, concurrent instances, and redeploys — the store that
    # backs the env→version chips and the guarded promote/alias-move
    # operation.
    # ------------------------------------------------------------------

    @staticmethod
    def _alias_sk(pipeline_id: str, alias: str) -> str:
        return f"PIPELINE#{pipeline_id}#ALIAS#{alias}"

    @staticmethod
    def _alias_sk_prefix(pipeline_id: str) -> str:
        return f"PIPELINE#{pipeline_id}#ALIAS#"

    def set_alias(
        self,
        tenant_id: str,
        pipeline_id: str,
        alias: str,
        *,
        version: int,
        environment: str | None,
        updated_at: str,
    ) -> None:
        """Point an alias at a version (idempotent upsert)."""
        self._table.put_item(
            Item={
                "PK": self._pk(tenant_id),
                "SK": self._alias_sk(pipeline_id, alias),
                "entity_type": "PipelineAlias",
                "pipeline_id": pipeline_id,
                "alias": alias,
                "version": version,
                "environment": environment,
                "updated_at": updated_at,
            }
        )

    def list_aliases(self, tenant_id: str, pipeline_id: str) -> dict[str, dict]:
        """Return ``{alias_name: {version, environment, updated_at}}`` for a pipeline."""
        from boto3.dynamodb.conditions import Key

        result: dict[str, dict] = {}
        params: dict[str, Any] = {
            "KeyConditionExpression": (
                Key("PK").eq(self._pk(tenant_id))
                & Key("SK").begins_with(self._alias_sk_prefix(pipeline_id))
            ),
        }
        while True:
            resp = self._table.query(**params)
            for item in resp.get("Items", []):
                name = item.get("alias")
                if not name:
                    continue
                result[name] = {
                    "version": int(item["version"]) if item.get("version") is not None else None,
                    "environment": item.get("environment"),
                    "updated_at": item.get("updated_at"),
                }
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            params["ExclusiveStartKey"] = last
        return result

    def update_status(
        self,
        tenant_id: str,
        pipeline_id: str,
        status: str,
        resources: dict[str, Any] | None = None,
    ) -> None:
        """Update only the status field (and optionally resource ARNs)."""
        now = utc_iso()
        expr_parts = ["#status = :status", "#updated_at = :now"]
        attr_names: dict[str, str] = {
            "#status": "status",
            "#updated_at": "updated_at",
        }
        attr_values: dict[str, Any] = {
            ":status": status,
            ":now": now,
        }

        if resources:
            for idx, (key, value) in enumerate(resources.items()):
                name_placeholder = f"#r{idx}"
                value_placeholder = f":r{idx}"
                attr_names[name_placeholder] = key
                attr_values[value_placeholder] = value
                expr_parts.append(f"{name_placeholder} = {value_placeholder}")

        self._table.update_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._pipeline_sk(pipeline_id),
            },
            UpdateExpression="SET " + ", ".join(expr_parts),
            ExpressionAttributeNames=attr_names,
            ExpressionAttributeValues=attr_values,
        )

    # ------------------------------------------------------------------
    # Deployment system — optimistic lock + manifest persistence
    # ------------------------------------------------------------------

    def conditional_update_status(
        self,
        tenant_id: str,
        pipeline_id: str,
        expected_token: str,
        expected_status: str,
        new_status: str,
        *,
        new_version_token: str | None = None,
    ) -> None:
        """Atomically transition ``status`` when ``version_token`` matches.

        Used by the Deploy Lambda to acquire the provisioning lock
        (``INITIALIZING → PROVISIONING``) and by the API layer to
        serialise deploy / redeploy / test / delete requests. The
        DynamoDB ``ConditionExpression`` requires the current record
        to have both the expected status and the expected version
        token; any mismatch raises :class:`ConditionalCheckFailed`.

        Args:
            tenant_id: Tenant partition.
            pipeline_id: Pipeline row.
            expected_token: The ``version_token`` the caller believes
                the pipeline currently holds.
            expected_status: The ``status`` value the caller believes
                the pipeline currently holds.
            new_status: The status to write on success.
            new_version_token: Optional replacement version token. When
                supplied it is rotated in the same atomic update. When
                ``None`` the existing token is preserved (used during
                the INITIALIZING → PROVISIONING transition where the
                token must stay stable so stale invocations continue
                to see the same token they were invoked with).

        Raises:
            ConditionalCheckFailed: If the stored ``status`` or
                ``version_token`` does not match the expected values.
        """
        now = utc_iso()
        expr = "SET #status = :new_status, #updated_at = :now"
        attr_names = {"#status": "status", "#updated_at": "updated_at"}
        attr_values: dict[str, Any] = {
            ":new_status": new_status,
            ":expected_status": expected_status,
            ":expected_token": expected_token,
            ":now": now,
        }

        if new_version_token is not None:
            expr += ", #version_token = :new_token"
            attr_names["#version_token"] = "version_token"
            attr_values[":new_token"] = new_version_token

        # When the pipeline has never been deployed, version_token does not
        # exist on the DynamoDB item.  Use attribute_not_exists for that case
        # so the condition doesn't fail on a missing attribute.
        if expected_token:
            condition_expr = "#status = :expected_status AND #version_token_cond = :expected_token"
            attr_names["#version_token_cond"] = "version_token"
        else:
            condition_expr = (
                "#status = :expected_status AND "
                "(attribute_not_exists(#version_token_cond) OR #version_token_cond = :expected_token)"
            )
            attr_names["#version_token_cond"] = "version_token"

        try:
            self._table.update_item(
                Key={
                    "PK": self._pk(tenant_id),
                    "SK": self._pipeline_sk(pipeline_id),
                },
                UpdateExpression=expr,
                ConditionExpression=condition_expr,
                ExpressionAttributeNames=attr_names,
                ExpressionAttributeValues=attr_values,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise self.ConditionalCheckFailed(
                    f"conditional_update_status rejected for pipeline {pipeline_id}"
                ) from exc
            raise

    def finalize_deployment(
        self,
        tenant_id: str,
        pipeline_id: str,
        *,
        status: str,
        version_token: str,
        resource_manifest: dict[str, Any],
        state_machine_arn: str,
        lambda_arns: dict[str, str],
        active: bool | None = None,
        deployed_version: int | None = None,
    ) -> None:
        """Write the final state of a successful deployment in one call.

        Called by the Deploy Lambda after every provisioning tier
        succeeds. The four writes (status, new token, manifest, ARNs)
        happen as a single ``UpdateItem`` so an observer either sees the
        pre-deploy state or the fully-finalised state — never a partial
        mix.

        Args:
            tenant_id: Tenant partition.
            pipeline_id: Pipeline row.
            status: Terminal status to write (typically ``"deployed"``).
            version_token: Fresh UUID rotating the optimistic lock token.
            resource_manifest: Serialized :class:`ResourceManifest` dict
                (as produced by ``ResourceManifest.to_dict()``).
            state_machine_arn: SFN state machine ARN.
            lambda_arns: Mapping ``node_alias -> lambda ARN`` for the
                quick-access ``lambda_arns`` attribute on the row.
            active: When not ``None``, also persists the ``active`` flag so
                the row stays in sync with the live ESM state after deploy.
        """
        now = utc_iso()
        update_expr = (
            "SET #status = :status, #version_token = :token,"
            " #manifest = :manifest, #sfnArn = :sfn,"
            " #lambda_arns = :lambdas, #updated_at = :now"
        )
        attr_names: dict[str, str] = {
            "#status": "status",
            "#version_token": "version_token",
            "#manifest": "resource_manifest",
            "#sfnArn": "state_machine_arn",
            "#lambda_arns": "lambda_arns",
            "#updated_at": "updated_at",
            "#deployment_error": "deployment_error",
        }
        attr_values: dict[str, Any] = {
            ":status": status,
            ":token": version_token,
            ":manifest": json.dumps(resource_manifest, default=str),
            ":sfn": state_machine_arn,
            ":lambdas": lambda_arns,
            ":now": now,
        }
        if active is not None:
            update_expr += ", #active = :active"
            attr_names["#active"] = "active"
            attr_values[":active"] = active
        # Stamp which version is now live so the UI can distinguish the edited
        # version from the deployed one (they diverge after a post-deploy edit).
        if deployed_version is not None:
            update_expr += ", #deployed_version = :deployed_version"
            attr_names["#deployed_version"] = "deployed_version"
            attr_values[":deployed_version"] = deployed_version
        update_expr += " REMOVE #deployment_error"
        self._table.update_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._pipeline_sk(pipeline_id),
            },
            UpdateExpression=update_expr,
            ExpressionAttributeNames=attr_names,
            ExpressionAttributeValues=attr_values,
        )

    def clear_deployment(
        self,
        tenant_id: str,
        pipeline_id: str,
        *,
        new_status: str,
        new_version_token: str,
    ) -> None:
        """Null out deployment-system fields after a successful undeploy.

        Called by the Deploy Lambda after every per-pipeline AWS
        resource has been deleted. Removes ``resource_manifest``,
        ``state_machine_arn``, ``lambda_arns``, and the frozen
        ``resource_slug`` so the pipeline row no
        longer references deleted resources, and rotates the
        ``version_token`` to invalidate any in-flight invocation holding
        the previous token.

        Args:
            tenant_id: Tenant partition.
            pipeline_id: Pipeline row.
            new_status: Terminal status to write (typically
                ``"deleted"`` or ``"draft"``).
            new_version_token: Fresh UUID rotating the optimistic lock.
        """
        now = utc_iso()
        self._table.update_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._pipeline_sk(pipeline_id),
            },
            UpdateExpression=(
                "SET #status = :status, #version_token = :token,"
                " #updated_at = :now"
                " REMOVE #manifest, #sfnArn, #lambda_arns, #deployment_error, #slug"
            ),
            ExpressionAttributeNames={
                "#status": "status",
                "#version_token": "version_token",
                "#updated_at": "updated_at",
                "#manifest": "resource_manifest",
                "#sfnArn": "state_machine_arn",
                "#lambda_arns": "lambda_arns",
                "#deployment_error": "deployment_error",
                # No resources remain to address, so the frozen slug is released:
                # the next deploy names fresh resources after the current name.
                "#slug": "resource_slug",
            },
            ExpressionAttributeValues={
                ":status": new_status,
                ":token": new_version_token,
                ":now": now,
            },
        )

    def check_name_unique(
        self, tenant_id: str, name: str, *, exclude_pipeline_id: str | None = None
    ) -> bool:
        """Query GSI2 for name uniqueness. True when no LIVE pipeline holds *name*.

        Case-insensitive: GSI2SK holds :func:`pipeline_name_key` (normalized and
        case-folded), so "My Pipeline" and "my pipeline" collide. Pass
        ``exclude_pipeline_id`` when renaming, so a pipeline can change the case
        of its own name.

        Deletion is a soft delete — the record stays with ``status="deleted"`` — so
        tombstones are filtered out here. Counting them made a deleted pipeline hold
        its name forever: the name could never be reused, and deploy-time
        re-hydration could not replace a stale default pipeline.

        ``Limit`` is deliberately not set: DynamoDB applies ``Limit`` before the
        filter, so a tombstone occupying the first slot would mask a live match.
        """
        resp = self._table.query(
            IndexName="GSI2",
            KeyConditionExpression="GSI2PK = :pk AND GSI2SK = :name",
            FilterExpression="#s <> :deleted",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":pk": f"TENANT#{tenant_id}#NAME",
                ":name": pipeline_name_key(name),
                ":deleted": DeploymentStatus.DELETED.value,
            },
        )
        return not any(
            exclude_pipeline_id is None or item.get("pipeline_id") != exclude_pipeline_id
            for item in resp.get("Items", [])
        )

    def ensure_resource_slug(self, tenant_id: str, pipeline_id: str, slug: str) -> str:
        """Freeze the pipeline's resource slug, returning the one actually stored.

        Write-once: ``if_not_exists`` keeps a slug that is already set, so two
        concurrent deploys (or a retry) cannot disagree about which names the
        pipeline's resources carry. The returned value is authoritative — use
        it, not the proposed ``slug``, when building resource names.
        """
        resp = self._table.update_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._pipeline_sk(pipeline_id),
            },
            UpdateExpression="SET #slug = if_not_exists(#slug, :slug)",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeNames={"#slug": "resource_slug"},
            ExpressionAttributeValues={":slug": slug},
            ReturnValues="ALL_NEW",
        )
        stored = resp.get("Attributes", {}).get("resource_slug", slug)
        return str(stored)

    # ------------------------------------------------------------------
    # Versioning
    # ------------------------------------------------------------------

    def create_version(
        self,
        tenant_id: str,
        pipeline_id: str,
        version: int,
        snapshot: dict[str, Any],
    ) -> None:
        """PutItem for a version snapshot record."""
        item: dict[str, Any] = {
            "PK": self._pk(tenant_id),
            "SK": f"PIPELINE#{pipeline_id}#VERSION#{version}",
            "type": "PIPELINE_VERSION",
            "pipeline_id": pipeline_id,
            "tenant_id": tenant_id,
            "version": version,
            "snapshot": json.dumps(snapshot, default=str),
            "created_at": utc_iso(),
        }
        self._table.put_item(Item=item)

    def get_version(self, tenant_id: str, pipeline_id: str, version: int) -> dict[str, Any] | None:
        """GetItem for a single version snapshot record (as-ran graph)."""
        resp = self._table.get_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": f"PIPELINE#{pipeline_id}#VERSION#{version}",
            }
        )
        item = resp.get("Item")
        return strip_dynamo_keys(item) if item else None

    # ------------------------------------------------------------------
    # Draft snapshots — separate DRAFT# family
    # ------------------------------------------------------------------

    @staticmethod
    def _draft_sk(pipeline_id: str, draft_id: str) -> str:
        """DRAFT# sort key — deliberately disjoint from the VERSION# family."""
        return f"PIPELINE#{pipeline_id}#DRAFT#{draft_id}"

    def create_draft(self, tenant_id: str, draft: Any) -> None:
        """PutItem for an immutable draft snapshot (:class:`domain.drafts.PipelineDraft`).

        The conditional write enforces immutability: a draft row is written
        exactly once and there is no update path for its manifest.
        """
        item: dict[str, Any] = {
            "PK": self._pk(tenant_id),
            "SK": self._draft_sk(draft.pipeline_id, draft.draft_id),
            "type": "PIPELINE_DRAFT",
            "draft_id": draft.draft_id,
            "pipeline_id": draft.pipeline_id,
            "tenant_id": tenant_id,
            "pipeline_digest": draft.pipeline_digest,
            "manifest": json.dumps(draft.manifest, default=str),
            "created_at": draft.created_at or utc_iso(),
        }
        if draft.created_by:
            item["created_by"] = draft.created_by
        if draft.last_test_run_at:
            item["last_test_run_at"] = draft.last_test_run_at
        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ValueError(f"Draft {draft.draft_id} already exists") from exc
            raise

    def get_draft(self, tenant_id: str, pipeline_id: str, draft_id: str) -> dict[str, Any] | None:
        """GetItem for a single draft snapshot; ``manifest`` is decoded to a dict."""
        resp = self._table.get_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._draft_sk(pipeline_id, draft_id),
            }
        )
        item = resp.get("Item")
        if not item:
            return None
        item = strip_dynamo_keys(item)
        raw_manifest = item.get("manifest")
        if isinstance(raw_manifest, str):
            item["manifest"] = json.loads(raw_manifest) if raw_manifest else {}
        return item

    def list_drafts(
        self,
        tenant_id: str,
        pipeline_id: str,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """List draft snapshots — the deliberate second query over DRAFT#.

        This is the opt-in visibility path: version history and
        compare NEVER see drafts because they query the VERSION# prefix; a
        caller wanting drafts must make this explicit, separate query.
        Manifests are omitted from list results (fetch via :meth:`get_draft`).
        """
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :prefix)",
            "ExpressionAttributeValues": {
                ":pk": self._pk(tenant_id),
                ":prefix": f"PIPELINE#{pipeline_id}#DRAFT#",
            },
            "ScanIndexForward": True,
            "Limit": limit,
        }
        if cursor:
            kwargs["ExclusiveStartKey"] = decode_cursor(cursor)

        resp = self._table.query(**kwargs)
        items = []
        for raw in resp.get("Items", []):
            item = strip_dynamo_keys(raw)
            item.pop("manifest", None)
            items.append(item)
        next_cursor = encode_cursor(resp.get("LastEvaluatedKey"))
        return items, next_cursor

    def touch_draft_last_test_run(self, tenant_id: str, pipeline_id: str, draft_id: str) -> None:
        """Refresh ``last_test_run_at`` so retention counts from the last test run.

        The manifest itself stays immutable — only the retention clock moves.
        """
        self._table.update_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._draft_sk(pipeline_id, draft_id),
            },
            UpdateExpression="SET last_test_run_at = :now",
            ConditionExpression="attribute_exists(PK) AND attribute_exists(SK)",
            ExpressionAttributeValues={":now": utc_iso()},
        )

    def delete_draft(self, tenant_id: str, pipeline_id: str, draft_id: str) -> None:
        """DeleteItem for a draft snapshot (retention sweep only)."""
        self._table.delete_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._draft_sk(pipeline_id, draft_id),
            }
        )

    # ------------------------------------------------------------------
    # Versioning
    # ------------------------------------------------------------------

    def list_versions(
        self,
        tenant_id: str,
        pipeline_id: str,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Query versions by SK prefix, sorted by version number."""
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :prefix)",
            "ExpressionAttributeValues": {
                ":pk": self._pk(tenant_id),
                ":prefix": f"PIPELINE#{pipeline_id}#VERSION#",
            },
            "ScanIndexForward": True,
            "Limit": limit,
        }

        if cursor:
            kwargs["ExclusiveStartKey"] = decode_cursor(cursor)

        resp = self._table.query(**kwargs)
        items = resp.get("Items", [])
        next_cursor = encode_cursor(resp.get("LastEvaluatedKey"))
        return items, next_cursor


def _execution_from_item(item: dict[str, Any]) -> Execution:
    """Convert a DynamoDB item to an Execution domain object.

    Timestamps are stored as ISO 8601 strings directly — no conversion needed.
    """
    return Execution(
        execution_id=item["execution_id"],
        tenant_id=item["tenant_id"],
        pipeline_id=item["pipeline_id"],
        pipeline_name=item.get("pipeline_name", ""),
        pipeline_lineage_id=item.get("pipeline_lineage_id", ""),
        pipeline_version=item.get("pipeline_version"),
        status=ExecutionStatus(item.get("status", "running")),
        state_machine_arn=item.get("state_machine_arn", ""),
        execution_arn=item.get("execution_arn", ""),
        sfn_version_arn=item.get("sfn_version_arn", ""),
        sfn_alias_arn=item.get("sfn_alias_arn", ""),
        start_time=item.get("start_time", ""),
        end_time=item.get("end_time"),
        duration_seconds=int(item["duration_seconds"]) if item.get("duration_seconds") else None,
        error_type=item.get("error_type"),
        error_message=item.get("error_message"),
        failed_state_name=item.get("failed_state_name"),
        trigger_source=item.get("trigger_source"),
        environment_slug=item.get("environment_slug"),
        ttl=int(item["ttl"]) if item.get("ttl") else None,
        source_region=item.get("source_region"),
        source_account_id=item.get("source_account_id"),
        environment_id=item.get("environment_id"),
        # Refs are JSON numbers; DynamoDB hands back Decimal (rendered as strings).
        input_subjects=_floatify(list(item.get("input_subjects", []) or [])),
        produced_assets=refs_from_items(item.get("produced_assets")),
        involved_assets=list(item.get("involved_assets", []) or []),
        trigger_input=item.get("trigger_input"),
        trigger_input_uri=item.get("trigger_input_uri"),
        re_driven_from=item.get("re_driven_from"),
        run_group_id=item.get("run_group_id"),
        fan_out_group_id=item.get("fan_out_group_id"),
        subject_name=item.get("subject_name"),
        # SPAWNED lineage: the trigger worker stamps the row
        # attribute as camelCase parentNodeRunId (the pinned contract name).
        parent_execution_id=item.get("parent_execution_id"),
        parent_node_run_id=item.get("parentNodeRunId") or item.get("parent_node_run_id"),
        parent_pipeline_id=item.get("parent_pipeline_id"),
        initiated_by=item.get("initiated_by"),
        is_test=bool(item.get("is_test", False)),
        draft_id=item.get("draft_id"),
        test_input_source=item.get("test_input_source"),
        test_started_at=item.get("test_started_at"),
        first_node_result_at=item.get("first_node_result_at"),
        effective_path_digest=item.get("effective_path_digest"),
        branch_decision_digest=item.get("branch_decision_digest"),
        correlation_id=item.get("correlation_id"),
        trigger_recorded_at=item.get("trigger_recorded_at"),
        correlation_quality=item.get("correlation_quality"),
        trigger_event_id=item.get("trigger_event_id"),
        trigger_detail_type=item.get("trigger_detail_type"),
        cause_node_run_id=item.get("cause_node_run_id"),
        cause_execution_id=item.get("cause_execution_id"),
        trigger_depth=(
            int(item["trigger_depth"]) if item.get("trigger_depth") is not None else None
        ),
    )


def _execution_to_item(tenant_id: str, execution: Execution) -> dict[str, Any]:
    """Convert an Execution domain object to a DynamoDB item.

    Timestamps are stored as ISO 8601 strings directly.
    """
    item: dict[str, Any] = {
        "PK": f"TENANT#{tenant_id}",
        "SK": f"EXEC#{execution.execution_id}",
        "type": "EXECUTION",
        "execution_id": execution.execution_id,
        "tenant_id": tenant_id,
        "pipeline_id": execution.pipeline_id,
        "pipeline_name": execution.pipeline_name,
        "status": execution.status.value,
        "state_machine_arn": execution.state_machine_arn,
        "execution_arn": execution.execution_arn,
        "start_time": execution.start_time or "",
    }

    if execution.pipeline_version is not None:
        item["pipeline_version"] = execution.pipeline_version
    if execution.sfn_version_arn:
        item["sfn_version_arn"] = execution.sfn_version_arn
    if execution.sfn_alias_arn:
        item["sfn_alias_arn"] = execution.sfn_alias_arn
    if execution.end_time is not None:
        item["end_time"] = execution.end_time
    if execution.duration_seconds is not None:
        item["duration_seconds"] = execution.duration_seconds
    if execution.error_type:
        item["error_type"] = execution.error_type
    if execution.error_message:
        item["error_message"] = execution.error_message
    if execution.failed_state_name:
        item["failed_state_name"] = execution.failed_state_name
    if execution.trigger_source:
        item["trigger_source"] = execution.trigger_source
    if execution.environment_slug:
        item["environment_slug"] = execution.environment_slug
    if execution.ttl is not None:
        item["ttl"] = execution.ttl
    if execution.source_region:
        item["source_region"] = execution.source_region
    if execution.source_account_id:
        item["source_account_id"] = execution.source_account_id
    if execution.environment_id:
        item["environment_id"] = execution.environment_id
    # Subject-asset + trigger-input persistence.
    if execution.input_subjects:
        # DynamoDB has no float type. A region subject (and a rational with a
        # fractional value/rate) contains floats, so normalize exactly as every
        # other arbitrary JSON payload written by this repository.
        item["input_subjects"] = _decimalize(execution.input_subjects)
    if execution.produced_assets:
        # snake_case on the row, like every other attribute here; the API boundary
        # camelCases on the way out (``json_response``).
        item["produced_assets"] = [
            ref.model_dump(exclude_none=True) for ref in execution.produced_assets
        ]
    if execution.involved_assets:
        item["involved_assets"] = execution.involved_assets
    if execution.trigger_input is not None:
        item["trigger_input"] = execution.trigger_input
    if execution.trigger_input_uri:
        item["trigger_input_uri"] = execution.trigger_input_uri
    if execution.re_driven_from:
        item["re_driven_from"] = execution.re_driven_from
    # Run-group membership (trigger-worker-owned; sparse).
    if execution.run_group_id:
        item["run_group_id"] = execution.run_group_id
    # Fan-out group (trigger-worker-owned; sparse).
    if execution.fan_out_group_id:
        item["fan_out_group_id"] = execution.fan_out_group_id
    if execution.pipeline_lineage_id:
        item["pipeline_lineage_id"] = execution.pipeline_lineage_id
    # File the run worked on (trigger-worker-owned; sparse).
    if execution.subject_name:
        item["subject_name"] = execution.subject_name
    if execution.is_test:
        # ``is_test`` is only persisted when True to keep non-test rows compact
        # and to make sparse-index filtering trivial in the future.
        item["is_test"] = True
    # Draft-test identity, past-input provenance, baseline, and
    # readiness-rail digests. Sparse: only persisted when set.
    if execution.draft_id:
        item["draft_id"] = execution.draft_id
    if execution.test_input_source:
        item["test_input_source"] = execution.test_input_source
    if execution.test_started_at:
        item["test_started_at"] = execution.test_started_at
    if execution.first_node_result_at:
        item["first_node_result_at"] = execution.first_node_result_at
    if execution.effective_path_digest:
        item["effective_path_digest"] = execution.effective_path_digest
    if execution.branch_decision_digest:
        item["branch_decision_digest"] = execution.branch_decision_digest
    # Trigger-worker-owned causation evidence (sparse).
    if execution.correlation_id:
        item["correlation_id"] = execution.correlation_id
    if execution.trigger_recorded_at:
        item["trigger_recorded_at"] = execution.trigger_recorded_at
    # Cause vocabulary, sparse for the same reason: the trigger worker's stamp
    # is if_not_exists, so a create that carries them must not write blanks.
    for key in (
        "correlation_quality",
        "trigger_event_id",
        "trigger_detail_type",
        "cause_node_run_id",
        "cause_execution_id",
    ):
        value = getattr(execution, key)
        if value:
            item[key] = value
    if execution.trigger_depth is not None:
        item["trigger_depth"] = int(execution.trigger_depth)

    return item


def _step_sk(execution_id: str, step_name: str, attempt: int) -> str:
    """Attempt-scoped step-row sort key."""
    return f"EXEC#{execution_id}#STEP#{step_name}#ATTEMPT#{attempt}"


def _node_run_gsi1pk(tenant_id: str, node_run_id: str) -> str:
    """Sparse GSI1 partition key joining node_run_id → owning execution."""
    return f"TENANT#{tenant_id}#NODERUN#{node_run_id}"


def _step_prefix(execution_id: str) -> str:
    """begins_with prefix matching all step rows of an execution."""
    return f"EXEC#{execution_id}#STEP#"


def _model_cost_sk(execution_id: str, invocation_id: str) -> str:
    """Model-ledger row sort key — one per Models Service invocation."""
    return f"EXEC#{execution_id}#MODELCOST#{invocation_id}"


def _model_cost_prefix(execution_id: str) -> str:
    """begins_with prefix matching all model-ledger rows of an execution."""
    return f"EXEC#{execution_id}#MODELCOST#"


def _model_cost_to_item(tenant_id: str, record: ModelCostRecord) -> dict[str, Any]:
    """Ledger row. ``total_cost_usd`` is stored as a Decimal or omitted — never a
    float (DynamoDB rejects them) and never ``0`` for an unpriced invocation."""
    item: dict[str, Any] = {
        "PK": f"TENANT#{tenant_id}",
        "SK": _model_cost_sk(record.execution_id, record.invocation_id),
        "type": "MODEL_COST",
        "tenant_id": tenant_id,
        "execution_id": record.execution_id,
        "invocation_id": record.invocation_id,
        "logical_model_id": record.logical_model_id,
        "currency": record.currency,
        "unpriced": bool(record.unpriced),
        "usage": _decimalize(record.usage) if record.usage else {},
        "created_at": utc_iso(),
    }
    for key in (
        "pipeline_id",
        "node_id",
        "node_run_id",
        "provider",
        "provider_model_id",
        "invocation_type",
        "executed_at",
        "source_service",
    ):
        value = getattr(record, key)
        if value:
            item[key] = value
    if record.total_cost_usd is not None:
        item["total_cost_usd"] = Decimal(str(record.total_cost_usd))
    return item


def _model_cost_from_item(item: dict[str, Any]) -> ModelCostRecord:
    total = item.get("total_cost_usd")
    usage = item.get("usage")
    return ModelCostRecord(
        invocation_id=item["invocation_id"],
        execution_id=item["execution_id"],
        tenant_id=item.get("tenant_id", ""),
        pipeline_id=item.get("pipeline_id"),
        node_id=item.get("node_id"),
        node_run_id=item.get("node_run_id"),
        logical_model_id=item.get("logical_model_id", ""),
        provider=item.get("provider"),
        provider_model_id=item.get("provider_model_id"),
        invocation_type=item.get("invocation_type"),
        total_cost_usd=float(total) if total is not None else None,
        currency=item.get("currency") or "USD",
        unpriced=bool(item.get("unpriced", total is None)),
        usage=_floatify(usage) if isinstance(usage, dict) else {},
        executed_at=item.get("executed_at"),
        source_service=item.get("source_service"),
    )


def _decimalize(value: Any) -> Any:
    """Floats → Decimal recursively, for DynamoDB writes."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: _decimalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decimalize(v) for v in value]
    return value


def _floatify(value: Any) -> Any:
    """Decimal → int/float recursively, for reads."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _floatify(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_floatify(v) for v in value]
    return value


def _step_to_item(tenant_id: str, step: StepExecution) -> dict[str, Any]:
    """Convert a StepExecution to a DynamoDB item (only non-empty attrs)."""
    item: dict[str, Any] = {
        "PK": f"TENANT#{tenant_id}",
        "SK": _step_sk(step.execution_id, step.step_name, step.attempt),
        "type": "STEP_EXECUTION",
        "execution_id": step.execution_id,
        "tenant_id": tenant_id,
        "step_name": step.step_name,
        "attempt": step.attempt,
        "status": step.status.value,
    }
    optional = {
        "node_instance_id": step.node_instance_id,
        "node_version": step.node_version,
        "node_run_id": step.node_run_id,
        "start_time": step.start_time,
        "end_time": step.end_time,
        "duration_ms": step.duration_ms,
        "error_type": step.error_type,
        "error_message": step.error_message,
        "branch_taken": step.branch_taken,
        "item_count": step.item_count,
        # Playback ordering evidence — SFN history ids of the advancing
        # lifecycle observation.
        "source_event_id": step.source_event_id,
        "previous_source_event_id": step.previous_source_event_id,
        # Chunk-first Map identity — prepare-persisted.
        "map_run_id": step.map_run_id,
        "map_manifest_uri": step.map_manifest_uri,
        "chunk_count": step.chunk_count,
        "step_manifest_uri": step.step_manifest_uri,
        "child_execution_id": step.child_execution_id,
        "child_pipeline_id": step.child_pipeline_id,
        # Exact middleware moments (sparse).
        "step_effects_recorded_at": step.step_effects_recorded_at,
        "reused_at": step.reused_at,
        # "reused from" provenance.
        "reused_from_execution_id": step.reused_from_execution_id,
        "reused_from_step_manifest_uri": step.reused_from_step_manifest_uri,
        # Observability coordinates — the row describes where its own evidence
        # lives (log group/stream + the documents it wrote).
        "log_group": step.log_group,
        "log_stream": step.log_stream,
        "lambda_request_id": step.lambda_request_id,
        "retry_count": step.retry_count,
        "document_uris": step.document_uris,
        "artifacts": step.artifacts,
        # Metered units for cost attribution. Facts, not money — pricing happens
        # on the read path against a versioned book (domain/price_book.py).
        "metered_units": _metered_units_for_write(step.metered_units),
        # Round-trips with the read model so a writer that re-puts a row it read
        # does not strip the attribution the NodeRun ingest recorded.
        "model_invocations": step.model_invocations or None,
        "state_writes": step.state_writes or None,
        "state_writes_truncated": True if step.state_writes_truncated else None,
    }
    for key, value in optional.items():
        if value is not None:
            item[key] = value
    if step.reused:
        item["reused"] = True
    return item


def _step_from_item(item: dict[str, Any]) -> StepExecution:
    """Convert a DynamoDB item to a StepExecution domain object."""
    return StepExecution(
        execution_id=item["execution_id"],
        tenant_id=item["tenant_id"],
        step_name=item["step_name"],
        attempt=int(item["attempt"]),
        status=NodeStatus(item.get("status", "pending")),
        node_instance_id=item.get("node_instance_id"),
        node_version=item.get("node_version"),
        node_run_id=item.get("node_run_id"),
        start_time=item.get("start_time"),
        end_time=item.get("end_time"),
        duration_ms=int(item["duration_ms"]) if item.get("duration_ms") is not None else None,
        error_type=item.get("error_type"),
        error_message=item.get("error_message"),
        branch_taken=item.get("branch_taken"),
        item_count=int(item["item_count"]) if item.get("item_count") is not None else None,
        source_event_id=item.get("source_event_id"),
        previous_source_event_id=item.get("previous_source_event_id"),
        map_run_id=item.get("map_run_id"),
        map_manifest_uri=item.get("map_manifest_uri"),
        chunk_count=int(item["chunk_count"]) if item.get("chunk_count") is not None else None,
        step_manifest_uri=item.get("step_manifest_uri"),
        reused=bool(item.get("reused", False)),
        step_effects_recorded_at=item.get("step_effects_recorded_at"),
        reused_at=item.get("reused_at"),
        child_execution_id=item.get("child_execution_id"),
        child_pipeline_id=item.get("child_pipeline_id"),
        failure_handled=item.get("failure_handled") or None,
        reused_from_execution_id=item.get("reused_from_execution_id"),
        reused_from_step_manifest_uri=item.get("reused_from_step_manifest_uri"),
        log_group=item.get("log_group"),
        log_stream=item.get("log_stream"),
        lambda_request_id=item.get("lambda_request_id"),
        retry_count=int(item["retry_count"]) if item.get("retry_count") is not None else None,
        document_uris=_str_map(item.get("document_uris")),
        artifacts=_artifact_list(item.get("artifacts")),
        metered_units=_metered_unit_list(item.get("metered_units")),
        model_invocations=_model_invocation_list(item.get("model_invocations")),
        state_writes=_state_write_list(item.get("state_writes")),
        state_writes_truncated=bool(item.get("state_writes_truncated")) or None,
    )


def _state_write_list(value: Any) -> list[dict[str, Any]] | None:
    """Coerce stored state-write entries (``Decimal`` revisions and sizes → ``int``)."""
    if not isinstance(value, list) or not value:
        return None
    out: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        coerced = dict(entry)
        for key in ("revision", "size_bytes"):
            if coerced.get(key) is not None:
                coerced[key] = int(coerced[key])
        if "overflow" in coerced:
            coerced["overflow"] = bool(coerced["overflow"])
        out.append(coerced)
    return out or None


def _model_invocation_list(value: Any) -> list[dict[str, Any]] | None:
    """Coerce stored model-invocation records (``Decimal`` → ``int`` versions)."""
    if not isinstance(value, list) or not value:
        return None
    records: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        record = {str(k): v for k, v in entry.items() if v is not None and v != ""}
        version = record.get("prompt_version")
        if version is not None:
            try:
                record["prompt_version"] = int(version)
            except (TypeError, ValueError):
                record.pop("prompt_version")
        if record:
            records.append(record)
    return records or None


def _str_map(value: Any) -> dict[str, str] | None:
    """Coerce a DynamoDB map to ``{str: str}``, or ``None`` when absent/empty."""
    if not isinstance(value, dict) or not value:
        return None
    return {str(k): str(v) for k, v in value.items()}


def _artifact_list(value: Any) -> list[dict[str, Any]] | None:
    """Coerce a DynamoDB list of artifact records, normalising numerics.

    DynamoDB returns numbers as ``Decimal``; ``size_bytes`` is coerced to
    ``int`` so the API response carries a JSON number rather than a string.
    """
    if not isinstance(value, list) or not value:
        return None
    records: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        record = dict(entry)
        size = record.get("size_bytes")
        if size is not None:
            try:
                record["size_bytes"] = int(size)
            except (TypeError, ValueError):
                record.pop("size_bytes")
        records.append(record)
    return records or None


def _metered_units_for_write(value: Any) -> list[dict[str, Any]] | None:
    """Prepare metered units for DynamoDB.

    ``quantity`` is a float on the wire (a GB-second figure is fractional), and
    DynamoDB rejects Python floats outright. It is converted via ``Decimal(str(...))``
    — going through the string form is what avoids inheriting the binary float's
    representation error into the stored number.
    """
    if not isinstance(value, list) or not value:
        return None
    records: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        record = dict(entry)
        quantity = record.get("quantity")
        if quantity is None:
            continue
        try:
            record["quantity"] = Decimal(str(quantity))
        except (TypeError, ValueError, InvalidOperation):
            continue
        records.append(record)
    return records or None


def _metered_unit_list(value: Any) -> list[dict[str, Any]] | None:
    """Coerce a DynamoDB list of metered-unit records.

    ``quantity`` comes back as ``Decimal`` and is converted to ``float`` so the
    API emits a JSON number. A record without a usable service/unit/quantity is
    DROPPED rather than defaulted: a unit whose quantity cannot be read is not a
    zero-quantity unit, and pricing a fabricated zero would understate the run.
    """
    if not isinstance(value, list) or not value:
        return None
    records: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        service = entry.get("service")
        unit = entry.get("unit")
        if not service or not unit:
            continue
        try:
            quantity = float(entry.get("quantity"))
        except (TypeError, ValueError):
            continue
        record: dict[str, Any] = {
            "service": str(service),
            "unit": str(unit),
            "quantity": quantity,
            "source": str(entry.get("source") or "reported"),
        }
        if entry.get("resource"):
            record["resource"] = str(entry["resource"])
        records.append(record)
    return records or None


class StaleExecutionEvent(Exception):
    """An event of an earlier redrive attempt reached a row that has moved on."""

    def __init__(self, execution_id: str, event_redrive_count: int) -> None:
        super().__init__(
            f"Execution {execution_id}: event of redrive attempt {event_redrive_count} is stale"
        )
        self.execution_id = execution_id
        self.event_redrive_count = event_redrive_count


class ExecutionRepository:
    """DynamoDB repository for execution records.

    Key patterns (pipeline-executions table):
      PK: TENANT#{tenant_id}  SK: EXEC#{execution_id}                        — Execution record
      PK: TENANT#{tenant_id}  SK: EXEC#{id}#STEP#{step_name}#ATTEMPT#{epoch} — Step execution
      PK: CIRCUIT#{env}#{node_type}#{step_id}  SK: STATE                     — Circuit breaker (V1.1)
    """

    def __init__(self, table_name: str) -> None:
        self._table = _get_dynamodb().Table(table_name)

    # ------------------------------------------------------------------
    # Key helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _pk(tenant_id: str) -> str:
        return f"TENANT#{tenant_id}"

    @staticmethod
    def _exec_sk(execution_id: str) -> str:
        return f"EXEC#{execution_id}"

    # ------------------------------------------------------------------
    # Execution CRUD
    # ------------------------------------------------------------------

    def create_execution(self, tenant_id: str, execution: Execution) -> Execution:
        """PutItem for a new execution record."""
        item = _execution_to_item(tenant_id, execution)

        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ValueError(f"Execution {execution.execution_id} already exists") from exc
            raise

        return execution

    def record_run_starter(
        self, tenant_id: str, execution_id: str, pipeline_id: str, user_id: str
    ) -> None:
        """Write the person who started a run onto its row, creating the row if needed.

        Called BEFORE the run starts. The custom authorizer reads ``started_by_user_id``
        to decide whose collections a node of this run reaches (design: pipeline-run-as).
        Written once (``if_not_exists``), with the identity keys, so the row exists
        whichever writer arrives first and nothing later can replace the starter.
        """
        self._table.update_item(
            Key={"PK": self._pk(tenant_id), "SK": self._exec_sk(execution_id)},
            UpdateExpression=(
                "SET #eid = if_not_exists(#eid, :eid), #tid = if_not_exists(#tid, :tid), "
                "#pid = if_not_exists(#pid, :pid), #type = if_not_exists(#type, :type), "
                "#sbu = if_not_exists(#sbu, :sbu)"
            ),
            ExpressionAttributeNames={
                "#eid": "execution_id",
                "#tid": "tenant_id",
                "#pid": "pipeline_id",
                "#type": "type",
                "#sbu": "started_by_user_id",
            },
            ExpressionAttributeValues={
                ":eid": execution_id,
                ":tid": tenant_id,
                ":pid": pipeline_id,
                ":type": "EXECUTION",
                ":sbu": user_id,
            },
        )

    def record_run_root(
        self, tenant_id: str, execution_id: str, pipeline_id: str, root_execution_id: str
    ) -> None:
        """Write the run at the top of a run's chain onto its row, BEFORE the run starts.

        A child of the run reads it (the trigger worker's ``_root_execution_id``) and is
        refused when it is missing. Written once, with the identity keys, like
        :meth:`record_run_starter`.
        """
        self._table.update_item(
            Key={"PK": self._pk(tenant_id), "SK": self._exec_sk(execution_id)},
            UpdateExpression=(
                "SET #eid = if_not_exists(#eid, :eid), #tid = if_not_exists(#tid, :tid), "
                "#pid = if_not_exists(#pid, :pid), #type = if_not_exists(#type, :type), "
                "#rex = if_not_exists(#rex, :rex)"
            ),
            ExpressionAttributeNames={
                "#eid": "execution_id",
                "#tid": "tenant_id",
                "#pid": "pipeline_id",
                "#type": "type",
                "#rex": "root_execution_id",
            },
            ExpressionAttributeValues={
                ":eid": execution_id,
                ":tid": tenant_id,
                ":pid": pipeline_id,
                ":type": "EXECUTION",
                ":rex": root_execution_id,
            },
        )

    def get_execution(self, tenant_id: str, execution_id: str) -> Execution | None:
        """GetItem scoped to tenant partition."""
        resp = self._table.get_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._exec_sk(execution_id),
            }
        )
        item = resp.get("Item")
        if not item:
            return None
        return _execution_from_item(item)

    def execution_exists(self, tenant_id: str, execution_id: str) -> bool:
        """Whether this table holds a row for the run, however little it carries.

        A strongly consistent key-only read. The row may be the trigger worker's
        skeleton (no status yet), which :meth:`get_execution` is not meant to parse.
        """
        resp = self._table.get_item(
            Key={"PK": self._pk(tenant_id), "SK": self._exec_sk(execution_id)},
            ProjectionExpression="PK",
            ConsistentRead=True,
        )
        return bool(resp.get("Item"))

    def update_execution(
        self,
        tenant_id: str,
        execution_id: str,
        updates: dict[str, Any],
        remove: Sequence[str] = (),
        *,
        event_redrive_count: int | None = None,
    ) -> None:
        """UpdateItem with dynamic attribute updates.

        ``updates`` are SET; ``remove`` names attributes to REMOVE in the same write.

        ``event_redrive_count`` is the redrive count of the Step Functions event being
        applied (0 for the first attempt). The write is refused with
        :class:`StaleExecutionEvent` when the row already belongs to a later attempt
        (``redrive_count`` above the event's), so a late or replayed event of an
        earlier attempt cannot undo a Resume. The applied count is stored.
        """
        if not updates and not remove:
            return

        expr_parts: list[str] = []
        remove_parts: list[str] = []
        attr_names: dict[str, str] = {}
        attr_values: dict[str, Any] = {}

        for idx, (key, value) in enumerate(updates.items()):
            name_placeholder = f"#f{idx}"
            value_placeholder = f":v{idx}"
            attr_names[name_placeholder] = key
            attr_values[value_placeholder] = value
            expr_parts.append(f"{name_placeholder} = {value_placeholder}")
        for idx, key in enumerate(remove):
            attr_names[f"#r{idx}"] = key
            remove_parts.append(f"#r{idx}")

        condition = "attribute_exists(PK)"
        if event_redrive_count is not None:
            attr_names["#rc"] = "redrive_count"
            attr_values[":erc"] = event_redrive_count
            condition += " AND (attribute_not_exists(#rc) OR #rc <= :erc)"
            expr_parts.insert(0, "#rc = :erc")
        expression = ""
        if expr_parts:
            expression += "SET " + ", ".join(expr_parts)
        if remove_parts:
            expression += " REMOVE " + ", ".join(remove_parts)

        key = {"PK": self._pk(tenant_id), "SK": self._exec_sk(execution_id)}
        try:
            self._table.update_item(
                Key=key,
                UpdateExpression=expression.strip(),
                ExpressionAttributeNames=attr_names,
                ConditionExpression=condition,
                **({"ExpressionAttributeValues": attr_values} if attr_values else {}),
            )
        except ClientError as exc:
            if (
                event_redrive_count is not None
                and exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"
                and self._table.get_item(Key=key, ConsistentRead=True).get("Item")
            ):
                raise StaleExecutionEvent(execution_id, event_redrive_count) from exc
            raise

    def mark_execution_resumed(self, tenant_id: str, execution_id: str, redrive_count: int) -> bool:
        """Move a redriven execution back to ``running`` as its Resume is accepted.

        Clears what described the attempt that ended (error fields, end time, duration, ttl:
        a running execution carries none) and stamps ``redrive_count``. Only applies when the
        row belongs to an earlier attempt, so a Resume whose response is slow cannot reopen a
        run whose redriven attempt already ended. Returns whether the row changed.
        """
        try:
            self._table.update_item(
                Key={"PK": self._pk(tenant_id), "SK": self._exec_sk(execution_id)},
                UpdateExpression=(
                    "SET #s = :running, #rc = :n "
                    "REMOVE end_time, duration_seconds, error_type, error_message, #ttl"
                ),
                ExpressionAttributeNames={"#s": "status", "#rc": "redrive_count", "#ttl": "ttl"},
                ExpressionAttributeValues={":running": "running", ":n": redrive_count},
                ConditionExpression=(
                    "attribute_exists(PK) AND (attribute_not_exists(#rc) OR #rc < :n)"
                ),
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def merge_execution_defaults(
        self,
        tenant_id: str,
        execution_id: str,
        defaults: dict[str, Any],
    ) -> None:
        """UpdateItem writing each attribute only when it is absent.

        The disjoint-writer merge primitive: the trigger worker may have
        created the row skeleton (identity + run_group_id) before the SFN
        status event arrives, or vice versa — each writer merges around the
        other via ``if_not_exists`` so neither ever clobbers. Used by the
        execution event processor's create-collision path for the RUNNING
        creation fields (status/start_time/pipeline_name/asset persistence).
        """
        if not defaults:
            return

        expr_parts: list[str] = []
        attr_names: dict[str, str] = {}
        attr_values: dict[str, Any] = {}
        for idx, (key, value) in enumerate(defaults.items()):
            name_placeholder = f"#d{idx}"
            value_placeholder = f":d{idx}"
            attr_names[name_placeholder] = key
            attr_values[value_placeholder] = value
            expr_parts.append(
                f"{name_placeholder} = if_not_exists({name_placeholder}, {value_placeholder})"
            )

        self._table.update_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._exec_sk(execution_id),
            },
            UpdateExpression="SET " + ", ".join(expr_parts),
            ExpressionAttributeNames=attr_names,
            ExpressionAttributeValues=attr_values,
            ConditionExpression="attribute_exists(PK)",
        )

    # ------------------------------------------------------------------
    # Readiness rails + baseline writes on execution records
    # ------------------------------------------------------------------

    def write_execution_digests(
        self,
        tenant_id: str,
        execution_id: str,
        *,
        effective_path_digest: str | None = None,
        branch_decision_digest: str | None = None,
    ) -> bool:
        """Write the re-execution readiness digests onto an execution record.

        Write-only rails — persisted by the SFN-log ingest
        consumer with no reader yet. Attribute-scoped ``UpdateItem`` so the
        write merges around trigger-worker-owned attributes. Returns
        ``False`` when the execution row does not exist (event raced ahead of
        the execution record; a later delivery will land it).
        """
        updates: dict[str, Any] = {}
        if effective_path_digest:
            updates["effective_path_digest"] = effective_path_digest
        if branch_decision_digest:
            updates["branch_decision_digest"] = branch_decision_digest
        if not updates:
            return False
        try:
            self.update_execution(tenant_id, execution_id, updates)
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def record_first_node_result(
        self, tenant_id: str, execution_id: str, completed_at: str
    ) -> bool:
        """Close the interval at the FIRST NodeRunCompleted.

        Conditional write — ``first_node_result_at`` is set exactly once; any
        subsequent node completion is a no-op, so at-least-once delivery and
        out-of-order events cannot move the baseline. Returns ``True`` when
        this call closed the interval.
        """
        try:
            self._table.update_item(
                Key={
                    "PK": self._pk(tenant_id),
                    "SK": self._exec_sk(execution_id),
                },
                UpdateExpression="SET first_node_result_at = :ts",
                ConditionExpression=(
                    "attribute_exists(PK) AND attribute_not_exists(first_node_result_at)"
                ),
                ExpressionAttributeValues={":ts": completed_at},
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def list_referenced_draft_ids(self, tenant_id: str) -> set[str]:
        """Return the draft ids referenced by hot-window executions of a tenant.

        Used by the draft retention sweep: a draft referenced by
        any execution still present in the hot store must never be swept —
        deleting it would orphan the manifest the run's as-ran view uses.
        Only execution rows carry ``draft_id`` (sparse), so the filtered query
        returns a small set.
        """
        draft_ids: set[str] = set()
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(self._pk(tenant_id))
            & Key("SK").begins_with("EXEC#"),
            "FilterExpression": "attribute_exists(draft_id)",
            "ProjectionExpression": "draft_id",
        }
        while True:
            resp = self._table.query(**kwargs)
            for item in resp.get("Items", []):
                if item.get("draft_id"):
                    draft_ids.add(str(item["draft_id"]))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return draft_ids

    # ------------------------------------------------------------------
    # Step execution rows — attempt-keyed
    # ------------------------------------------------------------------

    def put_step_execution(self, tenant_id: str, step: StepExecution) -> StepExecution:
        """Write (or overwrite) a step-execution row.

        A plain ``PutItem`` is intentional for the domain-level model round
        trip; the event-ingest consumers use attribute-scoped
        ``UpdateItem`` instead so disjoint writers never clobber.
        """
        self._table.put_item(Item=_step_to_item(tenant_id, step))
        return step

    def get_step_execution(
        self, tenant_id: str, execution_id: str, step_name: str, attempt: int
    ) -> StepExecution | None:
        """GetItem for a single attempt-scoped step row."""
        resp = self._table.get_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": _step_sk(execution_id, step_name, attempt),
            }
        )
        item = resp.get("Item")
        return _step_from_item(item) if item else None

    def list_step_executions(self, tenant_id: str, execution_id: str) -> list[StepExecution]:
        """List all step rows for an execution (strong-consistency point-read
        of the step collection via begins_with — no GSI)."""
        steps: list[StepExecution] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(self._pk(tenant_id))
            & Key("SK").begins_with(_step_prefix(execution_id)),
            "ConsistentRead": True,
        }
        while True:
            resp = self._table.query(**kwargs)
            steps.extend(_step_from_item(it) for it in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return steps

    # ------------------------------------------------------------------
    # Model-cost ledger
    # ------------------------------------------------------------------

    def put_model_cost(self, tenant_id: str, record: ModelCostRecord) -> bool:
        """Write one ledger row; returns False when it already existed.

        Idempotent on ``invocation_id``: EventBridge delivers at-least-once and a
        redelivered ``ModelInvoked`` must not count the same call twice. The
        conditional put is the whole idempotency story — there is no aggregate to
        keep in step, readers sum the rows.
        """
        try:
            self._table.put_item(
                Item=_model_cost_to_item(tenant_id, record),
                ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def list_model_costs(self, tenant_id: str, execution_id: str) -> list[ModelCostRecord]:
        """All ledger rows for an execution (strongly consistent begins_with)."""
        records: list[ModelCostRecord] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(self._pk(tenant_id))
            & Key("SK").begins_with(_model_cost_prefix(execution_id)),
            "ConsistentRead": True,
        }
        while True:
            resp = self._table.query(**kwargs)
            records.extend(_model_cost_from_item(it) for it in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return records

    def advance_step_lifecycle(
        self,
        tenant_id: str,
        execution_id: str,
        step_name: str,
        attempt: int,
        *,
        status: NodeStatus,
        lifecycle_attrs: dict[str, Any] | None = None,
    ) -> bool:
        """Attribute-scoped, epoch-guarded lifecycle write for a step row.

        Owns ONLY lifecycle attributes (``status`` + timing/branch/item/error
        supplied in ``lifecycle_attrs``); never touches I/O attributes (owned by
        the middleware consumer). Uses a conditional ``UpdateItem`` so
        the write applies only when it strictly advances per the advance guard:
        a newer ``redrive_epoch`` always wins; at equal epoch only a
        strictly-higher lifecycle rank wins. Idempotent + safe under
        at-least-once, out-of-order delivery.

        ``attempt`` is the redrive epoch: step rows are keyed by it,
        so a same-epoch write targets one row and the guard compares lifecycle
        rank; a new epoch lands on a new row (fresh → always advances).

        Returns ``True`` if the write was applied, ``False`` if the guard
        rejected it as stale (a normal, non-error outcome).
        """
        rank = lifecycle_rank(status)
        names = {"#st": "status", "#rk": "_lifecycle_rank", "#ep": "redrive_epoch"}
        values: dict[str, Any] = {
            ":st": status.value,
            ":rk": rank,
            ":ep": attempt,
            ":type": "STEP_EXECUTION",
            ":exec": execution_id,
            ":tenant": tenant_id,
            ":step": step_name,
            ":attempt": attempt,
        }
        set_parts = [
            "#st = :st",
            "#rk = :rk",
            "#ep = :ep",
            "#type = :type",
            "execution_id = :exec",
            "tenant_id = :tenant",
            "step_name = :step",
            "#attempt = :attempt",
        ]
        names["#type"] = "type"
        names["#attempt"] = "attempt"
        fill_only: dict[str, Any] = {}
        for i, (attr, val) in enumerate((lifecycle_attrs or {}).items()):
            if val is None:
                continue
            names[f"#a{i}"] = attr
            values[f":a{i}"] = val
            if attr in _FILL_ONCE_ATTRS:
                # First observation wins. These are timestamps of a moment, not
                # a current state, so a later event that happens to mention the
                # same moment must not overwrite an earlier, more accurate one.
                fill_only[attr] = val
                set_parts.append(f"#a{i} = if_not_exists(#a{i}, :a{i})")
            else:
                set_parts.append(f"#a{i} = :a{i}")

        # Guard: apply when the row is new (no rank yet) OR the incoming epoch is
        # newer OR (same epoch AND strictly-higher rank).
        condition = "attribute_not_exists(#rk) OR :ep > #ep OR (:ep = #ep AND :rk > #rk)"
        try:
            self._table.update_item(
                Key={
                    "PK": self._pk(tenant_id),
                    "SK": _step_sk(execution_id, step_name, attempt),
                },
                UpdateExpression="SET " + ", ".join(set_parts),
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                # The STATUS did not advance — correct, and the guard's job. But
                # the rejected write may have carried timestamps, and discarding
                # those loses a fact rather than preventing a regression.
                #
                # Delivery is at-least-once and out-of-order, so a step's RUNNING
                # event can arrive AFTER its terminal event. The whole update is
                # one conditional UpdateItem, so that late RUNNING was rejected
                # together with its start_time and the row ended up with an
                # end_time, no start_time and therefore no duration.
                #
                # Backfill only the never-yet-set timestamps, and never touch
                # status/rank/epoch — monotonicity is fully preserved while a
                # moment that was genuinely observed is still recorded.
                if fill_only:
                    self._backfill_step_timestamps(
                        tenant_id, execution_id, step_name, attempt, fill_only
                    )
                return False
            raise

    def _backfill_step_timestamps(
        self,
        tenant_id: str,
        execution_id: str,
        step_name: str,
        attempt: int,
        timestamps: dict[str, Any],
    ) -> None:
        """Set absent step timestamps without touching lifecycle state.

        Unguarded by rank on purpose (see the caller): every attribute is written
        through ``if_not_exists``, so this can only ever fill a hole. It also
        requires the row to already exist, so it cannot resurrect a step no writer
        has claimed. Best-effort — a failure costs a duration, not correctness.
        """
        names: dict[str, str] = {}
        values: dict[str, Any] = {}
        parts: list[str] = []
        for i, (attr, val) in enumerate(timestamps.items()):
            names[f"#t{i}"] = attr
            values[f":t{i}"] = val
            parts.append(f"#t{i} = if_not_exists(#t{i}, :t{i})")
        try:
            self._table.update_item(
                Key={
                    "PK": self._pk(tenant_id),
                    "SK": _step_sk(execution_id, step_name, attempt),
                },
                UpdateExpression="SET " + ", ".join(parts),
                ConditionExpression="attribute_exists(SK)",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                logger.warning(
                    "Could not backfill step timestamps",
                    extra={"step_name": step_name, "attrs": sorted(timestamps)},
                )

    def set_step_dead_letter(
        self,
        tenant_id: str,
        execution_id: str,
        step_name: str,
        attempt: int,
        *,
        dead_letter: dict[str, Any],
    ) -> bool:
        """Stamp a ``dead_letter`` marker on a step row (human-review store).

        Written by the step-DLQ redrive worker for ``human_review`` failures so
        the human-review view is a per-pipeline QUERY over the executions table
        (``dead_letter_class`` is a top-level attribute for cheap filtering)
        rather than a queue scan. Never touches lifecycle attributes
        (status/rank/epoch) — the failure is already recorded there. Idempotent:
        the same marker overwrites harmlessly.

        Requires the step row to exist (a dead-letter marker on a non-existent
        step is meaningless). Returns ``True`` when applied, ``False`` when the
        row was absent.
        """
        names = {"#dl": "dead_letter", "#dlc": "dead_letter_class"}
        values = {
            ":dl": dead_letter,
            ":dlc": dead_letter.get("error_class", ""),
        }
        try:
            self._table.update_item(
                Key={
                    "PK": self._pk(tenant_id),
                    "SK": _step_sk(execution_id, step_name, attempt),
                },
                UpdateExpression="SET #dl = :dl, #dlc = :dlc",
                ConditionExpression="attribute_exists(SK)",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def set_step_failure_handled(
        self,
        tenant_id: str,
        execution_id: str,
        step_name: str,
        attempt: int,
        *,
        failure_handled: dict[str, Any],
        mark_failed: bool = False,
    ) -> bool:
        """Stamp ``failure_handled`` on a step row: its failure did not fail the run.

        Written by the step-failure-handled worker from the run's
        ``StepFailureHandled`` event, idempotently. With ``mark_failed`` it also
        corrects a row the log ingest recorded as ``succeeded`` from the state's
        exit (``domain.failure_handled.needs_status_correction``): status becomes
        ``failed`` with the event's error, and only while the row still says
        ``succeeded``, so it never overrides another terminal status. Returns
        ``False`` when the row does not exist.
        """
        names = {"#fh": "failure_handled"}
        values: dict[str, Any] = {":fh": failure_handled}
        update = "SET #fh = :fh"
        condition = "attribute_exists(SK)"
        if mark_failed:
            names.update({"#st": "status", "#et": "error_type", "#em": "error_message"})
            values.update(
                {
                    ":failed": NodeStatus.FAILED.value,
                    ":succeeded": NodeStatus.SUCCEEDED.value,
                    ":et": str(failure_handled.get("error") or "Error"),
                    ":em": str(failure_handled.get("cause") or ""),
                }
            )
            update += ", #st = :failed, #et = :et, #em = :em"
            condition += " AND #st = :succeeded"
        try:
            self._table.update_item(
                Key={
                    "PK": self._pk(tenant_id),
                    "SK": _step_sk(execution_id, step_name, attempt),
                },
                UpdateExpression=update,
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def correct_step_to_failed(
        self,
        tenant_id: str,
        execution_id: str,
        step_name: str,
        attempt: int,
        *,
        error_type: str,
        error_message: str,
    ) -> bool:
        """Mark a ``succeeded`` step row ``failed``: the execution history says it failed.

        The vended log's ``TaskFailed`` names no state, and the ``TaskStateExited``
        after a caught failure reads as success, so the live ingest can record a
        failed task as succeeded. At terminal time the execution history is
        authoritative. Conditional on the row still saying ``succeeded``, so it never
        overrides another terminal status. Returns ``False`` when nothing changed.
        """
        try:
            self._table.update_item(
                Key={"PK": self._pk(tenant_id), "SK": _step_sk(execution_id, step_name, attempt)},
                UpdateExpression="SET #st = :failed, #et = :et, #em = :em",
                ConditionExpression="attribute_exists(SK) AND #st = :succeeded",
                ExpressionAttributeNames={
                    "#st": "status",
                    "#et": "error_type",
                    "#em": "error_message",
                },
                ExpressionAttributeValues={
                    ":failed": NodeStatus.FAILED.value,
                    ":succeeded": NodeStatus.SUCCEEDED.value,
                    ":et": error_type or "Error",
                    ":em": error_message or "",
                },
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    # ------------------------------------------------------------------
    # Cold-pointer — durable pointer to a cold record
    # ------------------------------------------------------------------

    @staticmethod
    def _cold_pointer_sk(execution_id: str) -> str:
        return f"COLDPTR#{execution_id}"

    def write_cold_pointer(
        self,
        tenant_id: str,
        execution_id: str,
        *,
        location: dict[str, Any],
        expected_step_count: int | None = None,
        retention_seconds: int | None = None,
    ) -> None:
        """Write a durable cold-pointer so a cold execution is retrievable.

        The pointer's existence does NOT imply all step rows are archived, so it
        carries ``expected_step_count`` for the reader to detect a partially-
        assembled record. TTL = cold retention (default 13mo).
        """
        import time as _time

        item: dict[str, Any] = {
            "PK": self._pk(tenant_id),
            "SK": self._cold_pointer_sk(execution_id),
            "type": "COLD_POINTER",
            "tenant_id": tenant_id,
            "execution_id": execution_id,
            "cold_location": location,
        }
        if expected_step_count is not None:
            item["expected_step_count"] = expected_step_count
        if retention_seconds is not None:
            item["ttl"] = int(_time.time()) + retention_seconds
        self._table.put_item(Item=item)

    def get_cold_pointer(self, tenant_id: str, execution_id: str) -> dict[str, Any] | None:
        """Resolve the cold-pointer for a direct reference."""
        resp = self._table.get_item(
            Key={"PK": self._pk(tenant_id), "SK": self._cold_pointer_sk(execution_id)}
        )
        item = resp.get("Item")
        return strip_dynamo_keys(item) if item else None

    def add_produced_asset(
        self,
        tenant_id: str,
        execution_id: str,
        asset_ref: ProducedAssetRef,
    ) -> bool:
        """Merge a produced-asset ref into an execution.

        MERGE, not append-if-absent. One catalog artifact is described by more
        than one event and SQS gives no ordering guarantee between them: the mint
        path publishes ``AssetCreated`` and ``RepresentationRegistered`` for the
        same (asset, rep), and ``RepresentationSuperseded`` omits ``components``
        on purpose. Append-if-absent silently discarded whichever event lost the
        race, so a chip could end up without the components — or the net-new-asset
        fact — depending only on delivery order. Merging by
        ``(asset_id, representation_id, version)`` makes the outcome
        order-independent, which is the property that actually matters here.

        Concurrency is guarded by a monotonic ``produced_assets_rev`` counter
        rather than ``size(produced_assets)``: a merge leaves the list length
        unchanged, so the old size guard could not see a competing merge at all
        and one writer's enrichment would be clobbered.

        Returns True if the row changed, False on an idempotent no-op (a
        redelivery that adds nothing) or a missing execution row.
        """
        for _attempt in range(5):  # optimistic-concurrency retry
            resp = self._table.get_item(
                Key={"PK": self._pk(tenant_id), "SK": self._exec_sk(execution_id)}
            )
            item = resp.get("Item")
            if not item:
                return False

            existing = refs_from_items(item.get("produced_assets"))
            merged, changed = upsert_ref(existing, asset_ref)
            involved = list(item.get("involved_assets", []) or [])
            if asset_ref.asset_id and asset_ref.asset_id not in involved:
                involved.append(asset_ref.asset_id)
                changed = True
            if not changed:
                return False

            revision = int(item.get("produced_assets_rev", 0) or 0)
            try:
                self._table.update_item(
                    Key={"PK": self._pk(tenant_id), "SK": self._exec_sk(execution_id)},
                    UpdateExpression=(
                        "SET produced_assets = :p, involved_assets = :inv, "
                        "produced_assets_rev = :next"
                    ),
                    ConditionExpression=(
                        "attribute_exists(PK) AND "
                        "(attribute_not_exists(produced_assets_rev) OR "
                        "produced_assets_rev = :rev)"
                    ),
                    ExpressionAttributeValues={
                        ":p": [ref.model_dump(exclude_none=True) for ref in merged],
                        ":inv": involved,
                        ":rev": revision,
                        ":next": revision + 1,
                    },
                )
                return True
            except ClientError as exc:
                if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    continue  # a concurrent producer won; retry the read-modify-write
                raise
        logger.warning(
            "add_produced_asset exhausted retries",
            extra={"execution_id": execution_id, "asset_id": asset_ref.asset_id},
        )
        return False

    def find_step_name_for_node_run(self, tenant_id: str, node_run_id: str) -> str | None:
        """Resolve ``node_run_id`` -> the SFN state name of its step row, or None.

        A single query on the sparse node-run join index. This is what
        turns a produced artifact into a link to the step that made it: the step
        deep link is keyed on step NAME, while asset provenance carries the
        node-run id, so something has to bridge the two.
        """
        resp = self._table.query(
            IndexName="GSI1",
            KeyConditionExpression="GSI1PK = :pk",
            ExpressionAttributeValues={":pk": _node_run_gsi1pk(tenant_id, node_run_id)},
            Limit=1,
        )
        items = resp.get("Items") or []
        return items[0].get("step_name") if items else None

    @staticmethod
    def _node_run_pointer_sk(node_run_id: str) -> str:
        return f"NODERUN#{node_run_id}"

    def write_node_run_pointer(
        self,
        tenant_id: str,
        node_run_id: str,
        execution_id: str,
        *,
        node_id: str | None = None,
        node_version: str | None = None,
        node_instance_id: str | None = None,
        step_name: str | None = None,
        manifest_digest: str | None = None,
        pipeline_version: int | str | None = None,
    ) -> None:
        """Idempotent NodeRun → owning-execution join row.

        The scope owners' sanctioned verification read resolves
        ``created_by_run_id == node_run_id`` → execution via a
        strongly-consistent GetItem on this row (base table — a GSI read
        would be eventually consistent, and the metadata write races the
        NodeRunStarted ingest). SK prefix ``NODERUN#`` is disjoint from
        ``EXEC#`` / ``PIPELINE#`` / ``DLQ#`` / ``COLDPTR#``.

        Also records the WRITER's identity as the middleware reported it (node id,
        version, instance, step, pipeline manifest digest/version), so the
        verification response can hand a scope owner everything a provenance
        stamp's ``writerRun`` needs without a second lookup.
        """
        names = {"#type": "type"}
        values: dict[str, Any] = {
            ":type": "NODE_RUN_POINTER",
            ":exec": execution_id,
            ":tenant": tenant_id,
            ":nrid": node_run_id,
            ":now": utc_iso(),
        }
        sets = [
            "#type = :type",
            "execution_id = :exec",
            "tenant_id = :tenant",
            "node_run_id = :nrid",
            "created_at = if_not_exists(created_at, :now)",
        ]
        optional = {
            "node_id": node_id,
            "node_version": node_version,
            "node_instance_id": node_instance_id,
            "step_name": step_name,
            "manifest_digest": manifest_digest,
            "pipeline_version": pipeline_version,
        }
        for attr, value in optional.items():
            if value in (None, ""):
                continue
            sets.append(f"{attr} = :{attr}")
            values[f":{attr}"] = value
        self._table.update_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._node_run_pointer_sk(node_run_id),
            },
            UpdateExpression="SET " + ", ".join(sets),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )

    def get_node_run_pointer(self, tenant_id: str, node_run_id: str) -> dict[str, Any] | None:
        """Strongly-consistent NodeRun pointer row (execution id + writer identity)."""
        resp = self._table.get_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._node_run_pointer_sk(node_run_id),
            },
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return dict(item) if item else None

    def get_execution_id_for_node_run(self, tenant_id: str, node_run_id: str) -> str | None:
        """Strongly-consistent NodeRun → execution_id resolution (or ``None``)."""
        resp = self._table.get_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": self._node_run_pointer_sk(node_run_id),
            },
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return item.get("execution_id") if item else None

    def write_step_io(
        self,
        tenant_id: str,
        execution_id: str,
        step_name: str,
        attempt: int,
        *,
        node_run_id: str | None = None,
        node_instance_id: str | None = None,
        node_version: str | None = None,
        step_manifest_uri: str | None = None,
        reused: bool | None = None,
        reused_from_execution_id: str | None = None,
        reused_from_step_manifest_uri: str | None = None,
        step_effects_recorded_at: str | None = None,
        reused_at: str | None = None,
        map_run_id: str | None = None,
        map_manifest_uri: str | None = None,
        chunk_count: int | None = None,
        log_group: str | None = None,
        log_stream: str | None = None,
        lambda_request_id: str | None = None,
        retry_count: int | None = None,
        document_uris: dict[str, str] | None = None,
        artifacts: list[dict[str, Any]] | None = None,
        metered_units: list[dict[str, Any]] | None = None,
        model_invocations: list[dict[str, Any]] | None = None,
        state_writes: list[dict[str, Any]] | None = None,
        state_writes_truncated: bool | None = None,
    ) -> None:
        """Attribute-scoped I/O write for a step row.

        Owns ONLY I/O attributes (``step_manifest_uri`` + node identity refs);
        never touches lifecycle attributes (owned by the SFN-log consumer). Uses ``UpdateItem`` (never ``PutItem``) so a row that
        transiently carries only the lifecycle writer's attributes is not
        clobbered, and vice-versa. Initializes only the key skeleton so a
        reader tolerates a status-absent row (renders pending). Idempotent under
        at-least-once delivery (last NodeRun event for an attempt wins its own
        attributes; guarded by node-run attempt via the attempt-scoped key).

        Honest labeling: when the NodeRun event carries
        ``reused=true``, the flag + producing-run provenance land on the
        step row so the timeline API returns them.

        Observability coordinates (``log_group``/``log_stream``/
        ``lambda_request_id``/``document_uris``/``artifacts``) are I/O
        attributes too: the middleware is the only writer that knows them, and
        persisting them here is what makes a per-step log or document query a
        direct read instead of a reverse-engineering exercise against the
        pipeline's deploy manifest.
        """
        names = {"#type": "type", "#attempt": "attempt"}
        values: dict[str, Any] = {
            ":type": "STEP_EXECUTION",
            ":exec": execution_id,
            ":tenant": tenant_id,
            ":step": step_name,
            ":attempt": attempt,
        }
        set_parts = [
            "#type = :type",
            "execution_id = :exec",
            "tenant_id = :tenant",
            "step_name = :step",
            "#attempt = :attempt",
        ]
        io_attrs = {
            "node_run_id": node_run_id,
            "node_instance_id": node_instance_id,
            "node_version": node_version,
            "step_manifest_uri": step_manifest_uri,
            # Honest labeling — reuse flag + provenance.
            "reused": reused if reused else None,
            "reused_from_execution_id": reused_from_execution_id,
            "reused_from_step_manifest_uri": reused_from_step_manifest_uri,
            # Exact middleware moments, carried verbatim from
            # the NodeRun event (middleware_recorded provenance).
            "step_effects_recorded_at": step_effects_recorded_at,
            "reused_at": reused_at,
            # Chunk-first Map identity — persisted by the prepare
            # phase; the SFN ingest's MapIteration enrichment reads it back.
            "map_run_id": map_run_id,
            "map_manifest_uri": map_manifest_uri,
            "chunk_count": chunk_count,
            # Observability coordinates (empty collections are skipped by the
            # None filter below, so a NodeRunStarted that knows only the log
            # location does not blank out documents a later event recorded).
            "log_group": log_group,
            "log_stream": log_stream,
            "lambda_request_id": lambda_request_id,
            "retry_count": retry_count,
            # Prompt/model attribution (provenance): which prompt version and
            # which model produced what this step wrote.
            "model_invocations": model_invocations or None,
            "document_uris": document_uris or None,
            "artifacts": artifacts or None,
            "metered_units": _metered_units_for_write(metered_units),
            # Pipeline-state writes: addresses and sizes only.
            "state_writes": state_writes or None,
            "state_writes_truncated": True if state_writes_truncated else None,
        }
        if node_run_id is not None:
            # Sparse node-run join index: the
            # scope owners' sanctioned verification read resolves
            # ``created_by_run_id == node_run_id`` → owning execution via
            # GSI1. Only step rows that carry a node_run_id enter the index.
            io_attrs["GSI1PK"] = _node_run_gsi1pk(tenant_id, node_run_id)
            io_attrs["GSI1SK"] = f"EXEC#{execution_id}"
        for i, (attr, val) in enumerate(io_attrs.items()):
            if val is None:
                continue
            names[f"#i{i}"] = attr
            values[f":i{i}"] = val
            set_parts.append(f"#i{i} = :i{i}")

        self._table.update_item(
            Key={
                "PK": self._pk(tenant_id),
                "SK": _step_sk(execution_id, step_name, attempt),
            },
            UpdateExpression="SET " + ", ".join(set_parts),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )

    def find_execution_by_node_run_id(self, tenant_id: str, node_run_id: str) -> Execution | None:
        """The sanctioned verification read.

        Resolves ``created_by_run_id == node_run_id`` → step row (GSI1) →
        owning execution record, so a scope owner can read the run's TRUE
        ``is_test``/``draft_id`` binding server-side. Returns ``None`` when
        the node run is unknown for this tenant (caller fails closed to
        ``candidate``).
        """
        resp = self._table.query(
            IndexName="GSI1",
            KeyConditionExpression="GSI1PK = :pk",
            ExpressionAttributeValues={":pk": _node_run_gsi1pk(tenant_id, node_run_id)},
            Limit=1,
        )
        items = resp.get("Items", [])
        if not items:
            return None
        execution_id = items[0].get("execution_id")
        if not execution_id:
            return None
        return self.get_execution(tenant_id, execution_id)

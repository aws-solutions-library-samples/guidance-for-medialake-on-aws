"""Templates Service DynamoDB repository — single-table adapter.

Single table ``{prefix}-{env}-templates``. Business attributes are snake_case;
structural keys (``PK``/``SK``/``GSI4PK``/``GSI4SK``) are UPPERCASE.

**Every item is keyed ``PK=TENANT#{tenantId}``**, built with
``runtime_registry.build_tenant_pk`` — the *bare* builder, because
``shared_utilities.tenant_keys`` only composes composite ``TENANT#{t}#THING#{id}``
keys. Tenant isolation is therefore a key-shape guarantee rather than a filter
one forgotten predicate can defeat. The former partition key becomes the sort-key
prefix:

    Package root         PK=TENANT#SYSTEM  SK=PACKAGE#<id>#META
    Package release      PK=TENANT#SYSTEM  SK=PACKAGE#<id>#RELEASE#<version>
    Latest pointer       PK=TENANT#SYSTEM  SK=PACKAGE#<id>#RELEASE#LATEST
    Resource ref         PK=TENANT#SYSTEM  SK=PACKAGE#<id>#RELEASE#<v>#RESOURCE#<logical_id>
    Dependency edge      PK=TENANT#SYSTEM  SK=PACKAGE#<id>#RELEASE#<v>#EDGE#<from>#<to>
    Standalone root      PK=TENANT#SYSTEM  SK=RESOURCE#<id>#META
    Standalone release   PK=TENANT#SYSTEM  SK=RESOURCE#<id>#RELEASE#<version>
    Internal tpl root    PK=TENANT#<owner> SK=TEMPLATE#<id>#META
    Internal tpl draft   PK=TENANT#<owner> SK=TEMPLATE#<id>#DRAFT
    Internal tpl version PK=TENANT#<owner> SK=TEMPLATE#<id>#VERSION#<padded_semver>

Packages and standalone resources are *shipped* content, so their partition is
``SYSTEM`` by provenance and is never a caller-supplied parameter. Internal
templates carry their owning partition explicitly: ``SYSTEM`` when seeded from
``extensions/templates/``, ``PLATFORM`` when platform-scope-authored in the
deployment, the tenant otherwise. Where a route knows only a ``template_id``,
:meth:`TemplatesRepository.resolve_internal_template` reads the three partitions
a caller may legitimately see — it never guesses one.

``scope`` and ``owner_tenant_id`` are **not persisted**: the partition is
the single encoding of ownership authority, ``owner_tenant_id`` is stamped from
``PK`` on read, and ``scope`` is a computed field derived from it.

**One GSI: ``GSI4``** (availability by region, tenant-partitioned). The re-key
retired the other four: ``GSI2 TENANT#`` became byte-identical to the base
key, ``GSI5 IMPORTSTATE#`` moves to the imports table, and ``GSI1 DOMAIN#`` /
``GSI3 KIND#`` were the catalog's only two *platform-wide* GSI reads — a shape the
tenant partitioning cannot express — so those access patterns moved to the
OpenSearch projection (``TemplatesSearchGateway.list_internal_templates_by_domain``
and ``list_resources_by_kind``). Adding another GSI requires a PRD change.

Published releases/versions are immutable: writes are conditional and raise
``TEMPLATE-010`` / ``TEMPLATE-019`` on conflict.

"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any, NamedTuple

import boto3
from aws_lambda_powertools import Logger
from domain.errors import (
    ImmutableArtifactError,
    ImmutableVersionError,
    TemplateNotFoundError,
)
from domain.models import (
    InternalTemplate,
    Package,
    PackageRelease,
    ResolvedResource,
    StandaloneResourceRecord,
    StandaloneResourceRoot,
    TemplateVersion,
    TenantAvailability,
)
from domain.partitions import (
    PLATFORM_TENANT_ID,
    SYSTEM_TENANT_ID,
    tenant_from_pk,
)
from domain.semver import padded_semver

from shared_utilities.dynamo_utils import floats_to_decimal
from shared_utilities.runtime_registry import build_tenant_pk

logger = Logger(child=True)

# Module-level singleton — reused across warm invocations.
_dynamodb = boto3.resource("dynamodb")

_META = "META"
_RELEASE_LATEST_SUFFIX = "RELEASE#LATEST"

_TEMPLATE_SK_PREFIX = "TEMPLATE#"

# ``scope`` and ``owner_tenant_id`` are derived from the partition and are
# excluded from every persisted internal-template item.
_DERIVED_OWNERSHIP_FIELDS = {"scope", "owner_tenant_id"}

#: Fields no partial update may touch. ``_DERIVED_OWNERSHIP_FIELDS`` are excluded
#: because they are projections of ``PK`` and carry no independent value;
#: ``authoring_tenant_id`` is the opposite case — it *is* persisted, and is
#: unpatchable precisely because it is provenance. A rewritable "who authored
#: this" is not provenance, it is a comment.
_UNPATCHABLE_FIELDS = _DERIVED_OWNERSHIP_FIELDS | {"authoring_tenant_id"}


# ---------------------------------------------------------------------------
# Key builders — the partition is always TENANT#{id}; the former PK is the SK
# prefix, so every ``begins_with`` query still resolves.
# ---------------------------------------------------------------------------


def _system_pk() -> str:
    """Partition of all shipped content (packages + standalone resources)."""
    return build_tenant_pk(SYSTEM_TENANT_ID)


def _package_sk(package_id: str) -> str:
    return f"PACKAGE#{package_id}#{_META}"


def _package_release_prefix(package_id: str) -> str:
    return f"PACKAGE#{package_id}#RELEASE#"


def _package_release_sk(package_id: str, version: str) -> str:
    return f"{_package_release_prefix(package_id)}{version}"


def _package_latest_sk(package_id: str) -> str:
    return f"PACKAGE#{package_id}#{_RELEASE_LATEST_SUFFIX}"


def _resource_ref_prefix(package_id: str, version: str) -> str:
    return f"{_package_release_sk(package_id, version)}#RESOURCE#"


def _resource_ref_sk(package_id: str, version: str, resource_logical_id: str) -> str:
    return f"{_resource_ref_prefix(package_id, version)}{resource_logical_id}"


def _edge_prefix(package_id: str, version: str) -> str:
    return f"{_package_release_sk(package_id, version)}#EDGE#"


def _edge_sk(package_id: str, version: str, from_id: str, to_id: str) -> str:
    return f"{_edge_prefix(package_id, version)}{from_id}#{to_id}"


def _standalone_sk(standalone_resource_id: str) -> str:
    return f"RESOURCE#{standalone_resource_id}#{_META}"


def _standalone_release_prefix(standalone_resource_id: str) -> str:
    return f"RESOURCE#{standalone_resource_id}#RELEASE#"


def _standalone_release_sk(standalone_resource_id: str, version: str) -> str:
    return f"{_standalone_release_prefix(standalone_resource_id)}{version}"


def _template_sk(template_id: str) -> str:
    return f"{_TEMPLATE_SK_PREFIX}{template_id}#{_META}"


def _template_draft_sk(template_id: str) -> str:
    return f"{_TEMPLATE_SK_PREFIX}{template_id}#DRAFT"


def _template_version_prefix(template_id: str) -> str:
    return f"{_TEMPLATE_SK_PREFIX}{template_id}#VERSION#"


def _template_version_sk(template_id: str, version: str) -> str:
    return f"{_template_version_prefix(template_id)}{padded_semver(version)}"


class _TargetingEntity(NamedTuple):
    """How to address, parse and enumerate one entry kind that carries targeting."""

    sk: Callable[[str], str]
    model: type
    sk_prefix: str
    id_field: str


#: The entry kinds per-tenant targeting applies to — the **external** catalog only
#: Internal templates are deliberately absent: their visibility is the
#: partition, so a targeting field on one would be a second, weaker answer
#: to a question the key shape has already settled.
_TARGETING_ENTITIES: dict[str, _TargetingEntity] = {
    "Package": _TargetingEntity(_package_sk, Package, "PACKAGE#", "package_id"),
    "StandaloneResourceRoot": _TargetingEntity(
        _standalone_sk, StandaloneResourceRoot, "RESOURCE#", "standalone_resource_id"
    ),
}


def _targeting_entity(entity_type: str) -> _TargetingEntity:
    try:
        return _TARGETING_ENTITIES[entity_type]
    except KeyError:
        raise ValueError(f"{entity_type!r} does not carry per-tenant targeting") from None


def _hydrate_owner(item: dict[str, Any]) -> dict[str, Any]:
    """Stamp ``owner_tenant_id`` from the partition before model validation.

    The partition is the fact; the model field is its projection. Doing this here
    means no read path can produce an internal template whose owner disagrees
    with the key it was read from.
    """
    item["owner_tenant_id"] = tenant_from_pk(item.get("PK"))
    return item


def _decimals_to_native(value: Any) -> Any:
    """The read-side inverse of ``floats_to_decimal``: Decimal → int/float.

    A draft body is opaque author JSON (a pipeline graph, a prompt, a schema)
    written to DynamoDB and later read back out to an immutable S3 artifact.
    DynamoDB has no float type, so every number comes back as a ``Decimal`` — and
    the artifact store serializes with ``default=str``, which would turn
    ``Decimal("1.0")`` into the *string* ``"1.0"`` and hand an importer a string
    where its node manifest requires a number.

    Numbers therefore come back as numbers, with the same normalization the
    shared response serializer applies: an integral value is an ``int``
    (``1.0`` → ``1``), a fractional one a ``float``. JSON draws no distinction
    between the two, and matching one policy repo-wide beats a second one here.

    Kept local rather than shared: this domain is the one that round-trips opaque
    JSON back out to an artifact, and the conversion is only sound for values
    that originated as JSON.
    """
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _decimals_to_native(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decimals_to_native(v) for v in value]
    return value


class TemplatesRepository:
    """DynamoDB repository for the templates single table."""

    def __init__(self, table_name: str, dynamodb_resource: Any = None) -> None:
        self.table_name = table_name
        self._dynamodb = dynamodb_resource
        self._table: Any = None

    @property
    def table(self) -> Any:
        """Lazy-load the DynamoDB table handle."""
        if self._table is None:
            if self._dynamodb is None:
                self._dynamodb = _dynamodb
            self._table = self._dynamodb.Table(self.table_name)
        return self._table

    # -- cursor helpers ----------------------------------------------------

    @staticmethod
    def _encode_cursor(last_key: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(last_key).encode()).decode()

    @staticmethod
    def _decode_cursor(cursor: str) -> dict[str, Any]:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())

    @property
    def _conflict_exc(self) -> type[Exception]:
        return self.table.meta.client.exceptions.ConditionalCheckFailedException

    def _query_all(self, **params: Any) -> list[dict[str, Any]]:
        """Query every page of an unbounded prefix read.

        Nesting a release's resource refs and edges under the release's own SK
        prefix means a filtered release listing can be paged past the first 1 MB
        of children, so these reads drain ``LastEvaluatedKey`` rather than
        trusting one page.
        """
        items: list[dict[str, Any]] = []
        while True:
            result = self.table.query(**params)
            items.extend(result.get("Items", []))
            last_key = result.get("LastEvaluatedKey")
            if not last_key:
                return items
            params = {**params, "ExclusiveStartKey": last_key}

    # ====================================================================
    # Packages (shipped content — always the SYSTEM partition)
    # ====================================================================

    def put_package(self, package: Package) -> Package:
        """Upsert a package root record (mutable metadata + availability)."""
        region = package.allowed_regions[0] if package.allowed_regions else None
        item: dict[str, Any] = {
            "PK": _system_pk(),
            "SK": _package_sk(package.package_id),
            "entity_type": "Package",
            **package.model_dump(mode="json", exclude_none=True),
        }
        if region:
            item["GSI4PK"] = _system_pk()
            item["GSI4SK"] = (
                f"REGION#{region}#PACKAGE#{package.package_id}#STATE#{package.availability_state}"
            )
        self.table.put_item(Item=item)
        return package

    def get_package(self, package_id: str) -> Package | None:
        result = self.table.get_item(Key={"PK": _system_pk(), "SK": _package_sk(package_id)})
        item = result.get("Item")
        return Package.model_validate(item) if item else None

    def put_package_release(self, release: PackageRelease) -> PackageRelease:
        """Write an immutable package release (conditional → ``TEMPLATE-010``)."""
        item = {
            "PK": _system_pk(),
            "SK": _package_release_sk(release.package_id, release.package_release_version),
            "entity_type": "PackageRelease",
            **release.model_dump(mode="json", exclude_none=True),
        }
        try:
            # Evaluated against the item addressed by the full PK+SK, so this
            # still means "no item at this sort key" now that a partition holds
            # many items.
            self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(SK)")
        except self._conflict_exc as exc:
            raise ImmutableArtifactError(
                f"package release {release.package_id}@{release.package_release_version} "
                "already exists"
            ) from exc
        return release

    def get_package_release(self, package_id: str, version: str) -> PackageRelease | None:
        result = self.table.get_item(
            Key={"PK": _system_pk(), "SK": _package_release_sk(package_id, version)}
        )
        item = result.get("Item")
        return PackageRelease.model_validate(item) if item else None

    def list_package_releases(self, package_id: str) -> list[PackageRelease]:
        """List a package's releases.

        The release SK prefix is also the prefix of that release's resource refs
        and dependency edges, so the ``entity_type`` filter is load-bearing — it
        excludes those children and the ``RELEASE#LATEST`` pointer alike.
        """
        items = self._query_all(
            KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
            FilterExpression="entity_type = :et",
            ExpressionAttributeValues={
                ":pk": _system_pk(),
                ":sk": _package_release_prefix(package_id),
                ":et": "PackageRelease",
            },
        )
        return [PackageRelease.model_validate(item) for item in items]

    def set_latest_release(self, package_id: str, version: str) -> None:
        """Upsert the convenience latest-release pointer and the root field."""
        self.table.put_item(
            Item={
                "PK": _system_pk(),
                "SK": _package_latest_sk(package_id),
                "entity_type": "PackageLatest",
                "package_id": package_id,
                "latest_release_version": version,
            }
        )
        self.table.update_item(
            Key={"PK": _system_pk(), "SK": _package_sk(package_id)},
            UpdateExpression="SET latest_release_version = :v",
            ExpressionAttributeValues={":v": version},
        )

    def put_resource_ref(self, package_id: str, version: str, resolved: ResolvedResource) -> None:
        """Write one resolved resource reference for a package release."""
        self.table.put_item(
            Item={
                "PK": _system_pk(),
                "SK": _resource_ref_sk(package_id, version, resolved.resource_logical_id),
                "entity_type": "PackageResourceRef",
                "package_release_version": version,
                **resolved.model_dump(mode="json", exclude_none=True),
            }
        )

    def list_resource_refs(self, package_id: str, version: str) -> list[ResolvedResource]:
        items = self._query_all(
            KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
            ExpressionAttributeValues={
                ":pk": _system_pk(),
                ":sk": _resource_ref_prefix(package_id, version),
            },
        )
        return [ResolvedResource.model_validate(item) for item in items]

    def put_dependency_edge(
        self, package_id: str, version: str, from_id: str, to_id: str, edge_type: str
    ) -> None:
        """Write one normalized dependency edge for a package release."""
        self.table.put_item(
            Item={
                "PK": _system_pk(),
                "SK": _edge_sk(package_id, version, from_id, to_id),
                "entity_type": "DependencyEdge",
                "package_release_version": version,
                "from": from_id,
                "to": to_id,
                "type": edge_type,
            }
        )

    def list_dependency_edges(self, package_id: str, version: str) -> list[dict[str, Any]]:
        items = self._query_all(
            KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
            ExpressionAttributeValues={
                ":pk": _system_pk(),
                ":sk": _edge_prefix(package_id, version),
            },
        )
        return [{"from": item["from"], "to": item["to"], "type": item["type"]} for item in items]

    # ====================================================================
    # Standalone resources (shipped content — always the SYSTEM partition)
    # ====================================================================

    def put_standalone_root(self, root: StandaloneResourceRoot) -> StandaloneResourceRoot:
        region = root.allowed_regions[0] if root.allowed_regions else None
        item: dict[str, Any] = {
            "PK": _system_pk(),
            "SK": _standalone_sk(root.standalone_resource_id),
            "entity_type": "StandaloneResourceRoot",
            **root.model_dump(mode="json", exclude_none=True),
        }
        if region:
            item["GSI4PK"] = _system_pk()
            item["GSI4SK"] = (
                f"REGION#{region}#RESOURCE#{root.standalone_resource_id}"
                f"#STATE#{root.availability_state}"
            )
        self.table.put_item(Item=item)
        return root

    def get_standalone_root(self, standalone_resource_id: str) -> StandaloneResourceRoot | None:
        result = self.table.get_item(
            Key={"PK": _system_pk(), "SK": _standalone_sk(standalone_resource_id)}
        )
        item = result.get("Item")
        return StandaloneResourceRoot.model_validate(item) if item else None

    # ====================================================================
    # Per-tenant targeting — runtime-authored governance
    # ====================================================================

    def set_tenant_availability(
        self,
        entity_type: str,
        entry_id: str,
        availability: TenantAvailability,
        *,
        updated_at: str,
    ) -> Package | StandaloneResourceRoot:
        """Write **only** the targeting attributes of an external entry's root.

        A narrow ``UpdateItem`` rather than the read-modify-write ``put_*`` the route
        used to do, for two independent reasons:

        * A publish landing between the read and the write is silently lost — and a
          governance write is exactly the kind of small, deliberate change whose
          disappearance nobody notices until a tenant sees something it shouldn't.
        * The reverse holds too: a full ``PutItem`` built from a root read moments
          earlier writes back every content field as it was then, so a targeting
          change can quietly revert a concurrent re-publish.

        Conditional on the item existing, so targeting a nonexistent entry fails
        instead of creating a governance-only stub — an item carrying
        ``tenant_availability`` and no name would still satisfy the projector's
        ``entity_type`` gate and land in browse as a nameless entry.
        """
        spec = _targeting_entity(entity_type)
        try:
            result = self.table.update_item(
                Key={"PK": _system_pk(), "SK": spec.sk(entry_id)},
                UpdateExpression="SET tenant_availability = :ta, updated_at = :at",
                ExpressionAttributeValues={
                    ":ta": availability.model_dump(mode="json"),
                    ":at": updated_at,
                },
                ConditionExpression="attribute_exists(SK)",
                ReturnValues="ALL_NEW",
            )
        except self._conflict_exc as exc:
            raise TemplateNotFoundError(f"{entity_type} {entry_id} not found") from exc
        return spec.model.model_validate(result["Attributes"])

    def export_tenant_availability(self) -> list[dict[str, Any]]:
        """Export every entry whose targeting differs from the default.

        This is the migration seam. Targeting is authored at runtime by an admin and
        **no seeder can regenerate it**, so a re-key or re-seed that rebuilds the
        catalog from manifests rebuilds it with every entry visible to everyone. The
        runbook's export step needs a single call that answers "what did the admins
        decide?", and re-applying is the ordinary targeting write per row.

        Only non-default rows are returned, because the default *is* recoverable
        from a re-seed — exporting it would pad the artifact with rows whose
        re-application is a no-op, and make a genuinely-empty export
        indistinguishable from a failed one.
        """
        exported: list[dict[str, Any]] = []
        for entity_type, spec in _TARGETING_ENTITIES.items():
            cursor: str | None = None
            while True:
                items, cursor = self.list_roots_in_partition(
                    SYSTEM_TENANT_ID,
                    sk_prefix=spec.sk_prefix,
                    entity_type=entity_type,
                    limit=200,
                    cursor=cursor,
                )
                for item in items:
                    targeting = item.get("tenant_availability") or {}
                    mode = str(targeting.get("mode", "all_tenants"))
                    tenant_ids = list(targeting.get("tenant_ids") or [])
                    if mode == "all_tenants" and not tenant_ids:
                        continue
                    exported.append(
                        {
                            "entity_type": entity_type,
                            "entry_id": item.get(spec.id_field),
                            "tenant_availability": {"mode": mode, "tenant_ids": tenant_ids},
                        }
                    )
                if not cursor:
                    break
        return exported

    def put_standalone_release(self, record: StandaloneResourceRecord) -> StandaloneResourceRecord:
        """Write an immutable standalone resource release (conditional → ``TEMPLATE-010``)."""
        # `variables` is free-form author JSON, so it carries whatever numbers the
        # manifest declared — including fractional validation bounds like a rate's
        # `minimum: 0.1`. boto3 refuses Python floats and raises on the FIRST one it
        # meets, so a single fractional value anywhere in a manifest aborted the whole
        # seed with "Float types are not supported" and named no field. Same reason
        # `put_internal_template_version` does this; that path had the conversion and
        # these two did not, despite identical exposure.
        item = floats_to_decimal(
            {
                "PK": _system_pk(),
                "SK": _standalone_release_sk(
                    record.standalone_resource_id, record.resource_version
                ),
                "entity_type": "StandaloneResourceRelease",
                **record.model_dump(mode="json", exclude_none=True),
            }
        )
        try:
            self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(SK)")
        except self._conflict_exc as exc:
            raise ImmutableArtifactError(
                f"standalone resource {record.standalone_resource_id}@"
                f"{record.resource_version} already exists"
            ) from exc
        return record

    def list_standalone_releases(
        self, standalone_resource_id: str
    ) -> list[StandaloneResourceRecord]:
        """List a standalone resource's releases.

        The ``entity_type`` filter is load-bearing for the same reason it is on
        ``list_package_releases``: the release SK prefix also prefixes the root
        record's own children, so ``begins_with`` alone over-matches.
        """
        items = self._query_all(
            KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
            FilterExpression="entity_type = :et",
            ExpressionAttributeValues={
                ":pk": _system_pk(),
                ":sk": _standalone_release_prefix(standalone_resource_id),
                ":et": "StandaloneResourceRelease",
            },
        )
        return [StandaloneResourceRecord.model_validate(item) for item in items]

    def get_standalone_release(
        self, standalone_resource_id: str, version: str
    ) -> StandaloneResourceRecord | None:
        result = self.table.get_item(
            Key={
                "PK": _system_pk(),
                "SK": _standalone_release_sk(standalone_resource_id, version),
            }
        )
        item = result.get("Item")
        return StandaloneResourceRecord.model_validate(item) if item else None

    # ====================================================================
    # Internal templates — the owning partition is always explicit
    # ====================================================================

    def put_internal_template(
        self, owner_tenant_id: str, template: InternalTemplate
    ) -> InternalTemplate:
        """Create/replace an internal template root in ``owner_tenant_id``'s partition.

        ``owner_tenant_id`` is the authority, not ``template.owner_tenant_id`` —
        any value carried on the model is ignored so a caller cannot re-home a
        template by setting a field.
        """
        item = {
            "PK": build_tenant_pk(owner_tenant_id),
            "SK": _template_sk(template.template_id),
            "entity_type": "InternalTemplate",
            **template.model_dump(
                mode="json", exclude_none=True, exclude=_DERIVED_OWNERSHIP_FIELDS
            ),
        }
        self.table.put_item(Item=item)
        return template.model_copy(update={"owner_tenant_id": owner_tenant_id})

    def get_internal_template(
        self, owner_tenant_id: str, template_id: str
    ) -> InternalTemplate | None:
        """Point-read an internal template from a known partition."""
        result = self.table.get_item(
            Key={"PK": build_tenant_pk(owner_tenant_id), "SK": _template_sk(template_id)}
        )
        item = result.get("Item")
        return InternalTemplate.model_validate(_hydrate_owner(item)) if item else None

    def resolve_internal_template(
        self, template_id: str, *, tenant_id: str
    ) -> tuple[str, InternalTemplate] | None:
        """Find a template across the three partitions ``tenant_id`` may see.

        Returns ``(owner_tenant_id, template)`` or ``None``. The caller's own
        partition wins over the shared libraries, and the read is bounded to
        exactly the partitions the partition model makes visible — a template belonging to
        another tenant is unreachable by key shape, not by a route predicate.
        """
        for owner in (tenant_id, PLATFORM_TENANT_ID, SYSTEM_TENANT_ID):
            if not owner:
                continue
            template = self.get_internal_template(owner, template_id)
            if template is not None:
                return owner, template
        return None

    def update_internal_template(
        self, owner_tenant_id: str, template_id: str, changes: dict[str, Any]
    ) -> InternalTemplate:
        """Apply a partial update to an internal template root."""
        set_parts = []
        names: dict[str, str] = {}
        values: dict[str, Any] = {}
        for key, value in changes.items():
            if key in _UNPATCHABLE_FIELDS:
                # Ownership authority is the partition; authoring provenance is
                # write-once. Neither is patchable.
                continue
            set_parts.append(f"#{key} = :{key}")
            names[f"#{key}"] = key
            values[f":{key}"] = value
        result = self.table.update_item(
            Key={"PK": build_tenant_pk(owner_tenant_id), "SK": _template_sk(template_id)},
            UpdateExpression="SET " + ", ".join(set_parts),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
            ReturnValues="ALL_NEW",
        )
        return InternalTemplate.model_validate(_hydrate_owner(result["Attributes"]))

    def soft_delete_internal_template(
        self,
        owner_tenant_id: str,
        template_id: str,
        *,
        actor: str | None = None,
        at: str | None = None,
    ) -> None:
        """Mark an internal template retired; the record and its versions survive.

        Soft, not hard, because the deprecation promise is two-sided: nothing new may be
        built on it, *and* imports already made from it stay explicable. The version
        records and their S3 bodies are never touched, so an existing import's
        lineage still resolves to the exact source version it was built from.

        ``actor``/``at`` are stamped when supplied so the retirement decision — not
        merely its effect — is retained. They are optional because the DDB-stream
        projector and the reprojector only read ``is_deleted``.
        """
        set_parts = ["is_deleted = :true"]
        values: dict[str, Any] = {":true": True}
        if at:
            set_parts.append("deleted_at = :at")
            values[":at"] = at
        if actor:
            set_parts.append("deleted_by = :by")
            values[":by"] = actor
        self.table.update_item(
            Key={"PK": build_tenant_pk(owner_tenant_id), "SK": _template_sk(template_id)},
            UpdateExpression="SET " + ", ".join(set_parts),
            ExpressionAttributeValues=values,
        )

    def find_internal_template_by_name(
        self, tenant_id: str, domain: str, name: str
    ) -> InternalTemplate | None:
        """Return a non-deleted tenant template matching name+domain (for uniqueness)."""
        templates, _ = self.list_internal_templates_by_tenant(tenant_id, limit=1000)
        for tpl in templates:
            if tpl.domain.value == domain and tpl.name == name and not tpl.is_deleted:
                return tpl
        return None

    def list_internal_templates_by_tenant(
        self, tenant_id: str, *, limit: int = 50, cursor: str | None = None
    ) -> tuple[list[InternalTemplate], str | None]:
        """List a tenant's internal templates from the base table (excludes soft-deleted).

        The re-key makes this a base-table read: ``GSI2 TENANT#`` would now be
        byte-identical to the base key. The ``entity_type`` filter excludes each
        template's draft and version children, which share the ``TEMPLATE#``
        prefix.
        """
        params: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
            "FilterExpression": "entity_type = :et",
            "ExpressionAttributeValues": {
                ":pk": build_tenant_pk(tenant_id),
                ":sk": _TEMPLATE_SK_PREFIX,
                ":et": "InternalTemplate",
            },
            "Limit": limit,
        }
        if cursor:
            params["ExclusiveStartKey"] = self._decode_cursor(cursor)
        result = self.table.query(**params)
        templates = [
            InternalTemplate.model_validate(_hydrate_owner(i))
            for i in result.get("Items", [])
            if not i.get("is_deleted", False)
        ]
        next_cursor = (
            self._encode_cursor(result["LastEvaluatedKey"])
            if "LastEvaluatedKey" in result
            else None
        )
        return templates, next_cursor

    # ====================================================================
    # Degraded listing — base-table reads for when the projection is down
    # ====================================================================

    def list_roots_in_partition(
        self,
        owner_tenant_id: str,
        *,
        sk_prefix: str,
        entity_type: str,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """One partition's root records, newest-key-last, as raw items.

        The single primitive behind the degraded listing. Returns raw
        items rather than models because the degraded path re-evaluates the
        availability specification against them and needs ``PK`` to recover the
        owning partition.

        Ordering is **sort-key lexicographic**, which is the only ordering this
        table can serve after the re-key: the partition model leaves no index on publish date, so
        a degraded listing that claimed date ordering would be lying.
        """
        params: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
            "FilterExpression": "entity_type = :et",
            "ExpressionAttributeValues": {
                ":pk": build_tenant_pk(owner_tenant_id),
                ":sk": sk_prefix,
                ":et": entity_type,
            },
            "Limit": limit,
        }
        if cursor:
            params["ExclusiveStartKey"] = self._decode_cursor(cursor)
        result = self.table.query(**params)
        items = list(result.get("Items", []))
        next_cursor = (
            self._encode_cursor(result["LastEvaluatedKey"])
            if "LastEvaluatedKey" in result
            else None
        )
        return items, next_cursor

    # -- internal template draft + versions --------------------------------

    def put_draft(
        self, owner_tenant_id: str, template_id: str, draft: dict[str, Any]
    ) -> dict[str, Any]:
        """Upsert the mutable draft working copy.

        The draft carries opaque author JSON (body / variables / node
        requirements), so any fractional number in it — a node's ``confidence``,
        a threshold, a weight — reaches boto3 as a Python float, which it refuses
        to serialize. One such value used to fail the whole write with a bare
        502 "Internal server error", after which publishing a version silently
        froze the *previous* (often empty) draft body.
        """
        self.table.put_item(
            Item=floats_to_decimal(
                {
                    "PK": build_tenant_pk(owner_tenant_id),
                    "SK": _template_draft_sk(template_id),
                    "entity_type": "InternalTemplateDraft",
                    "template_id": template_id,
                    **draft,
                }
            )
        )
        return draft

    def get_draft(self, owner_tenant_id: str, template_id: str) -> dict[str, Any] | None:
        result = self.table.get_item(
            Key={"PK": build_tenant_pk(owner_tenant_id), "SK": _template_draft_sk(template_id)}
        )
        item = result.get("Item")
        if not item:
            return None
        for structural in ("PK", "SK", "entity_type"):
            item.pop(structural, None)
        return _decimals_to_native(item)

    def put_template_version(
        self, owner_tenant_id: str, version: TemplateVersion
    ) -> TemplateVersion:
        """Write an immutable internal template version (conditional → ``TEMPLATE-019``)."""
        # `variables` and `dependencies` are free-form author JSON copied from the
        # draft (`node_requirements` alone is typed), so they can carry the same
        # floats the body does.
        item = floats_to_decimal(
            {
                "PK": build_tenant_pk(owner_tenant_id),
                "SK": _template_version_sk(version.template_id, version.version),
                "entity_type": "InternalTemplateVersion",
                **version.model_dump(mode="json", exclude_none=True),
            }
        )
        try:
            self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(SK)")
        except self._conflict_exc as exc:
            raise ImmutableVersionError(
                f"internal template version {version.template_id}@{version.version} is immutable"
            ) from exc
        return version

    def get_template_version(
        self, owner_tenant_id: str, template_id: str, version: str
    ) -> TemplateVersion | None:
        result = self.table.get_item(
            Key={
                "PK": build_tenant_pk(owner_tenant_id),
                "SK": _template_version_sk(template_id, version),
            }
        )
        item = result.get("Item")
        return TemplateVersion.model_validate(item) if item else None

    def list_template_versions(
        self, owner_tenant_id: str, template_id: str
    ) -> list[TemplateVersion]:
        """List a template's versions newest-first (padded SemVer SK, descending)."""
        items = self._query_all(
            KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
            ExpressionAttributeValues={
                ":pk": build_tenant_pk(owner_tenant_id),
                ":sk": _template_version_prefix(template_id),
            },
            ScanIndexForward=False,
        )
        return [TemplateVersion.model_validate(item) for item in items]

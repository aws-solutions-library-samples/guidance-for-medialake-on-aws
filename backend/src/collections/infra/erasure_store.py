"""DynamoDB, OpenSearch, S3 and EventBridge adapters of the erasure sweeper's ports."""

from __future__ import annotations

from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from domain import keys
from domain.erasure import PHASES, Checkpoint
from domain.models import Collection, Page
from infra.table import Expression, TenantTable, from_dynamo, is_condition_failure, strip_keys

_TABLE_KEYS = ("PK", "SK")
_PARENT_KEYS = ("PK", "SK", keys.PARENT_PK, keys.PARENT_SK)
_ROW_PAGE = 100


class TableErasureStore(TenantTable):
    """Reads and deletes one tenant's rows. Every query is a key query on a tenant-prefixed key."""

    # --- checkpoint ---

    def _checkpoint_key(self) -> dict[str, str]:
        return {"PK": keys.erasure_pk(self.tenant_id), "SK": keys.ERASURE_SK}

    def load_checkpoint(self) -> Checkpoint | None:
        row = self._table.get_item(Key=self._checkpoint_key(), ConsistentRead=True).get("Item")
        if not row:
            return None
        row = from_dynamo(row)
        phase = row.get("phase")
        return Checkpoint(phase if phase in PHASES else PHASES[0], dict(row.get("counts") or {}))

    def save_checkpoint(self, checkpoint: Checkpoint) -> None:
        """Store the phase and counts, unless a later phase is already stored."""
        expr = Expression()
        expr.set("phase", checkpoint.phase)
        expr.set("phase_no", checkpoint.phase_no)
        expr.set("counts", checkpoint.counts)
        expr.set("updated_at", self._clock())
        expr.set("tenant_id", self.tenant_id)
        condition = f"attribute_not_exists(PK) OR {expr.name('phase_no')} <= {expr.value(checkpoint.phase_no)}"
        try:
            self._table.update_item(Key=self._checkpoint_key(), **expr.params(condition))
        except ClientError as error:
            if not is_condition_failure(error):
                raise

    def delete_checkpoint(self) -> None:
        self._table.delete_item(Key=self._checkpoint_key())

    # --- collections ---

    def child_ids(self, parent_id: str | None, *, token: str | None, limit: int) -> Page[str]:
        rows, next_token = self.query_page(
            key_condition=Key(keys.PARENT_PK).eq(keys.parent_key(self.tenant_id, parent_id)),
            key_attrs=_PARENT_KEYS,
            index_name="by-parent",
            limit=limit,
            token=token,
        )
        return Page([keys.collection_id_from_pk(r["PK"]) for r in rows], next_token)

    def get_collection(self, collection_id: str) -> Collection | None:
        row = self._table.get_item(
            Key={"PK": keys.collection_pk(self.tenant_id, collection_id), "SK": keys.CORE_SK},
            ConsistentRead=True,
        ).get("Item")
        return Collection.model_validate(strip_keys(from_dynamo(row))) if row else None

    def delete_collection_rows(self, collection_id: str) -> int:
        pk = keys.collection_pk(self.tenant_id, collection_id)
        items = 0
        token = None
        while True:
            rows, token = self.query_page(
                key_condition=Key("PK").eq(pk),
                key_attrs=_TABLE_KEYS,
                limit=_ROW_PAGE,
                token=token,
                consistent=True,
                accept=lambda row: row["SK"] != keys.CORE_SK,
            )
            self.batch_delete([{"PK": r["PK"], "SK": r["SK"]} for r in rows])
            items += sum(1 for r in rows if r["SK"].startswith(keys.ITEM_SK_PREFIX))
            if token is None:
                return items

    def delete_grantee_rows(self, collection: Collection) -> int:
        grantees = [
            *collection.grants.users,
            *collection.grants.teams,
        ]
        self.batch_delete(
            [
                {
                    "PK": keys.grantee_pk(self.tenant_id, grantee_id),
                    "SK": keys.grant_sk(collection.collection_id),
                }
                for grantee_id in dict.fromkeys(grantees)
            ]
        )
        return len(grantees)

    def delete_collection_row(self, collection_id: str) -> None:
        self._table.delete_item(
            Key={"PK": keys.collection_pk(self.tenant_id, collection_id), "SK": keys.CORE_SK}
        )

    # --- types and favorites ---

    def _listed_keys(self, partition: str, token: str | None, limit: int) -> Page[dict[str, str]]:
        rows, next_token = self.query_page(
            key_condition=Key(keys.PARENT_PK).eq(partition),
            key_attrs=_PARENT_KEYS,
            index_name="by-parent",
            limit=limit,
            token=token,
        )
        return Page([{"PK": r["PK"], "SK": r["SK"]} for r in rows], next_token)

    def type_keys(self, *, token: str | None, limit: int) -> Page[dict[str, str]]:
        return self._listed_keys(keys.type_list_key(self.tenant_id), token, limit)

    def favorite_keys(self, *, token: str | None, limit: int) -> Page[dict[str, str]]:
        return self._listed_keys(keys.favorite_list_key(self.tenant_id), token, limit)

    def delete_keys(self, keys_: list[dict[str, str]]) -> None:
        self.batch_delete(keys_)


class OpenSearchTenantIndexes:
    """The tenant's documents in the collections and items indexes (routing = tenant id)."""

    def __init__(self, client: Any, tenant_id: str, collections_index: str, items_index: str):
        self._client = client
        self._tenant_id = tenant_id
        self._collections_index = collections_index
        self._items_index = items_index

    def _query(self) -> dict[str, Any]:
        return {"bool": {"filter": [{"term": {"tenantId": self._tenant_id}}]}}

    def stragglers(self, *, after: str | None, limit: int) -> list[str]:
        body: dict[str, Any] = {
            "size": limit,
            "_source": ["collectionId"],
            "query": self._query(),
            "sort": [{"collectionId": {"order": "asc"}}],
        }
        if after is not None:
            body["search_after"] = [after]
        response = self._client.search(
            index=self._collections_index, routing=self._tenant_id, body=body
        )
        hits = response.get("hits", {}).get("hits", [])
        return [
            h["_source"]["collectionId"] for h in hits if h.get("_source", {}).get("collectionId")
        ]

    def delete_documents(self) -> int:
        deleted = 0
        for index in (self._collections_index, self._items_index):
            response = self._client.delete_by_query(
                index=index,
                routing=self._tenant_id,
                body={"query": self._query()},
                conflicts="proceed",
                # No ``refresh``: the erasure role holds ``read`` and ``write``, and a refresh
                # is ``indices:admin/refresh``, which neither group carries (the first live
                # erasure failed with a 403 there). The sweep already treats a lagging listing
                # as empty, and the index refreshes itself within a second.
                wait_for_completion=True,
            )
            if response.get("failures") or response.get("timed_out"):
                raise RuntimeError(f"delete_by_query on {index} did not finish")
            deleted += int(response.get("deleted", 0))
        return deleted


class DisplayArtEraser:
    """Deletes the tenant's whole folder in the Display bucket: every version and delete marker.

    The prefix is built here from the tenant id, never taken from a caller, and a tenant id that
    is empty or holds a ``/`` is refused, so the delete cannot reach beyond one tenant's folder.
    The bucket is unversioned today; listing versions covers both cases (an unversioned object
    lists with version id ``null``).
    """

    _BATCH = 1000  # DeleteObjects caps at 1000 keys

    def __init__(self, bucket: str, tenant_id: str, *, client: Any = None) -> None:
        if not tenant_id or "/" in tenant_id:
            raise ValueError("a tenant id is needed to name the tenant's Display folder")
        self._bucket = bucket
        self._prefix = f"tenant/{tenant_id}/"
        self._client = client

    def erase_tenant(self) -> int:
        if not self._bucket:
            raise RuntimeError(
                "DISPLAY_BUCKET is not configured; the tenant's art cannot be erased"
            )
        if self._client is None:
            import boto3

            self._client = boto3.client("s3")
        deleted = 0
        # Each pass lists from the start: deleted objects are gone, so the listing shrinks and
        # a retry after a crash resumes with nothing to track.
        while True:
            page = self._client.list_object_versions(
                Bucket=self._bucket, Prefix=self._prefix, MaxKeys=self._BATCH
            )
            found = [
                {"Key": v["Key"], "VersionId": v["VersionId"]}
                for v in (*page.get("Versions", []), *page.get("DeleteMarkers", []))
            ]
            if not found:
                return deleted
            response = self._client.delete_objects(
                Bucket=self._bucket, Delete={"Objects": found, "Quiet": True}
            )
            errors = response.get("Errors") or []
            if errors:
                raise RuntimeError(
                    f"{len(errors)} object(s) under the tenant's Display folder were not "
                    f"deleted ({errors[0].get('Code')})"
                )
            deleted += len(found)


class EventBridgeErasureAck:
    """Publishes ``TenantDataErased{domain, erasure_contract_version}`` for Audit's verifier."""

    def __init__(self, tenant_id: str) -> None:
        self._tenant_id = tenant_id

    def publish(self, counts: dict[str, int], *, contract_version: str) -> bool:
        from domain.erasure import DOMAIN
        from domain.models import get_current_timestamp

        from shared_utilities.events import prepare_detail, publish_prepared
        from shared_utilities.tenant_erasure import erasure_ack_activity

        detail = {
            "tenant_id": self._tenant_id,
            "domain": DOMAIN,
            "erasure_contract_version": contract_version,
            "erased_at": get_current_timestamp(),
            "performed_by": "system:collections-erasure",
            "counts": counts,
            # One ack per tenant: a redelivered request re-sends the same event id.
            "event_id": f"collections-erasure-{self._tenant_id}",
        }
        detail["activity"] = erasure_ack_activity(detail)
        prepared = prepare_detail("media-lake.collections", "TenantDataErased", detail)
        return all(publish_prepared([prepared]))

"""Agent Fabric — tenant erasers.

The tenant run eraser serves the deprovision subscriber only. It writes the
tenant's ``ERASED#`` marker and deletes the tenant's run partition and run-store
prefix. The run archiver skips a tenant whose marker stands, so a run that
expires after erasure writes nothing.

The tenant cold eraser runs the per-tenant Athena DELETE on a cold table (the cost
facts, and the invocation export where every run lands).
"""

from __future__ import annotations

from typing import Any


class TenantRunEraser:
    """Erase a tenant's run data for the deprovision subscriber only.

    Writes the ``ERASED#`` marker first (so the archiver stops accepting new
    runs), then deletes the tenant's run partition rows and the run-store prefix.
    Ordering matters: the marker lands before the deletes so a run in flight is
    dropped rather than half-archived.

    Args:
        run_repository: A ``fabric_repositories.RunRepository`` (for the marker
            and the run-row deletes).
        run_store: A ``run_store.RunStore`` (for the ``agent-runs/{tenant}/`` prefix
            delete). Optional — the subscriber may delete the prefix itself.
        clock: ``() -> iso`` for the marker's ``created_at``.
    """

    def __init__(
        self,
        *,
        run_repository: Any,
        run_store: Any = None,
        clock: Any,
    ) -> None:
        self._runs = run_repository
        self._run_store = run_store
        self._clock = clock

    def erase_tenant(self, tenant_id: str) -> dict[str, Any]:
        """Erase one tenant's run data. Idempotent: the marker is a put.

        Returns a small summary (``marker``, ``objects_deleted``) for the
        subscriber's log and the ``TenantDataErased`` event it then publishes.
        """
        now = self._clock() if callable(self._clock) else self._clock.now_iso()
        self._runs.put_erased_marker(tenant_id, created_at=now)
        objects_deleted = 0
        if self._run_store is not None:
            objects_deleted = self._delete_run_store_prefix(tenant_id)
        return {"marker": True, "objects_deleted": objects_deleted}

    def _delete_run_store_prefix(self, tenant_id: str) -> int:
        """Delete every object under ``agent-runs/{tenant_id}/`` in the run store."""
        s3 = self._run_store.s3
        bucket = getattr(self._run_store, "_bucket", "")
        prefix = f"agent-runs/{tenant_id}/"
        deleted = 0
        continuation: str | None = None
        while True:
            kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
            if continuation:
                kwargs["ContinuationToken"] = continuation
            resp = s3.list_objects_v2(**kwargs)
            contents = resp.get("Contents", [])
            if contents:
                s3.delete_objects(
                    Bucket=bucket,
                    Delete={"Objects": [{"Key": obj["Key"]} for obj in contents]},
                )
                deleted += len(contents)
            if not resp.get("IsTruncated"):
                return deleted
            continuation = resp.get("NextContinuationToken")


class TenantColdEraser:
    """Per-tenant cold-tier delete for the deprovision subscriber.

    ``ColdStore`` (``shared_utilities.cold_store``) exposes only an idempotent
    ``merge`` — it has NO tenant-delete operation — so the deprovision cascade
    cannot delete a tenant's cold rows through it. This eraser therefore runs the
    one Athena ``DELETE ... WHERE tenant_id = <literal>`` directly, the SAME way
    ``run_archive_purge`` runs its by-age DELETE:

    * the catalog, database and table are IDENTIFIERS, which SQL cannot
      parameterise, so they are validated against the cold-store's own strict
      patterns (``validate_sql_catalog`` / ``validate_sql_identifier``) rather
      than escaped — a bad name raises before any SQL is built;
    * the tenant id is a VALUE, rendered through ``sql_string_literal`` (validated
      for control characters / backslashes, quoted, quotes doubled). It is NOT
      sent as an Athena ``?`` — an Athena ``?`` is substituted and evaluated as a
      SQL expression (see ``cold_store.sql_string_literal``), so a quoted literal
      is the safe boundary here.

    One eraser serves both cold tables (the run archive and the cost cold tier):
    the caller constructs one per ``(database, table)``. Idempotent: deleting a
    tenant that has no rows is a no-op, so a redelivered deprovision repeats it
    harmlessly.
    """

    def __init__(
        self,
        *,
        database: str,
        table: str,
        workgroup: str,
        catalog: str = "s3tablescatalog",
        tenant_column: str = "tenant_id",
        athena_client: Any = None,
        poll_interval_s: float = 1.0,
        timeout_s: float = 120.0,
    ) -> None:
        from shared_utilities.cold_store import validate_sql_catalog, validate_sql_identifier

        validate_sql_identifier(database, "database")
        validate_sql_identifier(table, "table")
        validate_sql_identifier(tenant_column, "column")
        validate_sql_catalog(catalog)
        if not workgroup:
            raise ValueError("workgroup is required")
        self._database = database
        self._table = table
        self._workgroup = workgroup
        self._catalog = catalog
        self._tenant_column = tenant_column
        self._client = athena_client
        self._poll_interval_s = poll_interval_s
        self._timeout_s = timeout_s

    def delete_tenant(self, tenant_id: str) -> None:
        """Run the one ``DELETE ... WHERE tenant_id = <literal>`` for a tenant."""
        from shared_utilities.cold_store import ColdStoreError, sql_string_literal

        if not tenant_id:
            raise ValueError("tenant_id is required for a cold-tier tenant delete")
        qualified = f'"{self._catalog}"."{self._database}"."{self._table}"'
        literal = sql_string_literal(tenant_id, "tenant_id")
        sql = f'DELETE FROM {qualified} WHERE "{self._tenant_column}" = {literal}'
        client = self._athena()
        try:
            started = client.start_query_execution(QueryString=sql, WorkGroup=self._workgroup)
        except Exception as exc:  # noqa: BLE001 — surfaced as a cold-store error
            raise ColdStoreError(f"failed to start cold-tier tenant delete: {exc}") from exc
        execution_id = started["QueryExecutionId"]
        state, reason = self._wait(client, execution_id)
        if state != "SUCCEEDED":
            raise ColdStoreError(
                f"cold-tier tenant delete {execution_id} ended {state}: {reason or 'no reason'}"
            )

    def _wait(self, client: Any, execution_id: str) -> tuple[str, str]:
        import time

        terminal = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})
        deadline = time.monotonic() + self._timeout_s
        while True:
            response = client.get_query_execution(QueryExecutionId=execution_id)
            status = response["QueryExecution"]["Status"]
            state = status["State"]
            if state in terminal:
                return state, status.get("StateChangeReason", "")
            if time.monotonic() >= deadline:
                from shared_utilities.cold_store import ColdStoreError

                raise ColdStoreError(
                    f"cold-tier tenant delete {execution_id} still {state} after {self._timeout_s}s"
                )
            time.sleep(self._poll_interval_s)

    def _athena(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("athena")
        return self._client

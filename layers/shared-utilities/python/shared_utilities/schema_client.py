"""One client for the Schema service's catalog reads.

Every domain that validates metadata or reads namespace governance asks the Schema service
three questions, and before this module each of them asked through its own copy of the
transport (two ``schema_validator_adapter`` modules, two ``namespace_config_resolver``
modules, each with its own SigV4 wrapper, timeout and failure handling):

* :meth:`SchemaClient.block_artifact` — ``GET /schemas/blocks/{blockId}/versions/{major}/artifact``,
  the compiled standalone artifact a validator enforces;
* :meth:`SchemaClient.namespace_config` — ``GET /schemas/blocks/by-namespace/{ns}/config``,
  the governance the metadata write gate reads;
* :meth:`SchemaClient.block_by_namespace` — ``GET /schemas/blocks/by-namespace/{ns}``.

**Transport (AGENTS.md backend rule 10).** Calls go through the shared API Gateway
(``shared_utilities.service_urls``), SigV4-signed (``execute-api``) with ``X-Source-Service``
and ``X-Tenant-ID`` inside the signature and the caller proof added before signing, and are
sent through :class:`~shared_utilities.http_client.HttpClient` with a timeout and a retry
policy. The service names itself with ``source_service``; its registry ceiling must hold
``schemas:read`` (``ApiStack._seed_service_registry``).

**Timeouts.** A request-path read gets :data:`REQUEST_TIMEOUT_SECONDS` (8 s). A worker read
gets :data:`WORKER_TIMEOUT_SECONDS` (15 s) and retries the same request (:meth:`for_worker`):
the schema API's cold start has been measured at ~2.7 s, and a 3-5 s budget on a worker that
always meets a cold function turned every sweep into a failure (reference branch
``e36bc0709f``).

**Answers.** Each read returns the ``data`` object, or ``None`` for an authoritative ``404``.
Every other outcome raises :class:`SchemaUnavailableError` (503): no base URL, a timeout, a
5xx, a 401/403, and a ``200`` whose body is not the ``{data: {...}}`` envelope. An unreadable
``200`` is a failure, never "nothing there" (reference branch ``974dadcd75``: a pager read
``items`` flat out of a ``{data, meta}`` envelope and saw an empty catalog). The caller
decides what a failure means for its write: the metadata write paths refuse it with a 503.

**Caches.**

* Artifacts: a published major's body is frozen at publish and identified by its
  ``contentHash``, so bodies are memoised by content hash and shared across tenants. Which
  hash a ``(tenant, blockId, major)`` currently answers, and its status (a deprecate or an
  archive changes the status, not the hash), is held for :data:`CONFIG_TTL_SECONDS`.
* Namespace config and block-by-namespace: the mutable policy class, held for
  :data:`CONFIG_TTL_SECONDS` (60 s) per ``(tenant, namespace)``. A ``404`` is never cached
  ("no block" must not outlive the publish that fixes it), and neither is a failure.
"""

from __future__ import annotations

import logging
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from shared_utilities.exceptions import MediaLakeError
from shared_utilities.http_client import HttpClient, HttpClientConfig, RetryPolicy
from shared_utilities.http_exceptions import HttpNotFoundError
from shared_utilities.service_urls import ServicePaths, base_url_configured, get_base_url

logger = logging.getLogger(__name__)

#: A read on a user's request path (the metadata write gate, a validator).
REQUEST_TIMEOUT_SECONDS = 8
#: A read from a worker, which usually meets a cold schema API.
WORKER_TIMEOUT_SECONDS = 15
#: How long the mutable answers (config, status, namespace → block) are held.
CONFIG_TTL_SECONDS = 60.0

#: Request path: one retry for a transient 5xx or timeout, no longer than the caller's budget.
_REQUEST_RETRY = RetryPolicy(max_attempts=2, base_delay_seconds=0.5, max_delay_seconds=2.0)
#: Worker: the same request again, twice, with room for a cold start.
_WORKER_RETRY = RetryPolicy(
    max_attempts=3,
    base_delay_seconds=1.0,
    max_delay_seconds=5.0,
    min_remaining_ms_for_retry=WORKER_TIMEOUT_SECONDS * 1000 + 5000,
)


class SchemaUnavailableError(MediaLakeError):
    """The Schema service could not answer (503). Never means "not found".

    Raised for a missing base URL, a timeout, a 5xx, an authorization refusal and an
    unreadable ``200``. A writer that cannot resolve the contract it must validate against
    refuses with this error rather than writing unvalidated.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="SCHEMA_UNAVAILABLE", status_code=503)


@dataclass(frozen=True)
class BlockArtifact:
    """One published block major as a validator consumes it (the artifact route's body)."""

    block_id: str
    major: int
    namespace: str
    compiled_schema: dict[str, Any]
    content_hash: str
    resolved_version: str
    schema_status: str
    #: Display name, description and vocabulary per field, in declared order.
    fields: tuple[dict[str, Any], ...] = field(default_factory=tuple)


def _default_signer(source_service: str) -> Callable[[str, str], dict[str, str]]:
    """Identity-proof + SigV4 (``execute-api``) headers for a GET.

    The custom authorizer refuses a service call without ``X-ML-Identity-Proof``, so the
    proof is minted by ``sign_platform_request`` together with the caller proof.
    """

    def sign(url: str, tenant_id: str) -> dict[str, str]:
        from botocore.awsrequest import AWSRequest

        from shared_utilities.service_signing import sign_platform_request

        request = AWSRequest(
            method="GET",
            url=url,
            headers={"X-Source-Service": source_service, "X-Tenant-ID": tenant_id},
        )
        try:
            sign_platform_request(request)
        except Exception as exc:
            raise SchemaUnavailableError(
                f"could not sign the schema read: {type(exc).__name__}"
            ) from exc
        return dict(request.headers)

    return sign


class SchemaClient:
    """Signed, cached reads of the Schema service catalog.

    Args:
        source_service: The caller's ``X-Source-Service`` name (``asset-service``,
            ``entity-service``, …), which the authorizer resolves to its ceiling.
        timeout_seconds: Per-attempt budget.
        retry_policy: Retry policy for the ``HttpClient``.
        http_client: An object with ``get(path, *, headers=None, timeout=None)`` returning a
            response with ``.json()``, raising ``HttpNotFoundError`` on a 404 and any other
            exception on a failure. Defaults to a signed ``HttpClient`` on
            ``PLATFORM_API_BASE_URL``; tests inject a fake.
        signer: ``(url, tenant_id) -> headers``; defaults to SigV4. Ignored when
            ``http_client`` is injected without a base URL to sign against.
        config_ttl_seconds: How long mutable answers are held.
        clock: Monotonic clock (tests move it).
    """

    def __init__(
        self,
        *,
        source_service: str,
        timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
        retry_policy: RetryPolicy | None = None,
        http_client: Any = None,
        signer: Callable[[str, str], dict[str, str]] | None = None,
        config_ttl_seconds: float = CONFIG_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._source = source_service
        self._timeout = timeout_seconds
        self._retry = retry_policy or _REQUEST_RETRY
        self._http = http_client
        self._injected = http_client is not None
        self._signer = signer
        self._ttl = config_ttl_seconds
        self._clock = clock
        # content hash -> artifact body (immutable once published)
        self._bodies: dict[str, BlockArtifact] = {}
        # (tenant, block_id, major) -> (expires_at, artifact | None)
        self._artifacts: dict[tuple[str, str, int], tuple[float, BlockArtifact | None]] = {}
        # (kind, tenant, namespace) -> (expires_at, data | None)
        self._namespace_reads: dict[tuple[str, str, str], tuple[float, dict[str, Any] | None]] = {}

    @classmethod
    def for_worker(cls, *, source_service: str, **kwargs: Any) -> SchemaClient:
        """A client for a worker: 15 s per attempt, the same request retried twice."""
        kwargs.setdefault("timeout_seconds", WORKER_TIMEOUT_SECONDS)
        kwargs.setdefault("retry_policy", _WORKER_RETRY)
        return cls(source_service=source_service, **kwargs)

    # -- transport -------------------------------------------------------------

    def _client(self) -> Any:
        if self._http is None:
            if not base_url_configured():
                raise SchemaUnavailableError(
                    "PLATFORM_API_BASE_URL is not configured; the schema catalog cannot be read"
                )
            self._http = HttpClient(
                config=HttpClientConfig(
                    service_name="schema-service",
                    base_url=get_base_url().rstrip("/"),
                    timeout_seconds=int(self._timeout),
                    retry_policy=self._retry,
                    # The tenant travels in the SIGNED X-Tenant-ID; an unsigned duplicate in
                    # another casing would be a second, unauthenticated claim.
                    propagate_context=False,
                )
            )
        return self._http

    def _headers(self, path: str, tenant_id: str) -> dict[str, str]:
        if self._injected and self._signer is None:
            return {"X-Source-Service": self._source, "X-Tenant-ID": tenant_id}
        signer = self._signer or _default_signer(self._source)
        return signer(f"{get_base_url().rstrip('/')}{path}", tenant_id)

    def _get(self, tenant_id: str, path: str) -> dict[str, Any] | None:
        """``data`` of a 2xx, ``None`` for a 404, :class:`SchemaUnavailableError` otherwise."""
        client = self._client()
        try:
            response = client.get(
                path, headers=self._headers(path, tenant_id), timeout=self._timeout
            )
        except HttpNotFoundError:
            return None
        except SchemaUnavailableError:
            raise
        except Exception as exc:
            logger.warning(
                "Schema catalog read failed",
                extra={"path": path, "tenant_id": tenant_id, "error": type(exc).__name__},
            )
            raise SchemaUnavailableError(
                f"The schema service could not answer {path}: {type(exc).__name__}"
            ) from exc
        try:
            body = response.json()
        except Exception as exc:
            raise SchemaUnavailableError(
                f"The schema service returned an unreadable body for {path}"
            ) from exc
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, dict):
            raise SchemaUnavailableError(
                f"The schema service answered {path} without a `data` object"
            )
        return data

    # -- reads -----------------------------------------------------------------

    def block_artifact(self, tenant_id: str, block_id: str, major: int) -> BlockArtifact | None:
        """The compiled artifact of ``block_id@major``; ``None`` when the major does not exist.

        Raises:
            SchemaUnavailableError: the service could not answer, or answered without a
                ``compiledSchema`` object.
        """
        key = (tenant_id, block_id, int(major))
        now = self._clock()
        cached = self._artifacts.get(key)
        if cached is not None and cached[0] > now:
            return cached[1]
        path = (
            f"{ServicePaths.SCHEMAS}/blocks/{urllib.parse.quote(block_id, safe='')}"
            f"/versions/{int(major)}/artifact"
        )
        data = self._get(tenant_id, path)
        artifact = None if data is None else self._artifact_from(block_id, int(major), data)
        self._artifacts[key] = (now + self._ttl, artifact)
        return artifact

    def _artifact_from(self, block_id: str, major: int, data: dict[str, Any]) -> BlockArtifact:
        compiled = data.get("compiledSchema")
        if not isinstance(compiled, dict):
            raise SchemaUnavailableError(
                f"The artifact of {block_id}@{major} carries no compiledSchema object"
            )
        content_hash = str(data.get("contentHash") or "")
        status = str(data.get("schemaStatus") or "active")
        body = self._bodies.get(content_hash) if content_hash else None
        if body is None or body.block_id != block_id or body.major != major:
            fields = data.get("fields")
            body = BlockArtifact(
                block_id=block_id,
                major=major,
                namespace=str(data.get("namespace") or ""),
                compiled_schema=compiled,
                content_hash=content_hash,
                resolved_version=str(data.get("resolvedVersion") or major),
                schema_status=status,
                fields=tuple(dict(f) for f in fields if isinstance(f, dict))
                if isinstance(fields, list)
                else (),
            )
            if content_hash:
                self._bodies[content_hash] = body
        if body.schema_status != status:
            # Same frozen body, a newer lifecycle status (deprecated, archived).
            body = BlockArtifact(**{**body.__dict__, "schema_status": status})
        return body

    def namespace_config(self, tenant_id: str, namespace: str) -> dict[str, Any] | None:
        """The governance of ``namespace`` (the config route's ``data``); ``None`` on a 404.

        Raises:
            SchemaUnavailableError: the service could not answer.
        """
        return self._namespace_read("config", tenant_id, namespace, "/config")

    def block_by_namespace(self, tenant_id: str, namespace: str) -> dict[str, Any] | None:
        """The block claiming ``namespace`` for ``tenant_id``; ``None`` on a 404.

        Raises:
            SchemaUnavailableError: the service could not answer.
        """
        return self._namespace_read("block", tenant_id, namespace, "")

    def _namespace_read(
        self, kind: str, tenant_id: str, namespace: str, suffix: str
    ) -> dict[str, Any] | None:
        key = (kind, tenant_id, namespace)
        now = self._clock()
        cached = self._namespace_reads.get(key)
        if cached is not None and cached[0] > now:
            return None if cached[1] is None else dict(cached[1])
        path = (
            f"{ServicePaths.SCHEMAS}/blocks/by-namespace/"
            f"{urllib.parse.quote(namespace, safe='')}{suffix}"
        )
        data = self._get(tenant_id, path)
        if data is None:
            # A 404 is not held: "no block yet" must not outlive the publish that fixes it.
            return None
        self._namespace_reads[key] = (now + self._ttl, data)
        return dict(data)

    def list_mappings(
        self, tenant_id: str, *, kinds: tuple[str, ...] = (), page_size: int = 200
    ) -> list[dict[str, Any]]:
        """Every visible block's content-index mapping (``GET /schemas/mappings``), all pages.

        Not cached: the reconciler reads it once per run and must see a publish that
        landed a moment ago. A retried page re-sends the SAME cursor, so a timeout never
        skips or repeats a page.

        Raises:
            SchemaUnavailableError: the service could not answer a page, or answered a 200
                without ``data.items`` — a body the reconciler must not read as an empty
                catalog.
        """
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            query = [("pageSize", str(page_size)), *(("kind", kind) for kind in kinds)]
            if cursor:
                query.append(("cursor", cursor))
            path = f"{ServicePaths.SCHEMAS}/mappings?{urllib.parse.urlencode(query)}"
            data = self._get(tenant_id, path)
            page = (data or {}).get("items")
            if not isinstance(page, list):
                raise SchemaUnavailableError(
                    f"The schema service answered {path} without a `data.items` list"
                )
            items.extend(item for item in page if isinstance(item, dict))
            pagination = (data or {}).get("pagination") or {}
            cursor = pagination.get("nextCursor")
            if not pagination.get("hasMore") or not cursor:
                return items

    def list_blocks(
        self,
        tenant_id: str,
        *,
        scope: str | None = None,
        status: str | None = None,
        page_size: int = 100,
    ) -> list[dict[str, Any]]:
        """Blocks visible to ``tenant_id`` (``GET /schemas/blocks``), all pages.

        Each item carries ``blockId``, ``namespace``, ``scope`` and ``resolvableMajor``. Not
        cached here: the one caller, the tag worker, holds its own answer for
        :data:`CONFIG_TTL_SECONDS`, so a block published a moment ago is seen within that bound.

        Raises:
            SchemaUnavailableError: the service could not answer a page, or answered a 200
                without ``data.items``.
        """
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            query = [("pageSize", str(page_size))]
            if scope:
                query.append(("scope", scope))
            if status:
                query.append(("status", status))
            if cursor:
                query.append(("cursor", cursor))
            path = f"{ServicePaths.SCHEMAS}/blocks?{urllib.parse.urlencode(query)}"
            data = self._get(tenant_id, path)
            page = (data or {}).get("items")
            if not isinstance(page, list):
                raise SchemaUnavailableError(
                    f"The schema service answered {path} without a `data.items` list"
                )
            items.extend(item for item in page if isinstance(item, dict))
            pagination = (data or {}).get("pagination") or {}
            cursor = pagination.get("nextCursor")
            if not pagination.get("hasMore") or not cursor:
                return items


__all__ = [
    "CONFIG_TTL_SECONDS",
    "REQUEST_TIMEOUT_SECONDS",
    "WORKER_TIMEOUT_SECONDS",
    "BlockArtifact",
    "SchemaClient",
    "SchemaUnavailableError",
]

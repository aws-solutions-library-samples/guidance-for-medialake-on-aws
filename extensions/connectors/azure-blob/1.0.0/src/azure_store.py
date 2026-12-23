"""The shared worker's :class:`ObjectStore` for one Azure Blob Storage container.

``describe``, ``list_page`` and ``read_range`` are :class:`azure_api.AzureApi`'s three calls
turned into the worker's :class:`ObjectFacts`. ``check_access`` is the ``sign_in`` and
``read`` rows of ``check_setup``. :func:`make_store` builds the store for one invocation from
the environment; the sign-in is kept for the life of the container.

**Version.** The blob's version id when the account keeps versions (``x-ms-version-id`` /
``VersionId``), else its ``ETag`` (Q50). A version travels in a copy tag, a ledger key and a
queue message, so it is written in the form the core takes (:func:`encode_version`):

* a version id is kept as it is (``2026-12-19T01:02:03.1234567Z``);
* an ETag (``0x8DC1A2B3C4D5E6F``, without its quotes) is written ``e-`` and the ETag.

:func:`pin_of` reads either back, so a read is pinned to exactly what was listed.

**Checksum.** The blob's ``Content-MD5`` when it has one, else none: the copy is then checked
by size, and every read of it is pinned to the version (a blob that changed in the meantime
fails the read, not the check).

**Not copyable** (the worker records each as skipped, with the reason, and does not try
again until the blob changes): a page blob (``page_blob_unsupported``), an append blob
(``append_blob_unsupported``), a blob in the archive tier (``archive_tier``: it cannot be read
without rehydration), a name over 1,024 bytes (``name_too_long``: the landing bucket's key
limit), and a directory placeholder of an account with a hierarchical namespace
(``directory_marker``).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import azure_api
import config as cfg
from azure_api import AzureApi, BlobFacts
from azure_auth import CLIENT_ID_MISSING, AzureAuth, SignInError
from shared_utilities.copy_worker.errors import (
    ObjectGone,
    SignInLost,
    StoreError,
    StoreRefused,
)
from shared_utilities.copy_worker.settings import Settings
from shared_utilities.copy_worker.store import (
    AccessCheck,
    ByteSource,
    ObjectFacts,
    StoreByteSource,
    decode_version,
    encode_version,
)
from shared_utilities.remote_copy.source import SourceChanged

CHUNK = 1024 * 1024
ETAG_PREFIX = "e-"
#: One sign-in per container's identity: a copy function's runs share the token.
_AUTHS: dict[tuple[str, str, str], AzureAuth] = {}

PAGE_BLOB_UNSUPPORTED = "page_blob_unsupported"
APPEND_BLOB_UNSUPPORTED = "append_blob_unsupported"
ARCHIVE_TIER = "archive_tier"
NAME_TOO_LONG = "name_too_long"
DIRECTORY_MARKER = "directory_marker"


def version_of(blob: BlobFacts) -> str:
    """The worker's version of a blob: its version id, else its ETag."""
    if blob.version_id:
        return encode_version(blob.version_id)
    return encode_version(f"{ETAG_PREFIX}{blob.etag}")


def pin_of(version: str) -> tuple[str, str]:
    """``("versionid", id)`` or ``("etag", etag)`` for a version :func:`version_of` made."""
    raw = decode_version(version)
    if raw.startswith(ETAG_PREFIX):
        return "etag", raw[len(ETAG_PREFIX) :]
    return "versionid", raw


def skip_reason_of(blob: BlobFacts) -> str | None:
    """Why this blob cannot be copied, or ``None``."""
    if len(blob.name.encode("utf-8")) > azure_api.MAX_NAME_BYTES:
        return NAME_TOO_LONG
    if blob.is_directory:
        return DIRECTORY_MARKER
    if blob.blob_type == azure_api.PAGE_BLOB:
        return PAGE_BLOB_UNSUPPORTED
    if blob.blob_type == azure_api.APPEND_BLOB:
        return APPEND_BLOB_UNSUPPORTED
    if (blob.access_tier or "").lower() == azure_api.ARCHIVE_TIER.lower():
        return ARCHIVE_TIER
    return None


def facts_of(blob: BlobFacts) -> ObjectFacts:
    return ObjectFacts(
        name=blob.name,
        version=version_of(blob),
        size=blob.size,
        checksum=blob.checksum,
        modified=blob.modified,
        content_type=blob.content_type,
        skip_reason=skip_reason_of(blob),
    )


class AzureStore:
    def __init__(self, api: AzureApi, auth: AzureAuth) -> None:
        self._api = api
        self._auth = auth

    def byte_source(self) -> ByteSource:
        return StoreByteSource(self)

    def describe(self, name: str) -> ObjectFacts | None:
        blob = self._api.get_properties(name)
        return facts_of(blob) if blob is not None else None

    def list_page(self, token: str | None) -> tuple[list[ObjectFacts], str | None]:
        blobs, following = self._api.list_page(token)
        return [facts_of(blob) for blob in blobs], following

    def read_range(self, facts: ObjectFacts, start: int, end: int) -> Iterator[bytes]:
        """Bytes ``[start, end)`` of exactly this version. A 404 or a 412 means the version
        is gone (the blob was overwritten or deleted): :class:`SourceChanged`."""
        try:
            response = self._api.read(facts.name, pin_of(facts.version), start, end)
        except ObjectGone:
            raise SourceChanged(f"{facts.name} no longer has version {facts.version}") from None
        return self._stream(response, start, end)

    @staticmethod
    def _stream(response: Any, start: int, end: int) -> Iterator[bytes]:
        remaining = end - start
        try:
            if response.status_code == 200 and start != 0:
                raise StoreRefused("Blob Storage ignored the range header", status=200)
            for chunk in response.iter_content(chunk_size=CHUNK):
                if not chunk:
                    continue
                chunk = chunk[:remaining]
                remaining -= len(chunk)
                yield chunk
                if remaining == 0:
                    break
        finally:
            response.close()
        if remaining:
            raise StoreRefused("Blob Storage ended the download early", status=200)

    def check_access(self) -> list[AccessCheck]:
        try:
            self._auth.token()
        except SignInError as exc:
            return [_sign_in_failure(exc)]
        except SignInLost:
            return [
                AccessCheck(
                    "sign_in",
                    "fail",
                    "SIGN_IN_REFUSED",
                    "Azure refused the sign-in. Check the client id and the federated "
                    "credential's issuer and subject.",
                )
            ]
        except StoreError as exc:
            return [
                AccessCheck(
                    "sign_in",
                    "fail",
                    exc.code or "SIGN_IN_UNAVAILABLE",
                    "A sign-in service did not answer. Try again.",
                )
            ]
        checks = [AccessCheck("sign_in", "pass")]
        try:
            self._api.list_page(None, page_size=1)
        except StoreRefused as exc:
            if exc.code in ("CONTAINER_NOT_FOUND", "ContainerNotFound"):
                checks.append(
                    AccessCheck(
                        "read", "fail", "CONTAINER_NOT_FOUND", "The container was not found."
                    )
                )
            else:
                checks.append(
                    AccessCheck(
                        "read",
                        "fail",
                        "READ_DENIED",
                        "The identity may not list the container. Check the Storage Blob "
                        "Data Reader role assignment on the container.",
                    )
                )
        except SignInLost:
            checks.append(
                AccessCheck("read", "fail", "SIGN_IN_REFUSED", "Azure refused the token.")
            )
        except StoreError as exc:
            checks.append(
                AccessCheck(
                    "read", "fail", exc.code or "READ_UNAVAILABLE", "Blob Storage did not answer."
                )
            )
        else:
            checks.append(AccessCheck("read", "pass"))
        return checks


def _sign_in_failure(exc: SignInError) -> AccessCheck:
    if exc.code == CLIENT_ID_MISSING:
        return AccessCheck(
            "sign_in",
            "fail",
            CLIENT_ID_MISSING,
            "Enter the client id from the deployment's outputs, then check again.",
        )
    cause = f" (Entra: {exc.detail})" if exc.detail else ""
    messages = {
        "WEB_IDENTITY_UNSUPPORTED": "This connector's runtime cannot ask AWS for a web "
        "identity token. Ask the platform's operator to update it.",
        "WEB_IDENTITY_DISABLED": "AWS outbound identity federation is not turned on for the "
        "AWS account. Ask the platform's operator to turn it on.",
        "WEB_IDENTITY_DENIED": "The connector's role may not ask AWS for a web identity token.",
    }
    return AccessCheck(
        "sign_in",
        "fail",
        exc.code or "SIGN_IN_REFUSED",
        messages.get(
            exc.code,
            "Azure refused the sign-in" + cause + ". Check the client id, the tenant id and "
            "that the federated credential names this connector's issuer and role.",
        ),
    )


def make_store(
    platform: Any, settings: Settings, *, session: Any = None, sts: Any = None
) -> AzureStore:
    """The store of this connector: its container, signed in as its managed identity."""
    config = cfg.load(os.environ.get("CONNECTOR_CONFIG"))
    key = (config.tenant_id, config.client_id or "", cfg.short_id(str(platform.connector_id)))
    auth = _AUTHS.get(key)
    if auth is None or session is not None or sts is not None:
        auth = AzureAuth(
            tenant_id=config.tenant_id, client_id=config.client_id, session=session, sts=sts
        )
        _AUTHS[key] = auth
    api = AzureApi(auth, config.storage_account, config.container, session=session)
    return AzureStore(api, auth)

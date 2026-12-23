"""The shared worker's :class:`ObjectStore` for one Google Cloud Storage bucket.

``describe``, ``list_page`` and ``read_range`` are :class:`gcs_api.GcsApi`'s three calls.
``check_access`` is the ``sign_in`` and ``read`` rows of ``check_setup``: it signs in, then
lists one object of the bucket, and names what is wrong in terms of the customer's template.
:func:`make_store` builds the store for one invocation from the environment; the Google
sign-in is kept for the life of the container.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import config as cfg
from gcs_api import GcsApi
from gcs_auth import GcsAuth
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
)
from shared_utilities.remote_copy.source import SourceChanged

CHUNK = 1024 * 1024
#: One sign-in per container and pool: a copy function's runs share the token.
_AUTHS: dict[tuple[str, str], GcsAuth] = {}


class GcsStore:
    def __init__(self, api: GcsApi, auth: GcsAuth) -> None:
        self._api = api
        self._auth = auth

    def byte_source(self) -> ByteSource:
        return StoreByteSource(self)

    def describe(self, name: str) -> ObjectFacts | None:
        return self._api.get_object(name)

    def list_page(self, token: str | None) -> tuple[list[ObjectFacts], str | None]:
        return self._api.list_page(token)

    def read_range(self, facts: ObjectFacts, start: int, end: int) -> Iterator[bytes]:
        """Bytes ``[start, end)`` of exactly this generation. A 404 means the generation is
        gone (the object was overwritten or deleted): :class:`SourceChanged`."""
        try:
            response = self._api.read(facts.name, facts.version, start, end)
        except ObjectGone:
            raise SourceChanged(f"{facts.name} no longer has generation {facts.version}") from None
        return self._stream(response, start, end)

    @staticmethod
    def _stream(response: Any, start: int, end: int) -> Iterator[bytes]:
        remaining = end - start
        try:
            if response.status_code == 200 and start != 0:
                raise StoreRefused("Cloud Storage ignored the Range header", status=200)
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
            raise StoreRefused("Cloud Storage ended the download early", status=200)

    def check_access(self) -> list[AccessCheck]:
        try:
            self._auth.token()
        except SignInLost:
            return [
                AccessCheck(
                    "sign_in",
                    "fail",
                    "SIGN_IN_REFUSED",
                    "Google refused the sign-in. Check the project number and that the "
                    "workload identity pool's provider names this connector's role.",
                ),
            ]
        except StoreError as exc:
            return [
                AccessCheck(
                    "sign_in",
                    "fail",
                    exc.code or "SIGN_IN_UNAVAILABLE",
                    "Google's token service did not answer. Try again.",
                ),
            ]
        checks = [AccessCheck("sign_in", "pass")]
        try:
            self._api.list_page(None, page_size=1)
        except StoreRefused as exc:
            if exc.code == "BUCKET_NOT_FOUND":
                checks.append(
                    AccessCheck("read", "fail", "BUCKET_NOT_FOUND", "The bucket was not found.")
                )
            else:
                checks.append(
                    AccessCheck(
                        "read",
                        "fail",
                        "READ_DENIED",
                        "The role may not list the bucket. Check the Storage Object Viewer "
                        "grant on the bucket.",
                    )
                )
        except SignInLost:
            checks.append(
                AccessCheck("read", "fail", "SIGN_IN_REFUSED", "Google refused the token.")
            )
        except StoreError as exc:
            checks.append(
                AccessCheck(
                    "read", "fail", exc.code or "READ_UNAVAILABLE", "Cloud Storage did not answer."
                )
            )
        else:
            checks.append(AccessCheck("read", "pass"))
        return checks


def make_store(platform: Any, settings: Settings, *, session: Any = None) -> GcsStore:
    """The store of this connector: its bucket, signed in for its pool."""
    config = cfg.load(os.environ.get("CONNECTOR_CONFIG"))
    short = cfg.short_id(str(platform.connector_id))
    key = (config.project_number, short)
    auth = _AUTHS.get(key)
    if auth is None or session is not None:
        auth = GcsAuth(project_number=config.project_number, short_id=short, session=session)
        _AUTHS[key] = auth
    return GcsStore(GcsApi(auth, settings.source, session=session), auth)

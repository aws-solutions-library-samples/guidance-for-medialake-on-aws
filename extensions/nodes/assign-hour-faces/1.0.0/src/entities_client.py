"""The Entity Service calls ``assign-hour-faces`` makes (person-faces).

Through the middleware HTTP client (``ctx.http``, SigV4 as the ``pipeline-node`` service
identity) at the shared API base (``PLATFORM_API_BASE_URL``). Writes carry
``authorization: {policyRef, runId}``. A 409 ``FACES_OFF`` / ``FACES_NOT_PERSISTENT``
raises :class:`FacesRefused`; a 503 ``FACE_CLUSTER_BUSY`` (or another busy code) is
retried 3 times with backoff; any other non-2xx, a timeout or a dropped connection raises
:class:`EntitiesError`. Its ``transient`` (5xx, 429, timeout) tells the step to mark the
face ``degraded`` and retry next run; any other 4xx is a final answer for that request.
"""

from __future__ import annotations

import threading
import time
from typing import Any
from urllib.parse import quote, urlencode

from medialake_node_core.service_urls import get_base_url

_FACE_MODE_CODES = ("FACES_OFF", "FACES_NOT_PERSISTENT")
_BUSY_CODES = ("FACE_CLUSTER_BUSY", "FACE_REGISTRY_CONFLICT", "FACE_SERVICE_BUSY")
_BUSY_ATTEMPTS = 4
_BUSY_BACKOFF_SECONDS = (1.0, 2.0, 4.0)
_sleep = time.sleep


class FacesRefused(Exception):  # noqa: N818 - a refusal, not a bug
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class EntitiesError(RuntimeError):
    def __init__(self, action: str, status: int, code: str = "") -> None:
        super().__init__(f"could not {action} (HTTP {status} {code})".strip())
        self.status = status
        self.code = code

    @property
    def transient(self) -> bool:
        """A 5xx, a 429, a timeout or a dropped connection (``status`` 0): worth retrying.

        Any other 4xx is the service's answer about this request (a 422
        ``FACE_CROP_UNUSABLE`` probe, for one) and repeats unchanged next run.
        """
        return self.status == 0 or self.status == 429 or self.status >= 500


def _error_code(response: Any) -> str:
    try:
        body = response.json() or {}
    except Exception:  # noqa: BLE001 - an unreadable body has no code
        return ""
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    source = error if isinstance(error, dict) else body
    return str(source.get("code") or source.get("errorCode") or "")


def _data(response: Any) -> Any:
    try:
        payload = response.json() or {}
    except Exception:  # noqa: BLE001
        return {}
    return payload.get("data", payload) if isinstance(payload, dict) else payload


class EntitiesClient:
    def __init__(self, ctx: Any, policy_ref: str) -> None:
        self._http = ctx.http
        self._base = get_base_url().rstrip("/")
        self.authorization = {
            "policyRef": policy_ref,
            "runId": str(ctx.node_run_id or ctx.execution_id),
        }
        self.calls: dict[str, int] = {}
        # 1.0.1: the step calls from several threads.
        self._lock = threading.Lock()

    def _count(self, name: str) -> None:
        with self._lock:
            self.calls[name] = self.calls.get(name, 0) + 1

    def _check(self, response: Any, action: str) -> Any:
        status = int(getattr(response, "status_code", 500) or 500)
        if status < 300:
            return _data(response)
        code = _error_code(response)
        if status == 409 and code in _FACE_MODE_CODES:
            raise FacesRefused(code)
        raise EntitiesError(action, status, code)

    def _send(self, method: str, path: str, action: str, **kwargs: Any) -> Any:
        self._count(action)
        for attempt in range(1, _BUSY_ATTEMPTS + 1):
            try:
                response = getattr(self._http, method)(f"{self._base}/{path}", **kwargs)
            except Exception as exc:  # noqa: BLE001 - a timeout or a dropped connection
                raise EntitiesError(action, 0, type(exc).__name__) from exc
            status = int(getattr(response, "status_code", 500) or 500)
            if status == 503 and _error_code(response) in _BUSY_CODES and attempt < _BUSY_ATTEMPTS:
                _sleep(_BUSY_BACKOFF_SECONDS[min(attempt - 1, len(_BUSY_BACKOFF_SECONDS) - 1)])
                continue
            return self._check(response, action)
        return None  # pragma: no cover - the loop always returns

    def _post(self, path: str, body: dict[str, Any], action: str) -> Any:
        return self._send("post", path, action, json=body)

    def _get(self, path: str, params: dict[str, str], action: str) -> Any:
        query = f"?{urlencode(params)}" if params else ""
        return self._send("get", f"{path}{query}", action)

    # ------------------------------------------------------------------ reads

    def face_mode(self) -> str:
        data = self._get("entities/settings/faces", {}, "read the face switch") or {}
        return str(data.get("effective") or "off")

    def human_decisions(self, scope: str, assignment_ids: list[str]) -> dict[str, str]:
        """``{"{assignmentId}/{subject}": personId}`` under the listed assignment ids only."""
        ids = [a for a in dict.fromkeys(assignment_ids) if a]
        if not ids:
            return {}
        data = (
            self._get(
                "entities/identity/human-decisions",
                {"scopeAssetId": scope, "assignmentIds": ",".join(ids)},
                "read human decisions",
            )
            or {}
        )
        return {
            f"{row.get('assignmentId')}/{row.get('subject')}": str(row.get("personId") or "")
            for row in data.get("items") or []
            if row.get("personId")
        }

    def face_labels(self, asset_id: str, person_ids: list[str]) -> dict[str, Any]:
        params = {"assetId": asset_id}
        if person_ids:
            params["personIds"] = ",".join(sorted(set(person_ids))[:50])
        return self._get("entities/faces/labels", params, "read face labels") or {}

    def voice_labels(self, asset_id: str) -> dict[str, Any]:
        return self._get("entities/voices/labels", {"assetId": asset_id}, "read voice labels") or {}

    def person(self, entity_id: str) -> dict[str, Any]:
        return self._get(f"entities/{quote(entity_id, safe='')}", {}, "read a person") or {}

    # ------------------------------------------------------------------ writes

    def identify(self, probe_key: str) -> list[dict[str, Any]]:
        data = (
            self._post(
                "entities/identify",
                {
                    "modality": "face",
                    "probeKey": probe_key,
                    "maxCandidates": 5,
                    "minSimilarity": 80,
                    "singleFaceProbe": True,
                },
                "identify a face",
            )
            or {}
        )
        return list(data.get("candidates") or [])

    def retire(self, scope: str, keep_assignment_id: str) -> dict[str, Any]:
        return (
            self._post(
                "entities/faces/clusters/retire",
                {
                    "scopeAssetId": scope,
                    "keepAssignmentId": keep_assignment_id,
                    "authorization": self.authorization,
                },
                "retire the hour's earlier faces",
            )
            or {}
        )

    def resolve(self, body: dict[str, Any]) -> dict[str, Any]:
        return (
            self._post(
                "entities/faces/clusters/resolve",
                {**body, "authorization": self.authorization},
                "resolve faces",
            )
            or {}
        )

    def bind(
        self, scope: str, assignment_id: str, bindings: list[dict[str, Any]]
    ) -> dict[str, Any]:
        return (
            self._post(
                "entities/faces/clusters/bind",
                {
                    "scopeAssetId": scope,
                    "assignmentId": assignment_id,
                    "authorization": self.authorization,
                    "bindings": bindings,
                },
                "bind faces",
            )
            or {}
        )

    def face_match(self, body: dict[str, Any]) -> str:
        data = (
            self._post(
                "entities/faces/proposals",
                {**body, "authorization": self.authorization},
                "raise a face.match proposal",
            )
            or {}
        )
        return str(data.get("proposalId") or "")

    def conflict(self, body: dict[str, Any]) -> str:
        data = (
            self._post(
                "entities/identity/conflicts",
                {**body, "authorization": self.authorization},
                "raise an identity conflict",
            )
            or {}
        )
        return str(data.get("proposalId") or "")

    def delete_transient(self, collection_id: str) -> None:
        self._send(
            "delete",
            f"entities/faces/transient-collections/{quote(collection_id, safe='')}",
            "delete the hour collection",
        )

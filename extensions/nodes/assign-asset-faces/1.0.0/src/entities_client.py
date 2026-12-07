"""The Entity Service calls ``assign-asset-faces`` makes (person-faces).

Every call goes through the middleware HTTP client (``ctx.http``, SigV4 as the
``pipeline-node`` service identity). Writes carry ``authorization: {policyRef, runId}``.
A 409 ``FACES_OFF`` / ``FACES_NOT_PERSISTENT`` raises :class:`FacesRefused`, which the node
treats as a skip; any other non-2xx raises :class:`EntitiesError` with the status, so the
node can mark one face ``degraded`` (a 5xx or a timeout) and go on.
"""

from __future__ import annotations

import os
import time
from typing import Any
from urllib.parse import quote, urlencode

#: The authorizing policy recorded on every unattended face write of this node.
POLICY_REF = "faces/asset-faces@v1"

_FACE_MODE_CODES = ("FACES_OFF", "FACES_NOT_PERSISTENT")
_BUSY_CODES = ("FACE_CLUSTER_BUSY", "FACE_REGISTRY_CONFLICT", "FACE_SERVICE_BUSY")
_BUSY_ATTEMPTS = 4
_BUSY_BACKOFF_SECONDS = (1.0, 2.0, 4.0)
_sleep = time.sleep


class FacesRefused(Exception):  # noqa: N818 - a refusal, not a bug
    """The tenant's face switch refuses the call (a skip)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class EntitiesError(RuntimeError):
    def __init__(self, action: str, status: int, code: str = "") -> None:
        super().__init__(f"could not {action} (HTTP {status} {code})".strip())
        self.status = status
        self.code = code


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
    payload = response.json() or {}
    return payload.get("data", payload) if isinstance(payload, dict) else payload


class EntitiesClient:
    def __init__(self, ctx: Any, *, base_url: str | None = None) -> None:
        url = base_url or os.environ.get("ENTITIES_SERVICE_URL") or os.environ.get(
            "ASSET_SERVICE_URL"
        )
        if not url:
            raise RuntimeError("ENTITIES_SERVICE_URL is required")
        self._http = ctx.http
        self._base = url.rstrip("/") + "/v1"
        self.authorization = {"policyRef": POLICY_REF, "runId": str(ctx.node_run_id)}
        self.calls: dict[str, int] = {}

    def _count(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1

    def _check(self, response: Any, action: str) -> Any:
        status = getattr(response, "status_code", 500)
        if status < 300:
            return _data(response)
        code = _error_code(response)
        if status == 409 and code in _FACE_MODE_CODES:
            raise FacesRefused(code)
        raise EntitiesError(action, status, code)

    def _post(self, path: str, body: dict[str, Any], action: str) -> Any:
        self._count(action)
        for attempt in range(1, _BUSY_ATTEMPTS + 1):
            response = self._http.post(f"{self._base}/{path}", json=body)
            status = getattr(response, "status_code", 500)
            if status == 503 and _error_code(response) in _BUSY_CODES and attempt < _BUSY_ATTEMPTS:
                _sleep(_BUSY_BACKOFF_SECONDS[min(attempt - 1, len(_BUSY_BACKOFF_SECONDS) - 1)])
                continue
            return self._check(response, action)
        return None  # pragma: no cover - the loop always returns

    def _get(self, path: str, params: dict[str, str], action: str) -> Any:
        self._count(action)
        response = self._http.get(f"{self._base}/{path}?{urlencode(params)}")
        return self._check(response, action)

    # ------------------------------------------------------------------ reads

    def face_mode(self) -> str:
        """The tenant's effective face mode (``off``, ``hour_only`` or ``persistent``)."""
        data = self._get("entities/settings/faces", {}, "read the face switch") or {}
        return str(data.get("effective") or "off")

    def human_decisions(self, scope: str, assignment_ids: list[str]) -> dict[str, str]:
        """``{"{assignmentId}/{subject}": personId}`` under the listed assignment ids only."""
        ids = [a for a in dict.fromkeys(assignment_ids) if a]
        if not ids:
            return {}
        data = self._get(
            "entities/identity/human-decisions",
            {"scopeAssetId": scope, "assignmentIds": ",".join(ids)},
            "read human decisions",
        ) or {}
        return {
            f"{row.get('assignmentId')}/{row.get('subject')}": str(row.get("personId") or "")
            for row in data.get("items") or []
            if row.get("personId")
        }

    def asset_relationships(self, asset_id: str) -> list[dict[str, Any]]:
        """Every whole-asset relation of the asset (all pages)."""
        links: list[dict[str, Any]] = []
        cursor = ""
        for _ in range(100):
            params = {"limit": "200"}
            if cursor:
                params["cursor"] = cursor
            data = self._get(
                f"entities/assets/{quote(asset_id, safe='')}/relationships",
                params,
                "read the asset's relations",
            ) or {}
            # The route answers camelCase keys (``attributes`` kept as stored); both
            # spellings are read so the node does not depend on the envelope's casing.
            for group in data.get("groups") or []:
                kind = group.get("relationshipType") or group.get("relationship_type")
                for link in group.get("links") or []:
                    links.append(
                        {
                            "relationship_type": kind,
                            "entity_id": link.get("entityId") or link.get("entity_id"),
                            "name": link.get("name"),
                            "attributes": link.get("attributes") or {},
                            "entity_status": link.get("entityStatus") or link.get("entity_status"),
                        }
                    )
            pagination = data.get("pagination") or {}
            cursor = str(pagination.get("nextCursor") or pagination.get("next_cursor") or "")
            if not cursor:
                break
        return links

    def labels(self, asset_id: str, person_ids: list[str]) -> dict[str, Any]:
        params = {"assetId": asset_id}
        if person_ids:
            params["personIds"] = ",".join(sorted(set(person_ids))[:50])
        return self._get("entities/faces/labels", params, "read face labels") or {}

    # ------------------------------------------------------------------ writes

    def identify(self, probe_key: str) -> list[dict[str, Any]]:
        data = self._post(
            "entities/identify",
            {
                "modality": "face",
                "probeKey": probe_key,
                "maxCandidates": 5,
                "minSimilarity": 80,
                "singleFaceProbe": True,
            },
            "identify a face",
        ) or {}
        return list(data.get("candidates") or [])

    def retire(self, scope: str, keep_assignment_id: str) -> dict[str, Any]:
        return self._post(
            "entities/faces/clusters/retire",
            {
                "scopeAssetId": scope,
                "keepAssignmentId": keep_assignment_id,
                "authorization": self.authorization,
            },
            "retire the asset's earlier faces",
        ) or {}

    def resolve(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._post(
            "entities/faces/clusters/resolve",
            {**body, "authorization": self.authorization},
            "resolve faces",
        ) or {}

    def bind(self, scope: str, assignment_id: str, bindings: list[dict[str, Any]]) -> dict[str, Any]:
        return self._post(
            "entities/faces/clusters/bind",
            {
                "scopeAssetId": scope,
                "assignmentId": assignment_id,
                "authorization": self.authorization,
                "bindings": bindings,
            },
            "bind faces",
        ) or {}

    def face_match(self, body: dict[str, Any]) -> str:
        data = self._post(
            "entities/faces/proposals",
            {**body, "authorization": self.authorization},
            "raise a face.match proposal",
        ) or {}
        return str(data.get("proposalId") or "")

    def conflict(self, body: dict[str, Any]) -> str:
        data = self._post(
            "entities/identity/conflicts",
            {**body, "authorization": self.authorization},
            "raise an identity conflict",
        ) or {}
        return str(data.get("proposalId") or "")

    def batch(self, body: dict[str, Any]) -> dict[str, Any]:
        self._count("link participants")
        response = self._http.post(f"{self._base}/entities/batch", json=body)
        return self._check(response, "link participants") or {}

"""The Entity Service reads and writes the 1.6.0 decision point makes (person-faces).

Through the middleware HTTP client (``ctx.http``, SigV4 as the ``pipeline-node`` service
identity) at the shared API base. Reads: the voice registry's labels for the hour and the
reviewers' decisions under the hour's current assignment ids (both ``entities:read``).
Writes, with ``authorization: {policyRef, runId}``: ``evidence.conflict`` items and the
card and biometric agreements (both ``entities.faces:resolve``; the routes also demand a
service principal).

Any non-2xx, a timeout, a dropped connection or (on a read) an unreadable or non-object body
raises :class:`IdentityError`; its
``transient`` (5xx, 429, a timeout) tells the caller to try again next run, while any other
4xx is the service's final answer about that request.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from medialake_node_core.service_urls import get_base_url

#: The labels read names at most this many persons (the route's own bound).
MAX_LABEL_PERSONS = 50
#: Persons per labels request. The API's WAF (AWSManagedRulesCommonRuleSet,
#: SizeRestrictions_QUERYSTRING) refuses a query string over 2,048 bytes with a bare 403, and
#: one entity id is 44 bytes once comma-joined and encoded: 50 ids made 2,341 bytes and every
#: decide on a busy hour degraded with read_403. 25 ids stay near 1,200 bytes.
LABEL_PERSONS_PER_REQUEST = 25


class IdentityError(RuntimeError):
    def __init__(self, action: str, status: int) -> None:
        super().__init__(f"could not {action} (HTTP {status})")
        self.status = status

    @property
    def transient(self) -> bool:
        return self.status == 0 or self.status == 429 or self.status >= 500


def _data(response: Any, *, strict: bool = False) -> Any:
    """The body's ``data`` (or the body). ``strict`` (reads): an unreadable body is ``None``,
    which the caller treats as a failed read; a write's empty body is fine."""
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001 - an unreadable body carries nothing
        return None if strict else {}
    if payload is None:
        return None if strict else {}
    return payload.get("data", payload) if isinstance(payload, dict) else payload


class IdentityClient:
    def __init__(self, ctx: Any, policy_ref: str) -> None:
        self._http = ctx.http
        self._base = get_base_url().rstrip("/")
        self.authorization = {
            "policyRef": policy_ref,
            "runId": str(getattr(ctx, "node_run_id", "") or getattr(ctx, "execution_id", "") or ""),
        }
        self.calls: dict[str, int] = {}

    def _send(
        self, method: str, path: str, action: str, *, read: bool = False, **kwargs: Any
    ) -> Any:
        self.calls[action] = self.calls.get(action, 0) + 1
        try:
            response = getattr(self._http, method)(f"{self._base}/{path}", **kwargs)
        except Exception as exc:  # noqa: BLE001 - a timeout or a dropped connection
            raise IdentityError(action, 0) from exc
        status = int(getattr(response, "status_code", 500) or 500)
        if status >= 300:
            raise IdentityError(action, status)
        return _data(response, strict=read)

    def _get(self, path: str, params: dict[str, str], action: str) -> dict[str, Any]:
        """A read's ``data`` object. An unreadable or non-object body is a failure, never
        an empty answer: an empty labels read would let lower evidence replace a voice
        decision."""
        data = self._send("get", f"{path}?{urlencode(params)}", action, read=True)
        if not isinstance(data, dict):
            raise IdentityError(f"{action} (unreadable body)", 0)
        return data

    def voice_labels(self, asset_id: str, person_ids: list[str]) -> dict[str, Any]:
        """The asset's voice labels and up to :data:`MAX_LABEL_PERSONS` persons.

        Read in requests of :data:`LABEL_PERSONS_PER_REQUEST` persons and merged: every
        response carries the same asset-scoped ``speakers`` and ``voiceMatching``, and its
        own slice of ``persons``. Any failed request fails the whole read.
        """
        ids = sorted({p for p in person_ids if p})[:MAX_LABEL_PERSONS]
        chunks = [
            ids[i : i + LABEL_PERSONS_PER_REQUEST]
            for i in range(0, len(ids), LABEL_PERSONS_PER_REQUEST)
        ] or [[]]
        merged: dict[str, Any] = {}
        for chunk in chunks:
            params = {"assetId": asset_id}
            if chunk:
                params["personIds"] = ",".join(chunk)
            data = self._get("entities/voices/labels", params, "voice_labels")
            persons = {**(merged.get("persons") or {}), **(data.get("persons") or {})}
            merged = {**merged, **data, "persons": persons}
        return merged

    def human_decisions(self, scope: str, assignment_ids: list[str]) -> list[dict[str, Any]]:
        ids = [a for a in dict.fromkeys(assignment_ids) if a]
        if not ids:
            return []
        data = self._get(
            "entities/identity/human-decisions",
            {"scopeAssetId": scope, "assignmentIds": ",".join(ids)},
            "human_decisions",
        )
        return [row for row in data.get("items") or [] if isinstance(row, dict)]

    def conflict(self, body: dict[str, Any]) -> None:
        self._send(
            "post",
            "entities/identity/conflicts",
            "conflicts",
            json={**body, "authorization": self.authorization},
        )

    def agreements(self, body: dict[str, Any]) -> dict[str, Any]:
        return (
            self._send(
                "post",
                "entities/identity/evidence-agreements",
                "evidence_agreements",
                json={**body, "authorization": self.authorization},
            )
            or {}
        )

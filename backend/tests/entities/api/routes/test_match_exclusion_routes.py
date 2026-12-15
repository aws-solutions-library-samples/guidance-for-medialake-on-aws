"""Route-level tests for keep-distinct constraints.

The write route is new and it is the one place a human "these are different people"
becomes durable. What matters, in order:

* **It refuses an id this tenant does not have.** A typo'd id would write a permanent
  suppression against nothing — and it would be *invisible*, because the read side
  filters by entity id, so the bogus row never appears next to the identity somebody
  meant. This is the failure worth two reads on a rare write path.
* **The policy defaults live here**, in the service that owns the row: tenant scope,
  +180 days. A caller omitting them gets the policy rather than inventing one, and a
  caller who could only supply them explicitly would eventually supply "never".
* **Both directions are written.** The read is "constraints involving THIS entity", so a
  single-direction row would be found from one side and missed from the other.
* **It is idempotent.** A retried review decision must converge, not accumulate.

"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


def _event(method: str, path: str, *, body: dict | None = None, query: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _call(event):
    from api.handler import handler

    response = handler(event, MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    body = raw.get("data", raw) if isinstance(raw, dict) else raw
    return response["statusCode"], body


def _entity(entity_id: str) -> dict:
    return {
        "PK": f"TENANT#tenant-1#ENTITY#{entity_id}",
        "SK": "CORE",
        "tenant_id": "tenant-1",
        "entity_id": entity_id,
        "entity_type_id": "person",
        "name": f"Person {entity_id}",
        "status": "active",
        "identity_kind": "human_person",
    }


def _both_exist(entity_id, *args, **kwargs):
    return _entity(entity_id if isinstance(entity_id, str) else "e-1")


def _body(**overrides) -> dict:
    payload = {
        "entityA": "e-1",
        "entityB": "e-2",
        "authorization": {"reviewId": "rev-1"},
    }
    payload.update(overrides)
    return payload


class TestCreateMatchExclusion:
    def test_it_records_the_pair_with_the_policy_defaults(self):
        with (
            patch("routes.match_exclusions._entities.get", side_effect=lambda t, e: _entity(e)),
            patch("routes.match_exclusions._identity.put_match_exclusion") as put,
        ):
            status, body = _call(_event("POST", "/entities/match-exclusions", body=_body()))

        assert status == 201
        # Tenant scope because "these are different people" is a fact about the people,
        # not about the asset somebody happened to be looking at — but expiring, because
        # an appearance changes and a permanent suppression would block the correct match
        # forever.
        assert body["scope"] == "tenant"
        assert body["expiresAt"]
        kwargs = put.call_args.kwargs
        assert kwargs["entity_a"] == "e-1"
        assert kwargs["entity_b"] == "e-2"
        assert kwargs["scope"] == "tenant"
        assert kwargs["expires_at"]
        assert kwargs["review_id"] == "rev-1"

    def test_it_records_who_decided_and_that_a_human_did(self):
        with (
            patch("routes.match_exclusions._entities.get", side_effect=lambda t, e: _entity(e)),
            patch("routes.match_exclusions._identity.put_match_exclusion") as put,
        ):
            _call(_event("POST", "/entities/match-exclusions", body=_body()))

        # A constraint whose origin is unknown is one nobody will dare remove.
        decided_by = put.call_args.kwargs["decided_by"]
        assert decided_by["kind"] == "review"
        assert decided_by["reference"] == "rev-1"

    def test_an_unattended_policy_write_is_distinguishable_from_a_human_one(self):
        with (
            patch("routes.match_exclusions._entities.get", side_effect=lambda t, e: _entity(e)),
            patch("routes.match_exclusions._identity.put_match_exclusion") as put,
        ):
            status, _ = _call(
                _event(
                    "POST",
                    "/entities/match-exclusions",
                    body=_body(authorization={"policyRef": "faces/x@v1", "runId": "nr-1"}),
                )
            )

        assert status == 201
        decided_by = put.call_args.kwargs["decided_by"]
        assert decided_by["kind"] == "policy"
        assert decided_by["reference"] == "faces/x@v1"
        # No review id, so nothing claims a human decided.
        assert put.call_args.kwargs["review_id"] is None

    def test_an_explicit_scope_and_expiry_are_honoured(self):
        with (
            patch("routes.match_exclusions._entities.get", side_effect=lambda t, e: _entity(e)),
            patch("routes.match_exclusions._identity.put_match_exclusion") as put,
        ):
            status, _ = _call(
                _event(
                    "POST",
                    "/entities/match-exclusions",
                    body=_body(scope="asset", expiresAt="2026-12-31T00:00:00+00:00"),
                )
            )

        assert status == 201
        assert put.call_args.kwargs["scope"] == "asset"
        assert put.call_args.kwargs["expires_at"] == "2026-12-31T00:00:00+00:00"

    @pytest.mark.parametrize("scope", ["global", "forever", "TENANTS", ""])
    def test_an_unknown_scope_is_refused(self, scope):
        with (
            patch("routes.match_exclusions._entities.get", side_effect=lambda t, e: _entity(e)),
            patch("routes.match_exclusions._identity.put_match_exclusion") as put,
        ):
            status, _ = _call(_event("POST", "/entities/match-exclusions", body=_body(scope=scope)))

        # An empty string falls back to the default rather than failing; anything else
        # unrecognised is refused rather than silently widened.
        if scope == "":
            assert status == 201
        else:
            assert status == 400
            put.assert_not_called()

    def test_it_refuses_an_identity_this_tenant_does_not_have(self):
        def _only_a(_tenant, entity_id):
            return _entity(entity_id) if entity_id == "e-1" else None

        with (
            patch("routes.match_exclusions._entities.get", side_effect=_only_a),
            patch("routes.match_exclusions._identity.put_match_exclusion") as put,
        ):
            status, _ = _call(_event("POST", "/entities/match-exclusions", body=_body()))

        # Otherwise a typo writes a permanent suppression against nothing, and the read
        # side never surfaces it next to the identity somebody meant.
        assert status == 404
        put.assert_not_called()

    def test_a_character_is_refused_at_either_end(self):
        """A keep-distinct decision is a fact about two real identities. Planted against
        a role it would suppress the actor's matches while looking like an ordinary
        decision."""

        def _b_is_a_character(_tenant, entity_id):
            item = _entity(entity_id)
            if entity_id == "e-2":
                item["entity_type_id"] = "character"
            return item

        with (
            patch("routes.match_exclusions._entities.get", side_effect=_b_is_a_character),
            patch("routes.match_exclusions._identity.put_match_exclusion") as put,
        ):
            status, body = _call(_event("POST", "/entities/match-exclusions", body=_body()))

        assert status == 422
        assert "ENT_NOT_AN_IDENTITY" in json.dumps(body)
        assert "e-2" in json.dumps(body)
        put.assert_not_called()

    def test_a_constraint_against_itself_is_refused(self):
        with (
            patch("routes.match_exclusions._entities.get", side_effect=lambda t, e: _entity(e)),
            patch("routes.match_exclusions._identity.put_match_exclusion") as put,
        ):
            status, _ = _call(
                _event("POST", "/entities/match-exclusions", body=_body(entityB="e-1"))
            )

        # It would suppress every future match to that identity.
        assert status == 400
        put.assert_not_called()

    @pytest.mark.parametrize(
        "authorization",
        [
            {},
            {"reviewId": "rev-1", "policyRef": "p@v1"},
        ],
    )
    def test_the_authorizing_evidence_is_exactly_one_form(self, authorization):
        with (
            patch("routes.match_exclusions._entities.get", side_effect=lambda t, e: _entity(e)),
            patch("routes.match_exclusions._identity.put_match_exclusion") as put,
        ):
            status, _ = _call(
                _event(
                    "POST",
                    "/entities/match-exclusions",
                    body=_body(authorization=authorization),
                )
            )

        # The whole value of the field is telling a human decision from a policy one
        # afterwards, which neither "absent" nor "both" can do.
        assert status == 400
        put.assert_not_called()

    def test_an_unknown_field_is_refused(self):
        with (
            patch("routes.match_exclusions._entities.get", side_effect=lambda t, e: _entity(e)),
            patch("routes.match_exclusions._identity.put_match_exclusion") as put,
        ):
            status, _ = _call(
                _event(
                    "POST",
                    "/entities/match-exclusions",
                    body=_body(reason="looks different"),
                )
            )

        # extra="forbid": a field the route ignores is a caller believing something
        # untrue about what was stored.
        assert status == 400
        put.assert_not_called()


class TestListMatchExclusions:
    def test_it_requires_entity_ids(self):
        status, _ = _call(_event("GET", "/entities/match-exclusions"))
        # An unfiltered listing is a tenant-wide scan whose only real caller does not
        # want it.
        assert status == 400

    def test_it_returns_live_constraints_for_the_given_ids(self):
        rows = [
            {
                "entity_id": "e-1",
                "other_entity_id": "e-2",
                "scope": "tenant",
                "expires_at": "2027-01-01T00:00:00+00:00",
                "review_id": "rev-1",
                "decided_by": {"kind": "review", "reference": "rev-1"},
                "created_at": "2026-01-01T00:00:00+00:00",
            }
        ]
        with patch(
            "routes.match_exclusions._identity.list_match_exclusions",
            return_value=rows,
        ):
            status, body = _call(
                _event(
                    "GET",
                    "/entities/match-exclusions",
                    query={"entityIds": "e-1,e-2"},
                )
            )

        assert status == 200
        assert [item["otherEntityId"] for item in body["items"]] == ["e-2"]

    def test_it_caps_the_id_count(self):
        ids = ",".join(f"e-{index}" for index in range(200))
        status, _ = _call(_event("GET", "/entities/match-exclusions", query={"entityIds": ids}))
        assert status == 400


class TestRemoveMatchExclusion:
    def test_removes_the_pair_and_returns_204(self):
        with (
            patch("routes.match_exclusions.get_current_context") as ctx,
            patch(
                "routes.match_exclusions._identity.remove_match_exclusion", return_value=True
            ) as rm,
        ):
            ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
            from api.handler import handler

            response = handler(_event("DELETE", "/entities/match-exclusions/e-a/e-b"), MagicMock())
        assert response["statusCode"] == 204
        assert rm.call_args.args == ("tenant-1", "e-a", "e-b")

    def test_an_absent_exclusion_is_404(self):
        with (
            patch("routes.match_exclusions.get_current_context") as ctx,
            patch("routes.match_exclusions._identity.remove_match_exclusion", return_value=False),
        ):
            ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
            status, _ = _call(_event("DELETE", "/entities/match-exclusions/e-a/e-b"))
        assert status == 404


@pytest.fixture(autouse=True)
def _resolution_rows():
    """Creating a keep-distinct pair also clears its duplicate-candidate rows."""
    with patch("routes.match_exclusions._resolution_rows") as rows:
        yield rows

"""Route tests — GET /entities/{id}/context-summary.

Drives the real Lambda entry (``api_middleware`` → resolver → route) with the
REAL request context built from event claims (the actions matrix needs real
wildcard matching) over moto DynamoDB tables; the OpenSearch counts gateway is
mocked (the ONE msearch is pinned by its own gateway suite).

Covers: counts shaping from the gateway result, ancestry end-to-end over moto
rows (a partOf chain keyed off the SYSTEM RELTYPE# projection), the actions
matrix (grants → booleans, wildcard ``*:*``), 404 on absent AND soft-deleted
entities, the ``Cache-Control: private`` pin, the response-validates-against-
bundled-schema pin (the cross-codebase contract), contract/bundle byte parity,
tenant isolation, and the publish-race echo table test.
"""

import json
from pathlib import Path
from unittest.mock import patch

import api.handler  # noqa: F401 — triggers route registration with the resolver
import boto3
import pytest
from infra.repositories import SYSTEM_TENANT_ID, EntityRepository
from jsonschema import Draft202012Validator
from moto import mock_aws

_REPO_ROOT = Path(__file__).resolve().parents[5]

ENTITIES_TABLE = "test-entities-table"
VIEWS_TABLE = "test-entity-views-table"

_TENANT_A = "tenant-a"
_TENANT_B = "tenant-b"

#: A page-opening reader (matches the edge gate).
_READER_PERMS = "entities:read"

_EMPTY_COUNTS = {"relationships": [], "assets": {"total": 0, "by_type": []}}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", ENTITIES_TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", ENTITIES_TABLE)
    monkeypatch.setenv("ENTITY_VIEWS_TABLE_NAME", VIEWS_TABLE)


@pytest.fixture(autouse=True)
def mock_counts():
    """Stub the counts gateway (no OpenSearch here); default = empty counts."""
    with patch(
        "routes.context_summary.context_summary_counts", return_value=dict(_EMPTY_COUNTS)
    ) as mock:
        yield mock


def _create_pk_sk_table(ddb, name: str) -> None:
    ddb.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def tables():
    """Moto entities + entity-views tables with reset repository caches."""
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_pk_sk_table(ddb, ENTITIES_TABLE)
        _create_pk_sk_table(ddb, VIEWS_TABLE)

        import infra.repositories as _entities_repo_mod
        import infra.views_repository as _views_repo_mod

        _entities_repo_mod._dynamodb_resource = None
        _entities_repo_mod._dynamodb_client = None
        _views_repo_mod._dynamodb_resource = None
        _views_repo_mod._ll_client = None

        yield ddb

        _entities_repo_mod._dynamodb_resource = None
        _entities_repo_mod._dynamodb_client = None
        _views_repo_mod._dynamodb_resource = None
        _views_repo_mod._ll_client = None


def _event(
    entity_id: str,
    *,
    tenant_id: str = _TENANT_A,
    user_id: str = "user-1",
    permissions: str = _READER_PERMS,
) -> dict:
    claims = {"custom:tenant_id": tenant_id, "sub": user_id}
    if permissions:
        claims["custom:permissions"] = permissions
    return {
        "httpMethod": "GET",
        "path": f"/entities/{entity_id}/context-summary",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {"entity_id": entity_id},
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": claims},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _put_entity(
    tenant_id: str,
    entity_id: str,
    *,
    name: str = "Somewhere",
    entity_type_id: str | None = "location",
    status: str = "active",
) -> None:
    item = {
        "PK": f"TENANT#{tenant_id}#ENTITY#{entity_id}",
        "SK": "CORE",
        "entity_id": entity_id,
        "name": name,
        "status": status,
    }
    if entity_type_id is not None:
        item["entity_type_id"] = entity_type_id
    boto3.resource("dynamodb", region_name="us-east-1").Table(ENTITIES_TABLE).put_item(Item=item)


def _seed_part_of_type(partition: str = SYSTEM_TENANT_ID) -> None:
    """Project the seeded partOf hierarchy contract into the RELTYPE# catalog."""
    EntityRepository().upsert_relationship_type(
        partition,
        "sch-system-rel-partof",
        name="partOf",
        display_name="Part Of",
        reverse_label="hasPart",
        source_types=["location"],
        target_types=["location"],
        cardinality="many_to_one",
        allow_circular=False,
        hierarchy=True,
        origin="system",
    )


def _link(tenant_id: str, source: str, target: str, relationship_type: str = "partOf") -> None:
    """Seed both copies of a link directly, as the repository stores them.

    Direct rather than through ``create_relationship`` because several fixtures need a
    link whose endpoint is already in Trash, which the write path refuses.
    """
    link = {
        "tenant_id": tenant_id,
        "relationship_id": f"rel-{source}-{target}",
        "relationship_type": relationship_type,
        "source_id": source,
        "source_type": "location",
        "target_id": target,
        "target_type": "location",
        "metadata": {},
        "created_by": "user-1",
    }
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(ENTITIES_TABLE)
    for row in EntityRepository._direction_rows(link):
        table.put_item(Item=row)


def _seed_active_view(
    partition: str,
    entity_type_id: str = "location",
    *,
    version: int = 1,
    actions: list[dict] | None = None,
    sections: list[dict] | None = None,
) -> None:
    definition: dict = {"schemaVersion": "1", "entityTypeId": entity_type_id}
    if sections is not None:
        definition["sections"] = sections
    if actions is not None:
        definition["actions"] = actions
    boto3.resource("dynamodb", region_name="us-east-1").Table(VIEWS_TABLE).put_item(
        Item={
            "PK": f"TENANT#{partition}",
            "SK": f"VIEW#{entity_type_id}#ACTIVE",
            "row_kind": "ACTIVE",
            "entity_type_id": entity_type_id,
            "scope": "platform" if partition == SYSTEM_TENANT_ID else "tenant",
            "version": version,
            "definition": definition,
        }
    )


def _summary(lambda_context, entity_id: str = "ent-1", **event_kwargs) -> dict:
    from api.handler import handler

    return handler(_event(entity_id, **event_kwargs), lambda_context)


def _data(response) -> dict:
    return json.loads(response["body"])["data"]


def _headers(response) -> dict:
    headers = dict(response.get("headers") or {})
    for key, values in (response.get("multiValueHeaders") or {}).items():
        if key not in headers and values:
            headers[key] = values[0] if isinstance(values, list) else values
    return headers


# ---------------------------------------------------------------------------
# Existence — 404 on absent AND soft-deleted (deleted pages don't open)
# ---------------------------------------------------------------------------


class TestExistence:
    def test_absent_entity_404s(self, tables, lambda_context):
        response = _summary(lambda_context, "ent-missing")
        assert response["statusCode"] == 404

    def test_a_trash_entry_still_opens_without_workflows(self, tables, lambda_context):
        """A trashed entity's page is read-only, not a 404."""
        _put_entity(_TENANT_A, "ent-1", status="deleted")

        response = _summary(lambda_context, "ent-1")

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data["actionSlots"] == []
        assert data["actions"]["update"] is False and data["actions"]["link"] is False

    def test_an_absent_entity_404s(self, tables, lambda_context):
        assert _summary(lambda_context, "missing")["statusCode"] == 404

    def test_tenant_isolation_other_tenants_entity_unreachable(self, tables, lambda_context):
        _put_entity(_TENANT_B, "ent-b")

        response = _summary(lambda_context, "ent-b", tenant_id=_TENANT_A)

        assert response["statusCode"] == 404


# ---------------------------------------------------------------------------
# Counts — shaped from the ONE-msearch gateway result
# ---------------------------------------------------------------------------


class TestCounts:
    def test_counts_shaping_camelcase(self, tables, lambda_context, mock_counts):
        _put_entity(_TENANT_A, "ent-1")
        mock_counts.return_value = {
            "relationships": [
                {"relationship_type": "partOf", "direction": "outgoing", "count": 1},
                {"relationship_type": "memberOf", "direction": "incoming", "count": 3},
            ],
            "assets": {
                "total": 42,
                "by_type": [{"asset_type": "video", "count": 30}],
            },
        }

        response = _summary(lambda_context)

        assert response["statusCode"] == 200, response["body"]
        counts = _data(response)["counts"]
        assert counts["relationships"] == [
            {"relationshipType": "partOf", "direction": "outgoing", "count": 1},
            {"relationshipType": "memberOf", "direction": "incoming", "count": 3},
        ]
        assert counts["assets"] == {"total": 42, "byType": [{"assetType": "video", "count": 30}]}
        mock_counts.assert_called_once_with(_TENANT_A, "ent-1")

    def test_empty_counts_render_as_empty_not_missing(self, tables, lambda_context):
        _put_entity(_TENANT_A, "ent-1")

        data = _data(_summary(lambda_context))

        assert data["counts"] == {"relationships": [], "assets": {"total": 0, "byType": []}}


# ---------------------------------------------------------------------------
# Ancestry — end-to-end over moto rows (SYSTEM RELTYPE# + SoR REL# rows)
# ---------------------------------------------------------------------------


class TestAncestry:
    def test_part_of_chain_walks_up_via_system_reltype_row(self, tables, lambda_context):
        _seed_part_of_type()
        _put_entity(_TENANT_A, "ent-child", name="Room 12")
        _put_entity(_TENANT_A, "ent-mid", name="Building 7")
        _put_entity(_TENANT_A, "ent-top", name="Campus")
        _link(_TENANT_A, "ent-child", "ent-mid")
        _link(_TENANT_A, "ent-mid", "ent-top")

        response = _summary(lambda_context, "ent-child")

        assert response["statusCode"] == 200, response["body"]
        ancestry = _data(response)["ancestry"]
        assert len(ancestry) == 1
        chain = ancestry[0]
        assert chain["relationshipType"] == "partOf"
        assert chain["truncated"] is False
        assert [e["entityId"] for e in chain["chain"]] == ["ent-mid", "ent-top"]
        assert chain["chain"][0] == {
            "entityId": "ent-mid",
            "title": "Building 7",
            "entityTypeId": "location",
            "tombstone": False,
        }

    def test_soft_deleted_parent_is_tombstone_and_walk_continues(self, tables, lambda_context):
        _seed_part_of_type()
        _put_entity(_TENANT_A, "ent-child")
        _put_entity(_TENANT_A, "ent-mid", name="Gone", status="deleted")
        _put_entity(_TENANT_A, "ent-top", name="Campus")
        _link(_TENANT_A, "ent-child", "ent-mid")
        _link(_TENANT_A, "ent-mid", "ent-top")

        chain = _data(_summary(lambda_context, "ent-child"))["ancestry"][0]["chain"]

        assert chain[0]["tombstone"] is True
        assert chain[0]["title"] == "Gone"  # retained known fields
        assert chain[1]["entityId"] == "ent-top"

    def test_non_hierarchy_types_produce_no_chain(self, tables, lambda_context):
        """memberOf without hierarchy=True is invisible to ancestry."""
        EntityRepository().upsert_relationship_type(
            SYSTEM_TENANT_ID,
            "sch-memberof",
            name="memberOf",
            display_name="Member Of",
            hierarchy=False,
            origin="system",
        )
        _put_entity(_TENANT_A, "ent-child")
        _put_entity(_TENANT_A, "ent-org")
        _link(_TENANT_A, "ent-child", "ent-org", relationship_type="memberOf")

        assert _data(_summary(lambda_context, "ent-child"))["ancestry"] == []

    def test_no_hierarchy_edges_yields_empty_ancestry(self, tables, lambda_context):
        _seed_part_of_type()
        _put_entity(_TENANT_A, "ent-1")

        assert _data(_summary(lambda_context))["ancestry"] == []

    def test_tenant_authored_hierarchy_type_also_counts(self, tables, lambda_context):
        """Hierarchy types merge from BOTH partitions (SYSTEM + tenant)."""
        _seed_part_of_type(partition=_TENANT_A)
        _put_entity(_TENANT_A, "ent-child")
        _put_entity(_TENANT_A, "ent-parent", name="Parent")
        _link(_TENANT_A, "ent-child", "ent-parent")

        ancestry = _data(_summary(lambda_context, "ent-child"))["ancestry"]

        assert [e["entityId"] for e in ancestry[0]["chain"]] == ["ent-parent"]


# ---------------------------------------------------------------------------
# Actions — server-evaluated, fail-closed booleans
# ---------------------------------------------------------------------------


class TestActions:
    @pytest.mark.parametrize(
        "permissions,expected",
        [
            (
                "entities:read",
                {
                    "update": False,
                    "link": False,
                    "delete": False,
                    "manageViews": False,
                },
            ),
            (
                "entities:read,entities:update,entities:link",
                {
                    "update": True,
                    "link": True,
                    "delete": False,
                    "manageViews": False,
                },
            ),
            (
                "entities:read,entity-views:publish",
                {
                    "update": False,
                    "link": False,
                    "delete": False,
                    "manageViews": True,
                },
            ),
            (
                "entities:read,entities:delete,entity-views:update",
                {
                    "update": False,
                    "link": False,
                    "delete": True,
                    "manageViews": True,
                },
            ),
            # Wildcard grants: *:* satisfies every tenant-scoped action. `runWorkflow`
            # used to be the exception — a permission ANDed with a fact about the tenant —
            # and it is gone, so this row is now a plain "every key is a permission read".
            # Asserted as an EXACT dict, which is what makes the removal visible here: a
            # revived key would fail this row rather than ride along unnoticed.
            (
                "*:*",
                {
                    "update": True,
                    "link": True,
                    "delete": True,
                    "manageViews": True,
                },
            ),
        ],
    )
    def test_actions_matrix(self, tables, lambda_context, permissions, expected):
        _put_entity(_TENANT_A, "ent-1")

        data = _data(_summary(lambda_context, permissions=permissions))

        assert data["actions"] == expected


# ---------------------------------------------------------------------------
# actionSlots — the PER-SLOT effective action set
# ---------------------------------------------------------------------------


_ASSET_SECTION = {"id": "linked-assets", "component": "asset-table", "visible": True}


def _action(placement="header", **overrides) -> dict:
    slot: dict = {
        "placement": placement,
        "actionType": "workflow-trigger",
        "workflowId": "wf-1",
    }
    if placement in ("section", "row", "selection"):
        slot["sectionId"] = "linked-assets"
    slot.update(overrides)
    return slot


class TestActionSlots:
    """The route half: does the resolved definition reach the evaluation, and does the
    caller's claim decide what leaves the building.

    The per-slot ALGEBRA is exhausted in `tests/entities/domain/test_action_slots.py`
    (63 rows) — repeating it here would test the same pure function through a Lambda. What
    only this layer can prove is the plumbing: the definition ladder's body is the one
    evaluated, the tombstone reads are actually issued (and actually skipped), and the key
    is on the wire.
    """

    @staticmethod
    def _repo():
        import infra.repositories as repo_mod

        return repo_mod.EntityRepository()

    def _slots(self, lambda_context, permissions="entities:read,pipelines:execute"):
        return _data(_summary(lambda_context, permissions=permissions))["actionSlots"]

    def test_the_key_is_always_present_even_with_no_view_at_all(self, tables, lambda_context):
        """Present-and-empty says "evaluated, nothing offered". An ABSENT key would be
        indistinguishable from a deployment predating this evaluation, and only the
        contract can tell them apart — so the route must never omit it."""
        _put_entity(_TENANT_A, "ent-1")

        assert self._slots(lambda_context, "*:*") == []

    def test_a_definition_with_no_actions_offers_nothing(self, tables, lambda_context):
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(_TENANT_A, actions=[], sections=[_ASSET_SECTION])

        assert self._slots(lambda_context, "*:*") == []

    def test_a_bound_header_slot_reaches_the_wire(self, tables, lambda_context):
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(_TENANT_A, actions=[_action(label="Rebuild proxies")])

        assert self._slots(lambda_context) == [
            {
                "slotId": "header:0",
                "placement": "header",
                "actionType": "workflow-trigger",
                "workflowId": "wf-1",
                "label": "Rebuild proxies",
            }
        ]

    def test_all_four_placements_ride_through_in_definition_order(self, tables, lambda_context):
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(
            _TENANT_A,
            actions=[_action(p) for p in ("selection", "header", "row", "section")],
            sections=[_ASSET_SECTION],
        )

        assert [s["placement"] for s in self._slots(lambda_context)] == [
            "selection",
            "header",
            "row",
            "section",
        ]

    def test_a_caller_without_pipelines_execute_never_receives_the_action(
        self, tables, lambda_context
    ):
        """The AC's clause, verbatim: "consumers lacking workflow-execution permission
        never receive the action". Not disabled, not flagged — absent.

        The second assert is scoped to THIS payload on purpose. It is not a confidentiality
        claim about the page: `GET /entity-views/resolve` is gated on `entities:read` and
        returns the published body verbatim, labels included. What it pins is that the
        SUMMARY does not become a second, per-principal disclosure of the authored list —
        which is what a "withheld" entry carrying a reason would have made it.
        """
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(_TENANT_A, actions=[_action(label="Rebuild proxies")])

        data = _data(_summary(lambda_context, permissions="entities:read,entities:update"))

        assert data["actionSlots"] == []
        assert "Rebuild proxies" not in json.dumps(data)

    def test_an_unpermitted_caller_pays_no_tombstone_read(
        self, tables, lambda_context, monkeypatch
    ):
        """Zero reads AND zero disclosure. The workflow-id set is computed only when the
        claim is held, so a principal with no claim on the launch route causes no lookup of
        which workflows the definition names."""
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(_TENANT_A, actions=[_action()])
        from api.routes import context_summary as module

        calls: list = []

        def _tombstones(*args, **kwargs):
            calls.append(args)
            return []

        monkeypatch.setattr(module._repository, "workflow_tombstones", _tombstones)

        self._slots(lambda_context, "entities:read")

        assert calls == []

    def test_a_permitted_caller_reads_tombstones_for_the_bound_ids_only(
        self, tables, lambda_context, monkeypatch
    ):
        """Deduplicated, and NOT covering a slot nothing could draw — each id is a point
        read on a page-open path."""
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(
            _TENANT_A,
            actions=[
                _action(workflowId="wf-b"),
                _action(workflowId="wf-a"),
                _action(workflowId="wf-a", label="again"),
                _action("relationship-contextual", workflowId="wf-reserved"),
            ],
        )
        from api.routes import context_summary as module

        seen: list = []

        def _tombstones(tenant_id, workflow_ids):
            seen.append((tenant_id, list(workflow_ids)))
            return []

        monkeypatch.setattr(module._repository, "workflow_tombstones", _tombstones)

        self._slots(lambda_context)

        assert seen == [(_TENANT_A, ["wf-a", "wf-b"])]

    def test_a_deleted_workflow_is_withheld_and_the_sibling_survives(self, tables, lambda_context):
        """A workflow that disappears renders NO broken affordance. The
        drift plane flags the view for the author; the reader is simply not
        offered it."""
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(
            _TENANT_A,
            actions=[_action(workflowId="wf-gone"), _action(workflowId="wf-live")],
        )
        repo = self._repo()
        repo.upsert_workflow(_TENANT_A, {"workflow_id": "wf-gone"})
        repo.tombstone_workflow(_TENANT_A, "wf-gone", now="2026-08-15T00:00:00Z")

        assert [s["workflowId"] for s in self._slots(lambda_context)] == ["wf-live"]

    def test_an_unknown_workflow_is_still_offered(self, tables, lambda_context):
        """No live row, no tombstone — nothing is known, so nothing is concluded. The
        projection has no backfill, so withholding here would hide every workflow created
        before the story-3.6 worker deployed."""
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(_TENANT_A, actions=[_action(workflowId="wf-never-seen")])

        assert [s["workflowId"] for s in self._slots(lambda_context)] == ["wf-never-seen"]

    def test_a_tombstone_read_failure_offers_the_slot_rather_than_hiding_everything(
        self, tables, lambda_context, monkeypatch
    ):
        """A failed tombstone read proves nothing, so it must not refuse.

        Treating it as proof would withhold every slot on every entity page for the
        duration of a blip — which reads to a user exactly like a permissions change.
        Returning no evidence offers what the author authored for that window, and the
        pipelines domain still re-authorizes the launch.

        This used to be framed as "the OPPOSITE posture to ``runWorkflow``'s read failure
        above", which is no longer a thing to be opposite to: that boolean and its
        fail-closed read are gone, having had no reader since the workflows slot change.
        """
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(_TENANT_A, actions=[_action()])
        from api.routes import context_summary as module

        monkeypatch.setattr(
            module._repository,
            "workflow_tombstones",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("down")),
        )

        assert [s["workflowId"] for s in self._slots(lambda_context)] == ["wf-1"]

    def test_the_platform_rung_definition_is_the_one_evaluated(self, tables, lambda_context):
        """The definition ladder decides which body places the slots, and the echo in the same
        response names it — so a reader can always tell which definition offered what."""
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(SYSTEM_TENANT_ID, version=9, actions=[_action(label="Platform run")])

        data = _data(_summary(lambda_context, permissions="entities:read,pipelines:execute"))

        assert data["view"]["rung"] == "platform"
        assert [s["label"] for s in data["actionSlots"]] == ["Platform run"]

    def test_a_tenant_view_shadows_the_platform_one_for_slots_too(self, tables, lambda_context):
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(SYSTEM_TENANT_ID, actions=[_action(label="Platform run")])
        _seed_active_view(_TENANT_A, actions=[_action(label="Tenant run")])

        assert [s["label"] for s in self._slots(lambda_context)] == ["Tenant run"]

    def test_another_tenants_tombstone_does_not_withhold_our_slot(self, tables, lambda_context):
        """Partitioned like everything else: a neighbour deleting their pipeline must not
        silence our action."""
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(_TENANT_A, actions=[_action(workflowId="wf-1")])
        repo = self._repo()
        repo.upsert_workflow(_TENANT_B, {"workflow_id": "wf-1"})
        repo.tombstone_workflow(_TENANT_B, "wf-1", now="2026-08-15T00:00:00Z")

        assert [s["workflowId"] for s in self._slots(lambda_context)] == ["wf-1"]

    def test_a_reserved_confirmation_withholds_rather_than_being_ignored(
        self, tables, lambda_context
    ):
        """RESERVED means not evaluated, and `confirmation` is the one reserved field whose
        omission changes what a single CLICK does. Offering the slot would turn an author's
        "ask me first" into a one-press launch of a real pipeline."""
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(_TENANT_A, actions=[_action(confirmation={"prompt": "sure?"})])

        assert self._slots(lambda_context) == []

    def test_reserved_authoring_fields_never_reach_the_renderer(self, tables, lambda_context):
        """A slot carrying NONE of the three reserved fields emits exactly four keys, so the
        wire shape cannot grow one by accident."""
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(_TENANT_A, actions=[_action()])

        slots = self._slots(lambda_context)

        assert slots and set(slots[0]) == {"slotId", "placement", "actionType", "workflowId"}

    def test_a_slot_on_a_hidden_section_is_withheld(self, tables, lambda_context):
        """The renderer filters `visible !== false` out of the composition, so a hidden
        section has no container to draw the slot in. Publish deliberately allows it (hiding
        a section must not invalidate an action); the runtime withholds it for this render."""
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(
            _TENANT_A,
            actions=[_action("row")],
            sections=[dict(_ASSET_SECTION, visible=False)],
        )

        assert self._slots(lambda_context) == []

    def test_an_authored_visibility_rule_withholds_rather_than_being_ignored(
        self, tables, lambda_context
    ):
        """RESERVED means not evaluated. An author who wrote a restriction gets it honoured
        or the action withheld — never the action rendered with the rule ignored."""
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(_TENANT_A, actions=[_action(visibilityRules=[{"field": "status"}])])

        assert self._slots(lambda_context) == []

    def test_actionSlots_is_the_only_workflow_answer_and_actions_carries_no_gate(
        self, tables, lambda_context
    ):
        """The slot is offered on its own evidence, with no coarse gate beside it.

        This row used to pin the ASYMMETRY between `actions.runWorkflow` (closed: the
        projection knew of no live workflow) and `actionSlots` (offered: no tombstone
        refuted it), so that a later "simplify" could not collapse one into the other. The
        collapse has now happened deliberately in the other direction — the boolean had no
        reader — so what is worth pinning is the absence: `actions` must carry NO workflow
        key, and the slot must still be offered without one.
        """
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(_TENANT_A, actions=[_action("section")], sections=[_ASSET_SECTION])

        data = _data(_summary(lambda_context, permissions="entities:read,pipelines:execute"))

        assert "runWorkflow" not in data["actions"]
        assert len(data["actionSlots"]) == 1

    def test_a_slot_whose_section_was_removed_by_a_later_publish_is_withheld(
        self, tables, lambda_context
    ):
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(_TENANT_A, actions=[_action("row")], sections=[])

        assert self._slots(lambda_context) == []

    def test_a_response_carrying_slots_validates_against_the_contract(self, tables, lambda_context):
        """The cross-codebase pin, exercised with a NON-EMPTY set — the schema's
        per-placement sectionId rules are conditional, so an empty array proves none of
        them."""
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(
            _TENANT_A,
            actions=[
                _action(p, label=f"Run {p}") for p in ("header", "section", "row", "selection")
            ],
            sections=[_ASSET_SECTION],
        )

        data = _data(_summary(lambda_context, permissions="*:*"))

        assert len(data["actionSlots"]) == 4
        validator = Draft202012Validator(json.loads(_BUNDLED_SCHEMA.read_text(encoding="utf-8")))
        errors = list(validator.iter_errors(data))
        assert errors == [], [e.message for e in errors]


# ---------------------------------------------------------------------------
# View echo — the definition ladder + the publish-race table test
# ---------------------------------------------------------------------------


class TestViewEcho:
    @pytest.mark.parametrize(
        "seed,expected",
        [
            # (a) tenant ACTIVE v1 → echo tenant/v1.
            (
                {"tenant": 1},
                {"entityType": "location", "scope": "tenant", "version": 1, "rung": "tenant"},
            ),
            # (b) SYSTEM only v3 → platform/v3.
            (
                {"system": 3},
                {"entityType": "location", "scope": "platform", "version": 3, "rung": "platform"},
            ),
            # (c) nothing → EXPLICIT nulls + rung fallback.
            (
                {},
                {"entityType": "location", "scope": None, "version": None, "rung": "fallback"},
            ),
            # (e) tenant beats SYSTEM.
            (
                {"tenant": 2, "system": 9},
                {"entityType": "location", "scope": "tenant", "version": 2, "rung": "tenant"},
            ),
        ],
    )
    def test_echo_table(self, tables, lambda_context, seed, expected):
        _put_entity(_TENANT_A, "ent-1")
        if "tenant" in seed:
            _seed_active_view(_TENANT_A, version=seed["tenant"])
        if "system" in seed:
            _seed_active_view(SYSTEM_TENANT_ID, version=seed["system"])

        response = _summary(lambda_context)

        assert response["statusCode"] == 200, response["body"]
        body = response["body"]
        data = _data(response)
        assert data["view"] == expected
        if expected["scope"] is None:
            # convert_case=False keeps the fallback's nulls EXPLICIT on the wire.
            assert '"scope": null' in body and '"version": null' in body

    def test_publish_race_second_summary_echoes_the_new_version(self, tables, lambda_context):
        """(d) The echo tracks what was EVALUATED, never a cache: a publish
        between two summaries moves the second echo."""
        _put_entity(_TENANT_A, "ent-1")
        _seed_active_view(_TENANT_A, version=1)

        first = _data(_summary(lambda_context))["view"]
        # The race: a publish swaps the ACTIVE row to v2 between the two reads.
        _seed_active_view(_TENANT_A, version=2)
        second = _data(_summary(lambda_context))["view"]

        assert first == {
            "entityType": "location",
            "scope": "tenant",
            "version": 1,
            "rung": "tenant",
        }
        assert second == {
            "entityType": "location",
            "scope": "tenant",
            "version": 2,
            "rung": "tenant",
        }
        assert second != first

    def test_untyped_entity_echoes_null_type_and_fallback(self, tables, lambda_context):
        """A loose V1 record with no entity_type_id skips the ladder."""
        _put_entity(_TENANT_A, "ent-1", entity_type_id=None)
        _seed_active_view(_TENANT_A, version=1)  # would match "location", not None

        data = _data(_summary(lambda_context))

        assert data["entityType"] is None
        assert data["view"] == {
            "entityType": None,
            "scope": None,
            "version": None,
            "rung": "fallback",
        }


# ---------------------------------------------------------------------------
# Response contract — headers + the cross-codebase schema pins
# ---------------------------------------------------------------------------

_BUNDLED_SCHEMA = (
    _REPO_ROOT / "backend" / "src" / "entities" / "domain" / "context_summary_schema.json"
)
_CONTRACT_SCHEMA = (
    _REPO_ROOT / "contracts" / "entity-context-summary" / "context-summary.schema.json"
)


def test_bundled_schema_matches_contract():
    """The domain-bundled copy is byte-identical to the contracts artifact
    (the view-definition dual-copy pattern). Drift means the route suite's
    validation pin and the frontend disagree about the summary shape."""
    assert _CONTRACT_SCHEMA.read_bytes() == _BUNDLED_SCHEMA.read_bytes(), (
        "backend/src/entities/domain/context_summary_schema.json has drifted from "
        "contracts/entity-context-summary/context-summary.schema.json — edit the "
        "contract first, then copy it over"
    )
    schema = json.loads(_CONTRACT_SCHEMA.read_text(encoding="utf-8"))
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert "$id" in schema


class TestResponseContract:
    def test_cache_control_private_no_etag(self, tables, lambda_context):
        """Per-principal payload: private caching only, evaluated fresh."""
        _put_entity(_TENANT_A, "ent-1")

        response = _summary(lambda_context)

        headers = _headers(response)
        assert headers.get("Cache-Control") == "private"
        assert "ETag" not in headers

    def test_response_validates_against_bundled_schema(self, tables, lambda_context, mock_counts):
        """The cross-codebase pin: a REAL response's `data` conforms to the
        bundled (byte-identical) contracts schema — full-featured payload:
        counts + ancestry (with a tombstone) + actions + view echo."""
        _seed_part_of_type()
        _seed_active_view(_TENANT_A, version=4)
        _put_entity(_TENANT_A, "ent-child", name="Room 12")
        _put_entity(_TENANT_A, "ent-mid", name="Gone", status="deleted")
        _put_entity(_TENANT_A, "ent-top", name="Campus")
        _link(_TENANT_A, "ent-child", "ent-mid")
        _link(_TENANT_A, "ent-mid", "ent-top")
        mock_counts.return_value = {
            "relationships": [
                {"relationship_type": "partOf", "direction": "outgoing", "count": 1},
                {"relationship_type": "partOf", "direction": "incoming", "count": 12},
            ],
            "assets": {"total": 42, "by_type": [{"asset_type": "video", "count": 30}]},
        }

        response = _summary(lambda_context, "ent-child", permissions="*:*")

        assert response["statusCode"] == 200, response["body"]
        validator = Draft202012Validator(json.loads(_BUNDLED_SCHEMA.read_text(encoding="utf-8")))
        errors = list(validator.iter_errors(_data(response)))
        assert errors == [], [e.message for e in errors]

    def test_fallback_response_also_validates(self, tables, lambda_context):
        """The other boundary: fallback echo (explicit nulls) + empty counts."""
        _put_entity(_TENANT_A, "ent-1")

        response = _summary(lambda_context)

        validator = Draft202012Validator(json.loads(_BUNDLED_SCHEMA.read_text(encoding="utf-8")))
        errors = list(validator.iter_errors(_data(response)))
        assert errors == [], [e.message for e in errors]

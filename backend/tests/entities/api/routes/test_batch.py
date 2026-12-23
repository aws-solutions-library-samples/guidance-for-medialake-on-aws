"""POST /entities/batch end to end on moto."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from moto import mock_aws

from shared_utilities import entity_keys as ek
from tests._support.entity_tables import create_entity_tables, partition

T = "tenant-1"
ALL = {
    "entities:create",
    "entities:update",
    "entities:link",
    "entities.evidence:attach",
    "entities.evidence:remove",
}


def _ctx(granted=ALL, user="user-1"):
    return MagicMock(
        tenant_id=T,
        user_id=user,
        principal_id=user,
        principal_type="user",
        has_permission=lambda p: p in granted,
    )


@pytest.fixture()
def tables(monkeypatch):
    import api.handler  # noqa: F401 — registers routes
    from domain.relationship_types import relationship_type_from_row
    from infra import entity_writes, idempotency, repositories

    based_in = relationship_type_from_row(
        {
            "relationship_type_id": "basedIn",
            "source_types": ["person"],
            "target_types": ["location"],
        }
    )
    with mock_aws():
        monkeypatch.setattr(repositories, "_dynamodb_resource", None)
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        monkeypatch.setattr(idempotency, "_resource", None)
        made = create_entity_tables(monkeypatch)
        with patch("routes.relationship_linker.relationship_type_catalog", return_value=[based_in]):
            yield made


def _post(body, *, ctx=None, raw: str | None = None, full: bool = False):
    from api.handler import handler

    ctx = ctx or _ctx()
    event = {
        "httpMethod": "POST",
        "path": "/entities/batch",
        "headers": {"content-type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": None,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": T, "sub": ctx.user_id}},
            "requestId": "r",
        },
        "body": raw if raw is not None else json.dumps(body),
        "isBase64Encoded": False,
    }
    with (
        patch("routes.batch.get_current_context", return_value=ctx),
        patch("routes.relationship_linker.get_current_context", return_value=ctx),
    ):
        response = handler(event, MagicMock())
    payload = json.loads(response["body"])
    if full:
        return response["statusCode"], payload
    return response["statusCode"], payload.get("data") or payload.get("error")


def _create(ref, type_="person", name=None):
    return {"ref": ref, "type": "create", "payload": {"entityTypeId": type_, "name": name or ref}}


def _statuses(data):
    return [(r["ref"], r["status"], (r.get("error") or {}).get("code")) for r in data["results"]]


class TestBatch:
    def test_refs_versions_and_activity(self, tables):
        status, data = _post(
            {
                "batchId": "b1",
                "operations": [
                    _create("city", "location", "Lyon"),
                    _create("p"),
                    {
                        "ref": "u1",
                        "type": "updateCore",
                        "payload": {"entityId": {"$ref": "p"}, "expectedVersion": 1, "name": "P1"},
                    },
                    # the client read version 1; the batch threads it to 2
                    {
                        "ref": "u2",
                        "type": "updateCore",
                        "payload": {"entityId": {"$ref": "p"}, "expectedVersion": 1, "name": "P2"},
                    },
                    {
                        "ref": "l",
                        "type": "addRelationship",
                        "payload": {
                            "entityId": {"$ref": "p"},
                            "relationshipType": "basedIn",
                            "targetEntityId": {"$ref": "city"},
                        },
                    },
                ],
            }
        )
        assert status == 200, data
        assert [s for _, s, _ in _statuses(data)] == ["applied"] * 5
        person = data["results"][1]["result"]["entityId"]
        assert data["results"][3]["result"]["coreVersion"] == 3
        assert data["counts"] == {"applied": 5, "replayed": 0, "rejected": 0, "notAttempted": 0}

        acts = [
            r for r in partition(tables.data, ek.entity_pk(T, person)) if r["SK"].startswith("ACT#")
        ]
        assert {a["batch_id"] for a in acts} == {"b1"}
        # ACT# order equals request order
        assert [a["batch_sequence"] for a in sorted(acts, key=lambda a: a["SK"])] == [1, 2, 3, 4]

    def test_a_repeat_replays_without_writing_and_changed_input_mismatches(self, tables):
        body = {"batchId": "b2", "operations": [_create("p")]}
        _, first = _post(body)
        entity = first["results"][0]["result"]["entityId"]
        writes = len(partition(tables.data, ek.entity_pk(T, entity)))

        _, again = _post(body)
        assert _statuses(again) == [("p", "replayed", None)]
        assert again["results"][0]["result"]["entityId"] == entity
        assert len(partition(tables.data, ek.entity_pk(T, entity))) == writes

        body["operations"][0]["payload"]["name"] = "different"
        _, changed = _post(body)
        assert _statuses(changed) == [("p", "rejected", "IDEMPOTENCY_MISMATCH")]

    def test_the_key_is_scoped_to_the_actor(self, tables):
        body = {"batchId": "b3", "operations": [_create("p")]}
        _, one = _post(body, ctx=_ctx(user="user-1"))
        _, two = _post(body, ctx=_ctx(user="user-2"))
        assert _statuses(two) == [("p", "applied", None)]
        assert one["results"][0]["result"]["entityId"] != two["results"][0]["result"]["entityId"]

    def test_a_rejected_create_fails_its_dependants(self, tables):
        _, data = _post(
            {
                "operations": [
                    {"ref": "p", "type": "create", "payload": {"name": "no type"}},
                    {
                        "ref": "u",
                        "type": "updateCore",
                        "payload": {"entityId": {"$ref": "p"}, "expectedVersion": 1, "name": "x"},
                    },
                ]
            }
        )
        assert _statuses(data) == [
            ("p", "rejected", "VALIDATION_ERROR"),
            ("u", "rejected", "DEPENDENCY_FAILED"),
        ]

    @pytest.mark.parametrize(
        ("make", "code"),
        [
            ("no_block", "METADATA_NAMESPACE_NOT_GOVERNED"),
            ("no_usable_major", "METADATA_NAMESPACE_NO_USABLE_MAJOR"),
            ("unavailable", "SCHEMA_UNAVAILABLE"),
        ],
    )
    def test_a_create_of_an_ungoverned_type_is_rejected_and_writes_nothing(
        self, tables, monkeypatch, make, code
    ):
        from tests.entities.domain import metadata_fakes

        resolver = getattr(metadata_fakes, make)()
        monkeypatch.setattr("routes.create_entity._write_mode_resolver", resolver)
        op = _create("p")
        op["payload"]["metadata"] = {"sortName": "P"}
        _, data = _post({"operations": [op]})
        assert _statuses(data) == [("p", "rejected", code)]
        assert resolver.asked == ["entity.person"]

    def test_a_create_with_flat_metadata_of_a_governed_type_is_written(self, tables):
        op = _create("p")
        op["payload"]["metadata"] = {"sortName": "P", "clusterId": "c1"}
        _, data = _post({"operations": [op]})
        assert _statuses(data) == [("p", "applied", None)]

    def test_a_version_conflict_fails_later_versioned_ops_on_that_entity(self, tables):
        _, made = _post({"operations": [_create("p")]})
        entity = made["results"][0]["result"]["entityId"]
        _, data = _post(
            {
                "operations": [
                    {
                        "ref": "a",
                        "type": "updateCore",
                        "payload": {"entityId": entity, "expectedVersion": 7, "name": "x"},
                    },
                    {
                        "ref": "b",
                        "type": "updateCore",
                        "payload": {"entityId": entity, "expectedVersion": 7, "name": "y"},
                    },
                ]
            }
        )
        assert _statuses(data) == [
            ("a", "rejected", "VERSION_CONFLICT"),
            ("b", "rejected", "DEPENDENCY_FAILED"),
        ]

    def test_forbidden_operations_reject_on_their_own(self, tables):
        _, data = _post(
            {
                "operations": [
                    _create("p"),
                    {
                        "ref": "e",
                        "type": "removeEvidence",
                        "payload": {
                            "entityId": {"$ref": "p"},
                            "modality": "celebrity",
                            "evidenceKey": "k",
                        },
                    },
                ]
            },
            ctx=_ctx(granted={"entities:create", "entities:update"}),
        )
        assert _statuses(data) == [("p", "applied", None), ("e", "rejected", "FORBIDDEN")]

    def test_operations_past_the_start_budget_are_not_attempted(self, tables, monkeypatch):
        from routes import batch

        monkeypatch.setattr(batch, "START_BUDGET_SECONDS", -1.0)
        _, data = _post({"operations": [_create("p"), _create("q")]})
        assert [s for _, s, _ in _statuses(data)] == ["notAttempted", "notAttempted"]

    def test_envelope_errors_use_normal_status_codes(self, tables):
        assert _post({"operations": []})[0] == 400
        assert _post({"operations": [_create(f"r{i}") for i in range(101)]})[0] == 413
        assert _post(None, raw="x" * (1024 * 1024 + 1))[0] == 413
        status, error = _post({"operations": [{"ref": "a", "type": "merge", "payload": {}}]})
        assert (status, error["code"]) == (400, "UNKNOWN_OPERATION")
        assert error["details"][0]["operationIndex"] == 0

    def test_envelope_errors_use_the_shared_error_and_meta_shape(self, tables):
        _, response = _post({"operations": []}, full=True)
        assert set(response) == {"error", "meta"}
        assert response["error"]["code"]

    def test_a_run_that_does_not_verify_rejects_the_request(self, tables):
        from shared_utilities.exceptions import ForbiddenError

        with patch("routes.batch.verify_run", side_effect=ForbiddenError("run is not yours")):
            status, error = _post({"run": {"runId": "r-1"}, "operations": [_create("p")]})
        assert status == 403 and error["code"] == "FORBIDDEN"

    def test_write_metadata_reports_the_routes_refusal(self, tables):
        from aws_lambda_powertools.event_handler import Response
        from routes.versioned_metadata import MetadataWriteOutcome

        refusal = Response(
            status_code=403,
            content_type="application/json",
            body=json.dumps(
                {"success": False, "error": {"code": "FORBIDDEN", "message": "no grant"}}
            ),
        )
        with patch(
            "routes.batch.apply_write_metadata", return_value=MetadataWriteOutcome(refusal, 1, 1)
        ):
            _, data = _post(
                {
                    "operations": [
                        {
                            "ref": "m",
                            "type": "writeMetadata",
                            "payload": {"entityId": "e1", "patch": {"ns": {"a": 1}}},
                        }
                    ]
                }
            )
        assert _statuses(data) == [("m", "rejected", "FORBIDDEN")]


class _StingyCtx:
    """A caller the batch's per-operation permission check lets through but whose
    later checks fail: it proves the shared apply path re-checks link authority."""

    def __init__(self, allow_first: int = 1):
        self.tenant_id = T
        self.user_id = "user-1"
        self.principal_id = "user-1"
        self.principal_type = "user"
        self._remaining = {"entities:link": allow_first}

    def has_permission(self, permission: str) -> bool:
        if permission == "entities:link":
            if self._remaining["entities:link"] <= 0:
                return False
            self._remaining["entities:link"] -= 1
            return True
        return permission in ALL


class TestLinkAuthorityInBatch:
    def _two_people(self):
        _, made = _post({"operations": [_create("a"), _create("b")]})
        return [r["result"]["entityId"] for r in made["results"]]

    def _rel_rows(self, tables, entity_id):
        return [
            r
            for r in partition(tables.data, ek.entity_pk(T, entity_id))
            if r["SK"].startswith("REL#")
        ]

    def test_add_relationship_is_refused_on_the_shared_path_without_writing(self, tables):
        a, b = self._two_people()
        _, data = _post(
            {
                "operations": [
                    {
                        "ref": "l",
                        "type": "addRelationship",
                        "payload": {
                            "entityId": a,
                            "relationshipType": "basedIn",
                            "targetEntityId": b,
                        },
                    }
                ]
            },
            # the route check and the FIRST endpoint pass; the second endpoint is denied
            ctx=_StingyCtx(allow_first=2),
        )
        assert _statuses(data) == [("l", "rejected", "FORBIDDEN")]
        message = data["results"][0]["error"]["message"]
        assert a in message and b not in message
        assert self._rel_rows(tables, a) == [] and self._rel_rows(tables, b) == []

    def test_remove_relationship_is_refused_without_deleting(self, tables):
        _, made = _post({"operations": [_create("p"), _create("c", "location")]})
        p, c = (r["result"]["entityId"] for r in made["results"])
        _, linked = _post(
            {
                "operations": [
                    {
                        "ref": "l",
                        "type": "addRelationship",
                        "payload": {
                            "entityId": p,
                            "relationshipType": "basedIn",
                            "targetEntityId": c,
                        },
                    }
                ]
            }
        )
        rel = linked["results"][0]["result"]["relationshipId"]
        _, data = _post(
            {
                "operations": [
                    {
                        "ref": "r",
                        "type": "removeRelationship",
                        "payload": {"entityId": c, "relationshipId": rel},
                    }
                ]
            },
            # the route check and the path entity pass; the OTHER endpoint is denied
            ctx=_StingyCtx(allow_first=2),
        )
        assert _statuses(data) == [("r", "rejected", "FORBIDDEN")]
        message = data["results"][0]["error"]["message"]
        assert c in message and p not in message
        assert len(self._rel_rows(tables, p)) == 1 and len(self._rel_rows(tables, c)) == 1


class TestUnknownLinkKeysInBatch:
    """The batch's ``addRelationship`` is the same link path: an undeclared key is refused."""

    @staticmethod
    def _participant():
        from domain.relationship_types import relationship_type_from_row

        return relationship_type_from_row(
            {
                "relationship_type_id": "has-participant",
                "source_types": ["person"],
                "target_types": ["location"],
                "fields": [
                    {"name": "note", "type": "string"},
                    {"name": "role", "type": "string"},
                ],
            }
        )

    def _link(self, tables, metadata):
        _, made = _post({"operations": [_create("a"), _create("b", "location")]})
        a, b = (r["result"]["entityId"] for r in made["results"])
        with patch(
            "routes.relationship_linker.relationship_type_catalog",
            return_value=[self._participant()],
        ):
            _, data = _post(
                {
                    "operations": [
                        {
                            "ref": "l",
                            "type": "addRelationship",
                            "payload": {
                                "entityId": a,
                                "relationshipType": "has-participant",
                                "targetEntityId": b,
                                "metadata": metadata,
                            },
                        }
                    ]
                }
            )
        return data

    def test_an_unknown_key_is_rejected_and_named(self, tables):
        data = self._link(tables, {"rol": "Host"})
        assert _statuses(data) == [("l", "rejected", "ENT_EDGE_METADATA_INVALID")]
        assert "'rol'" in data["results"][0]["error"]["message"]

    def test_declared_and_platform_keys_apply(self, tables):
        data = self._link(tables, {"role": "Host", "startTime": "00:00:01.000"})
        assert _statuses(data) == [("l", "applied", None)]


class TestBatchMetrics:
    @pytest.fixture()
    def emitted(self, monkeypatch):
        from routes import batch

        recorded = {"metrics": [], "dimensioned": []}

        class FakeMetrics:
            def add_metric(self, name, unit, value):
                recorded["metrics"].append((name, value))

        class FakeSingle:
            def __init__(self, **kw):
                self.kw = kw
                self.dimensions = {}

            def __enter__(self):
                return self

            def add_dimension(self, name, value):
                self.dimensions[name] = value

            def __exit__(self, *exc):
                recorded["dimensioned"].append(
                    (self.kw["name"], self.kw["value"], dict(self.dimensions))
                )
                return False

        monkeypatch.setattr(batch, "metrics", FakeMetrics())
        monkeypatch.setattr(batch, "single_metric", lambda **kw: FakeSingle(**kw))
        return recorded

    def _by_name(self, emitted):
        return dict(emitted["metrics"])

    def test_outcome_counts_and_rejections_by_code(self, tables, emitted):
        _post(
            {
                "batchId": "m1",
                "operations": [
                    _create("p"),
                    {"ref": "bad", "type": "create", "payload": {"name": "no type"}},
                    {
                        "ref": "u",
                        "type": "updateCore",
                        "payload": {"entityId": {"$ref": "bad"}, "expectedVersion": 1, "name": "x"},
                    },
                ],
            }
        )
        named = self._by_name(emitted)
        assert named["BatchOperationsApplied"] == 1
        assert named["BatchOperationsRejected"] == 2
        assert named["BatchOperationsReplayed"] == 0
        assert named["BatchOperationsNotAttempted"] == 0
        by_code = {d["ErrorCode"]: v for _, v, d in emitted["dimensioned"]}
        assert by_code == {"VALIDATION_ERROR": 1, "DEPENDENCY_FAILED": 1}

    def test_replays_are_counted(self, tables, emitted):
        body = {"batchId": "m2", "operations": [_create("p")]}
        _post(body)
        emitted["metrics"].clear()
        _post(body)
        named = self._by_name(emitted)
        assert named["BatchOperationsReplayed"] == 1 and named["BatchOperationsApplied"] == 0

    def test_deadline_hits_are_counted_apart_from_not_attempted_dependants(
        self, tables, emitted, monkeypatch
    ):
        from routes import batch

        monkeypatch.setattr(batch, "START_BUDGET_SECONDS", -1.0)
        _post({"operations": [_create("p"), _create("q")]})
        named = self._by_name(emitted)
        assert named["BatchDeadlineHits"] == 2
        assert named["BatchOperationsNotAttempted"] == 2

    def test_conflict_retries_are_the_difference_across_the_request(
        self, tables, emitted, monkeypatch
    ):
        from infra import entity_writes

        readings = iter([10, 13])
        monkeypatch.setattr(entity_writes, "conflict_retries", lambda: next(readings))
        _post({"operations": [_create("p")]})
        assert self._by_name(emitted)["BatchConflictRetries"] == 3

    def test_a_telemetry_failure_never_changes_the_answer(self, tables, monkeypatch):
        from routes import batch

        class Broken:
            def add_metric(self, **_):
                raise RuntimeError("no metrics today")

        monkeypatch.setattr(batch, "metrics", Broken())
        status, data = _post({"operations": [_create("p")]})
        assert status == 200 and data["counts"]["applied"] == 1


class TestRunCopyInBatch:
    def test_each_touched_entity_gets_one_run_row(self, tables):
        _, data = _post(
            {
                "batchId": "run-b1",
                "operations": [
                    _create("p"),
                    {
                        "ref": "u",
                        "type": "updateCore",
                        "payload": {"entityId": {"$ref": "p"}, "expectedVersion": 1, "name": "x"},
                    },
                ],
            }
        )
        entity = data["results"][0]["result"]["entityId"]
        runs = [
            r for r in partition(tables.data, ek.entity_pk(T, entity)) if r["SK"].startswith("RUN#")
        ]
        assert [r["SK"] for r in runs] == [ek.run_sk("run-b1")]


class TestSizeRefusalMetric:
    """``EntitySizeRefusals`` counts every ENTITY_TOO_LARGE answer."""

    @pytest.fixture()
    def emitted(self, tables):
        import sys

        api_handler = sys.modules["handler"]
        fake = MagicMock()
        with patch.object(api_handler, "metrics", fake):
            yield lambda: [
                c.kwargs["name"] for c in fake.add_metric.call_args_list if c.kwargs.get("name")
            ]

    @staticmethod
    def _raising(code):
        from domain.write_errors import EntityWriteError

        def execute(*_args, **_kwargs):
            raise EntityWriteError(code, "e1")

        return execute

    def test_a_batch_operation_refused_as_too_large_is_counted(self, tables, emitted):
        from routes import batch

        with patch.dict(batch._EXECUTORS, {"create": self._raising("ENTITY_TOO_LARGE")}):
            status, data = _post({"batchId": "big", "operations": [_create("p")]})
        assert status == 200
        assert _statuses(data) == [("p", "rejected", "ENTITY_TOO_LARGE")]
        assert emitted().count("EntitySizeRefusals") == 1

    def test_another_rejection_is_not_counted(self, tables, emitted):
        from routes import batch

        with patch.dict(batch._EXECUTORS, {"create": self._raising("NOT_FOUND")}):
            _post({"batchId": "nf", "operations": [_create("p")]})
        assert "EntitySizeRefusals" not in emitted()

    def test_each_refused_operation_counts_once(self, tables, emitted):
        from routes import batch

        with patch.dict(batch._EXECUTORS, {"create": self._raising("ENTITY_TOO_LARGE")}):
            _post({"batchId": "two", "operations": [_create("a"), _create("b")]})
        assert emitted().count("EntitySizeRefusals") == 2

    def test_a_metrics_failure_never_changes_the_batch_answer(self, tables):
        import sys

        from routes import batch

        broken = MagicMock()
        broken.add_metric.side_effect = RuntimeError("emf down")
        with (
            patch.object(sys.modules["handler"], "metrics", broken),
            patch.dict(batch._EXECUTORS, {"create": self._raising("ENTITY_TOO_LARGE")}),
        ):
            status, data = _post({"batchId": "mf", "operations": [_create("p")]})
        assert status == 200
        assert _statuses(data) == [("p", "rejected", "ENTITY_TOO_LARGE")]


class TestKeyedCreateConvergence:
    """A keyed create (``mintKey``) converges instead of duplicating, and on a merged
    entity it converges on the survivor. Real moto tables, so the conditional write and
    the redirect chain are the repository's own."""

    @staticmethod
    def _keyed(ref, key, name="Gareth Pryce"):
        return {
            "ref": ref,
            "type": "create",
            "payload": {"entityTypeId": "person", "name": name, "mintKey": key},
        }

    def test_the_same_identity_key_creates_one_entity(self, tables):
        key = "identity:v1:person:name+affiliation:jerold powers|federal reserve"
        _, first = _post({"batchId": "k1", "operations": [self._keyed("a", key)]})
        _, second = _post({"batchId": "k2", "operations": [self._keyed("b", key)]})

        a = first["results"][0]["result"]
        b = second["results"][0]["result"]
        assert a["entityId"] == b["entityId"]
        assert "existed" not in a
        assert b["existed"] is True
        assert "resolvedFrom" not in b

    def test_a_merged_entity_resolves_to_its_survivor(self, tables):
        from infra.repositories import EntityRepository

        from tests._support.activity import make_test_ctx

        key = "identity:v1:person:name:jerold powers"
        _, made = _post({"batchId": "m1", "operations": [self._keyed("a", key)]})
        loser = made["results"][0]["result"]["entityId"]
        _, other = _post({"batchId": "m2", "operations": [_create("s", name="Gareth H. Pryce")]})
        survivor = other["results"][0]["result"]["entityId"]
        EntityRepository().merge_into(T, loser, survivor, {}, ctx=make_test_ctx())

        _, again = _post({"batchId": "m3", "operations": [self._keyed("b", key)]})

        result = again["results"][0]["result"]
        assert again["results"][0]["status"] == "applied"
        assert result["entityId"] == survivor
        assert result["resolvedFrom"] == loser
        assert result["existed"] is True


@pytest.fixture(autouse=True)
def _governed_entity_types(monkeypatch):
    """Every entity type these tests mint is governed by a block with a usable major."""
    from tests.entities.domain.metadata_fakes import BindingResolver

    monkeypatch.setattr("routes.create_entity._write_mode_resolver", BindingResolver())

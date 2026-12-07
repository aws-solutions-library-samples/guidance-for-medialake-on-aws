"""Tests for auto-matching requirements to the tenant's integrations.

The pure matching rules are covered in ``domain/test_bindings.py``. What is tested here
is the wiring, and the wiring has two failure modes that a unit test cannot see: the
integrations read happening when it should not, and a failed read presenting as "you have
no integrations".
"""

from __future__ import annotations

import deps
import pytest
from domain.import_state import JobState
from domain.manifests import IntegrationBindingDecl, NodeRequirementDecl
from domain.models import (
    Package,
    PackageRelease,
    ResolvedResource,
    StandaloneResourceRecord,
    StandaloneResourceRoot,
)

IMPORT = "templates:import"
READ = "templates:read"
TENANT = "t-1"


def _requirement(
    ref="slack",
    scopes=("chat:write",),
    logical_node_ref="app:nodes.notify",
    provider="slack",
):
    return NodeRequirementDecl(
        logical_node_ref=logical_node_ref,
        node_type="slack-post",
        version_range="^1.0.0",
        integration_bindings=[
            IntegrationBindingDecl(
                ref=ref,
                provider=provider,
                auth_type="oauth2",
                required=True,
                required_scopes=list(scopes),
            )
        ],
    )


def _seed(*, node_requirements=None):
    repo = deps.repo()
    repo.put_package(Package(package_id="pkg-1", name="Suite", latest_release_version="1.0.0"))
    repo.put_standalone_root(
        StandaloneResourceRoot(
            standalone_resource_id="member",
            name="Member",
            kind="pipeline",
            latest_release_version="1.0.0",
        )
    )
    repo.put_standalone_release(
        StandaloneResourceRecord(
            standalone_resource_id="member",
            resource_version="1.0.0",
            name="Member",
            kind="pipeline",
            snapshot_s3_key="templates/m.json",
            checksum_sha256="feed",
        )
    )
    repo.put_package_release(
        PackageRelease(
            package_id="pkg-1",
            package_release_version="1.0.0",
            resolved_resources=[
                ResolvedResource(
                    resource_logical_id="app",
                    kind="pipeline",
                    standalone_resource_id="member",
                    resource_version="1.0.0",
                )
            ],
            node_requirements=list(
                node_requirements if node_requirements is not None else [_requirement()]
            ),
        )
    )


@pytest.fixture
def integrations(monkeypatch):
    """Stand in for the Integrations service. Records whether it was asked at all."""
    import infra.destinations as destinations

    state: dict = {"rows": [], "calls": 0, "fail": False}

    def _list(self, *, actor):  # noqa: ARG001 — signature parity with the real client
        state["calls"] += 1
        state["actor"] = actor
        if state["fail"]:
            return None
        return list(state["rows"])

    monkeypatch.setattr(destinations.DestinationClient, "list_integrations", _list)
    return state


def _row(integration_id="int-1", provider="slack", auth="oauth2_authorization_code", scopes=None):
    return {
        "integrationId": integration_id,
        "provider": provider,
        "authMethod": auth,
        "displayName": f"Slack {integration_id}",
        "oauthConfig": {"scopes": list(scopes if scopes is not None else ["chat:write"])},
        "status": "active",
    }


def _preview(invoke, claims, body=None):
    return invoke(
        "POST",
        "/templates/packages/pkg-1/releases/1.0.0/preview",
        claims=claims(tenant=TENANT, permissions=IMPORT),
        body=body or {},
    )


class TestAutoMatchOnPreview:
    def test_a_single_candidate_is_applied_without_asking(
        self, invoke, templates_backend, claims, integrations
    ) -> None:
        _seed()
        integrations["rows"] = [_row()]
        rows = _preview(invoke, claims)["body"]["data"]["bindingRequirements"]
        assert rows[0]["resolved"] is True
        assert rows[0]["source"] == "auto_matched"
        assert rows[0]["integrationId"] == "int-1"
        assert rows[0]["needsDecision"] is False

    def test_two_candidates_are_offered_rather_than_guessed(
        self, invoke, templates_backend, claims, integrations
    ) -> None:
        _seed()
        integrations["rows"] = [_row("int-1"), _row("int-2")]
        rows = _preview(invoke, claims)["body"]["data"]["bindingRequirements"]
        assert rows[0]["resolved"] is False
        assert rows[0]["needsDecision"] is True
        assert [c["integrationId"] for c in rows[0]["candidates"]] == ["int-1", "int-2"]

    def test_no_candidate_leaves_the_requirement_open_with_nothing_to_offer(
        self, invoke, templates_backend, claims, integrations
    ) -> None:
        _seed()
        integrations["rows"] = [_row(provider="teams")]
        rows = _preview(invoke, claims)["body"]["data"]["bindingRequirements"]
        assert rows[0]["resolved"] is False
        assert rows[0]["candidates"] == []

    def test_the_read_happens_as_the_requesting_user(
        self, invoke, templates_backend, claims, integrations
    ) -> None:
        # Through the signed-call seam as an on-behalf-of actor, so the candidate list is the one
        # that user is entitled to see — enforced by the Integrations domain rather than
        # by a filter here.
        _seed()
        _preview(invoke, claims)
        actor = integrations["actor"]
        assert actor.tenant_id == TENANT
        assert actor.system_installer is False

    def test_an_entry_with_no_bindings_never_asks(
        self, invoke, templates_backend, claims, integrations
    ) -> None:
        # Most of the catalog. A cross-service round trip to answer a question nobody
        # asked would put Integrations on the latency path of every preview.
        _seed(node_requirements=[])
        _preview(invoke, claims)
        assert integrations["calls"] == 0

    def test_a_failed_read_leaves_requirements_unmatched_rather_than_unmatchable(
        self, invoke, templates_backend, claims, integrations
    ) -> None:
        # `[]` would tell the user to create a duplicate of an integration they own.
        _seed()
        integrations["fail"] = True
        resp = _preview(invoke, claims)
        assert resp["statusCode"] == 200
        row = resp["body"]["data"]["bindingRequirements"][0]
        assert row["resolved"] is False
        assert row["candidates"] == []
        assert row["source"] == "unresolved"

    def test_a_read_that_raises_does_not_break_the_preview(
        self, invoke, templates_backend, claims, monkeypatch
    ) -> None:
        import infra.destinations as destinations

        _seed()
        monkeypatch.setattr(
            destinations.DestinationClient,
            "list_integrations",
            lambda self, **_: (_ for _ in ()).throw(RuntimeError("network")),
        )
        assert _preview(invoke, claims)["statusCode"] == 200

    def test_a_supplied_answer_wins_over_a_match(
        self, invoke, templates_backend, claims, integrations
    ) -> None:
        _seed()
        integrations["rows"] = [_row("int-auto")]
        rows = _preview(invoke, claims, {"bindings": {"app:nodes.notify::slack": "int-chosen"}})[
            "body"
        ]["data"]["bindingRequirements"]
        assert rows[0]["integrationId"] == "int-chosen"
        assert rows[0]["source"] == "supplied"


class TestAutoMatchAvoidsTheParkEntirely:
    def test_a_matched_requirement_does_not_park_the_submission(
        self, invoke, templates_backend, claims, integrations, monkeypatch
    ) -> None:
        # The product point: the user only makes the decisions that need a decision,
        # and a fully auto-matched import never stops at all.
        import infra.orchestrator as orchestrator

        monkeypatch.setattr(orchestrator, "start_import", lambda **_: "")
        _seed()
        integrations["rows"] = [_row()]
        preview = _preview(invoke, claims)["body"]["data"]["bindingRequirements"]
        assert preview[0]["resolved"] is True

        # The submission must carry the matched answer, because the plan phase resolves
        # against the job record and does not re-read Integrations. Documented as the
        # boundary: a match shown on the preview is an *offer*, and committing it is what
        # makes it durable.
        job_id = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {"app:nodes.notify::slack": preview[0]["integrationId"]}},
        )["body"]["data"]["jobId"]
        import templates.workers.import_task.handler as task

        assert task._plan(TENANT, job_id)["parked"] is False


class TestScopeGapOnTheWire:
    def test_an_under_scoped_choice_is_selectable_and_warned(
        self, invoke, templates_backend, claims, integrations
    ) -> None:
        _seed(node_requirements=[_requirement(scopes=("chat:write", "files:read"))])
        integrations["rows"] = [_row(scopes=["chat:write"])]
        row = _preview(invoke, claims)["body"]["data"]["bindingRequirements"][0]
        assert row["resolved"] is True
        assert row["scopeGap"] == ["files:read"]
        # Selectable — the import proceeds — but not good enough to activate.
        assert row["needsDecision"] is False
        assert row["satisfiesActivation"] is False

    def test_the_gap_is_visible_on_a_parked_job_detail(
        self, invoke, templates_backend, claims, integrations, monkeypatch
    ) -> None:
        import infra.orchestrator as orchestrator

        monkeypatch.setattr(orchestrator, "start_import", lambda **_: "")
        _seed(
            node_requirements=[
                _requirement(scopes=("chat:write", "files:read")),
                # A provider the tenant has no integration for, so it stays unanswered
                # and the job actually parks.
                _requirement(ref="drive", logical_node_ref="app:nodes.upload", provider="google"),
            ]
        )
        integrations["rows"] = [_row(scopes=["chat:write"])]
        job_id = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {"app:nodes.notify::slack": "int-1"}},
        )["body"]["data"]["jobId"]
        import templates.workers.import_task.handler as task

        task._plan(TENANT, job_id)
        detail = invoke(
            "GET", f"/templates/imports/{job_id}", claims=claims(tenant=TENANT, permissions=READ)
        )["body"]["data"]
        assert detail["state"] == JobState.AWAITING_BINDINGS.value
        by_node = {row["logicalNodeRef"]: row for row in detail["bindingRequirements"]}
        assert by_node["app:nodes.notify"]["scopeGap"] == ["files:read"]
        assert by_node["app:nodes.upload"]["needsDecision"] is True

    def test_the_accepted_gap_is_frozen_onto_the_job_record(
        self, invoke, templates_backend, claims, integrations, monkeypatch
    ) -> None:
        """The gap survives to the activation decision, which cannot re-derive it.

        Activation happens minutes later in a task that does not read the tenant's
        integrations — and must not, or a scope granted elsewhere in the meantime would
        silently activate a resource the user was told would be inactive. Before this was
        frozen, ``_activation_scope_gap`` could only ever return empty in production and
        the whole "never satisfies the activation gate" rule was unreachable.
        """
        import infra.orchestrator as orchestrator

        import templates.workers.import_task.handler as task

        monkeypatch.setattr(orchestrator, "start_import", lambda **_: "")
        _seed(node_requirements=[_requirement(scopes=("chat:write", "files:read"))])
        integrations["rows"] = [_row(scopes=["chat:write"])]

        job_id = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {"app:nodes.notify::slack": "int-1"}},
        )["body"]["data"]["jobId"]

        job = deps.imports_repo().get_job(TENANT, job_id)
        assert job.run_parameters.bindings["app:nodes.notify::slack"]["scope_gap"] == ["files:read"]
        # And the task, reading only the record, sees the gap.
        assert task._activation_scope_gap(job, "app") == ("files:read",)

    def test_a_sufficient_choice_leaves_the_activation_gate_open(
        self, invoke, templates_backend, claims, integrations, monkeypatch
    ) -> None:
        import infra.orchestrator as orchestrator

        import templates.workers.import_task.handler as task

        monkeypatch.setattr(orchestrator, "start_import", lambda **_: "")
        _seed(node_requirements=[_requirement(scopes=("chat:write",))])
        integrations["rows"] = [_row(scopes=["chat:write", "files:read"])]
        job_id = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {"app:nodes.notify::slack": "int-1"}},
        )["body"]["data"]["jobId"]
        job = deps.imports_repo().get_job(TENANT, job_id)
        assert job.run_parameters.bindings["app:nodes.notify::slack"]["scope_gap"] == []
        assert task._activation_scope_gap(job, "app") == ()

    def test_candidates_are_not_resolved_for_a_job_that_is_not_parked(
        self, invoke, templates_backend, claims, integrations, monkeypatch
    ) -> None:
        # The detail read of a running or finished job renders no binding controls, so
        # asking Integrations would be a round trip nobody reads.
        import infra.orchestrator as orchestrator

        monkeypatch.setattr(orchestrator, "start_import", lambda **_: "")
        _seed()
        job_id = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {"app:nodes.notify::slack": "int-1"}},
        )["body"]["data"]["jobId"]
        integrations["calls"] = 0
        invoke(
            "GET", f"/templates/imports/{job_id}", claims=claims(tenant=TENANT, permissions=READ)
        )
        assert integrations["calls"] == 0

    def test_the_history_list_never_asks(
        self, invoke, templates_backend, claims, integrations, monkeypatch
    ) -> None:
        import infra.orchestrator as orchestrator

        monkeypatch.setattr(orchestrator, "start_import", lambda **_: "")
        _seed()
        invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {"app:nodes.notify::slack": "int-1"}},
        )
        integrations["calls"] = 0
        invoke("GET", "/templates/imports", claims=claims(tenant=TENANT, permissions=READ))
        assert integrations["calls"] == 0

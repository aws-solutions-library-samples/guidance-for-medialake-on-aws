"""Tests for the import state machine's task handler.

Against moto DynamoDB with a stubbed destination client, because the properties
under test are about what gets *recorded on the job* for each destination outcome —
and that is the thing a rollback report and a retry predicate both read later.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_TEMPLATES_ROOT = str(Path(__file__).resolve().parents[3] / "src" / "templates")
if _TEMPLATES_ROOT not in sys.path:
    sys.path.insert(0, _TEMPLATES_ROOT)

from templates.domain.import_job import RunParameters  # noqa: E402
from templates.domain.import_state import CreateStatus, JobState  # noqa: E402
from templates.infra.destinations import DestinationOutcome, OutcomeKind  # noqa: E402
from templates.infra.imports_repository import ImportsRepository  # noqa: E402

IMPORTS_TABLE = "test-import-task-jobs"
TENANT = "t-1"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeDestinations:
    """Records every call and returns queued outcomes."""

    def spec_for(self, destination):
        from templates.infra.destinations import DESTINATION_SPECS

        return DESTINATION_SPECS.get(destination)

    def __init__(self):
        self.creates: list[dict] = []
        self.activates: list[dict] = []
        self.deletes: list[dict] = []
        self.observations: list[dict] = []
        self.create_outcomes: dict[str, DestinationOutcome] = {}
        self.activate_outcomes: dict[str, DestinationOutcome] = {}
        #: Update seam. Recorded like the rest, so a test can assert what
        #: the destination was actually sent rather than that a mock was called.
        self.updates: list[dict] = []
        self.update_activates: list[dict] = []
        self.update_outcomes: dict[str, DestinationOutcome] = {}
        #: The metadata hop (schemas: PATCH block attributes before the version
        #: POST). Recorded + overridable like `update`; defaults to the real
        #: client's no-op success for destinations that declare no route.
        self.metadata_updates: list[dict] = []
        self.metadata_outcomes: dict[str, DestinationOutcome] = {}
        #: One ordered log across the post-update hops. The per-hop lists above cannot
        #: express RELATIVE order — each being non-empty says nothing about which ran
        #: first — and relative order is the whole contract of the metadata hop's
        #: position (after the version update's failure arms, before activation).
        self.calls: list[str] = []
        #: Ids the destination already minted for items the template names only by name.
        #: Empty by default so a test that cares about the carry has to say so.
        self.identities: dict[str, str] = {}
        self.identity_reads: list[tuple[str, str]] = []
        #: What the record a destination's precondition GUARDS reports, where that is not
        #: the item (``precondition_path``). ``None`` reads as "unavailable", which the
        #: caller must treat as no precondition rather than no precondition needed.
        self.precondition_source: dict | None = None
        self.precondition_reads: list[tuple[str, str]] = []
        self.default_update = DestinationOutcome(
            kind=OutcomeKind.UPDATED.value, runtime_resource_id="rt-1", minted_version="1.1.0"
        )
        self.default_create = DestinationOutcome(
            kind=OutcomeKind.CREATED.value, runtime_resource_id="rt-1"
        )
        self.default_activate = DestinationOutcome(kind=OutcomeKind.ACTIVATED.value)
        #: The restore a revive runs first on a destination with a ``revive_path`` (prompts).
        self.revives: list[dict] = []
        self.default_revive = DestinationOutcome(kind=OutcomeKind.ACTIVATED.value)
        #: What a read-back reports, per runtime id. Defaults to a body carrying a stamp
        #: *later* than anything our own clock produces, which is what a real destination
        #: returns after the activation write — the case the baseline exists for.
        self.observed: dict[str, dict | None] = {}
        #: Carries a stamp *later* than anything our own clock produces (what a real
        #: destination reports after its activation write) and a counter at its creation
        #: value — the combination an untouched imported resource actually presents.
        self.default_observed: dict | None = {
            "updatedAt": "2099-01-01T00:00:00.500000Z",
            "editRevision": 1,
        }

    def revive(
        self, *, destination, runtime_resource_id, actor, job_id, resource_logical_id, variant=None
    ):
        self.revives.append(
            {"destination": destination, "runtime_resource_id": runtime_resource_id}
        )
        self.calls.append("revive")
        return self.default_revive

    def observe(self, *, destination, runtime_resource_id, actor, variant=None, scope=None):
        self.observations.append(
            {
                "destination": destination,
                "runtime_resource_id": runtime_resource_id,
                "actor": actor,
                "variant": variant,
                "scope": scope,
            }
        )
        if runtime_resource_id in self.observed:
            return self.observed[runtime_resource_id]
        return self.default_observed

    def create(
        self, *, destination, body, actor, job_id, resource_logical_id, variant=None, scope=None
    ):
        self.creates.append(
            {
                "destination": destination,
                "body": body,
                "actor": actor,
                "job_id": job_id,
                "resource_logical_id": resource_logical_id,
                "variant": variant,
                "scope": scope,
            }
        )
        return self.create_outcomes.get(resource_logical_id, self.default_create)

    def activate(
        self,
        *,
        destination,
        runtime_resource_id,
        actor,
        job_id,
        resource_logical_id,
        variant=None,
        scope=None,
        minted_version="",
    ):
        # Replicate the real client's short-circuit rather than recording a call the
        # product would never make: a destination declaring `activate_path = None`
        # treats creation as activation, and a fake that "calls" it anyway would make
        # the no-activation assertion unfalsifiable.
        from templates.infra.destinations import DESTINATION_SPECS

        spec = DESTINATION_SPECS[destination]
        if spec.activate_path is None:
            return DestinationOutcome(
                kind=OutcomeKind.ACTIVATED.value, code="no_activation_required"
            )
        # Mirror the real client's fail-closed refusal: a default-version activation
        # (agents, skills) names the minted version in the body, so it cannot run
        # without one — asserting the refusal rather than pretending it activated.
        if spec.activate_version_field and not minted_version:
            return DestinationOutcome(
                kind=OutcomeKind.REFUSED.value,
                code="no_minted_version",
                message=f"{destination} has no minted version to set as the default",
            )
        self.activates.append(
            {
                "destination": destination,
                "runtime_resource_id": runtime_resource_id,
                "actor": actor,
                "resource_logical_id": resource_logical_id,
                "variant": variant,
                "scope": scope,
                "minted_version": minted_version,
            }
        )
        return self.activate_outcomes.get(resource_logical_id, self.default_activate)

    def read_identities(self, *, destination, runtime_resource_id, actor, variant=None):
        from templates.infra.destinations import DESTINATION_SPECS

        # Mirrors the real client's short-circuit: a destination declaring no
        # `update_identity` makes no read at all, so a fake that answered anyway would
        # make the "only schemas need this" assertion unfalsifiable.
        if DESTINATION_SPECS[destination].update_identity is None:
            return {}
        self.identity_reads.append((destination, runtime_resource_id))
        return dict(self.identities)

    def read_precondition_source(self, *, destination, runtime_resource_id, actor, variant=None):
        """Mirrors the real client's short-circuit on ``precondition_path``.

        A destination that guards the record it serves reads nothing extra and the caller
        falls back to the ``observe()`` payload. Answering anyway would hide the whole
        point of the field — that prompts guard the *draft*, a different record whose
        timestamp is never equal to the item's.
        """
        from templates.infra.destinations import DESTINATION_SPECS

        if not DESTINATION_SPECS[destination].precondition_path:
            return None
        self.precondition_reads.append((destination, runtime_resource_id))
        return self.precondition_source

    def update(
        self,
        *,
        destination,
        runtime_resource_id,
        body,
        actor,
        job_id,
        resource_logical_id,
        variant=None,
        precondition=None,
    ):
        self.calls.append("update")
        self.updates.append(
            {
                "destination": destination,
                "runtime_resource_id": runtime_resource_id,
                "body": body,
                "resource_logical_id": resource_logical_id,
                "variant": variant,
                "precondition": precondition,
            }
        )
        return self.update_outcomes.get(resource_logical_id, self.default_update)

    def update_metadata(
        self,
        *,
        destination,
        runtime_resource_id,
        body,
        actor,
        job_id,
        resource_logical_id,
        variant=None,
    ):
        from templates.infra.destinations import DESTINATION_SPECS

        spec = DESTINATION_SPECS[destination]
        # Mirror the real client's two no-op successes so every existing test's
        # flow is unchanged: no metadata route, or a body carrying none of its keys.
        if spec.metadata_update_path is None:
            return DestinationOutcome(kind=OutcomeKind.UPDATED.value, code="no_metadata_route")
        metadata_body = {k: body[k] for k in spec.metadata_body_fields if k in body}
        if not metadata_body:
            return DestinationOutcome(kind=OutcomeKind.UPDATED.value, code="no_metadata_change")
        self.calls.append("update_metadata")
        self.metadata_updates.append(
            {
                "destination": destination,
                "runtime_resource_id": runtime_resource_id,
                "body": metadata_body,
                "resource_logical_id": resource_logical_id,
                "variant": variant,
            }
        )
        return self.metadata_outcomes.get(resource_logical_id, self.default_update)

    def activate_after_update(
        self,
        *,
        destination,
        runtime_resource_id,
        actor,
        job_id,
        resource_logical_id,
        variant=None,
        minted_version="",
    ):
        from templates.infra.destinations import DESTINATION_SPECS

        if not DESTINATION_SPECS[destination].post_update_activate:
            return DestinationOutcome(
                kind=OutcomeKind.ACTIVATED.value, code="no_activation_required"
            )
        self.calls.append("activate_after_update")
        self.update_activates.append(
            {
                "destination": destination,
                "runtime_resource_id": runtime_resource_id,
                "resource_logical_id": resource_logical_id,
                "minted_version": minted_version,
            }
        )
        return self.activate_outcomes.get(resource_logical_id, self.default_activate)


class FakeCatalog:
    def __init__(self, records=None):
        self.records = records or {}

    def get_standalone_release(self, resource_id, version):
        return self.records.get((resource_id, version))


class FakeArtifacts:
    """Serves **bytes**, like S3 does.

    Deliberately no ``get_json``: the previous fake returned already-parsed
    objects, so the production decode never ran under test and a body whose
    content type is not JSON (a prompt ships ``text/markdown``) was never
    exercised. That is exactly the defect it hid — every prompt-kind resource
    failed its import on ``json.loads`` of markdown. A fake that skips the
    transformation under test cannot fail the way production does.
    """

    def __init__(self, bodies=None):
        self.bodies = bodies or {}

    def get_bytes(self, key):
        if key not in self.bodies:
            raise KeyError(f"no artifact at {key}")
        body = self.bodies[key]
        if isinstance(body, bytes):
            return body
        if isinstance(body, str):
            return body.encode("utf-8")
        return json.dumps(body).encode("utf-8")


class FakeRecord:
    """A catalog release row, as ``_build_create_body`` reads one.

    ``checksum_sha256`` is a real digest of the served bytes, wired up by the fixture
    (:func:`_attest`). A fake that carried no checksum — or a placeholder one — would
    make checksum verification untestable in the direction that matters: the happy path
    has to prove that verification *passes* over the actual artifact, or a check that
    rejected everything would look identical to one that worked.
    """

    def __init__(self, name="Res", snapshot_s3_key="k", kind="pipeline", checksum_sha256=None):
        self.name = name
        self.snapshot_s3_key = snapshot_s3_key
        self.kind = kind
        self.checksum_sha256 = checksum_sha256


def _attest(catalog: FakeCatalog, artifacts: FakeArtifacts) -> None:
    """Record on each release the true digest of the bytes its snapshot serves."""
    from templates.domain.body_render import body_checksum

    for record in catalog.records.values():
        record.checksum_sha256 = body_checksum(artifacts.get_bytes(record.snapshot_s3_key))


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def task_env(monkeypatch):
    """moto table + patched adapter factories on the task module."""
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        resource.create_table(
            TableName=IMPORTS_TABLE,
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
        repo = ImportsRepository(IMPORTS_TABLE, dynamodb_resource=resource)

        from templates.workers.import_task import handler as task

        destinations = FakeDestinations()
        catalog = FakeCatalog(
            {
                ("res-app", "2.0.0"): FakeRecord(),
                ("res-p", "2.0.0"): FakeRecord(kind="prompt"),
                # A prompt ships `text/markdown`, so its snapshot is body.txt —
                # the one shipped content type that is not JSON.
                ("res-md", "2.0.0"): FakeRecord(
                    name="Review System Prompt", snapshot_s3_key="k-md", kind="prompt"
                ),
                # A pipeline whose node points at a SIBLING prompt by plan logical
                # id — the sibling-reference rebind case.
                ("res-ref", "2.0.0"): FakeRecord(
                    name="Referencing Pipeline", snapshot_s3_key="k-ref"
                ),
                # Update-path destinations: a schema (new-version verb) and an agent
                # (patch-in-place, the one irreversible one).
                ("res-schema", "2.0.0"): FakeRecord(
                    name="Review Output Schema", snapshot_s3_key="k-schema-body", kind="schema"
                ),
                ("res-agent", "2.0.0"): FakeRecord(
                    name="Review Agent", snapshot_s3_key="k-agent", kind="agent"
                ),
            }
        )
        artifacts = FakeArtifacts(
            {
                "k": {
                    "nodes": [{"id": "n1", "name": "${pipeline_name}"}],
                    "edges": [],
                    "settings": {},
                },
                "k-md": "# Review\n\nAnswer as ${pipeline_name} would.\n",
                "k-ref": {
                    "nodes": [
                        {
                            "id": "review",
                            "promptRef": "{{ref:prompt.review}}",
                            # The destination's OWN render-time syntax, which must
                            # survive untouched alongside the rebind.
                            "text": "at most {{max_words}} words",
                        }
                    ],
                    "edges": [],
                    "settings": {},
                },
                "k-schema-body": {"name": "reviewOutput", "fields": []},
                "k-agent": {"name": "Review Agent", "instructions": "review it"},
            }
        )

        from templates.infra.installations_repository import InstallationsRepository

        installations = InstallationsRepository(IMPORTS_TABLE, dynamodb_resource=resource)
        monkeypatch.setattr(task, "_imports_repo", lambda: repo)
        monkeypatch.setattr(task, "_installations", lambda: installations)
        monkeypatch.setattr(task, "_destinations", lambda: destinations)
        monkeypatch.setattr(task, "_catalog_repo", lambda: catalog)
        monkeypatch.setattr(task, "_artifacts", lambda: artifacts)

        _attest(catalog, artifacts)

        yield {
            "repo": repo,
            "installations": installations,
            "task": task,
            "destinations": destinations,
            "catalog": catalog,
            "artifacts": artifacts,
        }


def _binding_decl(**overrides):
    """One declared integration requirement, as the frozen plan carries it."""
    row = {
        "logical_node_ref": "node.notify",
        "node_type": "slack-post",
        "ref": "slack",
        "provider": "slack",
        "auth_type": "oauth2",
        "required": True,
        "required_scopes": [],
        "resolved": False,
    }
    row.update(overrides)
    return row


def _plan_doc(resources=(("app", "pipelines", "res-app"),), levels=None, variant=None, **extra):
    return {
        "entry": {"plane": "package", "entry_id": "pkg-1", "version": "1.0.0"},
        "resources": [
            {
                "resource_logical_id": logical_id,
                "kind": "pipeline",
                "destination": destination,
                "source_resource_id": source,
                "resolved_version": "2.0.0",
                "declared_version_range": "^2.0.0",
                "level": 0,
                "depends_on": [],
                "variant": variant,
            }
            for logical_id, destination, source in resources
        ],
        "levels": levels if levels is not None else [[r[0] for r in resources]],
        "variables": [],
        "missing_variables": [],
        "unresolved_bindings": [],
        "would_park": False,
        **extra,
    }


def _create_job(env, plan_doc=None, variables=None, resources=("app",), bindings=None, entry=None):
    return env["repo"].create_job(
        tenant_id=TENANT,
        run_parameters=RunParameters(
            entry=entry
            if entry is not None
            else {"plane": "package", "entry_id": "pkg-1", "version": "1.0.0"},
            variables=variables if variables is not None else {"pipeline_name": "demo"},
            bindings=dict(bindings or {}),
            plan=plan_doc if plan_doc is not None else _plan_doc(),
            actor_permissions=["pipelines:create"],
        ),
        resource_states={
            logical_id: {
                "create_status": "pending",
                "rollback_status": "none",
                "runtime_resource_id": None,
                "possibly_created": False,
                # Mirrors `initial_resource_states`; the production shape is pinned
                # by test_import_plan's own shape test.
                "activated": False,
                "error_code": None,
                "error_message": None,
            }
            for logical_id in resources
        },
        performed_by="u-1",
    )


def _invoke(env, action, job, **extra):
    return env["task"].handler(
        {"action": action, "tenant_id": TENANT, "job_id": job.job_id, **extra}, None
    )


# ---------------------------------------------------------------------------


class TestDispatch:
    def test_an_unknown_action_raises(self, task_env):
        job = _create_job(task_env)
        with pytest.raises(ValueError):
            _invoke(task_env, "teleport", job)


class TestPlanPhase:
    def test_it_moves_the_job_to_in_progress(self, task_env):
        job = _create_job(task_env)
        result = _invoke(task_env, "plan", job)
        assert result["state"] == JobState.IN_PROGRESS.value
        assert result["parked"] is False

    def test_it_returns_the_frozen_levels_rather_than_recomputing_them(self, task_env):
        # The plan is written once at submission. A re-plan here could pick a
        # different creation order than the one the user was shown and agreed to.
        job = _create_job(
            task_env,
            plan_doc=_plan_doc(
                resources=(("a", "pipelines", "res-app"), ("b", "prompts", "res-p")),
                levels=[["b"], ["a"]],
            ),
            resources=("a", "b"),
        )
        result = _invoke(task_env, "plan", job)
        assert result["levels"] == [["b"], ["a"]]

    def test_a_missing_required_variable_parks_the_job(self, task_env):
        # Parking rather than failing is what makes "collect later" possible.
        job = _create_job(
            task_env, plan_doc=_plan_doc(missing_variables=["pipeline_name"], would_park=True)
        )
        result = _invoke(task_env, "plan", job)
        assert result["parked"] is True
        assert result["state"] == JobState.AWAITING_BINDINGS.value

    def test_an_unresolved_binding_parks_the_job(self, task_env):
        # Declares the *requirement*, not a pre-computed unresolved list. Bindings resolution
        # stopped the plan phase reading `plan["unresolved_bindings"]`: that list was
        # frozen before anything was supplied, so it read unresolved forever and parked
        # a job whose bindings arrived with the submission.
        job = _create_job(task_env, plan_doc=_plan_doc(bindings=[_binding_decl()]))
        result = _invoke(task_env, "plan", job)
        assert result["state"] == JobState.AWAITING_BINDINGS.value
        assert result["unresolved_bindings"] == ["node.notify::slack"]

    def test_a_binding_answered_at_submission_does_not_park(self, task_env):
        job = _create_job(
            task_env,
            plan_doc=_plan_doc(bindings=[_binding_decl()]),
            bindings={"node.notify::slack": "int-1"},
        )
        assert _invoke(task_env, "plan", job)["parked"] is False

    def test_an_optional_binding_does_not_park(self, task_env):
        job = _create_job(task_env, plan_doc=_plan_doc(bindings=[_binding_decl(required=False)]))
        assert _invoke(task_env, "plan", job)["parked"] is False

    def test_a_parked_job_has_no_ttl(self, task_env):
        # It may wait on a human indefinitely, so an expiring record would delete the
        # thing being waited on.
        job = _create_job(task_env, plan_doc=_plan_doc(missing_variables=["x"], would_park=True))
        _invoke(task_env, "plan", job)
        assert task_env["repo"].get_job(TENANT, job.job_id).ttl is None

    def test_a_parked_job_keeps_its_concurrency_slot(self, task_env):
        # Parked jobs count toward the cap; cancel is the release valve.
        job = _create_job(task_env, plan_doc=_plan_doc(missing_variables=["x"], would_park=True))
        _invoke(task_env, "plan", job)
        assert task_env["repo"].active_import_count(TENANT) == 1


class TestCreatePhase:
    def _running(self, env, **kwargs):
        job = _create_job(env, **kwargs)
        _invoke(env, "plan", job)
        return env["repo"].get_job(TENANT, job.job_id)

    def test_a_successful_create_records_created_and_the_runtime_id(self, task_env):
        job = self._running(task_env)
        _invoke(task_env, "create", job, resource_logical_id="app")
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["create_status"] == CreateStatus.CREATED.value
        # The lineage mapping IS the runtime id on the row.
        assert entry["runtime_resource_id"] == "rt-1"

    def test_the_call_goes_to_the_destination_the_plan_named(self, task_env):
        job = self._running(task_env)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert task_env["destinations"].creates[0]["destination"] == "pipelines"

    def test_the_call_carries_the_deterministic_idempotency_key_inputs(self, task_env):
        job = self._running(task_env)
        _invoke(task_env, "create", job, resource_logical_id="app")
        call = task_env["destinations"].creates[0]
        assert call["job_id"] == job.job_id
        assert call["resource_logical_id"] == "app"

    def test_the_actor_is_the_submitting_user_with_their_frozen_permissions(self, task_env):
        job = self._running(task_env)
        _invoke(task_env, "create", job, resource_logical_id="app")
        actor = task_env["destinations"].creates[0]["actor"]
        assert actor.user_id == "u-1"
        assert actor.tenant_id == TENANT
        assert actor.permissions == ("pipelines:create",)
        # A create acts as the user; it is never the installer.
        assert actor.system_installer is False

    def test_variables_are_substituted_into_the_body(self, task_env):
        job = self._running(task_env)
        _invoke(task_env, "create", job, resource_logical_id="app")
        body = task_env["destinations"].creates[0]["body"]
        assert body["configuration"]["nodes"][0]["name"] == "demo"

    def test_the_pipelines_body_carries_only_the_accepted_configuration_subset(self, task_env):
        # The pipelines create route validates strictly and rejects extra inputs.
        job = self._running(task_env)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert set(task_env["destinations"].creates[0]["body"]["configuration"]) == {
            "nodes",
            "edges",
            "settings",
        }

    def test_the_body_carries_lineage_back_to_the_source(self, task_env):
        job = self._running(task_env)
        _invoke(task_env, "create", job, resource_logical_id="app")
        body = task_env["destinations"].creates[0]["body"]
        assert body["templateId"] == "res-app"
        assert body["templateVersion"] == "2.0.0"

    def test_a_text_bodied_resource_is_sent_as_text_not_parsed_as_json(self, task_env):
        """A prompt ships ``text/markdown``, so its snapshot is not JSON.

        Reading every snapshot with ``get_json`` raised
        ``Expecting value: line 1 column 1 (char 0)`` before substitution ran, and
        made **every prompt-kind resource unimportable**. The create
        path's text branch existed all along and was simply unreachable.
        """
        from domain.import_plan import PlannedResource

        job = self._running(task_env)
        planned = PlannedResource(
            resource_logical_id="prompt.review",
            kind="prompt",
            destination="prompts",
            source_resource_id="res-md",
            resolved_version="2.0.0",
            declared_version_range=None,
            level=0,
            depends_on=(),
        )
        body = task_env["task"]._build_create_body(job, planned)
        # The text lands under `body`, and the variable was substituted INTO the text.
        assert body["body"] == "# Review\n\nAnswer as demo would.\n"
        # The display name goes under the field the PROMPTS contract names — `name`
        # in v2 (v1 had `displayName` and no `name`; the inversion is why the spec
        # holds one field name per destination rather than assuming one).
        assert body["name"] == "Review System Prompt"

    def test_a_display_name_variable_only_names_the_resource_that_declared_it(
        self, task_env
    ) -> None:
        """A package with TWO display-name variables must not cross them over.

        `display_targeted` was the whole job's display-name variables and
        the name was the first non-empty one in dict order, so in the Sports Review
        Suite the PIPELINE was created with the PROMPT's `prompt_display_name`
        ("Review System Prompt") — which POST /pipelines rejects with PIPE_004 on the
        spaces — and `pipeline_name` was never read at all. Every existing test package
        declared at most one, which is precisely why nothing caught it.

        `declared_by` is what scopes it, and it is already on every plan variable.
        """
        from domain.import_plan import PlannedResource

        plan_doc = _plan_doc(
            resources=(
                ("prompt.review", "prompts", "res-md"),
                ("pipeline.main", "pipelines", "res-app"),
            ),
            levels=[["prompt.review"], ["pipeline.main"]],
            variables=[
                # A body variable both fixture bodies reference — present so the
                # display-name scoping is the only thing under test here.
                {
                    "name": "pipeline_name",
                    "substitute_into": "body",
                    "has_default": True,
                    "default": "demo",
                },
                {
                    "name": "prompt_display_name",
                    "substitute_into": "display_name",
                    "has_default": True,
                    "default": "Review System Prompt",
                    "declared_by": ["prompt.review"],
                },
                {
                    "name": "pipeline_display_name",
                    "substitute_into": "display_name",
                    "has_default": True,
                    "default": "Sports-Review",
                    "declared_by": ["pipeline.main"],
                },
            ],
        )
        job = self._running(
            task_env,
            plan_doc=plan_doc,
            variables={},
            resources=("prompt.review", "pipeline.main"),
        )

        def _planned(logical_id: str, destination: str, source: str) -> PlannedResource:
            return PlannedResource(
                resource_logical_id=logical_id,
                kind="pipeline" if destination == "pipelines" else "prompt",
                destination=destination,
                source_resource_id=source,
                resolved_version="2.0.0",
                declared_version_range=None,
                level=0,
                depends_on=(),
            )

        pipeline_body = task_env["task"]._build_create_body(
            job, _planned("pipeline.main", "pipelines", "res-app")
        )
        prompt_body = task_env["task"]._build_create_body(
            job, _planned("prompt.review", "prompts", "res-md")
        )

        assert pipeline_body["name"] == "Sports-Review"
        assert prompt_body["name"] == "Review System Prompt"

    def test_no_display_name_variable_reaches_any_body(self, task_env) -> None:
        """The withhold-from-body rule stays job-wide even though naming is per-resource.

        A display-name variable belongs in NO resource's body — not just its own — so
        scoping the naming must not narrow the exclusion. Getting this wrong would send
        the other resource's display name into this one's body as a substitution.
        """
        from domain.import_plan import PlannedResource

        plan_doc = _plan_doc(
            resources=(("pipeline.main", "pipelines", "res-app"),),
            variables=[
                {
                    "name": "pipeline_name",
                    "substitute_into": "body",
                    "has_default": True,
                    "default": "demo",
                },
                {
                    "name": "prompt_display_name",
                    "substitute_into": "display_name",
                    "has_default": True,
                    "default": "Review System Prompt",
                    "declared_by": ["prompt.review"],
                },
                {
                    "name": "pipeline_display_name",
                    "substitute_into": "display_name",
                    "has_default": True,
                    "default": "Sports-Review",
                    "declared_by": ["pipeline.main"],
                },
            ],
        )
        job = self._running(task_env, plan_doc=plan_doc, variables={}, resources=("pipeline.main",))
        body = task_env["task"]._build_create_body(
            job,
            PlannedResource(
                resource_logical_id="pipeline.main",
                kind="pipeline",
                destination="pipelines",
                source_resource_id="res-app",
                resolved_version="2.0.0",
                declared_version_range=None,
                level=0,
                depends_on=(),
            ),
        )
        assert body["name"] == "Sports-Review"
        serialized = json.dumps(body["configuration"])
        assert "Review System Prompt" not in serialized
        assert "Sports-Review" not in serialized

    def test_an_unscoped_display_name_variable_still_names_the_resource(self, task_env) -> None:
        """A plan variable with no ``declared_by`` (older plans, hand-built fixtures)
        must keep working — dropping it would silently rename the resource to its
        logical id, which is a worse failure than the one being fixed."""
        from domain.import_plan import PlannedResource

        plan_doc = _plan_doc(
            resources=(("pipeline.main", "pipelines", "res-app"),),
            variables=[
                {
                    "name": "pipeline_name",
                    "substitute_into": "body",
                    "has_default": True,
                    "default": "demo",
                },
                {
                    "name": "pipeline_display_name",
                    "substitute_into": "display_name",
                    "has_default": True,
                    "default": "Unscoped-Name",
                },
            ],
        )
        job = self._running(task_env, plan_doc=plan_doc, variables={}, resources=("pipeline.main",))
        body = task_env["task"]._build_create_body(
            job,
            PlannedResource(
                resource_logical_id="pipeline.main",
                kind="pipeline",
                destination="pipelines",
                source_resource_id="res-app",
                resolved_version="2.0.0",
                declared_version_range=None,
                level=0,
                depends_on=(),
            ),
        )
        assert body["name"] == "Unscoped-Name"

    def test_the_display_name_goes_under_the_field_each_destination_names(self, task_env):
        """The contracts genuinely differ, and they move independently.

        The engine injects exactly one field into an authored body — the display
        name — so it holds one field name per destination rather than a copy of
        five other domains' schemas. Prompts v1 required `displayName` and had no
        `name`; v2 inverted it. Schemas require both, so the user's chosen name is
        the DISPLAY one and the authored body keeps `name`.
        """
        from infra.destinations import DESTINATION_SPECS

        # Schemas and agents require `displayName` (the agents API `Agent`); everything else that
        # has a display-name surface uses `name`.
        assert DESTINATION_SPECS["schemas"].name_field == "displayName"
        assert DESTINATION_SPECS["agents"].name_field == "displayName"
        for other in ("pipelines", "prompts", "skills", "nodes"):
            assert DESTINATION_SPECS[other].name_field == "name", other

    def test_a_sibling_reference_is_rebound_to_the_id_the_destination_minted(self, task_env):
        """Sibling-reference rebinding. A prompt id is a service-generated ULID, so no author can write
        the target down — the manifest names the sibling by plan logical id and the
        engine substitutes the real id once that sibling has landed.

        This works because creation runs in dependency order: the referenced
        resource has already been created and recorded its runtime id on the job.
        """
        job = self._running(
            task_env,
            plan_doc=_plan_doc(
                resources=(
                    ("prompt.review", "prompts", "res-p"),
                    ("pipeline.main", "pipelines", "res-ref"),
                ),
                levels=[["prompt.review"], ["pipeline.main"]],
            ),
            resources=("prompt.review", "pipeline.main"),
        )
        task_env["destinations"].create_outcomes["prompt.review"] = DestinationOutcome(
            kind=OutcomeKind.CREATED.value,
            runtime_resource_id="01JQ8ZK3MW9TXVYB2N4P6R8SQD",
        )
        _invoke(task_env, "create", job, resource_logical_id="prompt.review")
        job = task_env["repo"].get_job(TENANT, job.job_id)

        _invoke(task_env, "create", job, resource_logical_id="pipeline.main")
        sent = next(
            c
            for c in task_env["destinations"].creates
            if c["resource_logical_id"] == "pipeline.main"
        )
        node = sent["body"]["configuration"]["nodes"][0]
        assert node["promptRef"] == "01JQ8ZK3MW9TXVYB2N4P6R8SQD"
        # The destination's own render-time syntax is untouched — substituting it
        # would bake one value into something designed to take one per execution.
        assert node["text"] == "at most {{max_words}} words"

    def test_a_reference_to_something_not_yet_created_fails_that_resource(self, task_env):
        """Refused rather than passed through. A pipeline created carrying a literal
        `{{prompt.review}}` deploys, runs, and fails at execution against an id that
        is not an id — with nothing pointing at the cause."""
        job = self._running(
            task_env,
            plan_doc=_plan_doc(resources=(("pipeline.main", "pipelines", "res-ref"),)),
            resources=("pipeline.main",),
        )
        _invoke(task_env, "create", job, resource_logical_id="pipeline.main")

        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["pipeline.main"]
        assert entry["create_status"] == CreateStatus.FAILED.value
        assert entry["error_code"] == "TEMPLATE-004"
        assert "prompt.review" in entry["error_message"]
        # Nothing was sent: the body could not be built, so no destination was called.
        assert task_env["destinations"].creates == []

    def test_the_variant_from_the_frozen_plan_reaches_the_create_call(self, task_env):
        """Which sub-collection a schema goes to is plan data, and the plan is the
        authority. Re-deriving it at create time from a release that has since
        been re-published would route somewhere the user never previewed.
        """
        job = self._running(
            task_env,
            plan_doc=_plan_doc(
                resources=(("schema.subject", "schemas", "res-app"),),
                variant="entity-types",
            ),
            resources=("schema.subject",),
        )
        _invoke(task_env, "create", job, resource_logical_id="schema.subject")

        call = task_env["destinations"].creates[0]
        assert call["destination"] == "schemas"
        assert call["variant"] == "entity-types"

    def test_an_authored_name_cannot_override_the_users_chosen_name(self, task_env):
        """The display-name variable is the user naming their own copy.

        Injecting it FIRST let an authored name in the body win, which is the
        same silent rename the body/display-name split exists to prevent. Under the agents API
        the agent's name surface is `displayName`, so that is the field the user's
        chosen name must win on even when the authored body already carries one.
        """
        from domain.import_plan import PlannedResource

        task_env["artifacts"].bodies["k-named"] = {
            "ownerScope": "tenant",
            "displayName": "Whatever The Author Called It",
            "instructions": "…",
        }
        task_env["catalog"].records[("res-named", "2.0.0")] = FakeRecord(
            name="Record Name", snapshot_s3_key="k-named", kind="agent"
        )
        job = self._running(task_env)
        planned = PlannedResource(
            resource_logical_id="agent.x",
            kind="agent",
            destination="agents",
            source_resource_id="res-named",
            resolved_version="2.0.0",
            declared_version_range=None,
            level=0,
            depends_on=(),
        )
        body = task_env["task"]._build_create_body(job, planned)
        assert body["displayName"] == "Record Name"

    def test_a_json_bodied_resource_still_arrives_as_a_structure(self, task_env):
        """The other half of the same decision — the fix must not text-ify JSON."""
        from domain.import_plan import PlannedResource

        job = self._running(task_env)
        planned = PlannedResource(
            resource_logical_id="app",
            kind="pipeline",
            destination="pipelines",
            source_resource_id="res-app",
            resolved_version="2.0.0",
            declared_version_range=None,
            level=0,
            depends_on=(),
        )
        body = task_env["task"]._build_create_body(job, planned)
        assert isinstance(body["configuration"]["nodes"], list)
        assert "body" not in body

    def test_an_already_created_resource_is_never_re_attempted(self, task_env):
        # This is what makes a retry (a NEW execution over the same record) safe.
        job = self._running(task_env)
        _invoke(task_env, "create", job, resource_logical_id="app")
        again = _invoke(task_env, "create", job, resource_logical_id="app")
        assert again["skipped_because"] == "already_created"
        assert len(task_env["destinations"].creates) == 1

    def test_a_refusal_is_recorded_on_the_row_with_a_code_and_one_line(self, task_env):
        job = self._running(task_env)
        task_env["destinations"].create_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PIPE_009", message="input unconnected"
        )
        _invoke(task_env, "create", job, resource_logical_id="app")
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["create_status"] == CreateStatus.FAILED.value
        assert entry["error_code"] == "PIPE_009"
        assert entry["error_message"] == "input unconnected"

    def test_a_refusal_does_not_raise_out_of_the_task(self, task_env):
        # A per-resource failure is recorded on the job and NEVER surfaces as a
        # synchronous status or a job-level crash — the level must keep going.
        job = self._running(task_env)
        task_env["destinations"].create_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PIPE_009", message="no"
        )
        result = _invoke(task_env, "create", job, resource_logical_id="app")
        assert result["create_status"] == CreateStatus.FAILED.value

    def test_an_ambiguous_outcome_records_possibly_created(self, task_env):
        # The only thing between a lost create response and a permanent orphan.
        job = self._running(task_env)
        task_env["destinations"].create_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.AMBIGUOUS.value, code="duplicate_without_id", message="conflict"
        )
        _invoke(task_env, "create", job, resource_logical_id="app")
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["create_status"] == CreateStatus.FAILED.value
        assert entry["possibly_created"] is True

    def test_a_transient_outcome_raises_so_the_retrier_engages(self, task_env):
        # Raised rather than recorded: the state machine's task-level retrier — which
        # lives on the task, never on the iterator — gets a chance first.
        job = self._running(task_env)
        task_env["destinations"].create_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.TRANSIENT.value, code="http_503", message="unavailable"
        )
        with pytest.raises(task_env["task"].TransientDestinationError):
            _invoke(task_env, "create", job, resource_logical_id="app")
        # Nothing written off — the row is still pending for the retry.
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["create_status"] == CreateStatus.PENDING.value

    def test_an_already_created_response_is_treated_as_landed(self, task_env):
        job = self._running(task_env)
        task_env["destinations"].create_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.ALREADY_CREATED.value, runtime_resource_id="rt-existing"
        )
        _invoke(task_env, "create", job, resource_logical_id="app")
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["create_status"] == CreateStatus.CREATED.value
        assert entry["runtime_resource_id"] == "rt-existing"

    def test_a_body_that_cannot_be_built_fails_the_row_without_calling_out(self, task_env):
        # An unresolved variable must never reach a destination.
        job = self._running(task_env, variables={})
        _invoke(task_env, "create", job, resource_logical_id="app")
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["create_status"] == CreateStatus.FAILED.value
        assert entry["error_code"] == "TEMPLATE-013"
        assert task_env["destinations"].creates == []

    def test_a_declared_default_fills_a_variable_the_caller_omitted(self, task_env):
        plan = _plan_doc()
        plan["variables"] = [
            {"name": "pipeline_name", "has_default": True, "default": "Default Name"}
        ]
        job = self._running(task_env, plan_doc=plan, variables={})
        _invoke(task_env, "create", job, resource_logical_id="app")
        body = task_env["destinations"].creates[0]["body"]
        assert body["configuration"]["nodes"][0]["name"] == "Default Name"

    def test_a_resource_absent_from_the_plan_raises(self, task_env):
        job = self._running(task_env)
        with pytest.raises(ValueError):
            _invoke(task_env, "create", job, resource_logical_id="ghost")

    def test_two_resources_in_one_level_do_not_clobber_each_other(self, task_env):
        # The per-resource write is attribute-scoped; a full-item write would let the
        # second creation erase the first and look perfectly valid doing it.
        job = self._running(
            task_env,
            plan_doc=_plan_doc(
                resources=(("a", "pipelines", "res-app"), ("b", "prompts", "res-p")),
                levels=[["a", "b"]],
            ),
            resources=("a", "b"),
        )
        task_env["destinations"].create_outcomes["a"] = DestinationOutcome(
            kind=OutcomeKind.CREATED.value, runtime_resource_id="rt-a"
        )
        task_env["destinations"].create_outcomes["b"] = DestinationOutcome(
            kind=OutcomeKind.CREATED.value, runtime_resource_id="rt-b"
        )
        _invoke(task_env, "create", job, resource_logical_id="a")
        _invoke(task_env, "create", job, resource_logical_id="b")
        states = task_env["repo"].get_job(TENANT, job.job_id).resource_states
        assert states["a"]["runtime_resource_id"] == "rt-a"
        assert states["b"]["runtime_resource_id"] == "rt-b"


class TestActivatePhase:
    def _created(self, env):
        job = _create_job(env)
        _invoke(env, "plan", job)
        job = env["repo"].get_job(TENANT, job.job_id)
        _invoke(env, "create", job, resource_logical_id="app")
        return env["repo"].get_job(TENANT, job.job_id)

    def test_a_created_resource_is_activated(self, task_env):
        job = self._created(task_env)
        _invoke(task_env, "activate", job, resource_logical_id="app")
        assert task_env["destinations"].activates[0]["runtime_resource_id"] == "rt-1"

    def test_a_successful_activation_leaves_the_row_created(self, task_env):
        job = self._created(task_env)
        _invoke(task_env, "activate", job, resource_logical_id="app")
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["create_status"] == CreateStatus.CREATED.value

    def test_a_refused_activation_records_created_inactive_with_the_reason(self, task_env):
        # The reason IS the user's remediation instruction, so it is recorded
        # rather than logged and dropped.
        job = self._created(task_env)
        task_env["destinations"].activate_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PIPE_020", message="binding scopes insufficient"
        )
        _invoke(task_env, "activate", job, resource_logical_id="app")
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["create_status"] == CreateStatus.CREATED_INACTIVE.value
        assert entry["error_message"] == "binding scopes insufficient"
        # The resource still exists — its id must survive the activation refusal.
        assert entry["runtime_resource_id"] == "rt-1"

    def test_a_never_created_resource_is_skipped_rather_than_activated(self, task_env):
        job = _create_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        result = _invoke(task_env, "activate", job, resource_logical_id="app")
        assert result["skipped_because"] == "not_created"
        assert task_env["destinations"].activates == []

    def test_a_transient_activation_failure_raises_for_the_retrier(self, task_env):
        job = self._created(task_env)
        task_env["destinations"].activate_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.TRANSIENT.value, code="http_502"
        )
        with pytest.raises(task_env["task"].TransientDestinationError):
            _invoke(task_env, "activate", job, resource_logical_id="app")

    def test_the_minted_version_survives_the_create_to_activate_phase_boundary(self, task_env):
        """The publish mints a version the activate phase must NAME (agents, skills).

        Create and activate are separate task phases — separate Lambda invocations in
        the state machine — so the version cannot be handed between them in memory. It
        is persisted on the resource row as ``seed_version`` by the create phase and
        read back by the activate phase, the same way the runtime id and the partition
        scope travel. Without this an agent/skill default-version activation would be
        refused ``no_minted_version`` even though the publish succeeded.
        """
        job = _create_job(
            task_env,
            plan_doc=_plan_doc(resources=(("agent.a", "agents", "res-agent"),)),
            resources=("agent.a",),
        )
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        # The real client reads the minted version off the publish (seed) response and
        # carries it on the create outcome; the fake is scripted to do the same.
        task_env["destinations"].create_outcomes["agent.a"] = DestinationOutcome(
            kind=OutcomeKind.CREATED.value, runtime_resource_id="ag-1", minted_version="1"
        )
        _invoke(task_env, "create", job, resource_logical_id="agent.a")

        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["agent.a"]
        # Persisted beside the runtime id, as a fact about the created resource's address.
        assert entry["seed_version"] == "1"

        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "activate", job, resource_logical_id="agent.a")
        # Read back and passed into the default-version activation.
        activate = task_env["destinations"].activates[0]
        assert activate["destination"] == "agents"
        assert activate["minted_version"] == "1"
        states = task_env["repo"].get_job(TENANT, job.job_id).resource_states
        assert states["agent.a"]["activated"] is True


class TestTerminalDerivation:
    def test_all_created_is_completed(self, task_env):
        assert (
            task_env["task"].terminal_state_for({"a": {"create_status": "created"}})
            == JobState.COMPLETED.value
        )

    def test_a_created_inactive_row_still_completes_the_job(self, task_env):
        # THE clause that gets implemented wrongly. Reading "all activated" as the
        # completion condition would make an ordinary scope-insufficient binding
        # produce a rollback-eligible job and report "2 of 4 created" when 4 of 4
        # were. `created_inactive` is a resource status, never a job outcome.
        assert (
            task_env["task"].terminal_state_for(
                {"a": {"create_status": "created"}, "b": {"create_status": "created_inactive"}}
            )
            == JobState.COMPLETED.value
        )

    def test_only_created_inactive_still_completes(self, task_env):
        assert (
            task_env["task"].terminal_state_for({"a": {"create_status": "created_inactive"}})
            == JobState.COMPLETED.value
        )

    def test_one_failure_beside_a_success_is_partial_failed(self, task_env):
        assert (
            task_env["task"].terminal_state_for(
                {"a": {"create_status": "created"}, "b": {"create_status": "failed"}}
            )
            == JobState.PARTIAL_FAILED.value
        )

    def test_nothing_created_is_failed(self, task_env):
        assert (
            task_env["task"].terminal_state_for({"a": {"create_status": "failed"}})
            == JobState.FAILED.value
        )

    def test_an_all_pending_set_is_failed_rather_than_completed(self, task_env):
        # Nothing landed, so reporting `completed` would claim an import delivered
        # something it did not.
        assert (
            task_env["task"].terminal_state_for({"a": {"create_status": "pending"}})
            == JobState.FAILED.value
        )

    def test_an_empty_plan_is_failed(self, task_env):
        assert task_env["task"].terminal_state_for({}) == JobState.FAILED.value


class TestFinalizePhase:
    def test_it_writes_the_derived_terminal_state(self, task_env):
        job = _create_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        result = _invoke(task_env, "finalize", job)
        assert result["state"] == JobState.COMPLETED.value

    def test_finalizing_stamps_ttl_and_releases_the_slot(self, task_env):
        job = _create_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "finalize", job)
        final = task_env["repo"].get_job(TENANT, job.job_id)
        assert final.ttl is not None
        assert final.settled is True
        assert task_env["repo"].active_import_count(TENANT) == 0

    def test_a_failed_import_finalizes_as_failed(self, task_env):
        job = _create_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        task_env["destinations"].create_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PIPE_009", message="no"
        )
        _invoke(task_env, "create", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        assert _invoke(task_env, "finalize", job)["state"] == JobState.FAILED.value

    def _landed(self, task_env, logical_id="app"):
        """Drive one resource through plan → create → activate, stopping before finalize."""
        job = _create_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id=logical_id)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "activate", job, resource_logical_id=logical_id)
        return task_env["repo"].get_job(TENANT, job.job_id)

    def test_it_records_the_destinations_own_updated_at_as_the_baseline(self, task_env):
        # The F1 fix. The gate must compare the destination's clock against itself, so the
        # import reads the resource back once it has stopped writing and records what the
        # destination says — not our creation stamp, which predates the activation write.
        job = self._landed(task_env)
        _invoke(task_env, "finalize", job)
        lineage = task_env["repo"].get_lineage(
            TENANT, destination="pipelines", runtime_resource_id="rt-1"
        )
        assert lineage.destination_updated_at == "2099-01-01T00:00:00.500000Z"
        assert lineage.modification_baseline == "2099-01-01T00:00:00.500000Z"

    def test_it_records_the_edit_counter_where_the_destination_publishes_one(self, task_env):
        # The signal the timestamp cannot provide: pipelines finish deploying ~31s after
        # this runs, so `updatedAt` moves again afterwards and `editRevision` does not.
        job = self._landed(task_env)
        _invoke(task_env, "finalize", job)
        lineage = task_env["repo"].get_lineage(
            TENANT, destination="pipelines", runtime_resource_id="rt-1"
        )
        assert lineage.destination_revision == 1

    def test_the_baseline_is_read_after_activation_not_at_creation(self, task_env):
        # The whole point: a stamp taken at creation cannot include the activation write.
        # An untouched resource must compare equal to its baseline afterwards.
        job = self._landed(task_env)
        _invoke(task_env, "finalize", job)
        lineage = task_env["repo"].get_lineage(
            TENANT, destination="pipelines", runtime_resource_id="rt-1"
        )
        assert task_env["destinations"].activates, "activation must have run first"
        assert lineage.modification_baseline > lineage.created_at

    def test_it_reads_every_landed_resource_back_exactly_once(self, task_env):
        job = self._landed(task_env)
        before = len(task_env["destinations"].observations)
        _invoke(task_env, "finalize", job)
        new = task_env["destinations"].observations[before:]
        assert [row["runtime_resource_id"] for row in new] == ["rt-1"]

    def test_an_unreadable_resource_leaves_the_fallback_in_place(self, task_env):
        # A read-back that fails must not fail the job, and must not write a baseline —
        # the gate then keeps using our creation clock, which is the conservative
        # behaviour we already had.
        job = self._landed(task_env)
        task_env["destinations"].observed["rt-1"] = None
        assert _invoke(task_env, "finalize", job)["state"] == JobState.COMPLETED.value
        lineage = task_env["repo"].get_lineage(
            TENANT, destination="pipelines", runtime_resource_id="rt-1"
        )
        assert lineage.destination_updated_at == ""
        assert lineage.modification_baseline == lineage.created_at

    def test_a_read_back_that_raises_does_not_fail_a_landed_import(self, task_env, monkeypatch):
        # Every resource landed. Reporting the job failed over a provenance refinement
        # would invite a retry, and a retried create of resources that already exist is
        # the outcome idempotency exists to prevent.
        job = self._landed(task_env)
        monkeypatch.setattr(
            task_env["destinations"],
            "observe",
            lambda **_: (_ for _ in ()).throw(RuntimeError("throttled")),
        )
        assert _invoke(task_env, "finalize", job)["state"] == JobState.COMPLETED.value

    def test_a_failed_resource_is_not_read_back(self, task_env):
        # Nothing landed, so there is no resource to baseline and no lineage row to write.
        job = _create_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        task_env["destinations"].create_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PIPE_009", message="no"
        )
        _invoke(task_env, "create", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        before = len(task_env["destinations"].observations)
        assert _invoke(task_env, "finalize", job)["state"] == JobState.FAILED.value
        assert task_env["destinations"].observations[before:] == []

    def test_the_terminal_write_is_the_last_write_of_the_run(self, task_env):
        # `completed` can never coexist with a `pending` row, because finalize
        # runs only after every per-resource write has landed.
        job = _create_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "finalize", job)
        final = task_env["repo"].get_job(TENANT, job.job_id)
        statuses = {e["create_status"] for e in final.resource_states.values()}
        assert final.state == JobState.COMPLETED.value
        assert "pending" not in statuses


class TestMissingJob:
    def test_a_missing_job_raises(self, task_env):
        with pytest.raises(ValueError):
            task_env["task"].handler(
                {"action": "plan", "tenant_id": TENANT, "job_id": "nope"}, None
            )

    def test_another_tenants_job_is_unreachable(self, task_env):
        job = _create_job(task_env)
        with pytest.raises(ValueError):
            task_env["task"].handler(
                {"action": "plan", "tenant_id": "t-other", "job_id": job.job_id}, None
            )
        # Untouched.
        assert task_env["repo"].get_job(TENANT, job.job_id).state == JobState.PENDING.value


class TestNoDirectInvoke:
    def test_the_task_module_never_imports_boto3_lambda(self, task_env):
        # The synthetic-event + direct-invoke pattern is gone. Asserted on the
        # source because an accidental reintroduction would work perfectly in tests.
        source = (Path(_TEMPLATES_ROOT) / "workers" / "import_task" / "handler.py").read_text()
        assert 'client("lambda")' not in source
        assert "InvocationType" not in source
        assert "requestContext" not in source

    def test_the_deleted_shim_is_really_gone(self, task_env):
        assert not (Path(_TEMPLATES_ROOT) / "api" / "routes" / "import_engine.py").exists()

    def test_no_templates_source_builds_a_synthetic_authorizer_context(self, task_env):
        # Looks for the construct, not the words: a docstring may legitimately explain
        # why the fabricated-claims pattern was removed, and a guard that trips on
        # prose gets deleted rather than fixed. The two markers are the ones that
        # actually forge an identity — an authorizer block with claims inside it, and
        # a synchronous Lambda invocation type.
        forged = re.compile(r"[\"']authorizer[\"']\s*:\s*\{\s*[\"']claims[\"']")
        offenders = [
            str(path)
            for path in Path(_TEMPLATES_ROOT).rglob("*.py")
            if forged.search(path.read_text()) or "RequestResponse" in path.read_text()
        ]
        assert offenders == [], offenders


class TestPlanOutputFeedsTheMachine:
    """Every JSONPath the state machine reads must exist in the plan task's output."""

    def test_it_returns_the_resource_ids_the_activation_phase_iterates(self, task_env):
        # The definition reads `$.plan.resource_ids`. A path that does not exist is a
        # States.Runtime failure at runtime and passes every unit test that only
        # checks the returned dict's *values* — so the key set is asserted directly.
        job = _create_job(
            task_env,
            plan_doc=_plan_doc(
                resources=(("a", "pipelines", "res-app"), ("b", "prompts", "res-p")),
                levels=[["a"], ["b"]],
            ),
            resources=("a", "b"),
        )
        result = _invoke(task_env, "plan", job)
        assert result["resource_ids"] == ["a", "b"]

    def test_the_resource_ids_come_from_the_frozen_plan_not_the_execution_input(self, task_env):
        # The plan is the authority. Taking the list from the start input would
        # be a second source of truth the submitting route could get wrong.
        job = _create_job(task_env)
        result = task_env["task"].handler(
            {
                "action": "plan",
                "tenant_id": TENANT,
                "job_id": job.job_id,
                # Deliberately wrong, and deliberately ignored.
                "plan_resource_ids": ["not-in-the-plan"],
            },
            None,
        )
        assert result["resource_ids"] == ["app"]

    def test_the_plan_output_declares_both_paths_the_definition_reads(self, task_env):
        job = _create_job(task_env)
        result = _invoke(task_env, "plan", job)
        # `$.plan.parked` (the Choice) and `$.plan.levels` (the outer Map).
        assert "parked" in result
        assert "levels" in result


class TestActivationIsTheFinalPhase:
    """Activation runs last, and a refusal is not a failure."""

    def _two_level_job(self, env):
        # `db` is a NODE because nodes genuinely have no activation step (a created
        # node is complete). Prompts used to sit here, but v2 made a created prompt a
        # draft that must be published; agents and skills sat here next, but the agents API gave
        # them a create→publish→activate sequence — so using any of them as the
        # no-activation exemplar would make these assertions unfalsifiable.
        job = _create_job(
            env,
            plan_doc=_plan_doc(
                resources=(("db", "nodes", "res-p"), ("app", "pipelines", "res-app")),
                levels=[["db"], ["app"]],
            ),
            resources=("db", "app"),
        )
        _invoke(env, "plan", job)
        return env["repo"].get_job(TENANT, job.job_id)

    def _prompt_job(self, env):
        job = _create_job(
            env,
            plan_doc=_plan_doc(
                resources=(("p", "prompts", "res-p"),),
                levels=[["p"]],
            ),
            resources=("p",),
        )
        _invoke(env, "plan", job)
        return env["repo"].get_job(TENANT, job.job_id)

    def test_a_prompt_is_activated_because_v2_creates_a_draft(self, task_env):
        """A created prompt has status=draft and no version — nothing can resolve it.

        Publishing version 1 is what makes it usable, so it is an activation step,
        not an optional extra. Declared `None` before, which left every imported
        prompt `created_inactive`.
        """
        job = self._prompt_job(task_env)
        task_env["destinations"].create_outcomes["p"] = DestinationOutcome(
            kind=OutcomeKind.CREATED.value, runtime_resource_id="rt-p"
        )
        _invoke(task_env, "create", job, resource_logical_id="p")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "activate", job, resource_logical_id="p")

        assert [
            (c["destination"], c["runtime_resource_id"]) for c in task_env["destinations"].activates
        ] == [("prompts", "rt-p")]

    def test_a_successful_activation_is_recorded_on_the_row(self, task_env):
        """Without this the record cannot say whether activation ran — the success
        branch returned `created` to the state machine and wrote nothing."""
        job = self._prompt_job(task_env)
        task_env["destinations"].create_outcomes["p"] = DestinationOutcome(
            kind=OutcomeKind.CREATED.value, runtime_resource_id="rt-p"
        )
        _invoke(task_env, "create", job, resource_logical_id="p")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        assert job.resource_states["p"]["activated"] is False

        _invoke(task_env, "activate", job, resource_logical_id="p")
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["p"]
        assert entry["activated"] is True
        assert entry["create_status"] == CreateStatus.CREATED.value

    def test_an_already_activated_resource_is_not_activated_again(self, task_env):
        """Re-running activation is NOT harmless at every destination: re-publishing
        a schema version is refused as immutable (422 → the row flips to
        created_inactive, so a retry of a fully successful import would report it
        half-created), and re-publishing a prompt mints another version every time.
        Neither service honours the idempotency key the client sends, so the guard
        has to live on this side.
        """
        job = self._prompt_job(task_env)
        task_env["destinations"].create_outcomes["p"] = DestinationOutcome(
            kind=OutcomeKind.CREATED.value, runtime_resource_id="rt-p"
        )
        _invoke(task_env, "create", job, resource_logical_id="p")
        job = task_env["repo"].get_job(TENANT, job.job_id)

        _invoke(task_env, "activate", job, resource_logical_id="p")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        result = _invoke(task_env, "activate", job, resource_logical_id="p")

        assert result["skipped_because"] == "already_activated"
        assert len(task_env["destinations"].activates) == 1
        # The row is still CREATED, not downgraded by a second attempt.
        assert (
            task_env["repo"].get_job(TENANT, job.job_id).resource_states["p"]["create_status"]
            == CreateStatus.CREATED.value
        )

    def test_a_no_activation_destination_is_still_marked_activated(self, task_env):
        """That phase is complete for it, so a retry must not reconsider it."""
        job = self._two_level_job(task_env)
        _invoke(task_env, "create", job, resource_logical_id="db")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "activate", job, resource_logical_id="db")
        states = task_env["repo"].get_job(TENANT, job.job_id).resource_states
        assert states["db"]["activated"] is True

    def test_a_resource_is_only_activated_after_every_creation(self, task_env):
        # The ordering guarantee is structural: the activation Map is a sibling of the
        # levels Map, not nested inside it, so no activation can interleave with a
        # creation. Here the *behavioural* half — activation of a dependent works once
        # its dependency exists.
        job = self._two_level_job(task_env)
        task_env["destinations"].create_outcomes["db"] = DestinationOutcome(
            kind=OutcomeKind.CREATED.value, runtime_resource_id="rt-db"
        )
        task_env["destinations"].create_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.CREATED.value, runtime_resource_id="rt-app"
        )
        _invoke(task_env, "create", job, resource_logical_id="db")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)

        for logical_id in ("db", "app"):
            _invoke(task_env, "activate", job, resource_logical_id=logical_id)

        # Only the pipeline has an activation step; the agent reports
        # no_activation_required without a call.
        assert [c["resource_logical_id"] for c in task_env["destinations"].activates] == ["app"]

    def test_a_destination_with_no_activation_step_is_not_called(self, task_env):
        job = self._two_level_job(task_env)
        _invoke(task_env, "create", job, resource_logical_id="db")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "activate", job, resource_logical_id="db")
        assert task_env["destinations"].activates == []

    def test_a_fully_created_and_activated_job_is_completed(self, task_env):
        job = self._two_level_job(task_env)
        for logical_id in ("db", "app"):
            _invoke(task_env, "create", job, resource_logical_id=logical_id)
            job = task_env["repo"].get_job(TENANT, job.job_id)
        for logical_id in ("db", "app"):
            _invoke(task_env, "activate", job, resource_logical_id=logical_id)
            job = task_env["repo"].get_job(TENANT, job.job_id)
        assert _invoke(task_env, "finalize", job)["state"] == JobState.COMPLETED.value

    def test_a_refused_activation_still_completes_the_job(self, task_env):
        # The created-inactive load-bearing clause. Reading "all activated" as the completion
        # condition would make an ordinary scope-insufficient binding produce a
        # rollback-eligible job and report "1 of 2 created" when 2 of 2 were.
        job = self._two_level_job(task_env)
        for logical_id in ("db", "app"):
            _invoke(task_env, "create", job, resource_logical_id=logical_id)
            job = task_env["repo"].get_job(TENANT, job.job_id)
        task_env["destinations"].activate_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PIPE_020", message="scopes insufficient"
        )
        for logical_id in ("db", "app"):
            _invoke(task_env, "activate", job, resource_logical_id=logical_id)
            job = task_env["repo"].get_job(TENANT, job.job_id)
        assert _invoke(task_env, "finalize", job)["state"] == JobState.COMPLETED.value

    def test_the_refusal_reason_is_the_remediation_instruction(self, task_env):
        job = self._two_level_job(task_env)
        _invoke(task_env, "create", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        task_env["destinations"].activate_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value,
            code="PIPE_020",
            message="binding 'slack' lacks chat:write",
        )
        _invoke(task_env, "activate", job, resource_logical_id="app")
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["create_status"] == CreateStatus.CREATED_INACTIVE.value
        assert entry["error_message"] == "binding 'slack' lacks chat:write"

    def test_created_inactive_is_never_a_job_state(self, task_env):
        # It is a *resource* status. A job state of `created_inactive` does not exist,
        # and asserting that keeps someone from adding an eleventh member to a closed
        # set of ten.
        assert "created_inactive" not in {s.value for s in JobState}

    def test_a_job_where_nothing_was_created_is_failed_not_completed(self, task_env):
        job = self._two_level_job(task_env)
        for logical_id in ("db", "app"):
            task_env["destinations"].create_outcomes[logical_id] = DestinationOutcome(
                kind=OutcomeKind.REFUSED.value, code="PIPE_009", message="no"
            )
            _invoke(task_env, "create", job, resource_logical_id=logical_id)
            job = task_env["repo"].get_job(TENANT, job.job_id)
        assert _invoke(task_env, "finalize", job)["state"] == JobState.FAILED.value

    def test_a_completed_job_carrying_inactive_rows_can_only_reopen_to_reactivate(self, task_env):
        # Stated consequence of the created-inactive recovery path: `completed` is excluded
        # from *rollback* by policy — there is no uninstall — but it is not a dead end.
        # Its one edge is back to `in_progress`, which is how a created_inactive row's
        # recorded reason stops being the end of the story once the reason is fixed.
        from templates.domain.import_state import ALLOWED_TRANSITIONS

        assert ALLOWED_TRANSITIONS[JobState.COMPLETED.value] == frozenset(
            {JobState.IN_PROGRESS.value}
        )


class TestReactivatingAnInactiveResource:
    """Defect #3: a refused activation must be re-attemptable once its cause is fixed.

    Driven through the ordinary ``activate`` action, because that is the fix: the machine
    already visits every resource in dependency order, and a reactivation is the same
    phase run again over the same frozen plan. Nothing here is a second code path.
    """

    def _two_level_job(self, env):
        job = _create_job(
            env,
            plan_doc=_plan_doc(
                resources=(("db", "nodes", "res-p"), ("app", "pipelines", "res-app")),
                levels=[["db"], ["app"]],
            ),
            resources=("db", "app"),
        )
        _invoke(env, "plan", job)
        return env["repo"].get_job(TENANT, job.job_id)

    def _refused(self, env, *, code="PIPE_020", message="binding 'slack' lacks chat:write"):
        """One created resource whose activation the destination refused."""
        job = self._two_level_job(env)
        _invoke(env, "create", job, resource_logical_id="app")
        job = env["repo"].get_job(TENANT, job.job_id)
        env["destinations"].activate_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code=code, message=message
        )
        _invoke(env, "activate", job, resource_logical_id="app")
        return env["repo"].get_job(TENANT, job.job_id)

    def test_an_inactive_resource_is_activated_again_when_the_cause_is_fixed(self, task_env):
        job = self._refused(task_env)
        assert job.resource_states["app"]["create_status"] == CreateStatus.CREATED_INACTIVE.value

        # The scope is granted / the destination unblocked, and the phase runs again.
        task_env["destinations"].activate_outcomes.pop("app")
        result = _invoke(task_env, "activate", job, resource_logical_id="app")

        assert result["create_status"] == CreateStatus.CREATED.value
        assert result["reactivated"] is True
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["create_status"] == CreateStatus.CREATED.value
        assert entry["activated"] is True

    def test_the_recovered_row_drops_the_refusal_it_recovered_from(self, task_env):
        # Otherwise a live resource keeps a caption describing a problem it no longer
        # has — and the row is the only place the user reads either fact.
        job = self._refused(task_env)
        assert task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]["error_code"]

        task_env["destinations"].activate_outcomes.pop("app")
        _invoke(task_env, "activate", job, resource_logical_id="app")

        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert "error_code" not in entry
        assert "error_message" not in entry

    def test_a_second_refusal_records_the_new_reason_and_stays_inactive(self, task_env):
        job = self._refused(task_env)
        task_env["destinations"].activate_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PIPE_021", message="still not allowed"
        )
        result = _invoke(task_env, "activate", job, resource_logical_id="app")

        assert result["create_status"] == CreateStatus.CREATED_INACTIVE.value
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["error_code"] == "PIPE_021"
        assert entry["error_message"] == "still not allowed"

    def test_the_runtime_resource_id_is_preserved_across_the_recovery(self, task_env):
        # The whole value of recovering in place: the resource that becomes live is the
        # one the import created, not a second copy.
        job = self._refused(task_env)
        created_id = job.resource_states["app"]["runtime_resource_id"]
        assert created_id

        task_env["destinations"].activate_outcomes.pop("app")
        _invoke(task_env, "activate", job, resource_logical_id="app")

        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["runtime_resource_id"] == created_id
        assert [c["runtime_resource_id"] for c in task_env["destinations"].activates] == [
            created_id,
            created_id,
        ]

    def test_an_already_activated_row_is_still_refused(self, task_env):
        # The double-publish guard is untouched by admitting inactive rows: a schema
        # refuses a re-published version as immutable and a prompt mints another one.
        job = self._two_level_job(task_env)
        _invoke(task_env, "create", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "activate", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)

        result = _invoke(task_env, "activate", job, resource_logical_id="app")
        assert result["skipped_because"] == "already_activated"
        assert len(task_env["destinations"].activates) == 1

    def test_a_failed_row_is_still_never_activated(self, task_env):
        job = self._two_level_job(task_env)
        task_env["destinations"].create_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PIPE_009", message="no"
        )
        _invoke(task_env, "create", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)

        result = _invoke(task_env, "activate", job, resource_logical_id="app")
        assert result["skipped_because"] == "not_created"
        assert task_env["destinations"].activates == []

    def test_a_never_attempted_row_is_still_never_activated(self, task_env):
        job = self._two_level_job(task_env)
        result = _invoke(task_env, "activate", job, resource_logical_id="app")
        assert result["skipped_because"] == "not_created"
        assert task_env["destinations"].activates == []

    def test_the_recovered_job_finalizes_back_to_completed(self, task_env):
        # The fixpoint, end to end: reopening a completed job to activate its inactive
        # row settles it back to `completed` rather than relabelling it.
        job = self._refused(task_env)
        assert _invoke(task_env, "finalize", job)["state"] == JobState.COMPLETED.value

        job = task_env["repo"].get_job(TENANT, job.job_id)
        reopened = task_env["repo"].transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=JobState.COMPLETED.value,
            to_state=JobState.IN_PROGRESS.value,
            expected_version=job.version,
        )
        task_env["destinations"].activate_outcomes.pop("app")
        _invoke(task_env, "activate", reopened, resource_logical_id="app")

        job = task_env["repo"].get_job(TENANT, job.job_id)
        assert _invoke(task_env, "finalize", job)["state"] == JobState.COMPLETED.value


class TestAReactivationTouchesOnlyInactiveRows:
    """The blast radius of a reactivation.

    A reactivation that correctly recovered a stranded prompt *also* re-attempted the
    already-published schema beside it, was refused as immutable (`SCHEMA-006`), and
    recorded a healthy resource as `created_inactive`. The row was `created` with no
    `activated` flag — live at the destination, silent about it on the record — which the
    wider "created or created_inactive, not yet flagged" rule reads as needing activation.

    So a reactivate run admits ONLY `created_inactive`: exactly the set
    `reactivate_candidates` used to decide the action was available in the first place.
    """

    def _two_level_job(self, env):
        job = _create_job(
            env,
            plan_doc=_plan_doc(
                resources=(("db", "nodes", "res-p"), ("app", "pipelines", "res-app")),
                levels=[["db"], ["app"]],
            ),
            resources=("db", "app"),
        )
        _invoke(env, "plan", job)
        return env["repo"].get_job(TENANT, job.job_id)

    def _created_without_the_flag(self, env):
        """A row that is live at the destination but whose record does not say so.

        The shape the live failure had: created, no error, `activated` never written —
        a lost flag write, or a row created by an older deployment.
        """
        job = self._two_level_job(env)
        _invoke(env, "create", job, resource_logical_id="app")
        return env["repo"].get_job(TENANT, job.job_id)

    def test_a_reactivation_leaves_a_created_row_alone(self, task_env):
        job = self._created_without_the_flag(task_env)
        assert job.resource_states["app"]["create_status"] == CreateStatus.CREATED.value

        result = _invoke(task_env, "activate", job, resource_logical_id="app", mode="reactivate")

        assert result["skipped_because"] == "not_created"
        # The destination was never called, so it could not refuse and could not
        # downgrade the row.
        assert task_env["destinations"].activates == []
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["create_status"] == CreateStatus.CREATED.value
        assert "error_code" not in entry or not entry["error_code"]

    def test_a_reactivation_still_recovers_an_inactive_row(self, task_env):
        job = self._created_without_the_flag(task_env)
        task_env["destinations"].activate_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PIPE_020", message="scopes"
        )
        _invoke(task_env, "activate", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        assert job.resource_states["app"]["create_status"] == CreateStatus.CREATED_INACTIVE.value

        task_env["destinations"].activate_outcomes.pop("app")
        result = _invoke(task_env, "activate", job, resource_logical_id="app", mode="reactivate")

        assert result["create_status"] == CreateStatus.CREATED.value
        assert result["reactivated"] is True

    def test_an_import_run_still_activates_a_created_row(self, task_env):
        # The wider rule is right on a first run: nothing has been activated yet, and a
        # `created` row with no flag is precisely what needs activating.
        job = self._created_without_the_flag(task_env)
        result = _invoke(task_env, "activate", job, resource_logical_id="app")
        assert result["create_status"] == CreateStatus.CREATED.value
        assert result.get("skipped_because") is None
        assert [c["resource_logical_id"] for c in task_env["destinations"].activates] == ["app"]

    def test_the_default_mode_is_the_import_rule(self, task_env):
        # An execution started before `mode` existed carries none, and must behave as it
        # did before rather than silently becoming a no-op.
        job = self._created_without_the_flag(task_env)
        result = _invoke(task_env, "activate", job, resource_logical_id="app")
        assert result.get("skipped_because") is None

    def test_a_reactivation_never_reaches_a_failed_row(self, task_env):
        job = self._two_level_job(task_env)
        task_env["destinations"].create_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PIPE_009", message="no"
        )
        _invoke(task_env, "create", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)

        result = _invoke(task_env, "activate", job, resource_logical_id="app", mode="reactivate")
        assert result["skipped_because"] == "not_created"
        assert task_env["destinations"].activates == []


class TestScopeGapBlocksActivation:
    """Selecting an under-scoped integration never activates."""

    UNDER_SCOPED = {"app:nodes.notify::slack": "int-1"}

    @staticmethod
    def _scoped_binding(**overrides):
        return _binding_decl(
            logical_node_ref="app:nodes.notify",
            required_scopes=["chat:write", "files:read"],
            **overrides,
        )

    def _created(self, env, *, bindings, plan_bindings):
        job = _create_job(env, plan_doc=_plan_doc(bindings=plan_bindings), bindings=bindings)
        _invoke(env, "plan", job)
        job = env["repo"].get_job(TENANT, job.job_id)
        _invoke(env, "create", job, resource_logical_id="app")
        return env["repo"].get_job(TENANT, job.job_id)

    def test_an_unknown_gap_does_not_block_activation(self, task_env):
        """ "Unknown" is not "insufficient", and the difference matters here.

        The task resolves against the job record alone — it does not read the tenant's
        integrations — so it cannot see an integration's granted scopes and reports no
        gap. Activation therefore proceeds. Treating unknown as a gap would leave every
        resource with a scoped requirement permanently inactive, which is the failure this
        asserts against.
        """
        job = self._created(
            task_env,
            bindings=self.UNDER_SCOPED,
            plan_bindings=[self._scoped_binding()],
        )
        _invoke(task_env, "activate", job, resource_logical_id="app")
        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["create_status"] == CreateStatus.CREATED.value

    def test_the_destination_is_not_asked_when_the_gap_is_known(self, task_env, monkeypatch):
        # Decided *before* the destination is called: asking it to activate and hoping it
        # refuses would depend on every destination checking scopes, and on all of them
        # reporting the refusal the same way.
        import templates.workers.import_task.handler as task

        job = self._created(
            task_env, bindings=self.UNDER_SCOPED, plan_bindings=[self._scoped_binding()]
        )
        monkeypatch.setattr(task, "_activation_scope_gap", lambda *_a, **_k: ("files:read",))
        before = len(task_env["destinations"].activates)
        _invoke(task_env, "activate", job, resource_logical_id="app")

        entry = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert entry["create_status"] == CreateStatus.CREATED_INACTIVE.value
        assert "files:read" in entry["error_message"]
        assert entry["error_code"] == "TEMPLATE-014"
        # The resource exists — its id must survive.
        assert entry["runtime_resource_id"] == "rt-1"
        # And the destination was never asked.
        assert len(task_env["destinations"].activates) == before

    def test_the_job_still_resolves_completed(self, task_env, monkeypatch):
        # `created_inactive` is a **resource** status and never a job outcome.
        # Reading "all activated" as the completion condition would make an ordinary
        # scope shortfall produce a rollback-eligible job.
        import templates.workers.import_task.handler as task

        job = self._created(
            task_env, bindings=self.UNDER_SCOPED, plan_bindings=[self._scoped_binding()]
        )
        monkeypatch.setattr(task, "_activation_scope_gap", lambda *_a, **_k: ("files:read",))
        _invoke(task_env, "activate", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        result = _invoke(task_env, "finalize", job)
        assert result["state"] == JobState.COMPLETED.value

    def test_a_sibling_resource_is_not_held_back(self, task_env):
        # A package's requirements span several graphs; one node's under-scoped credential
        # must not block a sibling that is perfectly configured.
        import templates.workers.import_task.handler as task

        job = _create_job(
            task_env,
            plan_doc=_plan_doc(
                resources=(("app", "pipelines", "res-app"), ("other", "pipelines", "res-other")),
                bindings=[self._scoped_binding()],
            ),
            resources=("app", "other"),
            bindings=self.UNDER_SCOPED,
        )
        gap = task._activation_scope_gap(task_env["repo"].get_job(TENANT, job.job_id), "other")
        assert gap == ()


class TestADependencyThatFailed:
    """A resource whose declared dependency failed is not a broken manifest.

    Both causes of an unresolvable reference used to record `TEMPLATE-004` — "The
    template's manifest is not valid" — with the instruction to "Declare a
    `depends_on`/`references` dependency on each so it is created first, or correct the
    logical id". For a cascade that is wrong twice over: the dependency *was* declared and
    ordered first, and nothing in the manifest needs changing.

    A `sports-review-suite` re-import failed its prompt on a
    tenant-unique name collision; the pipeline consuming that prompt was then reported as
    a manifest fault, and the frozen plan for that same job held
    `pipeline.review.main dependsOn ['prompt.review.system', 'schema.review.output']` at
    level 2 against the prompt's level 1. The package was correct and was blamed anyway.
    """

    def _job_with_a_referencing_pipeline(self, task_env):
        plan_doc = _plan_doc(
            resources=(
                ("prompt.review", "prompts", "res-md"),
                # `res-ref`'s body carries `{{ref:prompt.review}}`.
                ("pipeline.main", "pipelines", "res-ref"),
            ),
            levels=[["prompt.review"], ["pipeline.main"]],
        )
        job = _create_job(
            task_env,
            plan_doc=plan_doc,
            resources=("prompt.review", "pipeline.main"),
        )
        _invoke(task_env, "plan", job)
        return task_env["repo"].get_job(TENANT, job.job_id)

    def _fail_the_prompt(self, task_env, job):
        task_env["destinations"].create_outcomes["prompt.review"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value,
            code="PROMPTS-001",
            message="A prompt named 'Review System Prompt' already exists in this tenant",
        )
        _invoke(task_env, "create", job, resource_logical_id="prompt.review")
        return task_env["repo"].get_job(TENANT, job.job_id)

    def test_the_consumer_is_not_blamed_for_the_manifest(self, task_env):
        job = self._fail_the_prompt(task_env, self._job_with_a_referencing_pipeline(task_env))
        _invoke(task_env, "create", job, resource_logical_id="pipeline.main")
        row = task_env["repo"].get_job(TENANT, job.job_id).resource_states["pipeline.main"]
        assert row["error_code"] == "TEMPLATE-027"
        assert row["error_code"] != "TEMPLATE-004"

    def test_it_names_the_dependency_that_failed(self, task_env):
        job = self._fail_the_prompt(task_env, self._job_with_a_referencing_pipeline(task_env))
        _invoke(task_env, "create", job, resource_logical_id="pipeline.main")
        row = task_env["repo"].get_job(TENANT, job.job_id).resource_states["pipeline.main"]
        assert "prompt.review" in row["error_message"]

    def test_it_does_not_tell_the_user_to_edit_a_correct_manifest(self, task_env):
        job = self._fail_the_prompt(task_env, self._job_with_a_referencing_pipeline(task_env))
        _invoke(task_env, "create", job, resource_logical_id="pipeline.main")
        row = task_env["repo"].get_job(TENANT, job.job_id).resource_states["pipeline.main"]
        assert "depends_on" not in row["error_message"]
        assert "correct the logical id" not in row["error_message"]

    def test_it_is_skipped_rather_than_failed(self, task_env):
        # `skipped`, so the counts distinguish "this broke" from "this never got a turn".
        job = self._fail_the_prompt(task_env, self._job_with_a_referencing_pipeline(task_env))
        _invoke(task_env, "create", job, resource_logical_id="pipeline.main")
        row = task_env["repo"].get_job(TENANT, job.job_id).resource_states["pipeline.main"]
        assert row["create_status"] == CreateStatus.SKIPPED.value

    def test_it_never_reached_the_destination(self, task_env):
        job = self._fail_the_prompt(task_env, self._job_with_a_referencing_pipeline(task_env))
        before = [c["resource_logical_id"] for c in task_env["destinations"].creates]
        _invoke(task_env, "create", job, resource_logical_id="pipeline.main")
        after = [c["resource_logical_id"] for c in task_env["destinations"].creates]
        assert after == before, "a resource with no id to substitute must not be created"

    def test_it_is_not_marked_possibly_created(self, task_env):
        # It certainly does not exist, so a retry must be free to attempt it.
        job = self._fail_the_prompt(task_env, self._job_with_a_referencing_pipeline(task_env))
        _invoke(task_env, "create", job, resource_logical_id="pipeline.main")
        row = task_env["repo"].get_job(TENANT, job.job_id).resource_states["pipeline.main"]
        assert row.get("possibly_created") is not True

    def test_a_retry_would_attempt_it_again(self, task_env):
        from domain.import_state import retry_candidates

        job = self._fail_the_prompt(task_env, self._job_with_a_referencing_pipeline(task_env))
        _invoke(task_env, "create", job, resource_logical_id="pipeline.main")
        states = task_env["repo"].get_job(TENANT, job.job_id).resource_states
        assert "pipeline.main" in retry_candidates(states)

    def test_the_job_still_reports_partial_failure(self, task_env):
        # The gentler per-row status must not soften the job's own verdict: something did
        # fail, and a caller polling the state has to see that.
        job = self._fail_the_prompt(task_env, self._job_with_a_referencing_pipeline(task_env))
        _invoke(task_env, "create", job, resource_logical_id="pipeline.main")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        assert _invoke(task_env, "finalize", job)["state"] in {
            JobState.FAILED.value,
            JobState.PARTIAL_FAILED.value,
        }

    def test_an_undeclared_dependency_is_still_a_manifest_fault(self, task_env):
        # The other cause, unchanged: the pipeline references a prompt the package does
        # not declare at all. That IS the author's problem and keeps its instruction.
        plan_doc = _plan_doc(
            resources=(("pipeline.main", "pipelines", "res-ref"),),
            levels=[["pipeline.main"]],
        )
        job = _create_job(task_env, plan_doc=plan_doc, resources=("pipeline.main",))
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="pipeline.main")
        row = task_env["repo"].get_job(TENANT, job.job_id).resource_states["pipeline.main"]
        assert row["error_code"] == "TEMPLATE-004"
        assert row["create_status"] == CreateStatus.FAILED.value
        assert "depends_on" in row["error_message"]


class TestSnapshotIntegrityIsVerified:
    """Immutability is *verified* at consumption, not assumed.

    ``_build_create_body``'s docstring claimed this check for a long time and the code
    never performed it: ``checksum_sha256`` was read from the catalog row and never
    compared to anything. Verification matters most to the update planner, whose base
    reconstruction replays this same rendering against an older release — an
    unverified base does not fail visibly, it produces confident wrong answers about
    which side changed a field.

    Prerequisite 4
    """

    def test_a_correct_checksum_lets_the_create_proceed(self, task_env):
        """The happy path has to prove verification PASSES over the real artifact.

        Otherwise a check that rejected everything would look identical to one that
        worked — which is how the un-implemented version went unnoticed.
        """
        job = _create_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        row = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert row["create_status"] == CreateStatus.CREATED.value

    def test_a_disagreeing_checksum_fails_the_resource_before_any_destination_call(self, task_env):
        task_env["catalog"].records[("res-app", "2.0.0")].checksum_sha256 = "0" * 64
        job = _create_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")

        row = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert row["create_status"] == CreateStatus.FAILED.value
        # Nothing was sent anywhere — that is the whole point of verifying first.
        assert task_env["destinations"].creates == []

    def test_it_is_not_reported_as_a_destination_refusal(self, task_env):
        """TEMPLATE-030, not TEMPLATE-017.

        The two say opposite things about where the fault is. A destination refusal
        means someone can change the content or the tenant's state; this means the
        artifact store and the catalog row disagree about what a published release
        contains, so no author edit and no retry helps and the remedy is an
        operator's.
        """
        task_env["catalog"].records[("res-app", "2.0.0")].checksum_sha256 = "0" * 64
        job = _create_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")

        row = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert row["error_code"] == "TEMPLATE-030"
        assert "checksum" in row["error_message"]

    def test_a_release_with_no_recorded_checksum_still_imports(self, task_env):
        """No attestation is honest; a failing one is not.

        Refusing releases seeded before the field existed would make previously
        working content unimportable in order to enforce a check there is no data for.
        """
        task_env["catalog"].records[("res-app", "2.0.0")].checksum_sha256 = None
        job = _create_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        row = task_env["repo"].get_job(TENANT, job.job_id).resource_states["app"]
        assert row["create_status"] == CreateStatus.CREATED.value


# ---------------------------------------------------------------------------
# Update execution — the same machine, a different verb per resource
# ---------------------------------------------------------------------------


def _update_plan_row(**over):
    row = {
        "resource_logical_id": "app",
        "kind": "pipeline",
        "destination": "pipelines",
        "disposition": "update",
        "runtime_resource_id": "rt-1",
        "variant": None,
        "from_version": "2.0.0",
        "to_version": "2.0.0",
        "source_resource_id": "res-app",
        "update_verb": "patch_and_redeploy",
        "reversible": True,
        "template_changes": [{"path": "configuration.settings.timeout", "before": 30, "after": 60}],
        "tenant_drift": [],
        "conflicts": [],
        "unobservable": [],
        "precondition": {"revision": 1, "revision_field": "editRevision"},
        "reason": "",
        "level": 0,
        "depends_on": [],
    }
    row.update(over)
    return row


def _create_update_job(env, *, rows=None, choices=None):
    from templates.domain.import_job import RunParameters, UpdateParameters
    from templates.domain.import_state import JobKind

    plan_rows = list(rows or [_update_plan_row()])
    update_plan = {
        "from_entry": {"plane": "package", "entry_id": "pkg-1", "version": "1.0.0"},
        "to_version": "2.0.0",
        "source_job_id": "src-1",
        "resources": plan_rows,
        "levels": [[row["resource_logical_id"] for row in plan_rows]],
        "conflicted": [
            row["resource_logical_id"] for row in plan_rows if row["disposition"] == "conflict"
        ],
        "refused": [],
        "orphaned": [],
        "warnings": [],
    }
    return env["repo"].create_job(
        tenant_id=TENANT,
        kind=JobKind.UPDATE.value,
        run_parameters=RunParameters(
            entry={"plane": "package", "entry_id": "pkg-1", "version": "2.0.0"},
            variables={"pipeline_name": "demo"},
            bindings={},
            plan=_plan_doc(),
            actor_permissions=["pipelines:update"],
            update=UpdateParameters(
                source_job_id="src-1",
                from_version="1.0.0",
                to_version="2.0.0",
                choices=dict(choices or {}),
                plan=update_plan,
            ),
        ),
        resource_states={
            row["resource_logical_id"]: {
                "create_status": "pending",
                "rollback_status": "none",
                "update_status": "pending",
                "runtime_resource_id": row["runtime_resource_id"],
                "possibly_created": False,
                "activated": False,
                "error_code": None,
                "error_message": None,
            }
            for row in plan_rows
        },
        performed_by="u-1",
    )


def _row_of(env, job_id, logical_id="app"):
    return env["repo"].get_job(TENANT, job_id).resource_states[logical_id]


class TestUpdateExecution:
    """One task, dispatched on the frozen plan's disposition.

    Nothing new is orchestrated: the update runs through the import machine unchanged,
    because it has the same dependency-ordering problem for the same reason — a prompt
    that pins a schema must be updated after it.
    """

    def test_an_update_patches_the_existing_resource_and_keeps_its_id(self, task_env):
        """The entire point: the tenant's resource, not a second copy."""
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")

        assert task_env["destinations"].creates == []
        assert task_env["destinations"].updates[0]["runtime_resource_id"] == "rt-1"
        row = _row_of(task_env, job.job_id)
        assert row["update_status"] == "updated"
        assert row["runtime_resource_id"] == "rt-1"

    def test_the_creation_record_is_not_overwritten(self, task_env):
        """The design freezes ``create_status`` so the creation record stays true.

        An update writing into it would destroy the record of how the resource came
        into existence — the exact bug the third axis exists to prevent.
        """
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert _row_of(task_env, job.job_id)["create_status"] == "pending"

    def test_a_pipeline_is_redeployed_after_the_patch(self, task_env):
        """A patched pipeline is a new *version*; the live graph changes on deploy.

        Skipping it would report an update that had not happened.
        """
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert task_env["destinations"].update_activates[0]["runtime_resource_id"] == "rt-1"

    def test_a_schema_publishes_the_version_the_update_minted(self, task_env):
        """Not the literal 1.0.0 the create path publishes — that number is the
        destination's own decision and only exists in the update response."""
        job = _create_update_job(
            task_env,
            rows=[
                _update_plan_row(
                    resource_logical_id="schema.out",
                    kind="schema",
                    destination="schemas",
                    variant="asset-schemas",
                    source_resource_id="res-schema",
                    runtime_resource_id="sc-1",
                )
            ],
        )
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="schema.out")
        assert task_env["destinations"].update_activates[0]["minted_version"] == "1.1.0"

    def test_an_unchanged_resource_makes_no_destination_call(self, task_env):
        job = _create_update_job(task_env, rows=[_update_plan_row(disposition="unchanged")])
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert task_env["destinations"].updates == []
        assert _row_of(task_env, job.job_id)["update_status"] == "unchanged"

    def test_a_resource_dropped_from_the_template_is_left_running(self, task_env):
        """**Never deleted**. Reported, and its lineage marked orphaned."""
        job = _create_update_job(
            task_env, rows=[_update_plan_row(disposition="removed_from_template")]
        )
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert task_env["destinations"].deletes == []
        assert _row_of(task_env, job.job_id)["update_status"] == "orphaned"

    def test_keep_mine_skips_without_touching_the_destination(self, task_env):
        job = _create_update_job(
            task_env,
            rows=[_update_plan_row(disposition="conflict")],
            choices={"app": "keep_mine"},
        )
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert task_env["destinations"].updates == []
        assert _row_of(task_env, job.job_id)["update_status"] == "skipped_kept_mine"


class TestUpdatePreconditions:
    """A precondition failure is **not** a transient.

    It means a tenant edit arrived between the preview and the run. Retrying would apply
    a diff computed against a base that no longer describes the resource, silently
    discarding that edit — the most destructive mistake available in this path.
    """

    def test_a_moved_revision_counter_stops_the_update(self, task_env):
        task_env["destinations"].observed["rt-1"] = {
            "updatedAt": "2026-05-01T00:00:00Z",
            "editRevision": 4,
        }
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")

        assert task_env["destinations"].updates == []
        row = _row_of(task_env, job.job_id)
        assert row["update_status"] == "conflict"
        assert "changed in this tenant" in row["error_message"]

    def test_the_refusal_tells_the_user_to_re_preview_not_to_retry(self, task_env):
        task_env["destinations"].observed["rt-1"] = {"editRevision": 9}
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert "Preview the update again" in _row_of(task_env, job.job_id)["error_message"]

    def test_a_conflicted_row_is_excluded_from_retry(self, task_env):
        from templates.domain.import_state import update_retry_candidates

        task_env["destinations"].observed["rt-1"] = {"editRevision": 9}
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        states = task_env["repo"].get_job(TENANT, job.job_id).resource_states
        assert update_retry_candidates(states) == ()

    def test_an_unchanged_counter_lets_the_update_proceed(self, task_env):
        task_env["destinations"].observed["rt-1"] = {
            "updatedAt": "2099-01-01T00:00:00Z",
            "editRevision": 1,
        }
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert _row_of(task_env, job.job_id)["update_status"] == "updated"

    def test_the_timestamp_is_not_consulted_when_the_counter_answers(self, task_env):
        """``updatedAt`` moves for writes that are *ours* — the pipelines service
        finishes deploying ~31s after the import's state machine has finished. Trusting
        it over a matching counter would refuse every pipeline update."""
        task_env["destinations"].observed["rt-1"] = {
            "updatedAt": "2030-01-01T00:00:00Z",  # nothing like the recorded value
            "editRevision": 1,
        }
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert _row_of(task_env, job.job_id)["update_status"] == "updated"

    def test_a_resource_the_destination_cannot_return_is_refused(self, task_env):
        """ "We could not look" is not "nothing changed"."""
        task_env["destinations"].observed["rt-1"] = None
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert _row_of(task_env, job.job_id)["update_status"] == "refused"
        assert task_env["destinations"].updates == []

    def test_a_destination_precondition_failure_is_recorded_as_a_conflict(self, task_env):
        task_env["destinations"].update_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.PRECONDITION_FAILED.value,
            code="http_412",
            message="ETag mismatch",
        )
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert _row_of(task_env, job.job_id)["update_status"] == "conflict"

    def test_a_resource_the_tenant_deleted_is_refused_not_recreated(self, task_env):
        task_env["destinations"].update_outcomes["app"] = DestinationOutcome(
            kind=OutcomeKind.GONE.value, code="not_found"
        )
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert _row_of(task_env, job.job_id)["update_status"] == "refused"
        assert task_env["destinations"].creates == []


class TestIrreversibleUpdatesSnapshotFirst:
    """The agent problem.

    ``PATCH /agents/{id}`` has no version axis, so the pre-update state is gone.
    "We changed your agent and cannot undo it" is not an acceptable outcome of clicking a
    chip, so the fields the update will touch are copied onto the job first.
    """

    def _agent_job(self, task_env):
        return _create_update_job(
            task_env,
            rows=[
                _update_plan_row(
                    resource_logical_id="agent.a",
                    kind="agent",
                    destination="agents",
                    source_resource_id="res-agent",
                    runtime_resource_id="ag-1",
                    reversible=False,
                    update_verb="patch_in_place",
                    template_changes=[{"path": "instructions", "before": "old", "after": "new"}],
                    precondition={},
                )
            ],
        )

    def test_the_touched_fields_are_snapshotted_before_the_patch(self, task_env):
        task_env["destinations"].observed["ag-1"] = {
            "data": {"agentId": "ag-1", "instructions": "the tenant's own wording"}
        }
        job = self._agent_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="agent.a")

        stored = task_env["repo"].get_job(TENANT, job.job_id).run_parameters.update
        assert stored.pre_update_snapshots["agent.a"] == {
            "instructions": "the tenant's own wording"
        }

    def test_only_the_touched_fields_are_stored(self, task_env):
        """Bounded on purpose: this is tenant content in a job record, and the smallest
        sufficient copy is the only defensible amount."""
        task_env["destinations"].observed["ag-1"] = {
            "data": {
                "agentId": "ag-1",
                "instructions": "mine",
                "modelId": "m-1",
                "description": "not touched",
            }
        }
        job = self._agent_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="agent.a")
        stored = task_env["repo"].get_job(TENANT, job.job_id).run_parameters.update
        assert set(stored.pre_update_snapshots["agent.a"]) == {"instructions"}

    def test_a_reversible_update_stores_nothing(self, task_env):
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        stored = task_env["repo"].get_job(TENANT, job.job_id).run_parameters.update
        assert stored.pre_update_snapshots == {}

    def test_an_agent_republishes_and_re_points_the_default(self, task_env):
        """An agent update is a REPUBLISH, not an in-place patch. The
        worker publishes a new `AgentVersion` and then makes it the default — the
        second call — because `agents.post_update_activate` is now True. The default
        pointer is addressed with the version the publish minted.
        """
        task_env["destinations"].observed["ag-1"] = {"data": {"instructions": "mine"}}
        job = self._agent_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="agent.a")
        # The publish (update) landed and the default-version activation followed it,
        # carrying the version the update minted.
        assert [a["resource_logical_id"] for a in task_env["destinations"].update_activates] == [
            "agent.a"
        ]
        assert task_env["destinations"].update_activates[0]["minted_version"] == "1.1.0"


class TestUpdateParkAndFinalize:
    def test_an_unanswered_conflict_parks_rather_than_failing(self, task_env):
        """Parking is what lets the user answer it without redoing the whole update."""
        from templates.domain.import_state import JobState

        job = _create_update_job(task_env, rows=[_update_plan_row(disposition="conflict")])
        result = _invoke(task_env, "plan", job)
        assert result["parked"] is True
        assert result["state"] == JobState.AWAITING_CONFLICT_RESOLUTION.value
        assert result["unresolved_conflicts"] == ["app"]

    def test_an_answered_conflict_does_not_park(self, task_env):
        job = _create_update_job(
            task_env,
            rows=[_update_plan_row(disposition="conflict")],
            choices={"app": "keep_mine"},
        )
        assert _invoke(task_env, "plan", job)["parked"] is False

    def test_finalize_reads_the_update_axis_not_the_creation_axis(self, task_env):
        """`terminal_state_for` reads `create_status`, which an update's UPDATE rows
        never set — it would report a wholly successful update as `failed`."""
        from templates.domain.import_state import JobState

        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        result = _invoke(task_env, "finalize", job)
        assert result["state"] == JobState.COMPLETED.value

    def test_a_failed_row_beside_a_success_is_partial(self, task_env):
        from templates.domain.import_state import JobState

        task_env["destinations"].update_outcomes["b"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PIPE_009", message="input unconnected"
        )
        job = _create_update_job(
            task_env,
            rows=[
                _update_plan_row(),
                _update_plan_row(resource_logical_id="b", runtime_resource_id="rt-2"),
            ],
        )
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="b")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        assert _invoke(task_env, "finalize", job)["state"] == JobState.PARTIAL_FAILED.value

    def test_activation_is_not_run_again_as_a_separate_phase(self, task_env):
        """An update's activation is part of its own verb, because for a schema the
        publish route is addressed by the version the update just minted — a number that
        exists only in that response."""
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        job = task_env["repo"].get_job(TENANT, job.job_id)
        result = _invoke(task_env, "activate", job, resource_logical_id="app")
        assert result["skipped_because"] == "update_activation_is_part_of_the_update"
        assert task_env["destinations"].activates == []


class TestASuccessfulUpdateCarriesNoErrorCode:
    """A note is not a failure, and an error code is not a caption.

    Three resources that correctly
    did nothing were each stamped ``TEMPLATE-017 the target version changes nothing
    here``, because the writer derived the code from the presence of a *message*. To
    every surface, log filter and support conversation that reads as three failures.

    """

    def test_an_unchanged_row_has_no_error_code(self, task_env):
        job = _create_update_job(task_env, rows=[_update_plan_row(disposition="unchanged")])
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        row = _row_of(task_env, job.job_id)
        assert row["update_status"] == "unchanged"
        assert row.get("error_code") is None
        assert row.get("error_message") is None

    def test_an_orphaned_row_has_no_error_code(self, task_env):
        job = _create_update_job(
            task_env, rows=[_update_plan_row(disposition="removed_from_template")]
        )
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        row = _row_of(task_env, job.job_id)
        assert row["update_status"] == "orphaned"
        assert row.get("error_code") is None

    def test_keep_mine_has_no_error_code(self, task_env):
        """The safe choice must not be tinted as a problem."""
        job = _create_update_job(
            task_env,
            rows=[_update_plan_row(disposition="conflict")],
            choices={"app": "keep_mine"},
        )
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        row = _row_of(task_env, job.job_id)
        assert row["update_status"] == "skipped_kept_mine"
        assert row.get("error_code") is None

    def test_an_updated_row_clears_an_earlier_attempts_error(self, task_env):
        job = _create_update_job(task_env)
        task_env["repo"].set_resource_state(
            tenant_id=TENANT,
            job_id=job.job_id,
            resource_logical_id="app",
            update_status="failed",
            error_code="PIPE_009",
            error_message="input unconnected",
        )
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        row = _row_of(task_env, job.job_id)
        assert row["update_status"] == "updated"
        assert row.get("error_code") is None

    def test_a_row_that_did_not_do_the_approved_work_does_carry_a_code(self, task_env):
        """`conflict` and `refused` are the two that genuinely did not happen."""
        job = _create_update_job(task_env, rows=[_update_plan_row(disposition="refused")])
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        row = _row_of(task_env, job.job_id)
        assert row["update_status"] == "refused"
        assert row["error_code"] == "TEMPLATE-023"

    def test_the_update_body_is_narrowed_to_what_the_route_accepts(self, task_env):
        """The rendered body is the CREATE payload; the schema version route forbids
        extras. Live, this failed with `400 name: Extra inputs are not permitted`."""
        job = _create_update_job(
            task_env,
            rows=[
                _update_plan_row(
                    resource_logical_id="schema.out",
                    kind="schema",
                    destination="schemas",
                    variant="asset-schemas",
                    source_resource_id="res-schema",
                    runtime_resource_id="sc-1",
                )
            ],
        )
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="schema.out")
        sent = task_env["destinations"].updates[0]["body"]
        assert "name" not in sent
        assert "displayName" not in sent
        assert set(sent) <= {"fields", "composes", "relationship"}


class TestTheUpdateCarriesExistingFieldIdentities:
    """So an additive schema change publishes MINOR rather than MAJOR.

    Before this, adding one optional field to
    ``review-output-schema`` published **2.0.0**, because the Schema service matches
    fields by ``fieldId``, the template body carries only names, and every field
    therefore read as removed-and-re-added. A MAJOR means consumers pinned to the old
    major never receive the addition — so the update delivered nothing to the pipeline
    that reads the schema while announcing a breaking change that did not happen.

    """

    def _schema_job(self, task_env):
        return _create_update_job(
            task_env,
            rows=[
                _update_plan_row(
                    resource_logical_id="schema.out",
                    kind="schema",
                    destination="schemas",
                    variant="asset-schemas",
                    source_resource_id="res-schema",
                    runtime_resource_id="sc-1",
                    precondition={},
                )
            ],
        )

    def _run(self, task_env, job):
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="schema.out")
        return task_env["destinations"].updates[0]["body"]

    def test_an_existing_field_keeps_its_minted_id(self, task_env):
        task_env["artifacts"].bodies["k-schema-body"] = {
            "name": "reviewOutput",
            "fields": [{"name": "summary"}, {"name": "confidence"}],
        }
        _attest(task_env["catalog"], task_env["artifacts"])
        task_env["destinations"].identities = {"summary": "fld-1"}
        body = self._run(task_env, self._schema_job(task_env))
        assert body["fields"][0] == {"name": "summary", "fieldId": "fld-1"}

    def test_the_added_field_carries_no_id(self, task_env):
        """Which is what makes the destination read it as an addition."""
        task_env["artifacts"].bodies["k-schema-body"] = {
            "name": "reviewOutput",
            "fields": [{"name": "summary"}, {"name": "confidence"}],
        }
        _attest(task_env["catalog"], task_env["artifacts"])
        task_env["destinations"].identities = {"summary": "fld-1"}
        body = self._run(task_env, self._schema_job(task_env))
        assert body["fields"][1] == {"name": "confidence"}

    def test_the_identities_are_read_from_the_destination(self, task_env):
        _attest(task_env["catalog"], task_env["artifacts"])
        task_env["destinations"].identities = {"summary": "fld-1"}
        self._run(task_env, self._schema_job(task_env))
        assert task_env["destinations"].identity_reads == [("schemas", "sc-1")]

    def test_a_destination_that_needs_no_carry_reads_nothing(self, task_env):
        """One read per updated resource is not free, and the other three destinations
        diff by a key the template already carries."""
        job = _create_update_job(task_env)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert task_env["destinations"].identity_reads == []

    def test_an_unavailable_identity_read_still_updates(self, task_env):
        """Over-cautious, never destructive: the old major stays published."""
        _attest(task_env["catalog"], task_env["artifacts"])
        task_env["destinations"].identities = {}
        job = self._schema_job(task_env)
        self._run(task_env, job)
        assert _row_of(task_env, job.job_id, "schema.out")["update_status"] == "updated"


class TestResolvingAConflictActuallyApplies:
    """A conflict the user resolved is work to do, not a conflict.

    Without the resolved-conflict branch, `take_theirs` and `merge` were accepted at the
    route, validated against the frozen plan, audited — and then silently did nothing,
    because the settled-without-a-call map claimed the row and recorded it `conflict`.
    That is worse than refusing them: the job reports the resource as still conflicted
    while the user has been told their decision was taken.

    """

    _CONFLICT = {
        "path": "configuration.settings.timeout",
        "base": 30,
        "theirs": 300,
        "target": 60,
    }

    def _conflicted_job(self, task_env, choice):
        return _create_update_job(
            task_env,
            rows=[
                _update_plan_row(
                    disposition="conflict",
                    conflicts=[self._CONFLICT],
                    template_changes=[
                        {"path": "configuration.settings.timeout", "before": 30, "after": 60}
                    ],
                    precondition={},
                )
            ],
            choices={"app": choice},
        )

    def _run(self, task_env, job):
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        return job

    def test_take_theirs_reaches_the_destination(self, task_env):
        job = self._conflicted_job(task_env, "take_theirs")
        self._run(task_env, job)
        assert len(task_env["destinations"].updates) == 1
        assert _row_of(task_env, job.job_id)["update_status"] == "updated"

    def test_take_theirs_sends_the_template_version(self, task_env):
        """That is what the user chose — the tenant's edit is discarded knowingly."""
        task_env["artifacts"].bodies["k"] = {
            "nodes": [],
            "edges": [],
            "settings": {"timeout": 60},
        }
        _attest(task_env["catalog"], task_env["artifacts"])
        job = self._conflicted_job(task_env, "take_theirs")
        self._run(task_env, job)
        sent = task_env["destinations"].updates[0]["body"]
        assert sent["configuration"]["settings"]["timeout"] == 60

    def test_merge_keeps_the_tenants_value_on_the_colliding_field(self, task_env):
        """The one thing `merge` exists to do, and the one thing it must not get wrong.

        Before this, `merge` fell through to the plain update path and sent the full
        target — which is `take_theirs` by another name, silently discarding the edit the
        whole conflict policy exists to protect.
        """
        task_env["artifacts"].bodies["k"] = {
            "nodes": [],
            "edges": [],
            "settings": {"timeout": 60, "retry_attempts": 5},
        }
        _attest(task_env["catalog"], task_env["artifacts"])
        job = self._conflicted_job(task_env, "merge")
        self._run(task_env, job)
        sent = task_env["destinations"].updates[0]["body"]
        assert sent["configuration"]["settings"]["timeout"] == 300  # theirs, kept
        assert sent["configuration"]["settings"]["retry_attempts"] == 5  # author's, applied
        assert _row_of(task_env, job.job_id)["update_status"] == "updated"

    def test_an_unresolved_conflict_still_records_a_conflict(self, task_env):
        job = _create_update_job(
            task_env, rows=[_update_plan_row(disposition="conflict", precondition={})]
        )
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        # Parked, so nothing ran. Drive the row directly to prove the executor's own
        # branch rather than the park.
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert task_env["destinations"].updates == []
        assert _row_of(task_env, job.job_id)["update_status"] == "conflict"

    def test_a_refusal_is_not_resolvable_by_a_choice(self, task_env):
        """`refused` means the planner could not reason about it at all — the resource is
        gone, or its destination has no update route. No decision changes that."""
        job = _create_update_job(
            task_env,
            rows=[_update_plan_row(disposition="refused")],
            choices={"app": "take_theirs"},
        )
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        assert task_env["destinations"].updates == []
        assert _row_of(task_env, job.job_id)["update_status"] == "refused"

    def test_keep_mine_still_wins_over_the_update_path(self, task_env):
        job = self._conflicted_job(task_env, "keep_mine")
        self._run(task_env, job)
        assert task_env["destinations"].updates == []
        assert _row_of(task_env, job.job_id)["update_status"] == "skipped_kept_mine"

    def test_a_resolved_conflict_still_honours_the_precondition(self, task_env):
        """Resolving a conflict does not license overwriting an edit that arrived
        *after* the decision was made."""
        job = _create_update_job(
            task_env,
            rows=[
                _update_plan_row(
                    disposition="conflict",
                    conflicts=[self._CONFLICT],
                    precondition={"revision": 1, "revision_field": "editRevision"},
                )
            ],
            choices={"app": "take_theirs"},
        )
        task_env["destinations"].observed["rt-1"] = {"editRevision": 7}
        self._run(task_env, job)
        assert task_env["destinations"].updates == []
        assert _row_of(task_env, job.job_id)["update_status"] == "conflict"


class TestAnUpdateKeepsTheTenantsLayout:
    """Node positions are the tenant's (``domain.reconcile.is_layout_path``).

    The update body is the full template target, so before this every upgrade — a
    plain one, with no conflict — put each node back at the template's coordinates and
    silently undid whatever the tenant had arranged on the canvas.
    """

    _TARGET = {
        "nodes": [
            {"instanceId": "n_a", "nodeType": "t", "alias": "a", "position": {"x": 0, "y": 0}},
            {"instanceId": "n_b", "nodeType": "t", "alias": "b", "position": {"x": 280, "y": 0}},
            {"instanceId": "n_new", "nodeType": "t", "alias": "c", "position": {"x": 560, "y": 0}},
        ],
        "edges": [],
        "settings": {"timeout": 60},
    }

    def _theirs(self):
        return {
            "updatedAt": "2099-01-01T00:00:00.500000Z",
            "editRevision": 1,
            "configuration": {
                "nodes": [
                    {"instanceId": "n_a", "alias": "a", "position": {"x": 40, "y": 900}},
                    {"instanceId": "n_b", "alias": "b", "position": {"x": 400, "y": 900}},
                ],
                "edges": [],
                "settings": {"timeout": 30},
            },
        }

    def _sent_positions(self, task_env):
        sent = task_env["destinations"].updates[0]["body"]
        return {n["instanceId"]: n["position"] for n in sent["configuration"]["nodes"]}

    def _update(self, task_env, **row):
        task_env["artifacts"].bodies["k"] = json.loads(json.dumps(self._TARGET))
        _attest(task_env["catalog"], task_env["artifacts"])
        task_env["destinations"].observed["rt-1"] = self._theirs()
        job = _create_update_job(task_env, **row)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        return job

    def test_a_plain_update_keeps_every_node_the_tenant_moved(self, task_env):
        job = self._update(task_env)
        assert self._sent_positions(task_env) == {
            "n_a": {"x": 40, "y": 900},
            "n_b": {"x": 400, "y": 900},
            # Only the template has it, so it arrives where the template put it.
            "n_new": {"x": 560, "y": 0},
        }
        sent = task_env["destinations"].updates[0]["body"]
        assert sent["configuration"]["settings"]["timeout"] == 60  # the author's change
        assert _row_of(task_env, job.job_id)["update_status"] == "updated"

    def test_take_theirs_discards_the_tenants_content_but_not_its_layout(self, task_env):
        conflict = {
            "path": "configuration.settings.timeout",
            "base": 30,
            "theirs": 300,
            "target": 60,
        }
        self._update(
            task_env,
            rows=[_update_plan_row(disposition="conflict", conflicts=[conflict], precondition={})],
            choices={"app": "take_theirs"},
        )
        positions = self._sent_positions(task_env)
        assert positions["n_a"] == {"x": 40, "y": 900}
        assert positions["n_b"] == {"x": 400, "y": 900}


class TestTheMetadataHopRunsAfterTheVersionUpdate:
    """A block's mutable ATTRIBUTES have no version axis, so ordering is a safety property.

    `description` and `presentation` are overwritten in place by
    `PATCH /schemas/blocks/{id}`. The `schemas` destination is classified
    ``reversible`` because it version-bumps, and `_snapshot_touched_fields` records a
    pre-update copy only for destinations that are NOT reversible — so nothing captures
    the previous attribute values. Running the metadata hop BEFORE the version update
    therefore left a failed update with presentation already rewritten and no recorded
    way back: a partial change to a resource the system calls undoable.

    Ordering it after the update's failure arms means the attributes are touched only
    once the version half has landed, and before activation so the publish still carries
    the new presentation.
    """

    def _schema_row(self):
        return _update_plan_row(
            resource_logical_id="schema.out",
            kind="schema",
            destination="schemas",
            variant="asset-schemas",
            source_resource_id="res-schema",
            runtime_resource_id="sc-1",
        )

    def test_a_failed_version_update_never_touches_the_metadata(self, task_env):
        """The regression: no in-place attribute write behind a failed update."""
        task_env["destinations"].update_outcomes["schema.out"] = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="TEMPLATE-017", message="refused"
        )
        job = _create_update_job(task_env, rows=[self._schema_row()])
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="schema.out")

        assert task_env["destinations"].metadata_updates == [], (
            "the version update failed, so the block's unversioned attributes must be "
            "untouched — there is no snapshot to restore them from"
        )
        assert _row_of(task_env, job.job_id, "schema.out")["update_status"] == "failed"

    def _metadata_carrying_body(self, task_env):
        """Point the schema artifact at a body that actually carries the hop's keys.

        The default fixture body carries neither ``description`` nor ``presentation``,
        which is the no-op case asserted by
        ``test_a_body_carrying_no_metadata_keys_makes_no_metadata_call``. Reusing it for
        the ordering test meant the hop never ran at all, so the test named for the
        ordering could not observe it.
        """
        task_env["artifacts"].bodies["k-schema-body"] = json.dumps(
            {
                "name": "reviewOutput",
                "fields": [],
                "description": "A schema whose unversioned attributes the hop carries.",
                "presentation": {"icon": "sparkles", "color": "cyan"},
            }
        ).encode()
        _attest(task_env["catalog"], task_env["artifacts"])

    def test_a_successful_update_applies_metadata_before_activation(self, task_env):
        """Order matters the other way too: the publish must carry the NEW presentation."""
        self._metadata_carrying_body(task_env)
        job = _create_update_job(task_env, rows=[self._schema_row()])
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="schema.out")

        dests = task_env["destinations"]
        assert dests.metadata_updates, (
            "the hop did not run, so this test cannot be asserting anything about its "
            "position — the body has to carry description/presentation for it to fire"
        )
        # The ordered log, not three independent non-empty lists: the contract is the
        # SEQUENCE. Metadata after the update means a refused update cannot leave the
        # unversioned attributes rewritten with no snapshot to restore; metadata before
        # activation means the publish activation performs carries the NEW presentation.
        assert dests.calls == ["update", "update_metadata", "activate_after_update"], (
            f"expected update → metadata → activate, got {dests.calls}"
        )

    def test_a_merge_keeps_the_tenants_value_on_the_metadata_hop_too(self, task_env):
        """`merge` means "keep the tenant's value on every collided field".

        The decision was applied to `body` only, and `spec.update_body` narrows that to
        `update_body_fields` — for schemas `fields`/`relationship`/`keyPolicy`/
        `granularityPolicy`. `description` and `presentation` are not in it, so a conflict
        on either was a path `body` does not contain and `set_leaves` (correctly) skipped
        it. Those keys survive only on the full rendered body, which is what the hop sends,
        so the hop pushed the TEMPLATE's value over the tenant's kept one — inverting the
        merge contract for exactly the fields the hop owns.

        Before the hop existed the metadata half was dropped entirely, so no tenant edit
        could be lost this way; the hop is what made it reachable.
        """
        self._metadata_carrying_body(task_env)
        job = _create_update_job(
            task_env,
            rows=[
                _update_plan_row(
                    resource_logical_id="schema.out",
                    kind="schema",
                    destination="schemas",
                    variant="asset-schemas",
                    source_resource_id="res-schema",
                    runtime_resource_id="sc-1",
                    disposition="conflict",
                    conflicts=[
                        {
                            "path": "description",
                            "base": "the original",
                            "theirs": "the tenant's own wording",
                            "target": "A schema whose unversioned attributes the hop carries.",
                        }
                    ],
                    precondition={},
                )
            ],
            choices={"schema.out": "merge"},
        )
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="schema.out")

        dests = task_env["destinations"]
        assert dests.metadata_updates, "the hop must have run for this to prove anything"
        assert dests.metadata_updates[0]["body"]["description"] == "the tenant's own wording", (
            "the author chose merge, so the tenant's value had to survive the metadata hop"
        )

    def test_a_body_carrying_no_metadata_keys_makes_no_metadata_call(self, task_env):
        """The hop is a no-op unless the authored body actually carries its keys.

        `update_metadata` narrows the rendered body to ``metadata_body_fields``
        (``description``/``presentation``) and returns a no-op success when that is empty,
        so an update that changes only fields costs no extra request. This fixture's body
        carries neither, which is exactly that case — asserted so a future widening of
        `metadata_body_fields` cannot start issuing a request per resource unnoticed.

        The failure-reporting path is covered at the client level in
        ``tests/templates/infra/test_destinations.py``; forcing it here would require the
        harness to render a body it does not model.
        """
        job = _create_update_job(task_env, rows=[self._schema_row()])
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="schema.out")

        assert task_env["destinations"].metadata_updates == []
        row = _row_of(task_env, job.job_id, "schema.out")
        assert row["update_status"] == "updated"
        assert not row.get("error_message")


class TestUpgradeAdvancesTheBaseline:
    """An in-place upgrade must move the baseline past its own write, but never over a
    tenant edit.

    The create-path baseline is once-only, so without this the upgrade's PATCH (which
    bumps ``editRevision``) reads as a tenant edit forever and the next release keeps
    the resource as the tenant's own instead of removing it.
    """

    @staticmethod
    def _imported(task_env, *, revision=1, updated_at="2099-01-01T00:00:00.500000Z"):
        from templates.domain.lineage import ResourceLineage

        task_env["repo"].put_lineage(
            tenant_id=TENANT,
            rows=[
                ResourceLineage(
                    destination="pipelines",
                    runtime_resource_id="rt-1",
                    plane="package",
                    entry_id="pkg-1",
                    entry_version="1.0.0",
                    resource_logical_id="app",
                    job_id="src-1",
                )
            ],
        )
        task_env["repo"].record_destination_baseline(
            tenant_id=TENANT,
            destination="pipelines",
            runtime_resource_id="rt-1",
            observed_updated_at=updated_at,
            observed_revision=revision,
        )

    def _upgrade(self, task_env, *, rows=None, choices=None):
        job = _create_update_job(task_env, rows=rows, choices=choices)
        _invoke(task_env, "plan", job)
        job = task_env["repo"].get_job(TENANT, job.job_id)
        _invoke(task_env, "create", job, resource_logical_id="app")
        # What the destination reports after the upgrade's PATCH + redeploy.
        task_env["destinations"].observed["rt-1"] = {
            "updatedAt": "2099-02-01T00:00:00Z",
            "editRevision": 2,
        }
        _invoke(task_env, "finalize", task_env["repo"].get_job(TENANT, job.job_id))
        return task_env["repo"].get_lineage(
            TENANT, destination="pipelines", runtime_resource_id="rt-1"
        )

    def test_a_clean_upgrade_moves_the_baseline_to_its_own_write(self, task_env):
        self._imported(task_env)
        lineage = self._upgrade(task_env)
        assert lineage.destination_revision == 2
        assert lineage.destination_updated_at == "2099-02-01T00:00:00Z"

    def test_an_upgrade_that_preserved_tenant_drift_keeps_the_old_baseline(self, task_env):
        self._imported(task_env)
        drift = [{"path": "description", "before": "a", "after": "b", "kind": "changed"}]
        lineage = self._upgrade(task_env, rows=[_update_plan_row(tenant_drift=drift)])
        assert lineage.destination_revision == 1

    def test_an_upgrade_over_an_already_edited_resource_keeps_the_old_baseline(self, task_env):
        # The counter at preview (3) had already passed the import's (1): an edit the
        # governed-path diff may not show. Moving the baseline would make it deletable.
        self._imported(task_env)
        row = _update_plan_row(precondition={"revision": 3, "revision_field": "editRevision"})
        lineage = self._upgrade(task_env, rows=[row])
        assert lineage.destination_revision == 1

    def test_a_merged_conflict_keeps_the_old_baseline(self, task_env):
        self._imported(task_env)
        row = _update_plan_row(
            disposition="conflict",
            conflicts=[{"path": "description", "base": "a", "theirs": "b", "target": "c"}],
        )
        lineage = self._upgrade(task_env, rows=[row], choices={"app": "merge"})
        assert lineage.destination_revision == 1

# ruff: noqa: F811 — `task_env` is a fixture imported from the import-task suite
"""The import task against shared installed resources.

Exercises the per-resource dispatch with the real repositories on moto:

* ``create`` lands the shared record under the job's lease, with this installation as
  consumer, and finalize folds the installation record;
* ``adopt`` attaches to another installation's copy with no destination call;
* a second package that shares a resource adopts it instead of colliding;
* a taken identity is a refusal naming the holder, or ``possibly_created`` when an
  earlier attempt of the same create may have taken it;
* an uninstall releases: deletes what only it used, keeps what others still use.
"""

from __future__ import annotations

import pytest

from templates.domain.import_state import CreateStatus, JobKind, UpdateStatus
from templates.domain.installations import ConsumerRecord, RenderContext
from templates.infra.destinations import DestinationOutcome, OutcomeKind
from templates.infra.installation_effects import take_leases
from tests.templates.workers.test_import_task import (  # noqa: F401 — fixture re-export
    TENANT,
    _invoke,
    _plan_doc,
    task_env,
)


def _shared_plan(*rows, entry_id="pkg-a"):
    """A plan doc whose rows carry resolved actions, as the installation planner writes."""
    doc = _plan_doc(resources=tuple((lid, dest, src) for lid, dest, src, *_ in rows))
    doc["entry"] = {"plane": "package", "entry_id": entry_id, "version": "1.0.0"}
    doc["installation"] = f"package:{entry_id}"
    for row, (_lid, _dest, src, action, *rest) in zip(doc["resources"], rows, strict=True):
        row["action"] = action
        row["resource_key"] = f"pipeline:{src}"
        row["pinned_version"] = "2.0.0"
        if rest:
            row["runtime_resource_id"] = rest[0]
            row["new_consumer"] = True
    return doc


def _job(env, plan_doc, *, entry_id="pkg-a", kind="import", update=None, variables=None):
    from templates.domain.import_job import RunParameters, UpdateParameters

    return env["repo"].create_job(
        tenant_id=TENANT,
        kind=kind,
        run_parameters=RunParameters(
            entry={"plane": "package", "entry_id": entry_id, "version": "1.0.0"},
            variables=variables if variables is not None else {"pipeline_name": "demo"},
            plan=plan_doc,
            actor_permissions=["pipelines:create"],
            update=UpdateParameters(**update) if update else None,
        ),
        resource_states={
            row["resource_logical_id"]: {
                "create_status": "pending",
                "rollback_status": "none",
                "update_status": "pending",
                "runtime_resource_id": None,
                "possibly_created": False,
                "activated": False,
                "error_code": None,
                "error_message": None,
            }
            for row in plan_doc["resources"]
        },
        performed_by="u-1",
    )


def _run(env, job):
    take_leases(
        env["installations"],
        tenant_id=TENANT,
        job_id=job.job_id,
        plan_doc=job.run_parameters.plan,
    )
    _invoke(env, "plan", job)
    for row in job.run_parameters.plan["resources"]:
        _invoke(
            env,
            "create",
            env["repo"].get_job(TENANT, job.job_id),
            resource_logical_id=row["resource_logical_id"],
        )
    _invoke(env, "finalize", env["repo"].get_job(TENANT, job.job_id))
    return env["repo"].get_job(TENANT, job.job_id)


class TestCreateLandsTheSharedRecord:
    def test_the_created_resource_is_live_with_this_installation_as_consumer(self, task_env):
        job = _job(task_env, _shared_plan(("app", "pipelines", "res-app", "create")))
        done = _run(task_env, job)
        assert done.resource_states["app"]["create_status"] == CreateStatus.CREATED.value

        record = task_env["installations"].get_resource(TENANT, "pipeline:res-app")
        assert record.state == "live"
        assert record.version == "2.0.0"
        assert record.runtime_resource_id == done.resource_states["app"]["runtime_resource_id"]
        assert set(record.consumers) == {"package:pkg-a"}
        assert record.lease_job_id is None
        # The render inputs travel with the resource, so an upgrade does not need the job.
        assert record.render.job_id == job.job_id
        assert record.render.variables == {"pipeline_name": "demo"}

    def test_finalize_writes_the_installation(self, task_env):
        job = _job(task_env, _shared_plan(("app", "pipelines", "res-app", "create")))
        done = _run(task_env, job)
        installation = task_env["installations"].get_installation(TENANT, "package", "pkg-a")
        assert installation.version == "1.0.0"
        assert installation.state == "installed"
        assert installation.resources == {"app": "pipeline:res-app"}
        assert installation.runtime_ids["app"] == done.resource_states["app"]["runtime_resource_id"]
        assert installation.to_api_response()["imported"] is True

    def test_a_fractional_variable_does_not_lose_the_shared_record(self, task_env):
        """The render inputs ride on the record, and a fractional value is a float.

        boto3 refuses a float outright. The refusal was swallowed as a failed ledger write,
        finalize then deleted the still-pending record, and the next upgrade planned the
        resource as new and collided with it (TEMPLATE-033), found on a dev account.
        """
        job = _job(
            task_env,
            _shared_plan(("app", "pipelines", "res-app", "create")),
            variables={"pipeline_name": "demo", "crop_fraction": 0.33},
        )
        done = _run(task_env, job)
        assert done.resource_states["app"]["create_status"] == CreateStatus.CREATED.value

        record = task_env["installations"].get_resource(TENANT, "pipeline:res-app")
        assert record is not None
        assert record.state == "live"
        assert set(record.consumers) == {"package:pkg-a"}
        assert record.render.variables["crop_fraction"] == 0.33
        installation = task_env["installations"].get_installation(TENANT, "package", "pkg-a")
        assert installation.resources == {"app": "pipeline:res-app"}

    def test_a_create_that_did_not_land_gives_its_lease_back(self, task_env):
        task_env["destinations"].default_create = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PIPE_014", message="no"
        )
        job = _job(task_env, _shared_plan(("app", "pipelines", "res-app", "create")))
        _run(task_env, job)
        # The pending record is gone, so the next install can create it.
        assert task_env["installations"].get_resource(TENANT, "pipeline:res-app") is None
        assert task_env["installations"].get_installation(TENANT, "package", "pkg-a") is None


class TestASecondPackageAdopts:
    def _install_a(self, env):
        return _run(env, _job(env, _shared_plan(("app", "pipelines", "res-app", "create"))))

    def test_it_adopts_without_a_destination_call(self, task_env):
        first = self._install_a(task_env)
        rid = first.resource_states["app"]["runtime_resource_id"]
        creates_before = len(task_env["destinations"].creates)

        second = _job(
            task_env,
            _shared_plan(("shared.app", "pipelines", "res-app", "adopt", rid), entry_id="pkg-b"),
            entry_id="pkg-b",
        )
        done = _run(task_env, second)

        assert len(task_env["destinations"].creates) == creates_before
        row = done.resource_states["shared.app"]
        assert row["create_status"] == CreateStatus.REUSED.value
        assert row["runtime_resource_id"] == rid
        assert row["activated"] is True
        assert "package:pkg-a" in (row.get("note") or "")
        record = task_env["installations"].get_resource(TENANT, "pipeline:res-app")
        assert set(record.consumers) == {"package:pkg-a", "package:pkg-b"}
        assert record.consumers["package:pkg-b"].logical_id == "shared.app"

    def test_an_adopt_of_a_copy_that_changed_since_the_preview_fails_that_row(self, task_env):
        first = self._install_a(task_env)
        rid = first.resource_states["app"]["runtime_resource_id"]
        task_env["installations"].table.update_item(
            Key={"PK": f"TENANT#{TENANT}", "SK": "IRES#pipeline:res-app"},
            UpdateExpression="SET version = :v",
            ExpressionAttributeValues={":v": "2.1.0"},
        )
        second = _job(
            task_env,
            _shared_plan(("shared.app", "pipelines", "res-app", "adopt", rid), entry_id="pkg-b"),
            entry_id="pkg-b",
        )
        done = _run(task_env, second)
        row = done.resource_states["shared.app"]
        assert row["create_status"] == CreateStatus.FAILED.value
        assert row["error_code"] == "TEMPLATE-034"


class TestAReImportThatOnlyAdopts:
    """A same-version re-import resolves every row to ``adopt`` and renders nothing.

    Its values must not become the installation's. The next upgrade renders its target
    from the installation's variables, and a re-import whose values changed nothing looks
    as if they were ignored — so an upgrade applying them later renamed and re-pointed a
    pipeline that no diff had shown changing.
    """

    def _install(self, env):
        return _run(env, _job(env, _shared_plan(("app", "pipelines", "res-app", "create"))))

    def _reimport(self, env, rid, variables):
        plan = _shared_plan(("app", "pipelines", "res-app", "adopt", rid))
        # The installation already consumes the copy: this job adds no consumer row.
        plan["resources"][0]["new_consumer"] = False
        return _run(env, _job(env, plan, variables=variables))

    def test_the_installation_keeps_the_values_its_resources_were_rendered_with(self, task_env):
        first = self._install(task_env)
        rid = first.resource_states["app"]["runtime_resource_id"]

        again = self._reimport(task_env, rid, {"pipeline_name": "renamed"})

        assert again.resource_states["app"]["create_status"] == CreateStatus.REUSED.value
        installation = task_env["installations"].get_installation(TENANT, "package", "pkg-a")
        assert installation.variables == {"pipeline_name": "demo"}
        # The job an upgrade names as its source is still the one that rendered.
        assert installation.installed_by == first.job_id
        assert installation.last_job_id == first.job_id
        # What the re-import did do — attach — is still folded in.
        assert installation.state == "installed"
        assert installation.resources == {"app": "pipeline:res-app"}
        assert installation.runtime_ids == {"app": rid}

    def test_the_shared_record_still_names_the_job_that_rendered_it(self, task_env):
        first = self._install(task_env)
        rid = first.resource_states["app"]["runtime_resource_id"]

        self._reimport(task_env, rid, {"pipeline_name": "renamed"})

        record = task_env["installations"].get_resource(TENANT, "pipeline:res-app")
        assert record.render.job_id == first.job_id
        assert record.render.variables == {"pipeline_name": "demo"}
        assert set(record.consumers) == {"package:pkg-a"}

    def test_a_first_install_that_only_adopts_still_records_its_own_values(self, task_env):
        # The guard is about an installation that already has render inputs. A package
        # installed for the first time onto another package's copy has none until this job.
        first = self._install(task_env)
        rid = first.resource_states["app"]["runtime_resource_id"]

        second = _job(
            task_env,
            _shared_plan(("shared.app", "pipelines", "res-app", "adopt", rid), entry_id="pkg-b"),
            entry_id="pkg-b",
            variables={"pipeline_name": "theirs"},
        )
        done = _run(task_env, second)

        installation = task_env["installations"].get_installation(TENANT, "package", "pkg-b")
        assert installation.variables == {"pipeline_name": "theirs"}
        assert installation.installed_by == done.job_id
        assert installation.last_job_id == done.job_id


class TestATakenIdentity:
    def _taken(self, env):
        env["destinations"].default_create = DestinationOutcome(
            kind=OutcomeKind.IDENTITY_TAKEN.value,
            code="PIPE_003",
            message="Pipeline name 'demo' already exists",
        )

    def test_a_holder_no_template_manages_is_a_refusal_that_names_it(self, task_env):
        self._taken(task_env)
        done = _run(
            task_env, _job(task_env, _shared_plan(("app", "pipelines", "res-app", "create")))
        )
        row = done.resource_states["app"]
        assert row["create_status"] == CreateStatus.FAILED.value
        assert row["error_code"] == "TEMPLATE-033"
        assert "already exists" in row["error_message"]
        assert row["possibly_created"] is False

    def test_after_an_earlier_attempt_it_may_have_been_ours(self, task_env):
        self._taken(task_env)
        job = _job(task_env, _shared_plan(("app", "pipelines", "res-app", "create")))
        task_env["repo"].set_resource_state(
            tenant_id=TENANT, job_id=job.job_id, resource_logical_id="app", create_attempted=True
        )
        done = _run(task_env, task_env["repo"].get_job(TENANT, job.job_id))
        row = done.resource_states["app"]
        assert row["create_status"] == CreateStatus.FAILED.value
        assert row["possibly_created"] is True
        assert row["error_code"] == "TEMPLATE-024"


class TestATakenIdentityThisInstallationCreated:
    """An earlier job of this installation created the holder, and the ledger lost it.

    The resource exists, is live, and its lineage names this installation, the same
    resource key and a job whose row landed and activated it at the version now planned.
    That copy is already installed: the row records it and the ledger is repaired,
    rather than refusing the upgrade with TEMPLATE-033 over this installation's own copy.
    """

    def _first_install_then_lose_the_ledger(self, env, *, entry_id="pkg-a"):
        job = _job(
            env,
            _shared_plan(("app", "pipelines", "res-app", "create"), entry_id=entry_id),
            entry_id=entry_id,
        )
        take_leases(
            env["installations"],
            tenant_id=TENANT,
            job_id=job.job_id,
            plan_doc=job.run_parameters.plan,
        )
        _invoke(env, "plan", job)
        _invoke(env, "create", env["repo"].get_job(TENANT, job.job_id), resource_logical_id="app")
        _invoke(env, "activate", env["repo"].get_job(TENANT, job.job_id), resource_logical_id="app")
        _invoke(env, "finalize", env["repo"].get_job(TENANT, job.job_id))
        first = env["repo"].get_job(TENANT, job.job_id)
        assert first.resource_states["app"]["activated"] is True
        # What the dev account showed: no installed-resource record and no ledger entry,
        # while the destination copy and its lineage are still there.
        env["installations"].table.delete_item(
            Key={"PK": f"TENANT#{TENANT}", "SK": "IRES#pipeline:res-app"}
        )
        env["installations"].delete_installation(TENANT, "package", entry_id)
        return first

    def _taken(self, env):
        env["destinations"].default_create = DestinationOutcome(
            kind=OutcomeKind.IDENTITY_TAKEN.value,
            code="PIPE_003",
            message="Pipeline name 'demo' already exists",
        )

    def test_the_row_records_the_existing_copy_and_the_ledger_is_repaired(self, task_env):
        first = self._first_install_then_lose_the_ledger(task_env)
        rid = first.resource_states["app"]["runtime_resource_id"]
        self._taken(task_env)

        done = _run(
            task_env, _job(task_env, _shared_plan(("app", "pipelines", "res-app", "create")))
        )

        row = done.resource_states["app"]
        assert row["create_status"] == CreateStatus.REUSED.value
        assert row["runtime_resource_id"] == rid
        assert row["activated"] is True
        assert not row.get("error_code")
        assert done.state == "completed"
        record = task_env["installations"].get_resource(TENANT, "pipeline:res-app")
        assert record is not None and record.state == "live"
        assert record.runtime_resource_id == rid
        assert set(record.consumers) == {"package:pkg-a"}
        installation = task_env["installations"].get_installation(TENANT, "package", "pkg-a")
        assert installation.resources == {"app": "pipeline:res-app"}
        assert installation.runtime_ids["app"] == rid
        # The lineage still names the job that created it.
        lineage = task_env["repo"].get_lineage(
            TENANT, destination="pipelines", runtime_resource_id=rid
        )
        assert lineage.job_id == first.job_id

    def test_a_copy_another_installation_created_is_still_a_refusal(self, task_env):
        self._first_install_then_lose_the_ledger(task_env, entry_id="pkg-b")
        self._taken(task_env)

        done = _run(
            task_env, _job(task_env, _shared_plan(("app", "pipelines", "res-app", "create")))
        )

        row = done.resource_states["app"]
        assert row["create_status"] == CreateStatus.FAILED.value
        assert row["error_code"] == "TEMPLATE-033"
        assert task_env["installations"].get_resource(TENANT, "pipeline:res-app") is None


class TestUninstallReleases:
    def _seed(self, env, consumers, *, rid="pl-1", kind="pipeline", destination="pipelines"):
        repo = env["installations"]
        repo.lease_for_create(
            TENANT,
            resource_key=f"{kind}:res-app",
            job_id="seed",
            kind=kind,
            resource_ref="res-app",
            destination=destination,
            version="2.0.0",
        )
        for i, key in enumerate(consumers):
            if i == 0:
                repo.land(
                    TENANT,
                    resource_key=f"{kind}:res-app",
                    job_id="seed",
                    installation=key,
                    consumer=ConsumerRecord(
                        logical_id="app", declared_range="^2.0.0", pinned_version="2.0.0"
                    ),
                    runtime_resource_id=rid,
                    version="2.0.0",
                    render=RenderContext(job_id="seed", logical_id="app"),
                )
            else:
                repo.adopt(
                    TENANT,
                    resource_key=f"{kind}:res-app",
                    installation=key,
                    consumer=ConsumerRecord(
                        logical_id="app", declared_range="^2.0.0", pinned_version="2.0.0"
                    ),
                    expected_version="2.0.0",
                )

    def _uninstall_job(
        self, env, *, kind="pipeline", destination="pipelines", rid="pl-1", entry_id="pkg-a"
    ):
        plan = _shared_plan(("app", destination, "res-app", "release", rid), entry_id=entry_id)
        plan["resources"][0]["resource_key"] = f"{kind}:res-app"
        plan["resources"][0]["kind"] = kind
        update = {
            "plan": {
                "resources": [
                    {
                        "resource_logical_id": "app",
                        "kind": kind,
                        "destination": destination,
                        "disposition": "removed_from_template",
                        "runtime_resource_id": rid,
                    }
                ],
                "levels": [["app"]],
            }
        }
        return _job(env, plan, entry_id=entry_id, kind=JobKind.UNINSTALL.value, update=update)

    def test_a_resource_another_installation_uses_keeps_running(self, task_env):
        self._seed(task_env, ["package:pkg-a", "package:pkg-b"])
        done = _run(task_env, self._uninstall_job(task_env))
        assert done.resource_states["app"]["update_status"] == UpdateStatus.ORPHANED.value
        assert "package:pkg-b" in done.resource_states["app"]["note"]
        record = task_env["installations"].get_resource(TENANT, "pipeline:res-app")
        assert set(record.consumers) == {"package:pkg-b"}
        assert task_env["destinations"].deletes == []

    def test_the_last_consumer_removes_an_unmodified_resource(self, task_env):
        self._seed(task_env, ["package:pkg-a"])
        task_env["destinations"].default_observed = {"updatedAt": "2000-01-01T00:00:00Z"}
        done = _run(task_env, self._uninstall_job(task_env))
        assert done.resource_states["app"]["update_status"] == UpdateStatus.REMOVED.value
        assert [d["runtime_resource_id"] for d in task_env["destinations"].deletes] == ["pl-1"]
        assert task_env["installations"].get_resource(TENANT, "pipeline:res-app") is None

    def test_the_last_consumer_keeps_a_resource_the_tenant_modified(self, task_env):
        self._seed(task_env, ["package:pkg-a"])
        task_env["destinations"].default_observed = {"updatedAt": "2999-01-01T00:00:00Z"}
        done = _run(task_env, self._uninstall_job(task_env))
        assert done.resource_states["app"]["update_status"] == UpdateStatus.ORPHANED.value
        assert task_env["destinations"].deletes == []
        assert (
            task_env["installations"].get_resource(TENANT, "pipeline:res-app").state == "retained"
        )

    def test_a_refused_removal_keeps_the_installation_consuming_it(self, task_env):
        """Found on a live deploy: the Prompts service refused two archives, but the
        consumer rows had already been removed, so the installation stopped listing two
        prompts that were still live. A refused removal must leave the record exactly as
        it was, so the installation keeps it and a retry releases it again."""
        self._seed(task_env, ["package:pkg-a"])
        task_env["destinations"].default_observed = {"updatedAt": "2000-01-01T00:00:00Z"}
        fake = task_env["destinations"]
        fake.delete = lambda **_: DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PROMPTS-004", message="still referenced"
        )
        done = _run(task_env, self._uninstall_job(task_env))
        assert done.resource_states["app"]["update_status"] == UpdateStatus.FAILED.value
        assert done.resource_states["app"]["error_code"] == "PROMPTS-004"
        record = task_env["installations"].get_resource(TENANT, "pipeline:res-app")
        assert record is not None and record.state == "live"
        assert set(record.consumers) == {"package:pkg-a"}
        # The installation record therefore survives, still listing the resource.
        installation = task_env["installations"].get_installation(TENANT, "package", "pkg-a")
        assert installation is not None and installation.resources == {"app": "pipeline:res-app"}

    def test_the_last_consumer_of_a_schema_leaves_an_archived_marker(self, task_env):
        """A schema's 'delete' only deprecates version 1 — the block itself stays
        `active` and keeps its namespace held for good (``sharing.IDENTITY_RETAINED_ON_
        REMOVAL``). Deleting the record here, as for a pipeline, left nothing for a later
        reinstall's preview to see: it previewed clean and then collided with the still-
        claimed namespace at the destination (found on a dev account, reinstalling a
        package right after a clean uninstall of the same one). The record must survive
        as a marker, exactly like a destination-initiated archive does.
        """
        self._seed(task_env, ["package:pkg-a"], kind="schema", destination="schemas")
        task_env["destinations"].default_observed = {"updatedAt": "2000-01-01T00:00:00Z"}
        done = _run(task_env, self._uninstall_job(task_env, kind="schema", destination="schemas"))
        assert done.resource_states["app"]["update_status"] == UpdateStatus.REMOVED.value
        assert [d["runtime_resource_id"] for d in task_env["destinations"].deletes] == ["pl-1"]
        record = task_env["installations"].get_resource(TENANT, "schema:res-app")
        assert record is not None
        assert record.state == "removed"
        assert record.consumers == {}

    def test_the_last_consumer_of_a_prompt_leaves_an_archived_marker(self, task_env):
        """Same identity-retention rule as schemas, for prompts' archive-not-delete."""
        self._seed(task_env, ["package:pkg-a"], kind="prompt", destination="prompts")
        task_env["destinations"].default_observed = {"updatedAt": "2000-01-01T00:00:00Z"}
        done = _run(task_env, self._uninstall_job(task_env, kind="prompt", destination="prompts"))
        assert done.resource_states["app"]["update_status"] == UpdateStatus.REMOVED.value
        record = task_env["installations"].get_resource(TENANT, "prompt:res-app")
        assert record is not None and record.state == "removed"

    def test_a_pipelines_last_consumer_still_fully_forgets_the_record(self, task_env):
        """The marker is schema/prompt-specific. A pipeline frees its identity on
        delete, so the pre-existing full-forget behaviour must be unchanged."""
        self._seed(task_env, ["package:pkg-a"])
        task_env["destinations"].default_observed = {"updatedAt": "2000-01-01T00:00:00Z"}
        done = _run(task_env, self._uninstall_job(task_env))
        assert done.resource_states["app"]["update_status"] == UpdateStatus.REMOVED.value
        assert task_env["installations"].get_resource(TENANT, "pipeline:res-app") is None


@pytest.fixture(autouse=True)
def _deletes(task_env):
    """Give the fake a delete seam if it lacks one."""
    fake = task_env["destinations"]
    if not hasattr(fake, "delete"):
        fake.deletes = []

        def delete(
            *,
            destination,
            runtime_resource_id,
            actor,
            job_id,
            resource_logical_id,
            variant=None,
            scope=None,
        ):
            fake.deletes.append(
                {"destination": destination, "runtime_resource_id": runtime_resource_id}
            )
            return DestinationOutcome(kind=OutcomeKind.DELETED.value)

        fake.delete = delete
    return fake


class TestReleaseWhenTheResourceCannotBeObserved:
    def test_an_unobservable_last_consumer_is_kept_not_forgotten(self, task_env):
        """`observe` returns None for anything that is not a clean 2xx. That is "could
        not tell", not "gone" — forgetting the record would leave a live resource no
        template tracks, which the next install would then collide with."""
        TestUninstallReleases()._seed(task_env, ["package:pkg-a"])
        task_env["destinations"].default_observed = None
        done = _run(task_env, TestUninstallReleases()._uninstall_job(task_env))
        assert done.resource_states["app"]["update_status"] == UpdateStatus.ORPHANED.value
        assert task_env["destinations"].deletes == []
        record = task_env["installations"].get_resource(TENANT, "pipeline:res-app")
        assert record is not None and record.state == "retained"


def test_releasing_a_resource_its_destination_already_removed_deletes_nothing(task_env):
    """Uninstalling over a marker: the resource is already gone or archived, so the
    release drops the marker and calls no destination."""
    TestUninstallReleases()._seed(task_env, ["package:pkg-a"])
    task_env["installations"].mark_removed(
        TENANT, resource_key="pipeline:res-app", runtime_resource_id="pl-1"
    )
    done = _run(task_env, TestUninstallReleases()._uninstall_job(task_env))
    assert done.resource_states["app"]["update_status"] == UpdateStatus.ORPHANED.value
    assert task_env["destinations"].deletes == []
    assert task_env["installations"].get_resource(TENANT, "pipeline:res-app") is None


class TestReinstallAfterUninstall:
    """A schema an uninstall retired comes back on reinstall instead of blocking forever.

    The block keeps its namespace after an uninstall deprecates it, and schemas have no
    restore and no delete, so the marker used to block every later install for good. The
    planner now resolves it to an ``upgrade`` with ``revive``, and the worker publishes the
    release onto the held block through the ordinary schema update path.
    """

    def _retire(self, env):
        seed = TestUninstallReleases()
        seed._seed(env, ["package:pkg-a"], kind="schema", destination="schemas")
        env["destinations"].default_observed = {"updatedAt": "2000-01-01T00:00:00Z"}
        _run(env, seed._uninstall_job(env, kind="schema", destination="schemas"))
        record = env["installations"].get_resource(TENANT, "schema:res-app")
        assert (record.state, record.removed_reason) == ("removed", "uninstalled")

    def _reinstall_job(self, env):
        plan = _shared_plan(("app", "schemas", "res-app", "upgrade", "pl-1"), entry_id="pkg-b")
        row = plan["resources"][0]
        row.update(
            resource_key="schema:res-app",
            kind="schema",
            from_version="2.0.0",
            resolved_version="2.0.0",
            revive=True,
        )
        update = {
            "plan": {
                "resources": [
                    {
                        "resource_logical_id": "app",
                        "kind": "schema",
                        "destination": "schemas",
                        "disposition": "update",
                        "runtime_resource_id": "pl-1",
                        "from_version": "2.0.0",
                        "to_version": "2.0.0",
                        "source_resource_id": "res-app",
                        "reversible": True,
                    }
                ],
                "levels": [["app"]],
            }
        }
        return _job(env, plan, entry_id="pkg-b", update=update)

    def _run_with_update_leases(self, env, job):
        take_leases(
            env["installations"],
            tenant_id=TENANT,
            job_id=job.job_id,
            plan_doc=job.run_parameters.plan,
            update_plan_doc=job.run_parameters.update.plan,
        )
        _invoke(env, "plan", job)
        _invoke(env, "create", env["repo"].get_job(TENANT, job.job_id), resource_logical_id="app")
        _invoke(env, "finalize", env["repo"].get_job(TENANT, job.job_id))
        return env["repo"].get_job(TENANT, job.job_id)

    def test_the_retired_schema_is_republished_and_live_for_the_new_installation(self, task_env):
        self._retire(task_env)
        done = self._run_with_update_leases(task_env, self._reinstall_job(task_env))

        assert done.resource_states["app"]["create_status"] == CreateStatus.REUSED.value
        assert [u["runtime_resource_id"] for u in task_env["destinations"].updates] == ["pl-1"]
        record = task_env["installations"].get_resource(TENANT, "schema:res-app")
        assert (record.state, record.runtime_resource_id) == ("live", "pl-1")
        assert set(record.consumers) == {"package:pkg-b"}
        assert (record.removed_reason, record.lease_job_id, record.lease_revive) == (
            "",
            None,
            False,
        )
        installation = task_env["installations"].get_installation(TENANT, "package", "pkg-b")
        assert installation.runtime_ids == {"app": "pl-1"}

    def test_a_republish_the_destination_refuses_leaves_the_marker_as_it_was(self, task_env):
        self._retire(task_env)
        task_env["destinations"].default_update = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="SCHEMA-048", message="no"
        )
        done = self._run_with_update_leases(task_env, self._reinstall_job(task_env))

        assert done.resource_states["app"]["create_status"] == CreateStatus.FAILED.value
        record = task_env["installations"].get_resource(TENANT, "schema:res-app")
        assert (record.state, record.removed_reason, record.lease_job_id) == (
            "removed",
            "uninstalled",
            None,
        )
        assert record.consumers == {}


def _schema_row(plan_doc):
    row = plan_doc["resources"][0]
    row.update(resource_key="schema:res-app", kind="schema", variant="asset/segment")
    return plan_doc


def test_a_revived_schema_is_removed_again_by_the_next_uninstall(task_env):
    """The revive's own publish must not read as a tenant edit afterwards.

    Found on a dev deployment: after a reinstall republished a retired schema, uninstalling
    the same suite kept it ("changed in this tenant since it was installed") because the
    lineage baseline still pointed at the original import, before the revive's write. A kept
    schema is tenant-owned, and every later install of it is blocked.
    """
    env = task_env
    fake = env["destinations"]
    fake.default_create = DestinationOutcome(
        kind=OutcomeKind.CREATED.value, runtime_resource_id="pl-1"
    )
    fake.default_observed = {"updatedAt": "2026-01-01T00:00:00Z", "status": "active"}
    first = _run(env, _job(env, _schema_row(_shared_plan(("app", "schemas", "res-app", "create")))))
    assert first.resource_states["app"]["create_status"] == CreateStatus.CREATED.value

    uninstall = TestUninstallReleases()._uninstall_job(env, kind="schema", destination="schemas")
    done = _run(env, uninstall)
    assert done.resource_states["app"]["update_status"] == UpdateStatus.REMOVED.value
    assert (
        env["installations"].get_resource(TENANT, "schema:res-app").removed_reason == "uninstalled"
    )

    # The revive publishes the next major, which moves the block's own clock.
    fake.default_observed = {"updatedAt": "2026-02-01T00:00:00Z", "status": "active"}
    reinstall = TestReinstallAfterUninstall()
    job = reinstall._reinstall_job(env)
    revived = reinstall._run_with_update_leases(env, job)
    assert revived.resource_states["app"]["create_status"] == CreateStatus.REUSED.value
    lineage = env["repo"].get_lineage(TENANT, destination="schemas", runtime_resource_id="pl-1")
    assert lineage is not None and lineage.live is True
    assert lineage.modification_baseline.startswith("2026-02-01")

    again = TestUninstallReleases()._uninstall_job(
        env, kind="schema", destination="schemas", entry_id="pkg-b"
    )
    done = _run(env, again)
    assert done.resource_states["app"]["update_status"] == UpdateStatus.REMOVED.value
    record = env["installations"].get_resource(TENANT, "schema:res-app")
    assert (record.state, record.removed_reason) == ("removed", "uninstalled")


class TestPromptReinstallAfterUninstall:
    """A prompt an uninstall archived comes back on reinstall, like a schema.

    Before, the reinstall blocked with ``archived_in_destination`` until someone restored
    every archived prompt by hand. Now the worker restores it (the prompts spec's
    ``revive_path``) and then publishes the release as its next version.
    """

    def _retire(self, env):
        seed = TestUninstallReleases()
        seed._seed(env, ["package:pkg-a"], kind="prompt", destination="prompts")
        env["destinations"].default_observed = {"updatedAt": "2000-01-01T00:00:00Z"}
        _run(env, seed._uninstall_job(env, kind="prompt", destination="prompts"))
        record = env["installations"].get_resource(TENANT, "prompt:res-app")
        assert (record.state, record.removed_reason) == ("removed", "uninstalled")

    def _reinstall_job(self, env):
        job = TestReinstallAfterUninstall()._reinstall_job(env)
        plan = job.run_parameters.plan
        plan["resources"][0].update(
            resource_key="prompt:res-app", kind="prompt", destination="prompts"
        )
        update = job.run_parameters.update.plan
        update["resources"][0].update(kind="prompt", destination="prompts")
        return _job(
            env,
            plan,
            entry_id="pkg-b",
            update={"plan": update},
        )

    def test_the_archived_prompt_is_restored_then_republished(self, task_env):
        self._retire(task_env)
        fake = task_env["destinations"]
        fake.calls.clear()
        done = TestReinstallAfterUninstall()._run_with_update_leases(
            task_env, self._reinstall_job(task_env)
        )

        assert done.resource_states["app"]["create_status"] == CreateStatus.REUSED.value
        assert [r["runtime_resource_id"] for r in fake.revives] == ["pl-1"]
        # Restored BEFORE the draft edit: an archived prompt refuses the edit.
        assert fake.calls.index("revive") < fake.calls.index("update")
        record = task_env["installations"].get_resource(TENANT, "prompt:res-app")
        assert (record.state, record.removed_reason, record.lease_revive) == ("live", "", False)
        assert set(record.consumers) == {"package:pkg-b"}

    def test_a_restore_the_prompts_service_refuses_leaves_the_marker(self, task_env):
        self._retire(task_env)
        fake = task_env["destinations"]
        fake.default_revive = DestinationOutcome(
            kind=OutcomeKind.REFUSED.value, code="PROMPTS-031", message="restore window expired"
        )
        done = TestReinstallAfterUninstall()._run_with_update_leases(
            task_env, self._reinstall_job(task_env)
        )

        row = done.resource_states["app"]
        assert row["create_status"] == CreateStatus.FAILED.value
        assert "restore window expired" in row["error_message"]
        assert fake.updates == []
        record = task_env["installations"].get_resource(TENANT, "prompt:res-app")
        assert (record.state, record.removed_reason, record.lease_job_id) == (
            "removed",
            "uninstalled",
            None,
        )

    def test_a_schema_revive_restores_nothing(self, task_env):
        """Schemas declare no revive_path: publishing the next major is the whole revive."""
        TestReinstallAfterUninstall()._retire(task_env)
        reinstall = TestReinstallAfterUninstall()
        reinstall._run_with_update_leases(task_env, reinstall._reinstall_job(task_env))
        assert task_env["destinations"].revives == []

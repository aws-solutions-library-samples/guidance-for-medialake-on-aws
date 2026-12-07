"""Installation upgrades, end to end through the real handler (shared installations).

An upgrade is addressed to the **installation**, not to the job that installed it, and
reconciles each shared resource against the render inputs recorded on it.

The design's own summary of what a naive implementation gets wrong: hydration's
delete-and-reimport is **not** a safe user-facing update, because it destroys tenant
customization, and "re-run the import" produces a second independent resource and
leaves the original flagged `update_available` forever (observed live: pipeline count
10 → 12, old row still stale).

So the assertions here are about what the planner *refuses* and what it *preserves*, not
about a happy path:

* a plan with an unresolved conflict cannot be submitted;
* the source job is never written;
* the runtime id does not change on an `UPDATE` — that is the entire point;
* a resource the target dropped is reported and left running, never deleted;
* a downgrade is refused rather than run backwards.

"""

from __future__ import annotations

import hashlib
import json

import boto3
import pytest

pytestmark = pytest.mark.usefixtures("templates_backend")

TENANT = "t-1"
IMPORT = "templates:import"
ADMIN = "templates:admin"
BUCKET = "test-templates-artifacts"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _repo():
    from infra.repositories import TemplatesRepository

    return TemplatesRepository("test-templates-table")


def _imports():
    from infra.imports_repository import ImportsRepository

    return ImportsRepository("test-template-imports-table")


def _installations():
    from infra.installations_repository import InstallationsRepository

    return InstallationsRepository("test-template-imports-table")


def _table():
    return boto3.resource("dynamodb", region_name="us-east-1").Table("test-templates-table")


_BODIES = {
    ("res-app", "2.0.0"): {"nodes": [{"instance_id": "n1", "alias": "analyze"}], "edges": []},
    # The author added a node. Nothing else changed.
    ("res-app", "3.0.0"): {
        "nodes": [
            {"instance_id": "n1", "alias": "analyze"},
            {"instance_id": "n2", "alias": "notify"},
        ],
        "edges": [],
    },
    ("res-greeting", "2.0.0"): {"name": "greet", "content": "hello"},
    ("res-greeting", "3.0.0"): {"name": "greet", "content": "hello there"},
    ("res-extra", "3.0.0"): {"name": "extra", "content": "new in the target"},
    # An underscore in the logical id, which is the whole point of this one: the response
    # envelope camelCases keys recursively, and `choices` is keyed by logical id.
    ("res-greet_card", "2.0.0"): {"name": "card", "content": "hi"},
    ("res-greet_card", "3.0.0"): {"name": "card", "content": "hi there"},
    # A release that ADDS a variable: 2.0.0 hardcodes the channel, 3.0.0 makes it an
    # input the installation has to name. This is the transition that used to be
    # unreachable — the target could not be rendered, so the row was REFUSED and no
    # answer existed.
    ("res-notifier", "2.0.0"): {"name": "notifier", "content": "post to demo-channel"},
    ("res-notifier", "3.0.0"): {"name": "notifier", "content": "post to ${notify_channel}"},
}

#: Variable declarations per release. Only the ones a test needs; everything else
#: declares none, which is what every other release in this file does.
_VARIABLES: dict[tuple[str, str], list[dict]] = {
    ("res-notifier", "3.0.0"): [
        {
            "name": "notify_channel",
            "type": "string",
            "required": True,
            "description": "Names a channel in the installation's own workspace.",
        }
    ],
}

#: Which resource release each package version references.
_VERSION_OF = {"1.0.0": "2.0.0", "2.0.0": "3.0.0", "0.9.0": "2.0.0"}

_KIND = {
    "app": "pipeline",
    "greeting": "prompt",
    "extra": "prompt",
    "greet_card": "prompt",
    "notifier": "prompt",
}
_DESTINATION = {
    "app": "pipelines",
    "greeting": "prompts",
    "extra": "prompts",
    "greet_card": "prompts",
    "notifier": "prompts",
}


def _put_release(record) -> None:
    """Write a release item unconditionally.

    Direct, because ``put_standalone_release`` is conditional on purpose — releases are
    immutable (``TEMPLATE-010``) — and a fixture that had to respect that could not set
    the snapshot key and checksum after writing the bytes. The immutability itself is
    covered by the publisher's own tests.
    """
    from infra.repositories import _standalone_release_sk, _system_pk

    _table().put_item(
        Item={
            "PK": _system_pk(),
            "SK": _standalone_release_sk(record.standalone_resource_id, record.resource_version),
            "entity_type": "StandaloneResourceRelease",
            **record.model_dump(mode="json", exclude_none=True),
        }
    )


def _seed_resource_release(resource_id: str, version: str, kind: str, *, variables=None) -> None:
    """One resource release, with its body in S3 and a **true** checksum recorded.

    Real bytes and real digests, because the planner **verifies** the reconstruction
    against the recorded checksum before it reconciles anything — a fixture with
    a placeholder digest would exercise the refusal path and nothing else.

    ``variables`` is the release's own declaration list. Needed because a release is
    entitled to declare a variable an earlier one did not, and that transition is what
    ``TestAReleaseThatAddsAVariable`` covers.
    """
    from domain.models import StandaloneResourceRecord, StandaloneResourceRoot

    body = _BODIES[(resource_id, version)]
    payload = json.dumps(body).encode()
    key = f"templates/resources/{resource_id}/{version}/body.json"
    boto3.client("s3", region_name="us-east-1").put_object(Bucket=BUCKET, Key=key, Body=payload)

    repo = _repo()
    if repo.get_standalone_root(resource_id) is None:
        repo.put_standalone_root(
            StandaloneResourceRoot(standalone_resource_id=resource_id, name=resource_id, kind=kind)
        )
    _put_release(
        StandaloneResourceRecord(
            standalone_resource_id=resource_id,
            resource_version=version,
            name=resource_id,
            kind=kind,
            snapshot_s3_key=key,
            content_type="application/json",
            checksum_sha256=hashlib.sha256(payload).hexdigest(),
            variables=list(variables or ()),
        )
    )


def _seed_package_version(version: str, logical_ids: tuple[str, ...]) -> None:
    from domain.models import Package, PackageRelease, ResolvedResource

    repo = _repo()
    if repo.get_package("pkg-1") is None:
        repo.put_package(Package(package_id="pkg-1", name="Sports Review Suite"))
    resource_version = _VERSION_OF[version]
    for logical_id in logical_ids:
        _seed_resource_release(
            f"res-{logical_id}",
            resource_version,
            _KIND[logical_id],
            variables=_VARIABLES.get((f"res-{logical_id}", resource_version)),
        )
    from infra.repositories import _package_release_sk, _system_pk

    _table().put_item(
        Item={
            "PK": _system_pk(),
            "SK": _package_release_sk("pkg-1", version),
            "entity_type": "PackageRelease",
            **PackageRelease(
                package_id="pkg-1",
                package_release_version=version,
                resolved_resources=[
                    ResolvedResource(
                        resource_logical_id=logical_id,
                        kind=_KIND[logical_id],
                        standalone_resource_id=f"res-{logical_id}",
                        resource_version=resource_version,
                        declared_version_range=f"^{resource_version}",
                    )
                    for logical_id in logical_ids
                ],
            ).model_dump(mode="json", exclude_none=True),
        }
    )


def _seed_two_versions(*, target=("app", "greeting")):
    """A package the tenant runs at 1.0.0, with 2.0.0 published beside it."""
    _seed_package_version("1.0.0", ("app", "greeting"))
    _seed_package_version("2.0.0", tuple(target))


def _landed_job(*, resources=(("app", "rt-app"), ("greeting", "rt-greeting")), variables=None):
    """A settled import job at 1.0.0 with live resources — the update's left side.

    ``variables`` is what the ORIGINAL import supplied. Load-bearing for the
    add-a-variable tests: a value the source already carries may not be restated by an
    update, and that is only testable against a job that actually carries one.
    """
    from domain.import_job import RunParameters
    from domain.import_state import CreateStatus, JobState
    from domain.installations import ConsumerRecord, Installation, RenderContext
    from domain.lineage import ResourceLineage

    repo = _imports()
    plan = {
        "entry": {"plane": "package", "entry_id": "pkg-1", "version": "1.0.0"},
        "resources": [
            {
                "resource_logical_id": logical_id,
                "kind": _KIND[logical_id],
                "destination": _DESTINATION[logical_id],
                "source_resource_id": f"res-{logical_id}",
                "resolved_version": "2.0.0",
                "level": 0,
                "depends_on": [],
                "variant": None,
            }
            for logical_id, _ in resources
        ],
        "levels": [[logical_id for logical_id, _ in resources]],
        "variables": [],
        "bindings": [],
    }
    job = repo.create_job(
        tenant_id=TENANT,
        run_parameters=RunParameters(
            entry=plan["entry"],
            variables=dict(variables or {}),
            bindings={},
            plan=plan,
            actor_permissions=[IMPORT],
        ),
        resource_states={
            logical_id: {
                "create_status": "pending",
                "rollback_status": "none",
                "runtime_resource_id": None,
                "possibly_created": False,
                "activated": False,
                "error_code": None,
                "error_message": None,
            }
            for logical_id, _ in resources
        },
        performed_by="u-1",
    )
    for logical_id, runtime_id in resources:
        repo.set_resource_state(
            tenant_id=TENANT,
            job_id=job.job_id,
            resource_logical_id=logical_id,
            create_status=CreateStatus.CREATED.value,
            runtime_resource_id=runtime_id,
        )
    repo.put_lineage(
        tenant_id=TENANT,
        rows=[
            ResourceLineage(
                destination=_DESTINATION[logical_id],
                runtime_resource_id=runtime_id,
                plane="package",
                entry_id="pkg-1",
                entry_version="1.0.0",
                resource_logical_id=logical_id,
                job_id=job.job_id,
                created_at="2026-01-01T00:00:00Z",
            )
            for logical_id, runtime_id in resources
        ],
    )
    installations = _installations()
    for logical_id, runtime_id in resources:
        key = f"{_KIND[logical_id]}:res-{logical_id}"
        installations.lease_for_create(
            TENANT,
            resource_key=key,
            job_id=job.job_id,
            kind=_KIND[logical_id],
            resource_ref=f"res-{logical_id}",
            destination=_DESTINATION[logical_id],
            version="2.0.0",
        )
        installations.land(
            TENANT,
            resource_key=key,
            job_id=job.job_id,
            installation="package:pkg-1",
            consumer=ConsumerRecord(
                logical_id=logical_id, declared_range="^2.0.0", pinned_version="2.0.0"
            ),
            runtime_resource_id=runtime_id,
            version="2.0.0",
            render=RenderContext(
                job_id=job.job_id,
                logical_id=logical_id,
                variables=dict(variables or {}),
                declared_variables=[],
                plan_bindings=[],
                binding_choices={},
                sibling_runtime_ids=dict(resources),
            ),
        )
    installations.put_installation(
        TENANT,
        Installation(
            plane="package",
            entry_id="pkg-1",
            version="1.0.0",
            state="installed",
            resources={lid: f"{_KIND[lid]}:res-{lid}" for lid, _ in resources},
            runtime_ids=dict(resources),
            destinations={lid: _DESTINATION[lid] for lid, _ in resources},
            variables=dict(variables or {}),
            last_job_id=job.job_id,
        ),
    )
    job = repo.get_job(TENANT, job.job_id)
    for from_state, to_state in (
        (JobState.PENDING.value, JobState.VALIDATING.value),
        (JobState.VALIDATING.value, JobState.IN_PROGRESS.value),
        (JobState.IN_PROGRESS.value, JobState.COMPLETED.value),
    ):
        job = repo.transition(
            tenant_id=TENANT,
            job_id=job.job_id,
            from_state=from_state,
            to_state=to_state,
            expected_version=job.version,
        )
    return job.job_id


@pytest.fixture
def observed(monkeypatch):
    """What each destination reports for its copy of a resource, and what was sent.

    Defaults to *exactly what the import created*, so the baseline case is "no tenant
    drift" and a test that wants drift says so. Anything else would make every test
    depend on a difference it did not declare.
    """
    from infra import destinations as destinations_module

    state: dict[str, dict] = {
        "rt-app": {
            "data": {
                "pipelineId": "rt-app",
                "name": "res-app",
                "currentVersion": 1,
                "configuration": {"nodes": [{"instanceId": "n1", "alias": "analyze"}], "edges": []},
            }
        },
        "rt-greeting": {"data": {"promptId": "rt-greeting", "name": "greet", "content": "hello"}},
        "rt-greet_card": {"data": {"promptId": "rt-greet_card", "name": "card", "content": "hi"}},
    }
    calls: dict[str, list] = {"observe": [], "update": [], "activate": []}

    def _observe(self, *, destination, runtime_resource_id, actor, variant=None):
        calls["observe"].append((destination, runtime_resource_id))
        return state.get(runtime_resource_id)

    def _update(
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
        from infra.destinations import DestinationOutcome, OutcomeKind

        calls["update"].append(
            {
                "destination": destination,
                "runtime_resource_id": runtime_resource_id,
                "body": body,
                "precondition": precondition,
            }
        )
        return DestinationOutcome(
            kind=OutcomeKind.UPDATED.value,
            runtime_resource_id=runtime_resource_id,
            minted_version="1.1.0",
        )

    def _activate_after_update(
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
        from infra.destinations import DestinationOutcome, OutcomeKind

        calls["activate"].append((destination, runtime_resource_id, minted_version))
        return DestinationOutcome(kind=OutcomeKind.ACTIVATED.value)

    monkeypatch.setattr(destinations_module.DestinationClient, "observe", _observe)
    monkeypatch.setattr(destinations_module.DestinationClient, "update", _update)
    monkeypatch.setattr(
        destinations_module.DestinationClient, "activate_after_update", _activate_after_update
    )
    return {"state": state, "calls": calls}


def _preview(invoke, claims, job_id, *, body=None, perms=IMPORT):
    return invoke(
        "POST",
        "/templates/installations/package/pkg-1/upgrade/preview",
        claims=claims(tenant=TENANT, permissions=perms),
        body=body or {},
    )


def _submit(invoke, claims, job_id, *, body=None, perms=IMPORT):
    return invoke(
        "POST",
        "/templates/installations/package/pkg-1/upgrade",
        claims=claims(tenant=TENANT, permissions=perms),
        body=body or {"toVersion": "2.0.0"},
    )


# ---------------------------------------------------------------------------
# Preview
# ---------------------------------------------------------------------------


class TestPreview:
    def test_it_reports_what_the_author_changed(self, invoke, claims, observed):
        _seed_two_versions()
        job_id = _landed_job()
        resp = _preview(invoke, claims, job_id)
        assert resp["statusCode"] == 200, resp["body"]
        plan = resp["body"]["data"]
        rows = {r["resourceLogicalId"]: r for r in plan["resources"]}
        assert plan["toVersion"] == "2.0.0"
        assert rows["app"]["disposition"] == "update"
        # The added node, attributed to the author — the tenant did not touch it.
        paths = [c["path"] for c in rows["app"]["templateChanges"]]
        assert "configuration.nodes.instance_id=n2.alias" in paths
        assert rows["app"]["tenantDrift"] == []

    def test_the_runtime_id_is_carried_and_unchanged(self, invoke, claims, observed):
        """The entire point of an update: the tenant's resource, not a second copy."""
        _seed_two_versions()
        job_id = _landed_job()
        rows = {
            r["resourceLogicalId"]: r
            for r in _preview(invoke, claims, job_id)["body"]["data"]["resources"]
        }
        assert rows["app"]["runtimeResourceId"] == "rt-app"

    def test_a_tenant_edit_the_author_did_not_touch_is_kept_silently(
        self, invoke, claims, observed
    ):
        """Not a conflict. Surfacing it as one would ask a user to adjudicate a
        collision that does not exist."""
        observed["state"]["rt-app"]["data"]["configuration"]["nodes"][0]["alias"] = "myAnalyze"
        _seed_two_versions()
        job_id = _landed_job()
        rows = {
            r["resourceLogicalId"]: r
            for r in _preview(invoke, claims, job_id)["body"]["data"]["resources"]
        }
        assert rows["app"]["disposition"] == "update"
        assert rows["app"]["conflicts"] == []
        assert [c["path"] for c in rows["app"]["tenantDrift"]] == [
            "configuration.nodes.instance_id=n1.alias"
        ]

    def test_the_same_field_edited_by_both_is_a_conflict_that_blocks(
        self, invoke, claims, observed
    ):
        observed["state"]["rt-greeting"]["data"]["content"] = "my own greeting"
        _seed_two_versions()
        job_id = _landed_job()
        plan = _preview(invoke, claims, job_id)["body"]["data"]
        assert plan["conflicted"] == ["greeting"]
        assert plan["blocked"] is True

    def test_a_resource_the_target_dropped_is_reported_and_left_running(
        self, invoke, claims, observed
    ):
        """**Never deleted.** Deleting would make the planner an uninstall path, which
        the product rules out, and would destroy a resource the tenant may now depend on."""
        _seed_two_versions(target=("app",))
        job_id = _landed_job()
        plan = _preview(invoke, claims, job_id)["body"]["data"]
        rows = {r["resourceLogicalId"]: r for r in plan["resources"]}
        assert rows["greeting"]["disposition"] == "removed_from_template"
        assert plan["orphaned"] == ["greeting"]
        # An orphan is a report, not a decision — it must not block the update.
        assert plan["blocked"] is False

    def test_a_resource_new_in_the_target_is_an_add(self, invoke, claims, observed):
        _seed_two_versions(target=("app", "greeting", "extra"))
        job_id = _landed_job()
        rows = {
            r["resourceLogicalId"]: r
            for r in _preview(invoke, claims, job_id)["body"]["data"]["resources"]
        }
        assert rows["extra"]["disposition"] == "add"
        assert rows["extra"]["runtimeResourceId"] is None

    def test_a_resource_the_tenant_deleted_is_refused_not_recreated(self, invoke, claims, observed):
        _seed_two_versions()
        job_id = _landed_job()
        _imports().record_lifecycle(
            tenant_id=TENANT,
            destination="prompts",
            runtime_resource_id="rt-greeting",
            live=False,
            event_id="e-1",
            at="2026-02-01T00:00:00Z",
            reason="destination_removed",
        )
        rows = {
            r["resourceLogicalId"]: r
            for r in _preview(invoke, claims, job_id)["body"]["data"]["resources"]
        }
        assert rows["greeting"]["disposition"] == "refused"
        assert "never re-creates" in rows["greeting"]["reason"]

    def test_a_downgrade_is_refused(self, invoke, claims, observed):
        """Out of scope. Accepting one would run the whole reconcile backwards and
        present the *removal* of the author's newer changes as an update."""
        _seed_two_versions()
        job_id = _landed_job()
        _seed_package_version("0.9.0", ("app", "greeting"))
        resp = _preview(invoke, claims, job_id, body={"toVersion": "0.9.0"})
        assert resp["statusCode"] == 409
        assert "older than" in resp["body"]["error"]["message"]

    def test_the_preview_writes_nothing(self, invoke, claims, observed):
        _seed_two_versions()
        job_id = _landed_job()
        before = _imports().get_job(TENANT, job_id)
        _preview(invoke, claims, job_id)
        after = _imports().get_job(TENANT, job_id)
        assert after.version == before.version
        assert after.state == before.state

    def test_previewing_needs_the_import_capability(self, invoke, claims, observed):
        _seed_two_versions()
        job_id = _landed_job()
        assert _preview(invoke, claims, job_id, perms="templates:read")["statusCode"] == 403

    def test_a_row_carries_the_authors_name_not_only_the_logical_id(self, invoke, claims, observed):
        """Friendly name first.

        The client cannot look this up: the resource has no catalog page of its own, and
        the entry's name is the *package's*. It costs no extra read — the planner already
        fetches the release record to render the body.
        """
        _seed_two_versions()
        job_id = _landed_job()
        rows = {
            r["resourceLogicalId"]: r
            for r in _preview(invoke, claims, job_id)["body"]["data"]["resources"]
        }
        # The fixture names each release after its resource id, which is what the real
        # catalog's `metadata.name` carries ("Review System Prompt").
        assert rows["greeting"]["displayName"] == "res-greeting"
        assert rows["app"]["displayName"] == "res-app"

    def test_the_preview_returns_the_plan_flat_and_marks_it(self, invoke, claims, observed):
        """Not wrapped as ``{"update": ...}``.

        The job read's ``update`` is an ``UpdateParameters`` whose plan sits a level
        deeper. One response key meaning two different types depending on which endpoint
        answered is a client bug waiting to be written — so the preview follows the import
        preview's convention: the document, flat, marked ``preview``.
        """
        _seed_two_versions()
        job_id = _landed_job()
        data = _preview(invoke, claims, job_id)["body"]["data"]
        assert data["preview"] is True
        assert data["toVersion"] == "2.0.0"
        assert "update" not in data

    def test_a_logical_id_with_an_underscore_survives_the_response(self, invoke, claims, observed):
        """The envelope camelCases dict keys **recursively**, at every depth.

        ``choices`` is keyed by ``resource_logical_id`` — an author-chosen identifier — so
        without a preserve rule a plan naming ``greet_card`` came back as ``greetCard``,
        and submitting the value the server just handed you earned
        ``'greetCard' is not part of this update``.
        """
        observed["state"]["rt-greet_card"]["data"]["content"] = "my own card"
        # Second call publishes `res-greet_card@2.0.0`, the release the base render reads;
        # `_seed_two_versions` only seeds two resources into 1.0.0.
        _seed_two_versions(target=("app", "greeting", "greet_card"))
        _seed_package_version("1.0.0", ("app", "greeting", "greet_card"))
        job_id = _landed_job(
            resources=(
                ("app", "rt-app"),
                ("greeting", "rt-greeting"),
                ("greet_card", "rt-greet_card"),
            )
        )
        plan = _preview(invoke, claims, job_id)["body"]["data"]
        assert "greet_card" in plan["conflicted"]
        assert [
            r["resourceLogicalId"] for r in plan["resources"] if "_" in r["resourceLogicalId"]
        ] == ["greet_card"]

        resp = _submit(
            invoke,
            claims,
            job_id,
            body={"toVersion": "2.0.0", "choices": {"greet_card": "keep_mine"}},
        )
        assert resp["statusCode"] == 202, resp["body"]
        # Echoed back under the key that was sent, so a client can round-trip it.
        assert resp["body"]["data"]["update"]["choices"] == {"greet_card": "keep_mine"}

    def test_an_empty_to_version_is_rejected_at_the_boundary(self, invoke, claims, observed):
        """``None`` means "resolve newest for me"; ``""`` means a client sent nothing.

        Without ``min_length`` the empty string reached the planner and was looked up as a
        literal version, failing somewhere less legible than the boundary.
        """
        _seed_two_versions()
        job_id = _landed_job()
        assert _preview(invoke, claims, job_id, body={"toVersion": ""})["statusCode"] == 400

    def test_an_unknown_choice_verb_is_rejected_at_the_boundary(self, invoke, claims, observed):
        """A malformed request, not an unavailable action — different status, different
        remedy. The availability check still runs; it answers a different question."""
        observed["state"]["rt-greeting"]["data"]["content"] = "my own greeting"
        _seed_two_versions()
        job_id = _landed_job()
        resp = _submit(
            invoke,
            claims,
            job_id,
            body={"toVersion": "2.0.0", "choices": {"greeting": "take_mine_probably"}},
        )
        assert resp["statusCode"] == 400, resp["body"]


# ---------------------------------------------------------------------------
# Submit
# ---------------------------------------------------------------------------


class TestSubmit:
    def test_it_creates_a_new_job_and_never_writes_the_source(self, invoke, claims, observed):
        """The job design closes a terminal job to everything except ``ttl``.

        An update that wrote into the originating job would change an audit record and
        a rollback report after the fact.
        """
        _seed_two_versions()
        job_id = _landed_job()
        before = _imports().get_job(TENANT, job_id)
        resp = _submit(invoke, claims, job_id)
        assert resp["statusCode"] == 202, resp["body"]
        assert resp["body"]["data"]["jobId"] != job_id
        assert resp["body"]["data"]["kind"] == "update"

        after = _imports().get_job(TENANT, job_id)
        assert after.version == before.version
        assert after.state == before.state
        assert after.run_parameters.entry["version"] == "1.0.0"

    def test_the_list_row_names_the_kind_and_offers_no_rollback(self, invoke, claims, observed):
        """The list row carried neither.

        ``available_actions`` takes ``kind`` as a keyword defaulting to ``import``, so the
        list silently produced import semantics: it offered a rollback the detail read
        correctly withholds and the API then refuses. And without ``kind`` on the row an
        update in a list called "Imports" is indistinguishable from one — same columns,
        same state vocabulary, and a progress fraction read off an axis it never writes.
        """
        _seed_two_versions()
        job_id = _landed_job()
        update_id = _submit(invoke, claims, job_id)["body"]["data"]["jobId"]

        rows = invoke(
            "GET",
            "/templates/imports",
            claims=claims(tenant=TENANT, permissions=f"{IMPORT},templates:read"),
        )["body"]["data"]["items"]
        row = next(r for r in rows if r["jobId"] == update_id)
        assert row["kind"] == "update"
        assert "rollback" not in row["availableActions"]
        assert "reactivate" not in row["availableActions"]

    def test_an_undecided_conflict_is_accepted_and_the_job_parks(self, invoke, claims, observed):
        """Blocking here made ``awaiting_conflict_resolution`` unreachable.

        The worker parks only when the frozen plan carries a conflict with no choice, and
        the old submit gate guaranteed it never could — two mechanisms for one problem, of
        which only the stricter could ever fire. It also forced a user facing twelve
        conflicts to answer all twelve before anything started.
        """
        observed["state"]["rt-greeting"]["data"]["content"] = "my own greeting"
        _seed_two_versions()
        job_id = _landed_job()
        resp = _submit(invoke, claims, job_id)
        assert resp["statusCode"] == 202, resp["body"]
        data = resp["body"]["data"]
        # The conflicted row is left PENDING, which is what the validate phase reads to
        # decide it must park. Recording it terminal would finalize the job instead.
        rows = {r["resourceLogicalId"]: r for r in data["resourceStates"]}
        assert rows["greeting"]["updateStatus"] == "pending"
        assert data["update"]["choices"] == {}

    def test_a_refusal_still_blocks_because_nobody_can_answer_one(self, invoke, claims, observed):
        """A refusal is not a decision pending — the planner cannot establish what to do.
        Parking to ask about one would ask a question with no available answers."""
        _seed_two_versions()
        job_id = _landed_job()
        # The tenant deleted it, so the plan refuses rather than re-creating it.
        _imports().record_lifecycle(
            tenant_id=TENANT,
            destination="prompts",
            runtime_resource_id="rt-greeting",
            live=False,
            event_id="e-refused-1",
            at="2026-02-01T00:00:00Z",
            reason="destination_removed",
        )
        resp = _submit(invoke, claims, job_id)
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-033"
        assert "res-greeting" in resp["body"]["error"]["message"]
        assert "not running in the tenant" in resp["body"]["error"]["message"]

    def test_a_conflict_answered_keep_mine_may_be_submitted(self, invoke, claims, observed):
        observed["state"]["rt-greeting"]["data"]["content"] = "my own greeting"
        _seed_two_versions()
        job_id = _landed_job()
        resp = _submit(
            invoke,
            claims,
            job_id,
            body={"toVersion": "2.0.0", "choices": {"greeting": "keep_mine"}},
        )
        assert resp["statusCode"] == 202, resp["body"]
        rows = {r["resourceLogicalId"]: r for r in resp["body"]["data"]["resourceStates"]}
        # Recorded terminal at creation: nothing will be sent for it, so leaving it
        # pending would report outstanding work no task will pick up.
        assert rows["greeting"]["updateStatus"] == "skipped_kept_mine"

    def test_a_choice_the_plan_does_not_offer_is_refused(self, invoke, claims, observed):
        """`take_theirs` needs the destination to be reversible; `merge` needs the drift
        to have been observable. Accepting either blindly performs exactly the
        destruction the availability rules exist to prevent."""
        observed["state"]["rt-greeting"]["data"]["content"] = "my own greeting"
        _seed_two_versions()
        job_id = _landed_job()
        resp = _submit(
            invoke,
            claims,
            job_id,
            body={"toVersion": "2.0.0", "choices": {"app": "keep_mine"}},
        )
        assert resp["statusCode"] == 409
        assert "no conflict to resolve" in resp["body"]["error"]["message"]

    def test_the_frozen_plan_travels_on_the_new_job(self, invoke, claims, observed):
        _seed_two_versions()
        job_id = _landed_job()
        data = _submit(invoke, claims, job_id)["body"]["data"]
        assert data["update"]["sourceJobId"] == job_id
        assert data["update"]["toVersion"] == "2.0.0"
        assert data["update"]["plan"]["resources"]

    def test_a_noop_update_is_refused_rather_than_run(self, invoke, claims, observed):
        _seed_two_versions()
        job_id = _landed_job()
        resp = _submit(invoke, claims, job_id, body={"toVersion": "1.0.0"})
        assert resp["statusCode"] == 409
        assert "already runs 1.0.0" in resp["body"]["error"]["message"]

    def test_updating_a_deploy_time_import_requires_admin(self, invoke, claims, observed):
        """The same gate retry, rollback and reactivate carry. A hydration job's
        resources are the tenant's defaults."""
        _seed_two_versions()
        job_id = _landed_job()
        repo = _imports()
        installation = _installations().get_installation(TENANT, "package", "pkg-1")
        _installations().put_installation(
            TENANT, installation.model_copy(update={"system_installed": True})
        )
        assert repo.get_job(TENANT, job_id) is not None
        assert _preview(invoke, claims, job_id)["statusCode"] == 403
        assert _preview(invoke, claims, job_id, perms=f"{IMPORT},{ADMIN}")["statusCode"] == 200

    def test_a_second_upgrade_while_one_is_running_is_refused(self, invoke, claims, observed):
        """One operation per installation at a time: two upgrades interleaved would each
        lease and write the same shared resources from different plans."""
        _seed_two_versions()
        job_id = _landed_job()
        assert _submit(invoke, claims, job_id)["statusCode"] == 202
        resp = _submit(invoke, claims, job_id)
        assert resp["statusCode"] == 409
        assert "already being changed" in resp["body"]["error"]["message"]


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


class TestUpdateActions:
    def test_an_update_job_is_never_offered_a_rollback(self, invoke, claims, observed):
        """`rollback_candidates` reads the CREATION axis; pointed at an update's rows it
        would offer to delete whatever the update happened to ADD. And the product rules out
        removal outright."""
        from domain.import_state import JobState, UpdateStatus

        _seed_two_versions()
        job_id = _landed_job()
        update_job_id = _submit(invoke, claims, job_id)["body"]["data"]["jobId"]
        repo = _imports()
        job = repo.get_job(TENANT, update_job_id)
        repo.set_resource_state(
            tenant_id=TENANT,
            job_id=update_job_id,
            resource_logical_id="app",
            update_status=UpdateStatus.FAILED.value,
        )
        job = repo.get_job(TENANT, update_job_id)
        job = repo.transition(
            tenant_id=TENANT,
            job_id=update_job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
        )
        job = repo.transition(
            tenant_id=TENANT,
            job_id=update_job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.IN_PROGRESS.value,
            expected_version=job.version,
        )
        repo.transition(
            tenant_id=TENANT,
            job_id=update_job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=JobState.PARTIAL_FAILED.value,
            expected_version=job.version,
        )
        resp = invoke(
            "GET",
            f"/templates/imports/{update_job_id}",
            claims=claims(tenant=TENANT, permissions="templates:read"),
        )
        actions = resp["body"]["data"]["availableActions"]
        assert "rollback" not in actions
        assert "reactivate" not in actions
        assert "retry" in actions


class TestTheTenantStripSeesUpdateJobs:
    """The summary strip derived IMPORT actions for every job.

    ``available_actions`` takes ``kind`` as a keyword defaulting to ``import``, so
    ``_tenant_summary`` counted an update job as rollback-eligible — a recovery the detail
    page correctly withholds and the API refuses. And a parked update was in neither the
    "running" nor the "awaiting input" branch, so the one job class that cannot progress
    without a person answering was the one class the strip never mentioned.
    """

    @staticmethod
    def _summary(invoke, claims):
        resp = invoke(
            "GET",
            "/templates/imports",
            claims=claims(tenant=TENANT, permissions=f"{IMPORT},templates:read"),
        )
        return resp["body"]["meta"]["summary"]

    def test_an_update_job_is_not_counted_as_needing_recovery(self, invoke, claims, observed):
        """It offers retry, never rollback — so it must not inflate the recovery tile."""
        _seed_two_versions()
        job_id = _landed_job()
        _submit(invoke, claims, job_id)
        assert self._summary(invoke, claims)["needsRecovery"] == 0

    def test_a_parked_update_counts_as_awaiting_input(self, invoke, claims, observed):
        observed["state"]["rt-greeting"]["data"]["content"] = "my own greeting"
        _seed_two_versions()
        job_id = _landed_job()
        # A conflict the user answers `keep_mine` submits fine; park the job directly so
        # the strip sees `awaiting_conflict_resolution` without needing the executor.
        upgrade_id = _submit(
            invoke,
            claims,
            job_id,
            body={"toVersion": "2.0.0", "choices": {"greeting": "keep_mine"}},
        )["body"]["data"]["jobId"]
        from domain.import_state import JobState

        repo = _imports()
        # `validating -> awaiting_conflict_resolution` is the ONLY park edge. There is
        # deliberately no `in_progress ->` one: a mid-run precondition failure means the
        # plan is stale, so the row records `conflict` and the job finalizes rather than
        # re-parking a user against a diff that no longer applies.
        for from_state, to_state in (
            (JobState.PENDING.value, JobState.VALIDATING.value),
            (JobState.VALIDATING.value, JobState.AWAITING_CONFLICT_RESOLUTION.value),
        ):
            job = repo.get_job(TENANT, upgrade_id)
            repo.transition(
                tenant_id=TENANT,
                job_id=upgrade_id,
                from_state=from_state,
                to_state=to_state,
                expected_version=job.version,
            )
        assert self._summary(invoke, claims)["awaitingInput"] == 1


# ---------------------------------------------------------------------------
# Resolving a parked update — POST .../conflicts
# ---------------------------------------------------------------------------


class TestResolveConflicts:
    """The route that answers a parked update, and the park that reaches it.

    This whole surface had **no route-level test at all** — only the domain assertion that
    a parked job *offers* ``resolve_conflicts``. It was also unreachable, because the
    submit gate refused any plan with an undecided conflict, so nothing could ever park.
    Both halves are covered here: the park is entered by the validate phase, and the route
    resumes it.
    """

    @pytest.fixture(autouse=True)
    def _callback(self, monkeypatch):
        """No real Step Functions. Records what the callback custodian was asked to do."""
        import infra.orchestrator as orchestrator
        import infra.sfn_callback as callback

        calls: dict[str, list] = {"resume": [], "fail": []}
        monkeypatch.setattr(orchestrator, "start_import", lambda **_: "arn:exec:1")
        monkeypatch.setattr(orchestrator, "stop_execution", lambda *a, **k: None)
        monkeypatch.setattr(
            callback, "resume_waiting_task", lambda **kw: calls["resume"].append(kw)
        )
        monkeypatch.setattr(callback, "fail_waiting_task", lambda **kw: calls["fail"].append(kw))
        # Held on the instance so a test can assert what the custodian was asked to do
        # without threading the fixture through every helper.
        self._callback_calls = calls
        return calls

    @staticmethod
    def _park(invoke, claims, observed, *, choices=None):
        """A submitted update, walked through the validate phase until it parks.

        Uses the real worker entry point rather than transitioning by hand, so the thing
        under test is the condition that actually parks a job.
        """
        observed["state"]["rt-greeting"]["data"]["content"] = "my own greeting"
        _seed_two_versions()
        source = _landed_job()
        body = {"toVersion": "2.0.0"}
        if choices:
            body["choices"] = choices
        update_id = _submit(invoke, claims, source, body=body)["body"]["data"]["jobId"]

        from workers.import_task.handler import handler as task_handler

        result = task_handler({"action": "plan", "tenant_id": TENANT, "job_id": update_id}, None)
        # The park stores the callback credential on the job, exactly as a binding park does.
        task_handler(
            {
                "action": "park",
                "tenant_id": TENANT,
                "job_id": update_id,
                "task_token": "tok-conflicts-1",
            },
            None,
        )
        return update_id, result

    def _resolve(self, invoke, claims, job_id, choices, *, perms=IMPORT):
        return invoke(
            "POST",
            f"/templates/imports/{job_id}/conflicts",
            claims=claims(tenant=TENANT, permissions=perms),
            body={"choices": choices},
        )

    def test_an_undecided_conflict_parks_the_run(self, invoke, claims, observed):
        from domain.import_state import JobState

        job_id, result = self._park(invoke, claims, observed)
        assert result["parked"] is True
        assert result["unresolved_conflicts"] == ["greeting"]
        job = _imports().get_job(TENANT, job_id)
        assert job.state == JobState.AWAITING_CONFLICT_RESOLUTION.value
        assert job.task_token == "tok-conflicts-1"

    def test_a_parked_update_offers_the_action(self, invoke, claims, observed):
        job_id, _ = self._park(invoke, claims, observed)
        resp = invoke(
            "GET",
            f"/templates/imports/{job_id}",
            claims=claims(tenant=TENANT, permissions=f"{IMPORT},templates:read"),
        )
        assert "resolve_conflicts" in resp["body"]["data"]["availableActions"]

    def test_answering_resumes_the_waiting_task(self, invoke, claims, observed):
        from domain.import_state import JobState

        job_id, _ = self._park(invoke, claims, observed)
        resp = self._resolve(invoke, claims, job_id, {"greeting": "keep_mine"})
        assert resp["statusCode"] == 202, resp["body"]

        job = _imports().get_job(TENANT, job_id)
        assert job.state == JobState.IN_PROGRESS.value
        assert job.run_parameters.update.choices == {"greeting": "keep_mine"}
        # The token the park stored is the one the resume carries.
        assert self._callback_calls["resume"], "the waiting task was never resumed"
        assert self._callback_calls["resume"][0]["task_token"] == "tok-conflicts-1"

    def test_a_partial_answer_is_refused_rather_than_re_parking(self, invoke, claims, observed):
        """Resuming with a conflict still open would just park the job again."""
        job_id, _ = self._park(invoke, claims, observed)
        resp = self._resolve(invoke, claims, job_id, {})
        assert resp["statusCode"] == 409
        assert "still undecided" in resp["body"]["error"]["message"]
        assert "'greeting'" in resp["body"]["error"]["message"]

    def test_answers_given_at_submit_are_merged_not_replaced(self, invoke, claims, observed):
        """`set_update_choices` writes the attribute whole, so passing only this request's
        answers would silently discard the earlier ones and re-park the job."""
        observed["state"]["rt-greet_card"]["data"]["content"] = "my own card"
        observed["state"]["rt-greeting"]["data"]["content"] = "my own greeting"
        # `_seed_two_versions` seeds 1.0.0 with two resources, so the second call is what
        # publishes `res-greet_card@2.0.0` — the release the BASE render reads. Order
        # matters only in that this one must come second, or its 1.0.0 package release is
        # overwritten by the two-resource one and stops matching the job's frozen plan.
        _seed_two_versions(target=("app", "greeting", "greet_card"))
        _seed_package_version("1.0.0", ("app", "greeting", "greet_card"))
        source = _landed_job(
            resources=(
                ("app", "rt-app"),
                ("greeting", "rt-greeting"),
                ("greet_card", "rt-greet_card"),
            )
        )
        update_id = _submit(
            invoke,
            claims,
            source,
            body={"toVersion": "2.0.0", "choices": {"greeting": "keep_mine"}},
        )["body"]["data"]["jobId"]

        from workers.import_task.handler import handler as task_handler

        result = task_handler({"action": "plan", "tenant_id": TENANT, "job_id": update_id}, None)
        assert result["unresolved_conflicts"] == ["greet_card"]
        task_handler(
            {"action": "park", "tenant_id": TENANT, "job_id": update_id, "task_token": "tok-2"},
            None,
        )
        resp = self._resolve(invoke, claims, update_id, {"greet_card": "keep_mine"})
        assert resp["statusCode"] == 202, resp["body"]
        job = _imports().get_job(TENANT, update_id)
        assert job.run_parameters.update.choices == {
            "greeting": "keep_mine",
            "greet_card": "keep_mine",
        }

    def test_two_callers_answering_the_same_park_cannot_lose_an_answer(
        self, invoke, claims, observed
    ):
        """The route merges, so it reads the existing choices and writes the union.

        Without a version guard both callers read the same set, both write a union, and the
        second silently drops the first's answer — the parked-state condition cannot see it
        because both are parked throughout. `set_bindings` has always guarded on version;
        `set_update_choices` did not until the merge made it a read-modify-write.
        """
        job_id, _ = self._park(invoke, claims, observed)
        job = _imports().get_job(TENANT, job_id)
        # First answer lands and moves the version.
        assert self._resolve(invoke, claims, job_id, {"greeting": "keep_mine"})["statusCode"] == 202
        # A second write computed against the STALE version must be refused, not applied.
        from domain.errors import JobStateConflictError

        with pytest.raises(JobStateConflictError):
            _imports().set_update_choices(
                tenant_id=TENANT,
                job_id=job_id,
                choices={"greeting": "take_theirs"},
                expected_version=job.version,
            )
        assert _imports().get_job(TENANT, job_id).run_parameters.update.choices == {
            "greeting": "keep_mine"
        }

    def test_a_park_whose_credential_is_gone_finalizes_rather_than_hanging(
        self, invoke, claims, observed, monkeypatch
    ):
        """`resume_waiting_task` raises ``ParkExpiredError`` when there is no token.

        The route transitions to `in_progress` *before* resuming, deliberately — the
        bindings route does the same — so it has to answer for that when the resume fails.
        It does: the job is put where its contents say it is instead of being left
        `in_progress` with nothing running behind it.
        """
        import infra.sfn_callback as callback
        from domain.errors import ParkExpiredError
        from domain.import_state import is_terminal

        job_id, _ = self._park(invoke, claims, observed)

        def _dead(**_kw):
            raise ParkExpiredError("the park has ended")

        monkeypatch.setattr(callback, "resume_waiting_task", _dead)
        resp = self._resolve(invoke, claims, job_id, {"greeting": "keep_mine"})
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-026"
        job = _imports().get_job(TENANT, job_id)
        assert is_terminal(job.state), job.state

    def test_a_choice_the_frozen_plan_does_not_offer_is_refused(self, invoke, claims, observed):
        """Judged against the FROZEN plan, not a fresh one: an answer arriving hours later
        must be validated against the diff the person actually saw."""
        job_id, _ = self._park(invoke, claims, observed)
        resp = self._resolve(invoke, claims, job_id, {"app": "take_theirs"})
        assert resp["statusCode"] == 409
        assert "no conflict to resolve" in resp["body"]["error"]["message"]

    def test_resolving_needs_the_import_capability(self, invoke, claims, observed):
        job_id, _ = self._park(invoke, claims, observed)
        resp = self._resolve(
            invoke, claims, job_id, {"greeting": "keep_mine"}, perms="templates:read"
        )
        assert resp["statusCode"] == 403

    def test_an_import_job_has_no_conflicts_to_resolve(self, invoke, claims, observed):
        _seed_two_versions()
        source = _landed_job()
        resp = self._resolve(invoke, claims, source, {})
        assert resp["statusCode"] == 409
        assert "not an update" in resp["body"]["error"]["message"]


# ---------------------------------------------------------------------------
# A release that adds a variable
# ---------------------------------------------------------------------------


class TestAReleaseThatAddsAVariable:
    """The transition that used to have no way through.

    The update path carries the originating import's variables forward verbatim, on
    purpose — re-collecting them would let a caller change an input under cover of an
    update. But a new release is entitled to declare a variable the original import
    never had, and the originating job cannot have a value for it. Rendering the target
    then raised ``TEMPLATE-013`` inside the planner, where the broad per-resource handler
    turned it into "this resource could not be rendered for comparison": a message that
    names the symptom, on a ``REFUSED`` row that accepts no answer, for a plan that could
    never be submitted.

    So the values are now collectable — and only the new ones.
    """

    def _job(self, *, variables=None):
        _seed_package_version("1.0.0", ("app", "notifier"))
        _seed_package_version("2.0.0", ("app", "notifier"))
        return _landed_job(
            resources=(("app", "rt-app"), ("notifier", "rt-notifier")), variables=variables
        )

    def test_the_preview_names_the_variable_and_says_what_to_do_about_it(
        self, invoke, claims, observed
    ):
        resp = _preview(invoke, claims, self._job())
        assert resp["statusCode"] == 200, resp["body"]
        plan = resp["body"]["data"]

        assert plan["missingVariables"] == ["notify_channel"]
        assert plan["blocked"] is True
        declared = {v["name"]: v for v in plan["variables"]}
        assert declared["notify_channel"]["required"] is True
        assert declared["notify_channel"]["supplied"] is False

        # The resource still cannot be rendered without a value — that part is honest.
        # What changed is the reason: it names the value and the remedy, instead of
        # "this resource could not be rendered for comparison", which reads as a fault
        # in the release and sends the user nowhere they can act.
        row = next(r for r in plan["resources"] if r["resourceLogicalId"] == "notifier")
        assert "notify_channel" in row["reason"]
        assert "Supply it with the upgrade" in row["reason"]

    def test_supplying_it_unblocks_the_plan_and_renders_the_target(self, invoke, claims, observed):
        resp = _preview(
            invoke, claims, self._job(), body={"variables": {"notify_channel": "#newsroom"}}
        )
        assert resp["statusCode"] == 200, resp["body"]
        plan = resp["body"]["data"]

        assert plan["missingVariables"] == []
        assert plan["blocked"] is False
        # The value reached substitution: the diff the user is asked to approve carries
        # the rendered channel, not the literal token.
        changes = [
            c
            for r in plan["resources"]
            if r["resourceLogicalId"] == "notifier"
            for c in r["templateChanges"]
        ]
        assert any("#newsroom" in json.dumps(c) for c in changes), changes

    def test_a_submit_without_it_says_which_values_are_needed(self, invoke, claims, observed):
        resp = _submit(invoke, claims, self._job())
        assert resp["statusCode"] == 409, resp["body"]
        message = resp["body"]["error"]["message"]
        assert "notify_channel" in message
        # Named as a missing input, not as an unanswerable refusal — the two send a user
        # to different places, and only one of them is somewhere they can act.
        assert "did not supply" in message

    def test_a_submit_with_it_starts_and_the_job_carries_the_merged_values(
        self, invoke, claims, observed
    ):
        job_id = self._job()
        resp = _submit(
            invoke,
            claims,
            job_id,
            body={"toVersion": "2.0.0", "variables": {"notify_channel": "#newsroom"}},
        )
        assert resp["statusCode"] == 202, resp["body"]

        update_job_id = resp["body"]["data"]["jobId"]
        update_job = _imports().get_job(TENANT, update_job_id)
        assert update_job.run_parameters.variables == {"notify_channel": "#newsroom"}
        # The frozen plan carries the TARGET's declarations, because the executor
        # re-renders from it. The source's would fail every resource that references the
        # new variable — the same failure, moved from preview to execution.
        assert [v["name"] for v in update_job.run_parameters.plan["variables"]] == [
            "notify_channel"
        ]

    def test_it_refuses_to_restate_a_variable_the_import_already_supplied(
        self, invoke, claims, observed
    ):
        job_id = self._job(variables={"notify_channel": "#original"})

        resp = _preview(invoke, claims, job_id, body={"variables": {"notify_channel": "#hijacked"}})
        assert resp["statusCode"] == 409, resp["body"]
        assert "cannot change a variable" in resp["body"]["error"]["message"]

    def test_a_variable_the_import_already_carries_needs_no_answer(self, invoke, claims, observed):
        """The other half of the rule: carried-over values still satisfy the target.

        Only a variable the release ADDS is ever asked for, so an import that already
        supplied one updates with no new input at all.
        """
        resp = _preview(invoke, claims, self._job(variables={"notify_channel": "#original"}))
        assert resp["statusCode"] == 200, resp["body"]
        plan = resp["body"]["data"]
        assert plan["missingVariables"] == []
        assert plan["newVariables"] == []
        assert plan["blocked"] is False

    def test_it_refuses_a_variable_the_target_does_not_declare(self, invoke, claims, observed):
        resp = _submit(
            invoke,
            claims,
            self._job(),
            body={"toVersion": "2.0.0", "variables": {"notify_chanel": "#typo"}},
        )
        assert resp["statusCode"] == 409, resp["body"]
        assert "declares no such variable" in resp["body"]["error"]["message"]


# ---------------------------------------------------------------------------
# Shared installations — reading, installing alongside, and uninstalling
# ---------------------------------------------------------------------------


def _seed_second_package(range_: str = "^2.0.0", *, package_id: str = "pkg-2") -> None:
    """Another package that references the same resource the tenant runs from pkg-1."""
    from domain.models import Package, PackageRelease, ResolvedResource
    from infra.repositories import _package_release_sk, _system_pk

    repo = _repo()
    repo.put_package(Package(package_id=package_id, name="Second Suite"))
    _table().put_item(
        Item={
            "PK": _system_pk(),
            "SK": _package_release_sk(package_id, "1.0.0"),
            "entity_type": "PackageRelease",
            **PackageRelease(
                package_id=package_id,
                package_release_version="1.0.0",
                resolved_resources=[
                    ResolvedResource(
                        resource_logical_id="shared.app",
                        kind="pipeline",
                        standalone_resource_id="res-app",
                        resource_version="3.0.0" if range_.startswith("^3") else "2.0.0",
                        declared_version_range=range_,
                    )
                ],
            ).model_dump(mode="json", exclude_none=True),
        }
    )


class TestInstallationReads:
    def test_the_list_names_every_installation(self, invoke, claims, observed):
        _seed_two_versions()
        _landed_job()
        resp = invoke(
            "GET",
            "/templates/installations",
            claims=claims(tenant=TENANT, permissions="templates:read"),
        )
        assert resp["statusCode"] == 200
        items = resp["body"]["data"]["items"]
        assert [i["installation"] for i in items] == ["package:pkg-1"]
        assert items[0]["version"] == "1.0.0"

    def test_the_detail_carries_each_shared_record(self, invoke, claims, observed):
        _seed_two_versions()
        _landed_job()
        resp = invoke(
            "GET",
            "/templates/installations/package/pkg-1",
            claims=claims(tenant=TENANT, permissions="templates:read"),
        )
        body = resp["body"]["data"]
        keys = {r["resourceKey"] for r in body["installedResources"]}
        assert keys == {"pipeline:res-app", "prompt:res-greeting"}

    def test_an_installed_resource_lists_its_consumers(self, invoke, claims, observed):
        _seed_two_versions()
        _landed_job()
        resp = invoke(
            "GET",
            "/templates/installed-resources/pipeline/res-app",
            claims=claims(tenant=TENANT, permissions="templates:read"),
        )
        assert resp["statusCode"] == 200
        assert [c["installation"] for c in resp["body"]["data"]["consumers"]] == ["package:pkg-1"]

    def test_an_uninstalled_entry_is_not_found(self, invoke, claims, observed):
        resp = invoke(
            "GET",
            "/templates/installations/package/nope",
            claims=claims(tenant=TENANT, permissions="templates:read"),
        )
        assert resp["statusCode"] == 404


class TestInstallingAlongside:
    def test_a_second_package_adopts_the_shared_resource(self, invoke, claims, observed):
        _seed_two_versions()
        _landed_job()
        _seed_second_package("^2.0.0")
        resp = invoke(
            "POST",
            "/templates/packages/pkg-2/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={},
        )
        assert resp["statusCode"] == 200, resp["body"]
        installation = resp["body"]["data"]["installation"]
        assert installation["executable"] is True
        [row] = installation["resolution"]["resources"]
        assert row["action"] == "adopt"
        assert row["toVersion"] == "2.0.0"

    def test_a_minimum_the_installed_copy_misses_is_an_upgrade(self, invoke, claims, observed):
        _seed_two_versions()
        _landed_job()
        _seed_second_package("^3.0.0")
        # pkg-1 accepts only ^2.0.0, so 3.0.0 would strand it: blocked, with pkg-1's 2.0.0
        # named as the release that clears it.
        resp = invoke(
            "POST",
            "/templates/packages/pkg-2/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={},
        )
        installation = resp["body"]["data"]["installation"]
        assert installation["executable"] is False
        [blocked] = installation["blockers"]
        assert blocked["blocker"]["reason"] == "incompatible_consumer"
        assert blocked["blocker"]["remedies"] == [
            {"installation": "package:pkg-1", "upgradeTo": "2.0.0"}
        ]

    def test_a_blocked_install_is_refused_before_any_job_exists(self, invoke, claims, observed):
        _seed_two_versions()
        _landed_job()
        _seed_second_package("^3.0.0")
        resp = invoke(
            "POST",
            "/templates/packages/pkg-2/releases/1.0.0/import",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={},
        )
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-033"

    def test_a_resource_another_job_is_creating_is_busy(self, invoke, claims, observed):
        _seed_second_package("^2.0.0")
        _seed_resource_release("res-app", "2.0.0", "pipeline")
        _installations().lease_for_create(
            TENANT,
            resource_key="pipeline:res-app",
            job_id="other-job",
            kind="pipeline",
            resource_ref="res-app",
            destination="pipelines",
            version="2.0.0",
        )
        resp = invoke(
            "POST",
            "/templates/packages/pkg-2/releases/1.0.0/import",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={},
        )
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-033"
        assert "being changed by other-job" in resp["body"]["error"]["message"]


class TestUninstall:
    def _uninstall(self, invoke, claims, perms=IMPORT):
        return invoke(
            "DELETE",
            "/templates/installations/package/pkg-1",
            claims=claims(tenant=TENANT, permissions=perms),
        )

    def test_an_editor_may_uninstall(self, invoke, claims, observed):
        _seed_two_versions()
        _landed_job()
        resp = self._uninstall(invoke, claims)
        assert resp["statusCode"] == 202, resp["body"]
        job = _imports().get_job(TENANT, resp["body"]["data"]["jobId"])
        assert job.kind == "uninstall"
        dispositions = {r["disposition"] for r in job.run_parameters.update.plan["resources"]}
        assert dispositions == {"removed_from_template"}
        assert _installations().get_installation(TENANT, "package", "pkg-1").state == "uninstalling"

    def test_a_deploy_installed_entry_needs_admin(self, invoke, claims, observed):
        _seed_two_versions()
        _landed_job()
        installation = _installations().get_installation(TENANT, "package", "pkg-1")
        _installations().put_installation(
            TENANT, installation.model_copy(update={"system_installed": True})
        )
        assert self._uninstall(invoke, claims)["statusCode"] == 403
        assert self._uninstall(invoke, claims, perms=f"{IMPORT},{ADMIN}")["statusCode"] == 202

    def test_uninstall_needs_the_import_capability(self, invoke, claims, observed):
        _seed_two_versions()
        _landed_job()
        assert self._uninstall(invoke, claims, perms="templates:read")["statusCode"] == 403


class TestAnUpgradeThatDropsAResource:
    """A resource the new release no longer references is released — its shared record
    must be addressable from the frozen plan, or the release silently does nothing."""

    def test_the_dropped_resource_carries_its_shared_key_on_the_plan(
        self, invoke, claims, observed
    ):
        _seed_two_versions(target=("app",))
        _landed_job()
        resp = _submit(invoke, claims, None)
        assert resp["statusCode"] == 202, resp["body"]
        job = _imports().get_job(TENANT, resp["body"]["data"]["jobId"])
        rows = {r["resource_logical_id"]: r for r in job.run_parameters.plan["resources"]}
        assert rows["greeting"]["action"] == "release"
        assert rows["greeting"]["resource_key"] == "prompt:res-greeting"


class TestARefusedSubmitLeavesTheInstallationAlone:
    def test_a_lease_refusal_does_not_strand_the_installation_in_upgrading(
        self, invoke, claims, observed, monkeypatch
    ):
        import routes.imports as imports_routes
        from domain.errors import ResourceBusyError

        def busy(*_a, **_k):
            raise ResourceBusyError("taken", resource_key="pipeline:res-app")

        monkeypatch.setattr(imports_routes, "take_leases", busy)
        _seed_two_versions()
        _landed_job()
        resp = _submit(invoke, claims, None)
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-034"
        assert _installations().get_installation(TENANT, "package", "pkg-1").state == "installed"

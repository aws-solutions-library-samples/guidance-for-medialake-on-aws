"""Tests for the liveness owner.

Against moto DynamoDB rather than a fake repository, because the two properties that
matter are properties of *conditional writes*: an event for a resource Templates never
created must write nothing, and a redelivered event must be refused rather than
re-applied. A fake repository can only be made to agree.

The third property has no write at all and is the easiest to lose in a refactor: the
**job item is never touched**. It is asserted by comparing the raw item before and
after, not by trusting that nothing in the handler mentions it.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

_TEMPLATES_ROOT = str(Path(__file__).resolve().parents[3] / "src" / "templates")
if _TEMPLATES_ROOT not in sys.path:
    sys.path.insert(0, _TEMPLATES_ROOT)

from templates.domain.import_job import RunParameters, job_sk  # noqa: E402
from templates.domain.import_state import JobState  # noqa: E402
from templates.infra.imports_repository import ImportsRepository  # noqa: E402

IMPORTS_TABLE = "test-lineage-events"
TENANT = "t-1"


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("TEMPLATE_IMPORTS_TABLE_NAME", IMPORTS_TABLE)
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
    monkeypatch.setenv("ENVIRONMENT", "test")


@pytest.fixture
def repo(env):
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
        import templates.infra.imports_repository as repo_mod

        previous = repo_mod._dynamodb
        repo_mod._dynamodb = resource
        try:
            yield ImportsRepository(IMPORTS_TABLE, dynamodb_resource=resource)
        finally:
            repo_mod._dynamodb = previous


@pytest.fixture
def context():
    """The Powertools middleware reads the Lambda context, so it cannot be ``None``."""
    ctx = MagicMock()
    ctx.function_name = "ml2-dev-lambda-templates-lineage-events"
    ctx.memory_limit_in_mb = 1024
    ctx.invoked_function_arn = (
        "arn:aws:lambda:us-east-1:123456789012:function:templates-lineage-events"
    )
    ctx.aws_request_id = "test-request-id"
    ctx.get_remaining_time_in_millis.return_value = 30000
    return ctx


@pytest.fixture
def handler(context):
    """The worker module, with its context argument already bound."""
    import templates.workers.lineage_events.handler as module

    class _Bound:
        def handler(self, event, _ctx=None):
            return module.handler(event, context)

        def __getattr__(self, name):
            return getattr(module, name)

    return _Bound()


def _import_one(repo, *, destination="pipelines", runtime_id="pipe-1", entry_id="pkg-1"):
    """Run a real one-resource import to completion so all three items exist."""
    job = repo.create_job(
        tenant_id=TENANT,
        run_parameters=RunParameters(
            entry={"plane": "package", "entry_id": entry_id, "version": "1.0.0"},
            plan={
                "resources": [
                    {
                        "resource_logical_id": "a",
                        "destination": destination,
                        "resource_key": f"{_KIND[destination]}:{runtime_id}",
                    }
                ]
            },
        ),
        resource_states={
            "a": {
                "create_status": "pending",
                "rollback_status": "none",
                "runtime_resource_id": None,
                "possibly_created": False,
            }
        },
        performed_by="u-1",
    )
    current = repo.transition(
        tenant_id=TENANT,
        job_id=job.job_id,
        from_state=JobState.PENDING.value,
        to_state=JobState.VALIDATING.value,
        expected_version=job.version,
    )
    current = repo.transition(
        tenant_id=TENANT,
        job_id=job.job_id,
        from_state=JobState.VALIDATING.value,
        to_state=JobState.IN_PROGRESS.value,
        expected_version=current.version,
    )
    current = repo.set_resource_state(
        tenant_id=TENANT,
        job_id=job.job_id,
        resource_logical_id="a",
        create_status="created",
        runtime_resource_id=runtime_id,
    )
    repo.transition(
        tenant_id=TENANT,
        job_id=job.job_id,
        from_state=JobState.IN_PROGRESS.value,
        to_state=JobState.COMPLETED.value,
        expected_version=current.version,
    )
    # The shared record the create phase would have landed.
    repo.table.put_item(
        Item={
            "PK": f"TENANT#{TENANT}",
            "SK": f"IRES#{_KIND[destination]}:{runtime_id}",
            "resource_key": f"{_KIND[destination]}:{runtime_id}",
            "kind": _KIND[destination],
            "resource_ref": runtime_id,
            "destination": destination,
            "runtime_resource_id": runtime_id,
            "version": "1.0.0",
            "state": "live",
            "consumers": {
                f"package:{entry_id}": {
                    "logical_id": "a",
                    "declared_range": "^1.0.0",
                    "pinned_version": "1.0.0",
                }
            },
        }
    )
    return job


_KIND = {"pipelines": "pipeline", "prompts": "prompt", "agents": "agent", "skills": "skill"}


def _installed(repo, destination="pipelines", runtime_id="pipe-1"):
    return _raw(repo, f"IRES#{_KIND[destination]}:{runtime_id}")


def _event(
    *,
    source="media-lake.pipelines",
    detail_type="PipelineDeleted",
    detail=None,
    envelope_id="ebid-1",
):
    return {
        "id": envelope_id,
        "source": source,
        "detail-type": detail_type,
        "detail": detail if detail is not None else {},
    }


def _raw(repo, sk):
    return repo.table.get_item(Key={"PK": f"TENANT#{TENANT}", "SK": sk}, ConsistentRead=True).get(
        "Item"
    )


class TestRemoval:
    def test_a_deletion_marks_the_lineage_and_the_installed_resource(self, repo, handler):
        _import_one(repo)
        assert _installed(repo) is not None

        result = handler.handler(
            _event(detail={"pipeline_id": "pipe-1", "tenant_id": TENANT, "event_id": "evt-1"}),
            None,
        )
        assert result["applied"] is True

        lineage = repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pipe-1")
        assert lineage.live is False
        assert lineage.removed_reason == "destination_removed"
        # The shared record becomes a marker: the next install creates it again (the
        # name is free) instead of adopting an id that no longer resolves.
        assert _installed(repo)["state"] == "removed"

    def test_the_job_item_is_not_written(self, repo, handler):
        job = _import_one(repo)
        before = _raw(repo, job_sk(job.job_id))
        handler.handler(
            _event(detail={"pipeline_id": "pipe-1", "tenant_id": TENANT, "event_id": "evt-1"}),
            None,
        )
        assert _raw(repo, job_sk(job.job_id)) == before

    def test_one_of_two_resources_deleted_keeps_the_other(self, repo, handler):
        _import_one(repo, runtime_id="pipe-1")
        _import_one(repo, runtime_id="pipe-2")
        handler.handler(
            _event(detail={"pipeline_id": "pipe-1", "tenant_id": TENANT, "event_id": "evt-1"}),
            None,
        )
        assert _installed(repo, runtime_id="pipe-1")["state"] == "removed"
        assert _installed(repo, runtime_id="pipe-2")["state"] == "live"

    def test_an_archived_prompt_counts_as_removed(self, repo, handler):
        # Prompts archive rather than delete. Reading only `*Deleted` events would
        # leave every archived prompt marked live forever.
        _import_one(repo, destination="prompts", runtime_id="prompt-1", entry_id="pkg-p")
        handler.handler(
            _event(
                source="media-lake.prompts",
                detail_type="PromptArchived",
                detail={"prompt_id": "prompt-1", "tenant_id": TENANT, "event_id": "evt-1"},
            ),
            None,
        )
        assert (
            repo.get_lineage(TENANT, destination="prompts", runtime_resource_id="prompt-1").live
            is False
        )

    def test_the_echo_of_an_uninstall_archive_keeps_the_uninstall_reason(self, repo, handler):
        """An uninstall archives the prompt and marks the record ``uninstalled``; the Prompts
        service then publishes PromptArchived for that same archive. Applying the echo used
        to relabel the record ``destination_removed`` — the tenant's archive — so the
        reinstall blocked instead of restoring it (found on a dev deployment)."""
        _import_one(repo, destination="prompts", runtime_id="prompt-1", entry_id="pkg-p")
        from templates.infra.installations_repository import InstallationsRepository

        installations = InstallationsRepository(repo._table_name, repo._resource)
        installations.mark_removed(
            TENANT,
            resource_key="prompt:prompt-1",
            runtime_resource_id="prompt-1",
            reason="uninstalled",
        )
        handler.handler(
            _event(
                source="media-lake.prompts",
                detail_type="PromptArchived",
                detail={"prompt_id": "prompt-1", "tenant_id": TENANT, "event_id": "evt-1"},
            ),
            None,
        )
        record = _installed(repo, "prompts", "prompt-1")
        assert (record["state"], record["removed_reason"]) == ("removed", "uninstalled")

    def test_a_tenant_archive_of_a_live_prompt_is_the_tenants(self, repo, handler):
        _import_one(repo, destination="prompts", runtime_id="prompt-1", entry_id="pkg-p")
        handler.handler(
            _event(
                source="media-lake.prompts",
                detail_type="PromptArchived",
                detail={"prompt_id": "prompt-1", "tenant_id": TENANT, "event_id": "evt-1"},
            ),
            None,
        )
        assert _installed(repo, "prompts", "prompt-1")["removed_reason"] == "destination_removed"

    def test_a_restored_prompt_becomes_live_again(self, repo, handler):
        # Liveness is not monotonically decreasing, and an entry left marked
        # un-imported while a restored resource runs is exactly as wrong as the reverse.
        _import_one(repo, destination="prompts", runtime_id="prompt-1", entry_id="pkg-p")
        handler.handler(
            _event(
                source="media-lake.prompts",
                detail_type="PromptArchived",
                detail={"prompt_id": "prompt-1", "tenant_id": TENANT, "event_id": "evt-1"},
            ),
            None,
        )
        assert _installed(repo, "prompts", "prompt-1")["state"] == "removed"

        handler.handler(
            _event(
                source="media-lake.prompts",
                detail_type="PromptRestored",
                detail={"prompt_id": "prompt-1", "tenant_id": TENANT, "event_id": "evt-2"},
            ),
            None,
        )
        lineage = repo.get_lineage(TENANT, destination="prompts", runtime_resource_id="prompt-1")
        assert lineage.live is True
        assert lineage.removed_at is None
        # Restored as the same shared resource, so a reinstall adopts it.
        assert _installed(repo, "prompts", "prompt-1")["state"] == "live"


class TestIgnoredEvents:
    def test_a_deletion_of_a_resource_templates_never_created_writes_nothing(self, repo, handler):
        result = handler.handler(
            _event(
                detail={"pipeline_id": "made-by-hand", "tenant_id": TENANT, "event_id": "evt-1"}
            ),
            None,
        )
        assert result == {"applied": False, "reason": "unknown_or_duplicate"}
        assert _raw(repo, "LINEAGE#pipelines#made-by-hand") is None

    def test_an_event_outside_the_vocabulary_is_ignored_not_failed(self, repo, handler):
        # An over-broad rule is a deployment problem; failing the invocation would
        # dead-letter events that are simply not ours.
        result = handler.handler(
            _event(source="media-lake.assets", detail_type="AssetPermanentlyDeleted"),
            None,
        )
        assert result == {"applied": False, "reason": "unrecognised_event"}

    def test_a_non_deletion_from_a_tracked_source_is_ignored(self, repo, handler):
        result = handler.handler(
            _event(detail_type="PipelineUpdated", detail={"pipeline_id": "pipe-1"}),
            None,
        )
        assert result["applied"] is False

    def test_a_deletion_in_another_tenant_does_not_touch_this_one(self, repo, handler):
        _import_one(repo)
        handler.handler(
            _event(detail={"pipeline_id": "pipe-1", "tenant_id": "t-other", "event_id": "evt-1"}),
            None,
        )
        assert (
            repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pipe-1").live
            is True
        )


class TestDeduplication:
    def test_a_redelivered_event_is_applied_once(self, repo, handler):
        _import_one(repo)
        event = _event(detail={"pipeline_id": "pipe-1", "tenant_id": TENANT, "event_id": "evt-1"})
        assert handler.handler(event, None)["applied"] is True
        assert handler.handler(event, None) == {
            "applied": False,
            "reason": "unknown_or_duplicate",
        }

    def test_the_envelope_id_is_the_dedupe_key_when_detail_carries_none(self, repo, handler):
        # An event published by a path that does not stamp `detail.event_id` must still
        # have a dedupe key: a missing key cannot mean "apply every time".
        _import_one(repo)
        event = _event(detail={"pipeline_id": "pipe-1", "tenant_id": TENANT}, envelope_id="eb-9")
        assert handler.handler(event, None)["applied"] is True
        assert handler.handler(event, None)["applied"] is False
        assert (
            repo.get_lineage(
                TENANT, destination="pipelines", runtime_resource_id="pipe-1"
            ).last_event_id
            == "eb-9"
        )


class TestMalformedEvents:
    @pytest.mark.parametrize(
        "detail",
        [
            {"pipeline_id": "pipe-1", "event_id": "evt-1"},  # no tenant
            {"tenant_id": TENANT, "event_id": "evt-1"},  # no subject
        ],
    )
    def test_a_contract_break_is_raised_rather_than_swallowed(self, repo, handler, detail):
        # Silently dropping it would leave a deleted resource marked live with nothing
        # to show why. Raised so the rule's retry and DLQ can do their job.
        with pytest.raises(ValueError):
            handler.handler(_event(detail=detail, envelope_id=""), None)

    def test_a_missing_dedupe_key_is_a_contract_break(self, repo, handler):
        with pytest.raises(ValueError):
            handler.handler(
                _event(detail={"pipeline_id": "pipe-1", "tenant_id": TENANT}, envelope_id=""),
                None,
            )


class TestAggregateFailureIsolation:
    def test_a_failed_badge_update_does_not_fail_the_lineage_write(
        self, repo, handler, monkeypatch
    ):
        # The lineage item is the authority and has already been written; failing here
        # would re-deliver the event and re-run a write that is already correct.
        _import_one(repo)
        import templates.infra.installations_repository as installs  # noqa: PLC0415

        monkeypatch.setattr(
            installs.InstallationsRepository,
            "mark_removed",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("throttled")),
        )
        result = handler.handler(
            _event(detail={"pipeline_id": "pipe-1", "tenant_id": TENANT, "event_id": "evt-1"}),
            None,
        )
        assert result["applied"] is True
        assert (
            repo.get_lineage(TENANT, destination="pipelines", runtime_resource_id="pipe-1").live
            is False
        )


class TestAgentAndSkillDeletionOnC6DetailBase:
    """`AgentDeleted` / `SkillDeleted` are events on `DetailBase`.

    `performed_by` replaces the former `deleted_by` on the shared
    `DetailBase` (contracts/events/{agent-deleted,skill-deleted}.schema.json). The
    liveness owner never read the actor — it reads `agent_id`/`skill_id` and
    `event_id` only — so a detail carrying the full `DetailBase` (with `performed_by`
    and no `deleted_by`) must still clear the badge. These rows assert that
    transparency rather than leaving the rename to review.
    """

    def _detail_base(self, **overrides) -> dict:
        """A `DetailBase` with `performed_by` — never the retired `deleted_by`."""
        base = {
            "tenant_id": TENANT,
            "event_id": "evt-c6-1",
            "correlation_id": "corr-1",
            "performed_by": "u-1",
            "schema_version": "1",
            "occurred_at": "2026-10-25T00:00:00Z",
        }
        base.update(overrides)
        return base

    def test_agent_deleted_on_detail_base_clears_the_badge(self, repo, handler):
        _import_one(repo, destination="agents", runtime_id="agent-1", entry_id="agent-pkg")
        assert _installed(repo, "agents", "agent-1")["state"] == "live"

        detail = self._detail_base(agent_id="agent-1")
        assert "deleted_by" not in detail  # performed_by replaces deleted_by
        result = handler.handler(
            _event(source="media-lake.agents", detail_type="AgentDeleted", detail=detail),
            None,
        )
        assert result["applied"] is True

        lineage = repo.get_lineage(TENANT, destination="agents", runtime_resource_id="agent-1")
        assert lineage.live is False
        assert lineage.removed_reason == "destination_removed"
        assert _installed(repo, "agents", "agent-1")["state"] == "removed"

    def test_skill_deleted_on_detail_base_clears_the_badge(self, repo, handler):
        _import_one(repo, destination="skills", runtime_id="skill-1", entry_id="skill-pkg")
        assert _installed(repo, "skills", "skill-1")["state"] == "live"

        detail = self._detail_base(event_id="evt-c6-2", skill_id="skill-1")
        assert "deleted_by" not in detail
        result = handler.handler(
            _event(source="media-lake.agents", detail_type="SkillDeleted", detail=detail),
            None,
        )
        assert result["applied"] is True

        lineage = repo.get_lineage(TENANT, destination="skills", runtime_resource_id="skill-1")
        assert lineage.live is False
        assert lineage.removed_reason == "destination_removed"
        assert _installed(repo, "skills", "skill-1")["state"] == "removed"

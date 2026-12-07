"""InstallationsRepository — the conditional writes shared resources depend on."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from templates.domain.errors import ResourceBusyError
from templates.domain.installations import ConsumerRecord, Installation, RenderContext
from templates.infra.installations_repository import InstallationsRepository

TABLE = "test-installations"
TENANT = "t-1"
KEY = "schema:interview"


@pytest.fixture
def repo():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        resource.create_table(
            TableName=TABLE,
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
        yield InstallationsRepository(TABLE, dynamodb_resource=resource)


def _consumer(lid="schema.interview", range_="^1.0.0"):
    return ConsumerRecord(logical_id=lid, declared_range=range_, pinned_version="1.0.0")


def _lease(repo, job="job-a"):
    repo.lease_for_create(
        TENANT,
        resource_key=KEY,
        job_id=job,
        kind="schema",
        resource_ref="interview",
        destination="schemas",
        version="1.0.0",
    )


def _land(repo, job="job-a", installation="package:a"):
    return repo.land(
        TENANT,
        resource_key=KEY,
        job_id=job,
        installation=installation,
        consumer=_consumer(),
        runtime_resource_id="blk-1",
        version="1.0.0",
        render=RenderContext(job_id=job, logical_id="schema.interview"),
    )


class TestLeases:
    def test_a_second_job_cannot_create_what_the_first_is_creating(self, repo):
        _lease(repo, "job-a")
        with pytest.raises(ResourceBusyError) as exc:
            _lease(repo, "job-b")
        assert exc.value.error_code == "TEMPLATE-034"

    def test_the_same_job_may_lease_again(self, repo):
        _lease(repo, "job-a")
        _lease(repo, "job-a")

    def test_an_expired_lease_can_be_taken_over(self, repo):
        _lease(repo, "job-a")
        repo.table.update_item(
            Key={"PK": f"TENANT#{TENANT}", "SK": f"IRES#{KEY}"},
            UpdateExpression="SET lease_expires_at = :past",
            ExpressionAttributeValues={":past": "2000-01-01T00:00:00.000000Z"},
        )
        _lease(repo, "job-b")
        assert repo.get_resource(TENANT, KEY).lease_job_id == "job-b"

    def test_a_live_resource_cannot_be_leased_for_create(self, repo):
        _lease(repo)
        _land(repo)
        with pytest.raises(ResourceBusyError):
            _lease(repo, "job-b")

    def test_only_the_lease_holder_lands(self, repo):
        _lease(repo, "job-a")
        with pytest.raises(ResourceBusyError):
            _land(repo, "job-b")
        record = _land(repo, "job-a")
        assert record.state == "live"
        assert record.lease_job_id is None
        assert set(record.consumers) == {"package:a"}

    def test_releasing_an_unlanded_create_deletes_the_pending_record(self, repo):
        _lease(repo)
        repo.release_lease(TENANT, resource_key=KEY, job_id="job-a")
        assert repo.get_resource(TENANT, KEY) is None

    def test_releasing_an_upgrade_lease_leaves_the_resource_live(self, repo):
        _lease(repo)
        _land(repo)
        repo.lease_for_upgrade(TENANT, resource_key=KEY, job_id="job-u", from_version="1.0.0")
        assert repo.get_resource(TENANT, KEY).state == "upgrading"
        repo.release_lease(TENANT, resource_key=KEY, job_id="job-u")
        record = repo.get_resource(TENANT, KEY)
        assert (record.state, record.lease_job_id, record.version) == ("live", None, "1.0.0")

    def test_an_upgrade_lease_is_refused_when_the_version_moved(self, repo):
        _lease(repo)
        _land(repo)
        with pytest.raises(ResourceBusyError):
            repo.lease_for_upgrade(TENANT, resource_key=KEY, job_id="job-u", from_version="0.9.0")


class TestConsumers:
    def test_adopt_adds_a_consumer_at_the_resolved_version_only(self, repo):
        _lease(repo)
        _land(repo)
        record = repo.adopt(
            TENANT,
            resource_key=KEY,
            installation="package:b",
            consumer=_consumer("schema.rel"),
            expected_version="1.0.0",
        )
        assert set(record.consumers) == {"package:a", "package:b"}
        with pytest.raises(ResourceBusyError):
            repo.adopt(
                TENANT,
                resource_key=KEY,
                installation="package:c",
                consumer=_consumer(),
                expected_version="2.0.0",
            )

    def test_release_reports_who_remains_and_delete_refuses_a_used_resource(self, repo):
        _lease(repo)
        _land(repo)
        repo.adopt(
            TENANT,
            resource_key=KEY,
            installation="package:b",
            consumer=_consumer(),
            expected_version="1.0.0",
        )
        after = repo.remove_consumer(TENANT, resource_key=KEY, installation="package:a")
        assert set(after.consumers) == {"package:b"}
        assert repo.delete_resource(TENANT, resource_key=KEY) is False
        repo.remove_consumer(TENANT, resource_key=KEY, installation="package:b")
        assert repo.delete_resource(TENANT, resource_key=KEY) is True

    def test_removal_is_conditional_on_the_runtime_id(self, repo):
        _lease(repo)
        _land(repo)
        assert repo.mark_removed(TENANT, resource_key=KEY, runtime_resource_id="old") is False
        assert repo.mark_removed(TENANT, resource_key=KEY, runtime_resource_id="blk-1") is True
        assert repo.get_resource(TENANT, KEY).state == "removed"

    def test_a_platform_destination_scope_marks_the_resource_platform_managed(self, repo):
        _lease(repo)
        record = repo.land(
            TENANT,
            resource_key=KEY,
            job_id="job-a",
            installation="package:a",
            consumer=_consumer(),
            runtime_resource_id="blk-1",
            version="1.0.0",
            render=RenderContext(job_id="job-a", logical_id="x"),
            destination_scope="platform",
        )
        assert record.scope == "platform"
        assert record.to_resolution().scope.value == "platform"


class TestInstallations:
    def test_a_write_is_conditional_on_the_revision_it_read(self, repo):
        first = repo.put_installation(
            TENANT, Installation(plane="package", entry_id="a", version="1.0.0")
        )
        assert first.revision == 1
        second = repo.put_installation(TENANT, first.model_copy(update={"version": "1.1.0"}))
        assert second.revision == 2
        with pytest.raises(Exception):  # noqa: B017 — the conditional check failing
            repo.put_installation(TENANT, first.model_copy(update={"version": "9.9.9"}))

    def test_a_page_of_installations_is_one_batch_read(self, repo):
        repo.put_installation(TENANT, Installation(plane="package", entry_id="a", version="1.0.0"))
        repo.put_installation(TENANT, Installation(plane="resource", entry_id="a", version="2.0.0"))
        found = repo.installations_for(
            TENANT, [("package", "a"), ("resource", "a"), ("package", "nope")]
        )
        assert set(found) == {"package:a", "resource:a"}
        assert [i.key for i in repo.list_installations(TENANT)] == ["package:a", "resource:a"]


def test_a_lease_outlives_the_longest_park():
    """A job parked awaiting bindings can wait up to the import machine's 30-day timeout.
    A lease that expired sooner would let a second job take over and create the resource
    while the first is still going to create it on resume."""
    from templates.infra.installations_repository import LEASE_SECONDS

    assert LEASE_SECONDS > 30 * 24 * 60 * 60


def test_removing_a_resource_clears_it_from_every_consumer(repo):
    """ "installed" follows liveness. When a destination deletes the resource, the
    installations that used it must stop listing it, or the catalog says the tenant has
    something they do not."""
    _lease(repo)
    _land(repo, installation="package:a")
    repo.adopt(
        TENANT,
        resource_key=KEY,
        installation="package:b",
        consumer=_consumer("rel"),
        expected_version="1.0.0",
    )
    for key, lid in (("a", "schema.interview"), ("b", "rel")):
        repo.put_installation(
            TENANT,
            Installation(
                plane="package",
                entry_id=key,
                version="1.0.0",
                resources={lid: KEY},
                runtime_ids={lid: "blk-1"},
                destinations={lid: "schemas"},
            ),
        )
    assert repo.mark_removed(TENANT, resource_key=KEY, runtime_resource_id="blk-1") is True
    a = repo.get_installation(TENANT, "package", "a")
    b = repo.get_installation(TENANT, "package", "b")
    assert a.runtime_ids == {} and a.installed is False
    assert b.runtime_ids == {} and b.installed is False


class TestRemovedAndRestored:
    def _two_installations(self, repo):
        _lease(repo)
        _land(repo, installation="package:a")
        repo.put_installation(
            TENANT,
            Installation(
                plane="package",
                entry_id="a",
                version="1.0.0",
                resources={"schema.interview": KEY},
                runtime_ids={"schema.interview": "blk-1"},
            ),
        )

    def test_removal_keeps_a_marker_with_its_consumers(self, repo):
        self._two_installations(repo)
        assert repo.mark_removed(TENANT, resource_key=KEY, runtime_resource_id="blk-1") is True
        record = repo.get_resource(TENANT, KEY)
        assert record.state == "removed"
        assert set(record.consumers) == {"package:a"}
        assert repo.get_installation(TENANT, "package", "a").runtime_ids == {}

    def test_a_restore_brings_it_back_live_and_listed(self, repo):
        self._two_installations(repo)
        repo.mark_removed(TENANT, resource_key=KEY, runtime_resource_id="blk-1")
        assert repo.mark_restored(TENANT, resource_key=KEY, runtime_resource_id="blk-1") is True
        assert repo.get_resource(TENANT, KEY).state == "live"
        assert repo.get_installation(TENANT, "package", "a").runtime_ids == {
            "schema.interview": "blk-1"
        }

    def test_a_restore_of_an_older_copy_touches_nothing(self, repo):
        self._two_installations(repo)
        repo.mark_removed(TENANT, resource_key=KEY, runtime_resource_id="blk-1")
        assert repo.mark_restored(TENANT, resource_key=KEY, runtime_resource_id="old") is False
        assert repo.get_resource(TENANT, KEY).state == "removed"

    def test_a_restore_of_a_live_resource_is_a_no_op(self, repo):
        self._two_installations(repo)
        assert repo.mark_restored(TENANT, resource_key=KEY, runtime_resource_id="blk-1") is False

    def test_a_marker_can_be_created_over(self, repo):
        self._two_installations(repo)
        repo.mark_removed(TENANT, resource_key=KEY, runtime_resource_id="blk-1")
        _lease(repo, "job-b")
        assert repo.get_resource(TENANT, KEY).state == "pending"


class TestReviveARetiredMarker:
    """A schema an uninstall retired is brought back by an upgrade lease on its marker."""

    def _retired(self, repo, reason="uninstalled"):
        _lease(repo)
        _land(repo)
        repo.remove_consumer(TENANT, resource_key=KEY, installation="package:a")
        assert repo.mark_removed(
            TENANT, resource_key=KEY, runtime_resource_id="blk-1", reason=reason
        )

    def test_the_marker_records_why_it_was_removed(self, repo):
        self._retired(repo, "uninstalled")
        record = repo.get_resource(TENANT, KEY)
        assert (record.state, record.removed_reason) == ("removed", "uninstalled")
        assert record.to_resolution().removed_reason == "uninstalled"

    def test_a_later_removal_by_the_destination_overwrites_the_reason(self, repo):
        self._retired(repo, "uninstalled")
        repo.mark_removed(
            TENANT, resource_key=KEY, runtime_resource_id="blk-1", reason="destination_removed"
        )
        assert repo.get_resource(TENANT, KEY).removed_reason == "destination_removed"

    def test_the_destinations_echo_of_our_own_removal_keeps_our_reason(self, repo):
        """Archiving a prompt on uninstall publishes PromptArchived; the lifecycle consumer
        applying it afterwards relabelled the uninstall as the tenant's archive and the
        reinstall blocked (found on a dev deployment)."""
        self._retired(repo, "uninstalled")
        repo.mark_removed(
            TENANT,
            resource_key=KEY,
            runtime_resource_id="blk-1",
            reason="destination_removed",
            keep_existing_reason=True,
        )
        assert repo.get_resource(TENANT, KEY).removed_reason == "uninstalled"

    def test_an_event_removal_of_a_live_resource_records_the_tenants_reason(self, repo):
        _lease(repo)
        _land(repo)
        repo.mark_removed(
            TENANT,
            resource_key=KEY,
            runtime_resource_id="blk-1",
            reason="destination_removed",
            keep_existing_reason=True,
        )
        assert repo.get_resource(TENANT, KEY).removed_reason == "destination_removed"

    def test_an_ordinary_upgrade_lease_refuses_a_marker(self, repo):
        self._retired(repo)
        with pytest.raises(ResourceBusyError):
            repo.lease_for_upgrade(TENANT, resource_key=KEY, job_id="job-r", from_version="1.0.0")

    def test_a_revive_lease_lands_live_and_forgets_the_removal(self, repo):
        self._retired(repo)
        repo.lease_for_upgrade(
            TENANT, resource_key=KEY, job_id="job-r", from_version="1.0.0", revive=True
        )
        leased = repo.get_resource(TENANT, KEY)
        assert (leased.state, leased.lease_job_id, leased.lease_revive) == (
            "upgrading",
            "job-r",
            True,
        )
        record = _land(repo, job="job-r", installation="package:b")
        assert (record.state, record.runtime_resource_id) == ("live", "blk-1")
        assert set(record.consumers) == {"package:b"}
        assert (record.removed_reason, record.lease_revive) == ("", False)

    def test_a_revive_that_does_not_land_puts_the_marker_back(self, repo):
        self._retired(repo)
        repo.lease_for_upgrade(
            TENANT, resource_key=KEY, job_id="job-r", from_version="1.0.0", revive=True
        )
        repo.release_lease(TENANT, resource_key=KEY, job_id="job-r")
        record = repo.get_resource(TENANT, KEY)
        assert (record.state, record.removed_reason, record.lease_job_id) == (
            "removed",
            "uninstalled",
            None,
        )
        assert record.lease_revive is False

    def test_the_same_job_may_take_its_revive_lease_again(self, repo):
        self._retired(repo)
        for _ in range(2):
            repo.lease_for_upgrade(
                TENANT, resource_key=KEY, job_id="job-r", from_version="1.0.0", revive=True
            )

    def test_another_job_cannot_take_a_held_revive_lease(self, repo):
        self._retired(repo)
        repo.lease_for_upgrade(
            TENANT, resource_key=KEY, job_id="job-r", from_version="1.0.0", revive=True
        )
        with pytest.raises(ResourceBusyError):
            repo.lease_for_upgrade(
                TENANT, resource_key=KEY, job_id="job-x", from_version="1.0.0", revive=True
            )

    def test_a_restore_clears_the_reason(self, repo):
        self._retired(repo)
        assert repo.mark_restored(TENANT, resource_key=KEY, runtime_resource_id="blk-1")
        assert repo.get_resource(TENANT, KEY).removed_reason == ""

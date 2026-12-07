"""Tag-based managed-queue discovery.

The discovery mechanism is the reason there is no queue registry to keep in sync,
so the tests that matter are about what happens when a tag is missing or the API
fails — the cases where a registry would simply have been wrong instead.
"""

from __future__ import annotations

import pytest
from infra.queue_discovery import (
    TAG_DLQ_KIND,
    TAG_DOMAIN,
    TAG_MANAGED,
    TAG_REPLAY_TARGET,
    TAG_ROLE,
    TAG_ROLE_DLQ,
    TAG_ROLE_MAIN,
    UNKNOWN_DOMAIN,
    QueueDiscovery,
    QueueInventory,
)

ACCOUNT_ARN = "arn:aws:sqs:us-east-1:123456789012"


def _mapping(name: str, **tags: str) -> dict:
    return {
        "ResourceARN": f"{ACCOUNT_ARN}:{name}",
        "Tags": [{"Key": key, "Value": value} for key, value in tags.items()],
    }


class FakeTagging:
    """Minimal ``resourcegroupstaggingapi`` double with optional paging."""

    def __init__(self, pages: list[list[dict]] | None = None, error: Exception | None = None):
        self._pages = pages if pages is not None else [[]]
        self._error = error
        self.calls: list[dict] = []

    def get_resources(self, **kwargs):
        if self._error is not None:
            raise self._error
        self.calls.append(kwargs)
        index = len(self.calls) - 1
        page = self._pages[index] if index < len(self._pages) else []
        token = "next" if index + 1 < len(self._pages) else ""
        return {"ResourceTagMappingList": page, "PaginationToken": token}


@pytest.fixture(autouse=True)
def _clear_cache():
    """The cache is class-level so it survives warm containers — and test cases."""
    QueueDiscovery.clear_cache()
    yield
    QueueDiscovery.clear_cache()


class TestTheDiscoveryCall:
    def test_it_filters_on_the_managed_tag_and_sqs_only(self):
        """Key presence with no Values matches any value, which is what "is this
        queue managed at all" means."""
        client = FakeTagging([[_mapping("ml2-dev-q", **{TAG_MANAGED: "true"})]])
        QueueDiscovery(tagging_client=client).inventory()

        assert client.calls[0]["TagFilters"] == [{"Key": TAG_MANAGED}]
        assert client.calls[0]["ResourceTypeFilters"] == ["sqs"]

    def test_it_follows_pagination(self):
        client = FakeTagging(
            [
                [_mapping("ml2-dev-a", **{TAG_MANAGED: "true"})],
                [_mapping("ml2-dev-b", **{TAG_MANAGED: "true"})],
            ]
        )
        inventory = QueueDiscovery(tagging_client=client).inventory()
        assert [q.name for q in inventory.queues] == ["ml2-dev-a", "ml2-dev-b"]
        assert len(client.calls) == 2

    def test_queues_are_sorted_for_a_stable_row_order(self):
        client = FakeTagging(
            [
                [
                    _mapping("ml2-dev-z", **{TAG_MANAGED: "true"}),
                    _mapping("ml2-dev-a", **{TAG_MANAGED: "true"}),
                ]
            ]
        )
        inventory = QueueDiscovery(tagging_client=client).inventory()
        assert [q.name for q in inventory.queues] == ["ml2-dev-a", "ml2-dev-z"]


class TestPrefixFiltering:
    """`GetResources` is account-wide; two deployments in one account must not mix."""

    def test_another_deployments_queues_are_excluded(self):
        client = FakeTagging(
            [
                [
                    _mapping("ml2-dev-mine", **{TAG_MANAGED: "true"}),
                    _mapping("other-prod-theirs", **{TAG_MANAGED: "true"}),
                ]
            ]
        )
        inventory = QueueDiscovery(tagging_client=client).inventory(name_prefix="ml2-dev-")
        assert [q.name for q in inventory.queues] == ["ml2-dev-mine"]

    def test_no_prefix_returns_everything(self):
        client = FakeTagging(
            [[_mapping("a", **{TAG_MANAGED: "true"}), _mapping("b", **{TAG_MANAGED: "true"})]]
        )
        assert len(QueueDiscovery(tagging_client=client).inventory().queues) == 2


class TestTagParsing:
    def test_a_fully_tagged_dead_letter_queue_is_understood(self):
        client = FakeTagging(
            [
                [
                    _mapping(
                        "ml2-dev-assets-dlq",
                        **{
                            TAG_MANAGED: "true",
                            TAG_DOMAIN: "assets",
                            TAG_ROLE: TAG_ROLE_DLQ,
                            TAG_DLQ_KIND: "redrive",
                            TAG_REPLAY_TARGET: "ml2-dev-assets",
                        },
                    )
                ]
            ]
        )
        queue = QueueDiscovery(tagging_client=client).inventory().queues[0]

        assert queue.domain == "assets"
        assert queue.is_dlq is True
        assert queue.dlq_kind == "redrive"
        assert queue.replay_target == "ml2-dev-assets"
        assert queue.arn.endswith(":ml2-dev-assets-dlq")

    def test_an_untagged_domain_becomes_unknown_not_empty(self):
        """A real value so the queue still groups, still appears in the per-domain
        view, and is obviously wrong to whoever looks at it."""
        client = FakeTagging([[_mapping("ml2-dev-q", **{TAG_MANAGED: "true"})]])
        assert QueueDiscovery(tagging_client=client).inventory().queues[0].domain == UNKNOWN_DOMAIN

    def test_an_untagged_role_defaults_to_main(self):
        """The safer of the two defaults: a main queue misread as a dead-letter queue
        would be offered as a replay source and could re-inject live traffic."""
        client = FakeTagging([[_mapping("ml2-dev-q", **{TAG_MANAGED: "true"})]])
        queue = QueueDiscovery(tagging_client=client).inventory().queues[0]
        assert queue.role == TAG_ROLE_MAIN
        assert queue.is_dlq is False

    def test_whitespace_in_tag_values_is_stripped(self):
        client = FakeTagging(
            [[_mapping("ml2-dev-q", **{TAG_MANAGED: "true", TAG_DOMAIN: "  assets  "})]]
        )
        assert QueueDiscovery(tagging_client=client).inventory().queues[0].domain == "assets"

    def test_an_entry_with_no_arn_is_skipped_rather_than_crashing(self):
        client = FakeTagging([[{"Tags": []}, _mapping("ml2-dev-q", **{TAG_MANAGED: "true"})]])
        assert len(QueueDiscovery(tagging_client=client).inventory().queues) == 1


class TestDegradation:
    def test_a_tagging_failure_yields_an_empty_inventory_not_an_exception(self):
        """Losing queue depth must not take down a page that also shows Lambda
        errors — the queue signals read as unknown instead."""
        client = FakeTagging(error=RuntimeError("throttled"))
        inventory = QueueDiscovery(tagging_client=client).inventory()
        assert inventory.queues == ()

    def test_a_failure_is_not_cached_as_a_result(self):
        """Otherwise one throttle would blank the queue table for five minutes."""
        failing = FakeTagging(error=RuntimeError("throttled"))
        discovery = QueueDiscovery(tagging_client=failing)
        assert discovery.inventory().queues == ()

        discovery._client = FakeTagging([[_mapping("ml2-dev-q", **{TAG_MANAGED: "true"})]])
        assert len(discovery.inventory().queues) == 1


class TestCaching:
    def test_a_second_call_does_not_hit_the_api(self):
        """Class-level so it survives warm invocations, which is what collapses
        several panels on one page render into one call."""
        client = FakeTagging([[_mapping("ml2-dev-q", **{TAG_MANAGED: "true"})]])
        discovery = QueueDiscovery(tagging_client=client)

        discovery.inventory(name_prefix="ml2-dev-")
        discovery.inventory(name_prefix="ml2-dev-")

        assert len(client.calls) == 1

    def test_a_different_prefix_is_a_different_cache_entry(self):
        client = FakeTagging([[_mapping("ml2-dev-q", **{TAG_MANAGED: "true"})]])
        discovery = QueueDiscovery(tagging_client=client)

        discovery.inventory(name_prefix="ml2-dev-")
        discovery.inventory(name_prefix="other-")

        assert len(client.calls) == 2


class TestInventoryViews:
    """The splits are computed once here so three call sites cannot disagree about
    what counts as a dead-letter queue."""

    @pytest.fixture
    def inventory(self) -> QueueInventory:
        client = FakeTagging(
            [
                [
                    _mapping(
                        "ml2-dev-a", **{TAG_MANAGED: "true", TAG_DOMAIN: "assets", TAG_ROLE: "main"}
                    ),
                    _mapping(
                        "ml2-dev-a-dlq",
                        **{TAG_MANAGED: "true", TAG_DOMAIN: "assets", TAG_ROLE: TAG_ROLE_DLQ},
                    ),
                    _mapping(
                        "ml2-dev-p",
                        **{TAG_MANAGED: "true", TAG_DOMAIN: "pipelines", TAG_ROLE: "main"},
                    ),
                ]
            ]
        )
        return QueueDiscovery(tagging_client=client).inventory()

    def test_main_and_dead_letter_queues_split(self, inventory: QueueInventory):
        assert [q.name for q in inventory.main_queues] == ["ml2-dev-a", "ml2-dev-p"]
        assert [q.name for q in inventory.dead_letter_queues] == ["ml2-dev-a-dlq"]

    def test_domains_are_distinct_and_sorted(self, inventory: QueueInventory):
        assert inventory.domains == ("assets", "pipelines")

    def test_for_domain_selects_both_roles(self, inventory: QueueInventory):
        assert [q.name for q in inventory.for_domain("assets")] == ["ml2-dev-a", "ml2-dev-a-dlq"]

    def test_for_an_unknown_domain_it_is_empty_not_an_error(self, inventory: QueueInventory):
        assert inventory.for_domain("nope") == ()

    def test_to_dict_is_camel_case_for_the_wire(self, inventory: QueueInventory):
        payload = inventory.dead_letter_queues[0].to_dict()
        assert set(payload) == {"name", "arn", "domain", "role", "dlqKind", "replayTarget"}

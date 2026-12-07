"""Tag-based Lambda and alarm discovery for the health page."""

from __future__ import annotations

import pytest
from infra.function_discovery import (
    FunctionDiscovery,
    FunctionInventory,
    TaggedFunction,
    _parse_arn,
)

ACCOUNT = "arn:aws:{service}:us-east-1:123456789012"


def _mapping(arn: str, domain: str | None) -> dict:
    tags = [{"Key": "medialake:domain", "Value": domain}] if domain is not None else []
    return {"ResourceARN": arn, "Tags": tags}


def _fn(name: str, domain: str | None = "assets") -> dict:
    return _mapping(f"{ACCOUNT.format(service='lambda')}:function:{name}", domain)


def _alarm(name: str, domain: str | None = "assets") -> dict:
    return _mapping(f"{ACCOUNT.format(service='cloudwatch')}:alarm:{name}", domain)


class PagedTagging:
    def __init__(self, pages: list[list[dict]], error: Exception | None = None):
        self._pages = pages
        self._error = error
        self.calls: list[dict] = []

    def get_resources(self, **kwargs):
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        index = int(kwargs.get("PaginationToken") or 0)
        token = str(index + 1) if index + 1 < len(self._pages) else ""
        return {"ResourceTagMappingList": self._pages[index], "PaginationToken": token}


def _discover(pages, *, error=None, prefix="ml2-dev-", **kwargs) -> FunctionInventory:
    return FunctionDiscovery(tagging_client=PagedTagging(pages, error), **kwargs).inventory(
        name_prefix=prefix
    )


class TestParseArn:
    @pytest.mark.parametrize(
        ("arn", "expected"),
        [
            ("arn:aws:lambda:us-east-1:1:function:ml2-dev-a", ("function", "ml2-dev-a")),
            ("arn:aws:lambda:us-east-1:1:function:ml2-dev-a:live", ("function", "ml2-dev-a")),
            (
                "arn:aws:cloudwatch:us-east-1:1:alarm:ml2-dev-a-errors",
                ("alarm", "ml2-dev-a-errors"),
            ),
            # Alarm names may contain colons; everything after the type is the name.
            ("arn:aws:cloudwatch:us-east-1:1:alarm:a:b", ("alarm", "a:b")),
            ("arn:aws:sqs:us-east-1:1:ml2-dev-q", ("", "")),
            ("not-an-arn", ("", "")),
        ],
    )
    def test_shapes(self, arn, expected):
        assert _parse_arn(arn) == expected


class TestInventory:
    def test_functions_and_alarms_are_indexed_by_domain_and_name(self):
        inventory = _discover(
            [[_fn("ml2-dev-b", "pipelines"), _fn("ml2-dev-a"), _alarm("ml2-dev-a-errors")]]
        )
        assert inventory.functions == (
            TaggedFunction("ml2-dev-a", "assets"),
            TaggedFunction("ml2-dev-b", "pipelines"),
        )
        assert inventory.for_domain("assets") == ("ml2-dev-a",)
        assert inventory.domains == ("assets", "pipelines")
        assert inventory.alarm_domains == {"ml2-dev-a-errors": "assets"}

    def test_it_asks_for_tagged_functions_and_alarms_only(self):
        tagging = PagedTagging([[]])
        FunctionDiscovery(tagging_client=tagging).inventory()
        assert tagging.calls[0]["TagFilters"] == [{"Key": "medialake:domain"}]
        assert set(tagging.calls[0]["ResourceTypeFilters"]) == {
            "lambda:function",
            "cloudwatch:alarm",
        }

    def test_every_page_is_read(self):
        inventory = _discover([[_fn("ml2-dev-a")], [_fn("ml2-dev-b")], [_fn("ml2-dev-c")]])
        assert [f.name for f in inventory.functions] == ["ml2-dev-a", "ml2-dev-b", "ml2-dev-c"]

    def test_other_deployments_are_filtered_out(self):
        inventory = _discover([[_fn("ml2-prod-a"), _fn("ml2-dev-a")]])
        assert [f.name for f in inventory.functions] == ["ml2-dev-a"]

    def test_an_empty_or_missing_domain_tag_is_ignored(self):
        inventory = _discover([[_fn("ml2-dev-a", ""), _fn("ml2-dev-b", None)]])
        assert inventory.functions == ()

    def test_excluded_domains_are_not_observed_but_still_known(self):
        inventory = _discover([[_fn("ml2-dev-trigger", "build")]])
        assert inventory.functions == ()
        assert inventory.function_domains == {"ml2-dev-trigger": "build"}

    def test_a_tagging_failure_yields_an_empty_inventory_not_an_exception(self):
        inventory = _discover([[]], error=RuntimeError("AccessDenied"))
        assert inventory.functions == ()
        assert inventory.alarm_domains == {}

    def test_the_inventory_is_cached(self):
        tagging = PagedTagging([[_fn("ml2-dev-a")]])
        discovery = FunctionDiscovery(tagging_client=tagging)
        discovery.inventory(name_prefix="ml2-dev-")
        discovery.inventory(name_prefix="ml2-dev-")
        assert len(tagging.calls) == 1

    def test_a_failure_is_not_cached(self):
        """A transient throttle must not pin the page to name fallback for 5 minutes."""
        failing = PagedTagging([[]], error=RuntimeError("throttled"))
        FunctionDiscovery(tagging_client=failing).inventory(name_prefix="ml2-dev-")
        healthy = PagedTagging([[_fn("ml2-dev-a")]])
        inventory = FunctionDiscovery(tagging_client=healthy).inventory(name_prefix="ml2-dev-")
        assert [f.name for f in inventory.functions] == ["ml2-dev-a"]


class TestAlarmDomain:
    def _inventory(self) -> FunctionInventory:
        return _discover(
            [
                [
                    _fn("ml2-dev-applyembeddedmetadatafn", "assets"),
                    _alarm("ml2-dev-q-depth", "pipelines"),
                    _alarm("ml2-dev-trigger-failures", "build"),
                ]
            ]
        )

    def test_the_alarm_tag_wins(self):
        assert self._inventory().domain_for_alarm("ml2-dev-q-depth") == "pipelines"

    @pytest.mark.parametrize("suffix", ["-errors", "-throttles"])
    def test_an_untagged_function_alarm_uses_its_function(self, suffix):
        name = f"ml2-dev-applyembeddedmetadatafn{suffix}"
        assert self._inventory().domain_for_alarm(name) == "assets"

    def test_the_reported_health_alarm_names_its_domain(self):
        inventory = self._inventory()
        assert (
            inventory.domain_for_alarm("ml2-dev-entities-reported-health", name_prefix="ml2-dev-")
            == "entities"
        )
        # Without the deployment prefix it cannot be parsed safely.
        assert inventory.domain_for_alarm("ml2-dev-entities-reported-health") == ""

    def test_excluded_and_unknown_alarms_are_unattributed(self):
        inventory = self._inventory()
        assert inventory.domain_for_alarm("ml2-dev-trigger-failures") == ""
        assert inventory.domain_for_alarm("ml2-dev-nothing") == ""


class TestCreationTimes:
    class _Cfn:
        def __init__(self, stacks, error=None):
            self._stacks, self._error = stacks, error

        def get_paginator(self, _name):
            outer = self

            class _P:
                def paginate(self, **kwargs):
                    assert "DELETE_COMPLETE" not in kwargs["StackStatusFilter"]
                    if outer._error:
                        raise outer._error
                    yield {"StackSummaries": outer._stacks}

            return _P()

    @staticmethod
    def _with_stack(name: str, stack_id: str) -> dict:
        m = _fn(name)
        m["Tags"].append({"Key": "aws:cloudformation:stack-id", "Value": stack_id})
        return m

    def test_functions_get_their_stacks_creation_time(self):
        from datetime import UTC, datetime

        when = datetime(2026, 10, 2, 22, 44, tzinfo=UTC)
        sid = "arn:aws:cloudformation:us-east-1:1:stack/ml2-dev-AssetServiceStack/abc"
        inv = FunctionDiscovery(
            tagging_client=PagedTagging([[self._with_stack("ml2-dev-a", sid), _fn("ml2-dev-b")]]),
            cloudformation_client=self._Cfn(
                [{"StackId": sid, "StackName": "ml2-dev-AssetServiceStack", "CreationTime": when}]
            ),
        ).inventory(name_prefix="ml2-dev-")
        assert inv.created_at("ml2-dev-a") == when.timestamp()
        assert inv.created_at("ml2-dev-b") is None
        assert inv.domain_created_at("assets") == when.timestamp()

    def test_a_list_stacks_failure_leaves_times_empty_not_an_exception(self):
        sid = "arn:aws:cloudformation:us-east-1:1:stack/ml2-dev-X/abc"
        inv = FunctionDiscovery(
            tagging_client=PagedTagging([[self._with_stack("ml2-dev-a", sid)]]),
            cloudformation_client=self._Cfn([], error=RuntimeError("AccessDenied")),
        ).inventory(name_prefix="ml2-dev-")
        assert [f.name for f in inv.functions] == ["ml2-dev-a"]
        assert inv.created_at("ml2-dev-a") is None

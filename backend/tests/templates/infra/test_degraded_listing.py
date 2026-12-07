"""Tests for the one declared degraded listing path.

The load-bearing guarantee is not "a listing appears" — it is that the **visible
set is identical in scope** to the primary path. A fallback that quietly reads
only ``SYSTEM`` would look like a successful degradation while hiding a tenant's
own templates, so scope parity is asserted directly, as is the availability
specification still being enforced.
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.infra.degraded_listing import (
    DEGRADED_ORDERING,
    WITHDRAWN_FEATURES,
    list_degraded,
    list_degraded_multi,
)

TENANT = "t-1"


class FakeRepo:
    """Records which partitions were read and returns canned items per partition."""

    def __init__(self, by_partition: dict[str, list[dict]], fail: set[str] | None = None) -> None:
        self._by_partition = by_partition
        self._fail = fail or set()
        self.reads: list[str] = []

    def list_roots_in_partition(
        self, owner_tenant_id, *, sk_prefix, entity_type, limit=50, cursor=None
    ):
        self.reads.append(owner_tenant_id)
        if owner_tenant_id in self._fail:
            raise RuntimeError(f"leg {owner_tenant_id} unavailable")
        items = self._by_partition.get(owner_tenant_id, [])
        page = items[:limit]
        # Behave like DynamoDB: a truncated read reports a continuation key. A
        # fake that truncates *and* claims completeness would let a paging bug
        # pass.
        leg_cursor = f"{owner_tenant_id}:{limit}" if len(items) > limit else None
        return page, leg_cursor


def _template(template_id: str, partition: str, *, domain="pipeline", deleted=False) -> dict:
    return {
        "PK": f"TENANT#{partition}",
        "SK": f"TEMPLATE#{template_id}#META",
        "entity_type": "InternalTemplate",
        "template_id": template_id,
        "name": template_id,
        "domain": domain,
        "is_deleted": deleted,
    }


def _package(package_id: str, **over) -> dict:
    item = {
        "PK": "TENANT#SYSTEM",
        "SK": f"PACKAGE#{package_id}#META",
        "entity_type": "Package",
        "package_id": package_id,
        "name": package_id,
        "publication_state": "published",
        "availability_state": "active",
    }
    item.update(over)
    return item


class TestVisibilityScopeIsPreserved:
    def test_internal_templates_read_all_three_partitions(self) -> None:
        """A SYSTEM-only fallback would hide the tenant's own templates."""
        repo = FakeRepo(
            {
                "SYSTEM": [_template("shipped", "SYSTEM")],
                "PLATFORM": [_template("platform-authored", "PLATFORM")],
                TENANT: [_template("mine", TENANT)],
            }
        )
        page = list_degraded(repo, doc_type="internal_template", tenant_id=TENANT, page_size=20)
        assert set(repo.reads) == {"SYSTEM", "PLATFORM", TENANT}
        assert {i["template_id"] for i in page.items} == {
            "shipped",
            "platform-authored",
            "mine",
        }

    def test_another_tenants_partition_is_never_read(self) -> None:
        repo = FakeRepo({"SYSTEM": [], "PLATFORM": [], TENANT: []})
        list_degraded(repo, doc_type="internal_template", tenant_id=TENANT, page_size=20)
        assert "t-2" not in repo.reads

    def test_external_entries_read_only_system(self) -> None:
        """Shipped content lives in SYSTEM by provenance; there is no other leg."""
        repo = FakeRepo({"SYSTEM": [_package("p")]})
        list_degraded(repo, doc_type="package", tenant_id=TENANT, page_size=20)
        assert repo.reads == ["SYSTEM"]

    def test_soft_deleted_templates_are_excluded(self) -> None:
        repo = FakeRepo(
            {"SYSTEM": [], "PLATFORM": [], TENANT: [_template("gone", TENANT, deleted=True)]}
        )
        page = list_degraded(repo, doc_type="internal_template", tenant_id=TENANT, page_size=20)
        assert page.items == []


class TestAvailabilityIsStillEnforced:
    """Degradation reduces features, never visibility."""

    @pytest.mark.parametrize(
        "over",
        [
            {"publication_state": "draft"},
            {"availability_state": "disabled"},
            {"availability_state": "hidden"},
            {"tenant_availability": {"mode": "deny_tenants", "tenant_ids": [TENANT]}},
            {"tenant_availability": {"mode": "allow_tenants", "tenant_ids": ["t-2"]}},
        ],
    )
    def test_invisible_entries_stay_invisible(self, over) -> None:
        repo = FakeRepo({"SYSTEM": [_package("secret", **over)]})
        page = list_degraded(repo, doc_type="package", tenant_id=TENANT, page_size=20)
        assert page.items == [], f"{over} leaked through the degraded path"

    @pytest.mark.parametrize(
        "over",
        [
            {},
            {"tenant_availability": {"mode": "all_tenants", "tenant_ids": []}},
            {"tenant_availability": {"mode": "allow_tenants", "tenant_ids": [TENANT]}},
            {"tenant_availability": {"mode": "deny_tenants", "tenant_ids": ["t-2"]}},
        ],
    )
    def test_visible_entries_are_returned(self, over) -> None:
        repo = FakeRepo({"SYSTEM": [_package("open", **over)]})
        page = list_degraded(repo, doc_type="package", tenant_id=TENANT, page_size=20)
        assert [i["package_id"] for i in page.items] == ["open"]

    def test_region_blocked_entry_stays_visible_and_flagged(self) -> None:
        """Environment failures flag rather than hide — same rule as browse."""
        repo = FakeRepo({"SYSTEM": [_package("blocked", availability_state="region_blocked")]})
        page = list_degraded(repo, doc_type="package", tenant_id=TENANT, page_size=20)
        assert [i["package_id"] for i in page.items] == ["blocked"]


class TestHonestyAboutWhatWasLost:
    def test_summary_names_withdrawn_features_and_the_ordering(self) -> None:
        repo = FakeRepo({"SYSTEM": [_package("p")]})
        summary = list_degraded(
            repo, doc_type="package", tenant_id=TENANT, page_size=20
        ).to_summary()
        assert summary["degraded"] is True
        assert set(summary["withdrawn"]) == set(WITHDRAWN_FEATURES)
        assert "free_text_search" in summary["withdrawn"]
        assert "facets" in summary["withdrawn"]
        # Ordering is declared, not assumed — it is NOT publish date.
        assert summary["ordering"] == DEGRADED_ORDERING
        assert summary["ordering"] != "released_at"

    def test_a_failed_leg_is_declared_rather_than_silently_dropped(self) -> None:
        """A quietly narrower set is the failure mode this exists to prevent."""
        repo = FakeRepo(
            {"SYSTEM": [_template("shipped", "SYSTEM")], "PLATFORM": [], TENANT: []},
            fail={"PLATFORM"},
        )
        page = list_degraded(repo, doc_type="internal_template", tenant_id=TENANT, page_size=20)
        assert page.omitted_partitions == ["PLATFORM"]
        assert page.to_summary()["omittedPartitions"] == ["PLATFORM"]
        # The rest of the union is still served.
        assert [i["template_id"] for i in page.items] == ["shipped"]

    def test_no_omission_reported_when_every_leg_succeeds(self) -> None:
        repo = FakeRepo({"SYSTEM": [], "PLATFORM": [], TENANT: []})
        page = list_degraded(repo, doc_type="internal_template", tenant_id=TENANT, page_size=20)
        assert page.omitted_partitions == []


class TestOrderingAndPaging:
    def test_ordered_sort_key_lexicographic_within_kind(self) -> None:
        repo = FakeRepo(
            {
                "SYSTEM": [
                    _template("zebra", "SYSTEM", domain="pipeline"),
                    _template("alpha", "SYSTEM", domain="pipeline"),
                    _template("beta", "SYSTEM", domain="prompt"),
                ],
                "PLATFORM": [],
                TENANT: [],
            }
        )
        page = list_degraded(repo, doc_type="internal_template", tenant_id=TENANT, page_size=20)
        # pipeline before prompt (kind), then lexicographic on the sort key.
        assert [i["template_id"] for i in page.items] == ["alpha", "zebra", "beta"]

    def test_internal_helper_key_is_not_leaked_to_callers(self) -> None:
        repo = FakeRepo({"SYSTEM": [_template("a", "SYSTEM")], "PLATFORM": [], TENANT: []})
        page = list_degraded(repo, doc_type="internal_template", tenant_id=TENANT, page_size=20)
        assert "_sk" not in page.items[0]

    def test_page_size_is_respected(self) -> None:
        repo = FakeRepo(
            {
                "SYSTEM": [_template(f"t{n}", "SYSTEM") for n in range(10)],
                "PLATFORM": [],
                TENANT: [],
            }
        )
        page = list_degraded(repo, doc_type="internal_template", tenant_id=TENANT, page_size=3)
        assert len(page.items) == 3
        assert page.cursor is not None, "an overflowing page must be resumable"

    def test_malformed_cursor_restarts_rather_than_failing(self) -> None:
        repo = FakeRepo({"SYSTEM": [_package("p")]})
        page = list_degraded(
            repo, doc_type="package", tenant_id=TENANT, page_size=20, cursor="not-base64"
        )
        assert [i["package_id"] for i in page.items] == ["p"]

    def test_unknown_doc_type_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="no degraded listing"):
            list_degraded(FakeRepo({}), doc_type="bogus", tenant_id=TENANT, page_size=20)


class TestEnvelopeShapeMatchesBrowse:
    def test_items_carry_the_same_render_fields(self) -> None:
        """A degraded page must not need a second row renderer."""
        repo = FakeRepo({"SYSTEM": [_package("p")]})
        item = list_degraded(repo, doc_type="package", tenant_id=TENANT, page_size=20).items[0]
        for key in ("doc_type", "name", "description", "category", "tags", "kind", "tenant_id"):
            assert key in item

    def test_kind_is_always_a_list(self) -> None:
        repo = FakeRepo({"SYSTEM": [], "PLATFORM": [], TENANT: [_template("a", TENANT)]})
        item = list_degraded(
            repo, doc_type="internal_template", tenant_id=TENANT, page_size=20
        ).items[0]
        assert item["kind"] == ["pipeline"]


class ShapeAwareRepo:
    """Like ``FakeRepo`` but keyed by ``(partition, sk_prefix)``.

    The one-list catalog reads two root shapes out of the *same* partition, so a
    fake keyed by partition alone cannot tell them apart — and a test built on it
    would pass whether or not the second shape was read at all.
    """

    def __init__(self, by_leg: dict[tuple[str, str], list[dict]], failing=None) -> None:
        self._by_leg = by_leg
        self._failing = set(failing or ())
        self.reads: list[tuple[str, str]] = []

    def list_roots_in_partition(
        self, owner_tenant_id, *, sk_prefix, entity_type, limit=50, cursor=None
    ):
        self.reads.append((owner_tenant_id, sk_prefix))
        if (owner_tenant_id, sk_prefix) in self._failing:
            raise RuntimeError(f"leg {owner_tenant_id}/{sk_prefix} unavailable")
        items = self._by_leg.get((owner_tenant_id, sk_prefix), [])
        page = items[:limit]
        leg_cursor = f"{owner_tenant_id}:{sk_prefix}:{limit}" if len(items) > limit else None
        return page, leg_cursor


def _resource(resource_id: str, **over) -> dict:
    item = {
        "PK": "TENANT#SYSTEM",
        "SK": f"RESOURCE#{resource_id}#META",
        "entity_type": "StandaloneResourceRoot",
        "standalone_resource_id": resource_id,
        "name": resource_id,
        "kind": "prompt",
        "publication_state": "published",
        "availability_state": "active",
    }
    item.update(over)
    return item


class TestMultiDocTypeDegradedListing:
    """The fallback spans the same content types the primary listing does.

    The external catalog is one list. If the fallback served
    only packages, an outage would silently remove every standalone resource from
    browse — a *visibility* reduction, which the product forbids even while features are
    withdrawn.
    """

    def test_reads_every_root_shape_it_was_asked_for(self) -> None:
        repo = ShapeAwareRepo(
            {
                ("SYSTEM", "PACKAGE#"): [_package("pkg-a")],
                ("SYSTEM", "RESOURCE#"): [_resource("res-a")],
            }
        )
        page = list_degraded_multi(
            repo, doc_types=("package", "resource"), tenant_id=TENANT, page_size=20
        )
        assert {i["doc_type"] for i in page.items} == {"package", "resource"}
        assert {prefix for _, prefix in repo.reads} == {"PACKAGE#", "RESOURCE#"}

    def test_one_failing_shape_is_declared_not_hidden(self) -> None:
        repo = ShapeAwareRepo(
            {("SYSTEM", "PACKAGE#"): [_package("pkg-a")]},
            failing={("SYSTEM", "RESOURCE#")},
        )
        page = list_degraded_multi(
            repo, doc_types=("package", "resource"), tenant_id=TENANT, page_size=20
        )
        assert [i["doc_type"] for i in page.items] == ["package"]
        assert page.omitted_partitions == ["SYSTEM"]

    def test_an_empty_doc_type_set_is_refused(self) -> None:
        with pytest.raises(ValueError, match="at least one doc_type"):
            list_degraded_multi(ShapeAwareRepo({}), doc_types=(), tenant_id=TENANT, page_size=20)

    def test_the_cursor_keys_each_shape_separately(self) -> None:
        """One shape exhausting must not stop the other from resuming.

        Keying continuations by partition alone would collide across doc types —
        packages and resources both live in ``TENANT#SYSTEM`` — and the second
        shape would silently inherit the first's key.
        """
        repo = ShapeAwareRepo(
            {
                ("SYSTEM", "PACKAGE#"): [_package(f"pkg-{i}") for i in range(30)],
                ("SYSTEM", "RESOURCE#"): [_resource(f"res-{i}") for i in range(30)],
            }
        )
        page = list_degraded_multi(
            repo, doc_types=("package", "resource"), tenant_id=TENANT, page_size=5
        )
        assert page.cursor is not None
        decoded = json.loads(base64.urlsafe_b64decode(page.cursor.encode()).decode())
        assert set(decoded) == {"package:SYSTEM", "resource:SYSTEM"}

    def test_total_count_is_withdrawn_rather_than_estimated(self) -> None:
        """A page length presented as a total would be a quiet lie.

        A base-table union cannot answer "how many match" without draining every
        leg, so the count is named as withdrawn and the surface reports only what
        is on screen.
        """
        repo = ShapeAwareRepo({("SYSTEM", "PACKAGE#"): [_package("pkg-a")]})
        summary = list_degraded_multi(
            repo, doc_types=("package",), tenant_id=TENANT, page_size=20
        ).to_summary()
        assert "total_count" in summary["withdrawn"]
        assert "total" not in summary

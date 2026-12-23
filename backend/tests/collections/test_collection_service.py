"""Collection service over a moto table: create, read, update, list, children and ancestors,
with the access rule deciding on rows read from the table."""

from __future__ import annotations

import pytest
from domain.access import Caller
from domain.errors import (
    CollectionNotFoundError,
    CollectionStateError,
    CollectionTypeNotFoundError,
    CollectionValidationError,
    InvalidPageTokenError,
    MaxDepthExceededError,
    NotTeamMemberError,
    VersionConflictError,
)
from domain.models import (
    MAX_METADATA_BYTES,
    MAX_PATH_DEPTH,
    GranteeKind,
    GrantLevel,
    Owner,
    OwnerKind,
)

from shared_utilities.exceptions import ForbiddenError

from .service_support import (
    OTHER,
    OWNER,
    block_source,
    build_service,
    caller,
    chain_of,
    grant_to,
    make,
)
from .support import TENANT


class TestCreate:
    def test_root_defaults_to_the_caller_as_owner(self, service):
        resolved = service.create(OWNER, name="  Alpha  ", description="d")
        c = resolved.collection
        assert (c.name, c.parent_id, c.path, c.version) == ("Alpha", None, [], 1)
        assert c.owner == Owner(kind=OwnerKind.USER, id="u-owner")
        assert c.type_id == "default"
        assert resolved.access.level.name == "OWNER"

    def test_child_path_is_the_parent_path_plus_the_parent(self, service):
        a = make(service)
        b = make(service, "B", a.collection_id)
        c = make(service, "C", b.collection_id)
        assert b.path == [a.collection_id]
        assert c.path == [a.collection_id, b.collection_id]
        assert c.parent_id == b.collection_id

    def test_sibling_names_are_not_unique(self, service):
        a = make(service)
        one = make(service, "Same", a.collection_id)
        two = make(service, "Same", a.collection_id)
        assert one.collection_id != two.collection_id

    def test_unknown_type(self, service):
        with pytest.raises(CollectionTypeNotFoundError):
            service.create(OWNER, name="x", type_id="missing")

    @pytest.mark.parametrize("name", ["", "   ", "x" * 256])
    def test_name_limits(self, service, name):
        with pytest.raises(CollectionValidationError):
            service.create(OWNER, name=name)

    @pytest.mark.parametrize(
        "text",
        [
            "a\x00b",
            "a\x07b",
            "a\x1bb",
            "a\x7fb",
            "a\x85b",
            "a\u202eb",
            "a\u2066b",
            "a\u2069b",
            "a\nb",
        ],
    )
    def test_a_name_refuses_control_and_text_direction_characters(self, service, text):
        with pytest.raises(CollectionValidationError) as caught:
            service.create(OWNER, name=text)
        assert caught.value.error_code == "INVALID_CHARACTERS"

    @pytest.mark.parametrize("text", ["a\x00b", "a\u202eb", "a\u2067b", "a\x9fb"])
    def test_a_description_refuses_them_too(self, service, text):
        with pytest.raises(CollectionValidationError) as caught:
            service.create(OWNER, name="ok", description=text)
        assert caught.value.error_code == "INVALID_CHARACTERS"

    def test_a_rename_refuses_them(self, service):
        col = service.create(OWNER, name="ok").collection
        with pytest.raises(CollectionValidationError):
            service.update(OWNER, col.collection_id, expected_version=1, name="x\u202ey")

    def test_other_unicode_and_description_line_breaks_are_kept(self, service):
        resolved = service.create(
            OWNER, name="Café 東京 \U0001f600 ‎", description="line one\r\n\tline two"
        )
        assert resolved.collection.name == "Café 東京 \U0001f600 ‎"
        assert resolved.collection.description == "line one\r\n\tline two"

    def test_description_limit(self, service):
        with pytest.raises(CollectionValidationError):
            service.create(OWNER, name="x", description="d" * 2001)

    def test_metadata_cap(self, service):
        service.create(OWNER, name="ok", type_id="open", metadata={"k": "v" * 1000})
        with pytest.raises(CollectionValidationError) as err:
            service.create(
                OWNER, name="big", type_id="open", metadata={"k": "v" * MAX_METADATA_BYTES}
            )
        assert err.value.error_code == "METADATA_TOO_LARGE"

    def test_parent_needs_contributor(self, service, repo):
        a = make(service)
        with pytest.raises(CollectionNotFoundError):
            service.create(OTHER, name="x", parent_id=a.collection_id)
        grant_to(repo, a.collection_id, "u-other", GrantLevel.VIEWER)
        with pytest.raises(ForbiddenError):
            service.create(OTHER, name="x", parent_id=a.collection_id)
        grant_to(repo, a.collection_id, "u-other", GrantLevel.CONTRIBUTOR)
        child = service.create(OTHER, name="x", parent_id=a.collection_id)
        assert child.collection.owner.id == "u-other"

    def test_parent_must_exist(self, service):
        with pytest.raises(CollectionNotFoundError):
            service.create(OWNER, name="x", parent_id="nope")

    def test_deleted_parent(self, service):
        a = make(service)
        service.delete(OWNER, a.collection_id)
        with pytest.raises(CollectionStateError) as err:
            service.create(OWNER, name="x", parent_id=a.collection_id)
        assert err.value.error_code == "PARENT_DELETED"

    def test_safety_depth(self, service, repo):
        last = chain_of(repo, MAX_PATH_DEPTH - 1)  # its path has 99 ids
        with pytest.raises(MaxDepthExceededError):
            service.create(OWNER, name="too deep", parent_id=last)
        shallow = chain_of(repo, MAX_PATH_DEPTH - 2, root="deep2")
        assert service.create(OWNER, name="fits", parent_id=shallow)

    def test_team_owner_needs_membership(self, service):
        with pytest.raises(NotTeamMemberError):
            service.create(OWNER, name="x", owner=Owner(kind=OwnerKind.TEAM, id="t1"))
        member = caller("u-owner", teams=("t1",))
        made = service.create(member, name="x", owner=Owner(kind=OwnerKind.TEAM, id="t1"))
        assert made.collection.owner.id == "t1"

    def test_only_an_admin_creates_for_others_or_the_tenant(self, service):
        with pytest.raises(ForbiddenError):
            service.create(OWNER, name="x", owner=Owner(kind=OwnerKind.USER, id="u-other"))
        with pytest.raises(ForbiddenError):
            service.create(OWNER, name="x", owner=Owner(kind=OwnerKind.TENANT, id=TENANT))
        admin = caller("u-admin", admin=True)
        made = service.create(admin, name="x", owner=Owner(kind=OwnerKind.TENANT, id=TENANT))
        assert made.collection.owner.kind is OwnerKind.TENANT

    def test_a_caller_of_another_tenant_is_refused(self, service):
        with pytest.raises(ForbiddenError):
            service.create(Caller("u", "tenant-2"), name="x")


class TestGetAndPermission:
    def test_a_stranger_gets_not_found(self, service):
        a = make(service)
        with pytest.raises(CollectionNotFoundError):
            service.get(OTHER, a.collection_id)

    def test_missing(self, service):
        with pytest.raises(CollectionNotFoundError):
            service.get(OWNER, "nope")

    def test_inherited_grant_names_the_source_ancestor(self, service, repo):
        a = make(service)
        b = make(service, "B", a.collection_id)
        c = make(service, "C", b.collection_id)
        grant_to(repo, a.collection_id, "u-other", GrantLevel.EDITOR)
        got = service.get(OTHER, c.collection_id)
        assert got.access.level.name == "EDITOR"
        assert got.access.source_id == a.collection_id

    def test_a_direct_grant_names_the_collection_itself(self, service, repo):
        a = make(service)
        grant_to(repo, a.collection_id, "u-other")
        assert service.get(OTHER, a.collection_id).access.source_id == a.collection_id

    def test_expired_grant_confers_nothing(self, service, repo):
        a = make(service)
        grant_to(repo, a.collection_id, "u-other", expires_at="2020-01-01T00:00:00Z")
        with pytest.raises(CollectionNotFoundError):
            service.get(OTHER, a.collection_id)

    def test_a_chain_with_a_missing_row_fails_closed(self, service, repo):
        a = make(service)
        b = make(service, "B", a.collection_id)
        grant_to(repo, b.collection_id, "u-other")
        assert service.get(OTHER, b.collection_id)
        key = {"PK": f"TENANT#{TENANT}#COLLECTION#{a.collection_id}", "SK": "META#CORE"}
        repo._table.delete_item(Key=key)
        with pytest.raises(CollectionNotFoundError):
            service.get(OTHER, b.collection_id)

    def test_tenant_admin_reads_anything(self, service):
        a = make(service)
        got = service.get(caller("u-admin", admin=True), a.collection_id)
        assert got.access.level.name == "ADMIN"

    def test_owning_team_member_edits(self, service):
        member = caller("u-m", teams=("t1",))
        a = service.create(member, name="x", owner=Owner(kind=OwnerKind.TEAM, id="t1")).collection
        other_member = caller("u-m2", teams=("t1",))
        assert service.get(other_member, a.collection_id).access.level.name == "EDITOR"


class TestUpdate:
    def test_updates_and_bumps_the_version(self, service):
        a = service.create(OWNER, name="A", type_id="open").collection
        updated = service.update(
            OWNER, a.collection_id, expected_version=1, name="Renamed", metadata={"a": 1}
        ).collection
        assert (updated.name, updated.metadata, updated.version) == ("Renamed", {"a": 1}, 2)

    def test_a_block_less_collection_records_no_block_version(self, service):
        a = service.create(OWNER, name="A", type_id="default").collection
        assert a.block_version is None

    def test_a_write_records_the_full_version_it_was_checked_against(
        self, repo, searcher, depth, scheduler
    ):
        source = block_source()
        service = build_service(repo, searcher, depth, scheduler, source=source)
        a = service.create(OWNER, name="A", type_id="demo", metadata={"title": "t"}).collection
        assert a.block_version == "2.0.0"
        source.versions[("demo_ns", 2)] = "2.3.1"
        updated = service.update(
            OWNER, a.collection_id, expected_version=1, metadata={"title": "u"}
        ).collection
        assert updated.block_version == "2.3.1"
        # a change that does not touch metadata keeps the stamp of the metadata it describes
        renamed = service.update(OWNER, a.collection_id, expected_version=2, name="B").collection
        assert renamed.block_version == "2.3.1"

    def test_the_view_shows_the_block_version(self, service):
        from api.presenters import collection_view

        a = service.create(OWNER, name="A", type_id="demo", metadata={"title": "t"})
        assert collection_view(a)["block_version"] == "2.0.0"
        b = service.create(OWNER, name="B", type_id="default")
        assert "block_version" not in collection_view(b)

    def test_stale_version(self, service):
        a = make(service)
        service.update(OWNER, a.collection_id, expected_version=1, name="B")
        with pytest.raises(VersionConflictError):
            service.update(OWNER, a.collection_id, expected_version=1, name="C")

    def test_needs_edit(self, service, repo):
        a = make(service)
        grant_to(repo, a.collection_id, "u-other", GrantLevel.CONTRIBUTOR)
        with pytest.raises(ForbiddenError):
            service.update(OTHER, a.collection_id, expected_version=2, name="x")
        with pytest.raises(CollectionNotFoundError):
            service.update(caller("u-nobody"), a.collection_id, expected_version=2, name="x")

    def test_nothing_to_change_and_limits(self, service):
        a = service.create(OWNER, name="A", type_id="open").collection
        with pytest.raises(CollectionValidationError):
            service.update(OWNER, a.collection_id, expected_version=1)
        with pytest.raises(CollectionValidationError):
            service.update(OWNER, a.collection_id, expected_version=1, name=" ")
        big = {"k": "v" * MAX_METADATA_BYTES}
        with pytest.raises(CollectionValidationError):
            service.update(OWNER, a.collection_id, expected_version=1, metadata=big)

    def test_a_deleted_collection_is_not_updated(self, service):
        a = make(service)
        service.delete(OWNER, a.collection_id)
        with pytest.raises(CollectionStateError):
            service.update(OWNER, a.collection_id, expected_version=2, name="x")


class TestList:
    def test_drops_stale_and_unreadable_candidates(self, service, searcher):
        mine = make(service, "mine")
        theirs = make(service, "theirs", who=OTHER)
        searcher.ids = ["ghost", theirs.collection_id, mine.collection_id]
        page = service.list(OWNER)
        assert [r.collection.collection_id for r in page.items] == [mine.collection_id]
        assert page.next_cursor is None

    def test_a_deleted_root_and_its_descendants_are_hidden(self, service, searcher):
        a = make(service)
        b = make(service, "B", a.collection_id)
        service.delete(OWNER, a.collection_id)
        searcher.ids = [a.collection_id, b.collection_id]
        assert service.list(OWNER).items == []

    def test_deleted_ones_are_listed_on_request_to_who_may_recover_them(
        self, service, repo, searcher
    ):
        a = make(service)
        b = make(service, "B", a.collection_id)
        live = make(service, "live")
        grant_to(repo, a.collection_id, "u-other", GrantLevel.EDITOR)
        service.delete(OWNER, a.collection_id)
        searcher.ids = [a.collection_id, b.collection_id, live.collection_id]

        page = service.list(OWNER, include_deleted=True)
        assert [r.collection.collection_id for r in page.items] == searcher.ids
        # The deleted root and what is under it both read as deleted.
        assert [r.access.deleted for r in page.items] == [True, True, False]
        # An editor by grant cannot recover it, so the request shows them nothing more.
        assert service.list(OTHER, include_deleted=True).items == []
        # Without the request the list is as it was.
        assert [r.collection.collection_id for r in service.list(OWNER).items] == [
            live.collection_id
        ]

    def test_inherit_false_hides_the_child_from_a_parent_grantee(self, service, repo, searcher):
        a = make(service)
        b = make(service, "B", a.collection_id)
        repo.update(b.collection_id, expected_version=1, changes={"inherit": False}, updated_by="x")
        grant_to(repo, a.collection_id, "u-other")
        searcher.ids = [a.collection_id, b.collection_id]
        ids = [r.collection.collection_id for r in service.list(OTHER).items]
        assert ids == [a.collection_id]

    def test_follow_up_pages_fill_a_short_page_and_the_cursor_resumes(self, service, searcher):
        hidden = [make(service, f"h{n}", who=OTHER).collection_id for n in range(30)]
        shown = [make(service, f"s{n}").collection_id for n in range(5)]
        searcher.ids = hidden + shown
        page = service.list(OWNER, limit=3)
        assert [r.collection.collection_id for r in page.items] == shown[:3]
        assert page.next_cursor
        assert len(searcher.calls) > 1
        rest = service.list(OWNER, limit=3, cursor=page.next_cursor)
        assert [r.collection.collection_id for r in rest.items] == shown[3:]
        assert rest.next_cursor is None

    def test_follow_up_pages_are_bounded(self, service, searcher):
        searcher.ids = [f"ghost{n}" for n in range(1000)]
        page = service.list(OWNER, limit=5)
        assert page.items == []
        assert len(searcher.calls) == 4
        assert page.next_cursor  # the caller may continue; nothing scans to fill the page

    def test_access_is_decided_on_table_rows_not_index_data(self, service, searcher, repo):
        a = make(service)
        grant_to(repo, a.collection_id, "u-other")
        searcher.ids = [a.collection_id]
        assert len(service.list(OTHER).items) == 1
        repo.remove_grant(a.collection_id, GranteeKind.USER, "u-other", updated_by="u-owner")
        assert service.list(OTHER).items == []

    def test_filters_and_sort_are_validated(self, service):
        with pytest.raises(CollectionValidationError):
            service.list(OWNER, sort="owner")
        with pytest.raises(CollectionValidationError):
            service.list(OWNER, parent_id="x", root_only=True)

    def test_a_forged_cursor(self, service):
        with pytest.raises(InvalidPageTokenError):
            service.list(OWNER, cursor="not-a-cursor")

    def test_favorite_filter_with_no_favorites_is_empty(self, service, searcher):
        searcher.ids = [make(service).collection_id]
        assert service.list(OWNER, favorite=True).items == []


class TestChildrenAndAncestors:
    def test_children_are_access_filtered(self, service, repo):
        a = make(service)
        make(service, "open", a.collection_id)
        closed = make(service, "closed", a.collection_id)
        repo.update(
            closed.collection_id, expected_version=1, changes={"inherit": False}, updated_by="x"
        )
        grant_to(repo, a.collection_id, "u-other")
        names = [r.collection.name for r in service.children(OTHER, a.collection_id).items]
        assert names == ["open"]

    def test_children_of_an_unreadable_parent(self, service):
        a = make(service)
        with pytest.raises(CollectionNotFoundError):
            service.children(OTHER, a.collection_id)

    def test_children_skip_deleted_ones(self, service):
        a = make(service)
        b = make(service, "B", a.collection_id)
        make(service, "C", a.collection_id)
        service.delete(OWNER, b.collection_id)
        names = [r.collection.name for r in service.children(OWNER, a.collection_id).items]
        assert names == ["C"]

    def test_deleted_children_are_listed_on_request_to_who_may_recover_them(self, service, repo):
        a = make(service)
        b = make(service, "B", a.collection_id)
        make(service, "C", a.collection_id)
        grant_to(repo, a.collection_id, "u-other", GrantLevel.EDITOR)
        service.delete(OWNER, b.collection_id)

        mine = service.children(OWNER, a.collection_id, include_deleted=True).items
        assert [(r.collection.name, r.access.deleted) for r in mine] == [("B", True), ("C", False)]
        # An editor by grant cannot recover B, so it stays hidden from them.
        theirs = service.children(OTHER, a.collection_id, include_deleted=True).items
        assert [r.collection.name for r in theirs] == ["C"]

    def test_the_children_of_a_deleted_parent_are_listed_on_request(self, service, repo):
        a = make(service)
        make(service, "B", a.collection_id)
        grant_to(repo, a.collection_id, "u-other", GrantLevel.EDITOR)
        service.delete(OWNER, a.collection_id)

        # A deleted parent is not found without the request, as before.
        with pytest.raises(CollectionNotFoundError):
            service.children(OWNER, a.collection_id)
        under = service.children(OWNER, a.collection_id, include_deleted=True).items
        assert [(r.collection.name, r.access.deleted) for r in under] == [("B", True)]
        with pytest.raises(CollectionNotFoundError):
            service.children(OTHER, a.collection_id, include_deleted=True)

    def test_children_page_with_a_token(self, service):
        a = make(service)
        for name in "abcde":
            make(service, name, a.collection_id)
        first = service.children(OWNER, a.collection_id, limit=2)
        assert [r.collection.name for r in first.items] == ["a", "b"] and first.next_cursor
        second = service.children(OWNER, a.collection_id, limit=2, cursor=first.next_cursor)
        assert [r.collection.name for r in second.items] == ["c", "d"]

    def test_ancestors_root_first(self, service):
        a = make(service, "A")
        b = make(service, "B", a.collection_id)
        c = make(service, "C", b.collection_id)
        names = [r.collection.name for r in service.ancestors(OWNER, c.collection_id)]
        assert names == ["A", "B"]

    def test_ancestors_omit_a_parent_the_caller_cannot_read(self, service, repo):
        a = make(service, "A")
        b = make(service, "B", a.collection_id)
        c = make(service, "C", b.collection_id)
        repo.update(b.collection_id, expected_version=1, changes={"inherit": False}, updated_by="x")
        grant_to(repo, c.collection_id, "u-other")
        grant_to(repo, b.collection_id, "u-other")
        names = [r.collection.name for r in service.ancestors(OTHER, c.collection_id)]
        assert names == ["B"]  # A is private and never named

    def test_ancestors_of_a_collection_with_only_private_parents(self, service, repo):
        a = make(service, "A")
        b = make(service, "B", a.collection_id)
        grant_to(repo, b.collection_id, "u-other")
        repo.update(b.collection_id, expected_version=2, changes={"inherit": False}, updated_by="x")
        assert service.ancestors(OTHER, b.collection_id) == []

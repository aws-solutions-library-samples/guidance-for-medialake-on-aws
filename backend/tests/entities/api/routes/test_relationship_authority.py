"""Relationship mutations need link authority on BOTH entity endpoints.

Denial happens before anything is read for the mutation or written, and the error
never names the other endpoint. Link authority is the tenant-wide ``entities:link``
permission today (there is no per-entity ACL), so the check is evaluated per
endpoint and reduces to that permission; these tests pin that reduction.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from shared_utilities.exceptions import ForbiddenError, NotFoundError


def _ctx(link: bool = True):
    ctx = MagicMock(tenant_id="t-1", user_id="u-1")
    ctx.has_permission.side_effect = lambda p: link if p == "entities:link" else False
    return ctx


def _req(target="e-2"):
    from models import CreateRelationshipRequest

    return CreateRelationshipRequest(relationshipType="knows", targetEntityId=target)


class TestAuthorizeLink:
    def test_every_endpoint_is_asked_and_one_denial_refuses(self):
        from domain.link_authority import authorize_link

        asked = []
        authorize_link(lambda p: asked.append(p) or True, ["a", "b", "a"], addressed="a")
        assert asked == ["entities:link", "entities:link"]  # a de-duplicated, b once

        with pytest.raises(ForbiddenError) as info:
            authorize_link(lambda p: False, ["a", "b"], addressed="a")
        assert "'a'" in str(info.value) and "'b'" not in str(info.value)

    def test_a_per_entity_rule_has_one_place_to_live(self):
        from domain import link_authority

        with patch.object(link_authority, "may_link", side_effect=lambda _h, e: e != "b"):
            link_authority.authorize_link(lambda p: True, ["a"], addressed="a")
            with pytest.raises(ForbiddenError):
                link_authority.authorize_link(lambda p: True, ["a", "b"], addressed="a")


class TestCreate:
    def test_denied_before_any_read_or_write(self):
        from routes import relationships

        with (
            patch.object(relationships, "get_active_entity") as read,
            patch.object(relationships, "link_entity") as write,
        ):
            with pytest.raises(ForbiddenError) as info:
                relationships.apply_create_relationship(_ctx(link=False), "e-1", _req("e-2"))
        assert not read.called and not write.called
        assert "e-1" in str(info.value) and "e-2" not in str(info.value)

    def test_allowed_proceeds(self):
        from routes import relationships

        with (
            patch.object(relationships, "get_active_entity", return_value={"entity_type_id": "p"}),
            patch.object(relationships, "link_entity", return_value=({"x": 1}, True)) as write,
        ):
            assert relationships.apply_create_relationship(_ctx(), "e-1", _req()) == (
                {"x": 1},
                True,
            )
        assert write.called

    def test_the_asset_link_route_checks_the_entity_endpoint_first(self):
        from routes import asset_relationships

        with patch.object(asset_relationships, "resolve_relationship_type") as resolve:
            with pytest.raises(ForbiddenError) as info:
                asset_relationships.apply_create_asset_relationship(
                    _ctx(link=False), "asset-1", _req("e-9")
                )
        assert not resolve.called
        assert "e-9" in str(info.value)


class TestDelete:
    ROW = {
        "relationship_id": "r-1",
        "source_id": "e-1",
        "source_type": "person",
        "target_id": "e-2",
        "target_type": "person",
    }

    def test_denied_before_the_lookup_and_the_delete(self):
        from routes import relationships

        with patch.object(relationships, "_repository") as repo:
            with pytest.raises(ForbiddenError):
                relationships.apply_delete_relationship(_ctx(link=False), "e-2", "r-1")
        assert not repo.get_relationship.called and not repo.delete_relationship.called

    def test_the_other_endpoint_is_authorized_from_the_exact_row(self):
        from routes import relationships

        asked = []
        ctx = _ctx()
        ctx.has_permission.side_effect = lambda p: asked.append(p) or True
        with patch.object(relationships, "_repository") as repo:
            repo.get_relationship.return_value = dict(self.ROW)
            repo.delete_relationship.return_value = dict(self.ROW)
            relationships.apply_delete_relationship(ctx, "e-2", "r-1")
        # path entity, then both entity endpoints of the row
        assert len(asked) == 3
        repo.get_relationship.assert_called_once_with("t-1", "e-2", "r-1")
        assert repo.delete_relationship.called

    def test_denial_on_the_other_endpoint_deletes_nothing_and_does_not_name_it(self):
        from routes import relationships

        calls = iter([True, True, False])  # path entity, source, target
        ctx = _ctx()
        ctx.has_permission.side_effect = lambda p: next(calls)
        with patch.object(relationships, "_repository") as repo:
            repo.get_relationship.return_value = dict(self.ROW)
            with pytest.raises(ForbiddenError) as info:
                relationships.apply_delete_relationship(ctx, "e-1", "r-1")
        assert not repo.delete_relationship.called
        assert "e-1" in str(info.value) and "e-2" not in str(info.value)

    def test_an_unknown_link_is_a_404_that_names_only_the_path_entity(self):
        from routes import relationships

        with patch.object(relationships, "_repository") as repo:
            repo.get_relationship.return_value = None
            with pytest.raises(NotFoundError) as info:
                relationships.apply_delete_relationship(_ctx(), "e-1", "r-x")
        assert not repo.delete_relationship.called
        assert "e-1" in str(info.value)

    def test_an_asset_endpoint_needs_no_entity_authority(self):
        from routes import relationships

        row = {**self.ROW, "source_id": "a-1", "source_type": "asset"}
        seen = []
        ctx = _ctx()
        ctx.has_permission.side_effect = lambda p: seen.append(p) or True
        with (
            patch.object(relationships, "_repository") as repo,
            patch.object(relationships, "_repoint_primary_after_unlink", return_value=False),
        ):
            repo.get_relationship.return_value = row
            repo.delete_relationship.return_value = row
            relationships.apply_delete_relationship(ctx, "e-2", "r-1")
        assert len(seen) == 2  # the path entity and the one entity endpoint

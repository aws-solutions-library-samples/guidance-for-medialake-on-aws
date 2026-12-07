"""Unit tests for the vector routing entity (L1).

Three properties carry this module:

* **``write_index_id`` is explicit.** Deriving "the target whose role permits
  writes" is correct exactly until two targets do, at which point writes split
  silently across two graphs and neither is complete. The validator that rejects a
  ``write_index_id`` naming a read-only or absent target is what makes the field
  trustworthy.

* **Resolution raises on ambiguity rather than tie-breaking.** The behaviour being
  replaced sorted on ``(not is_default, not is_system, created_at)`` and took the
  first, which resolves a registry mistake by *write order* — so nobody learns the
  registry is ambiguous until vectors are already in the wrong graph.

* **A ``single`` route may not have two readable targets.** The caller asked for one
  answer; reading two indexes without fusing them returns whichever the client
  merged first.
"""

from __future__ import annotations

import pytest
from domain.vector_route import (
    QueryStrategy,
    RouteAmbiguousError,
    RouteNotFoundError,
    RouteTarget,
    TargetKind,
    TargetRole,
    VectorRoute,
    VectorRouteError,
    resolve_route,
    validate_route_against_indexes,
)
from pydantic import ValidationError


def _target(
    index_id: str = "vidx-a",
    *,
    role: str = "read_write",
    kind: str = "opensearch_alias",
) -> dict:
    return {
        "index_id": index_id,
        "target_kind": kind,
        "read_target": f"{index_id}-read",
        "write_target": f"{index_id}-write",
        "role": role,
    }


def _route(**overrides: object) -> VectorRoute:
    payload: dict = {
        "route_id": "vroute-video-visual-segment",
        "alias": "video-visual-segment",
        "modality": "video",
        "representation": "visual",
        "granularity": "segment",
        "dimension": 512,
        "is_default": True,
        "targets": [_target()],
        "write_index_id": "vidx-a",
        "query_strategy": "single",
        "status": "active",
    }
    payload.update(overrides)
    return VectorRoute.model_validate(payload)


class TestRouteTarget:
    def test_all_three_kinds_are_addressable(self) -> None:
        """The reason this layer sits above OpenSearch: S3 Vectors has no alias
        concept, so an OpenSearch-internal indirection covers half the fleet."""
        for kind in TargetKind:
            assert RouteTarget.model_validate(_target(kind=kind.value)).target_kind == kind.value

    def test_an_unknown_kind_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="unknown target_kind"):
            RouteTarget.model_validate(_target(kind="pinecone_namespace"))

    def test_an_unknown_role_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="unknown target role"):
            RouteTarget.model_validate(_target(role="readwrite"))

    def test_a_target_must_name_an_index(self) -> None:
        with pytest.raises(ValidationError, match="must name an index_id"):
            RouteTarget.model_validate({**_target(), "index_id": "  "})

    def test_a_readable_role_needs_a_read_address(self) -> None:
        """A `read_write` target with no read address looks usable and fails at the
        first query."""
        with pytest.raises(ValidationError, match="no read_target"):
            RouteTarget.model_validate({**_target(), "read_target": ""})

    def test_a_writable_role_needs_a_write_address(self) -> None:
        with pytest.raises(ValidationError, match="no write_target"):
            RouteTarget.model_validate({**_target(), "write_target": ""})

    def test_a_read_only_target_needs_no_write_address(self) -> None:
        """The old revision during a cutover is exactly this shape."""
        target = RouteTarget.model_validate({**_target(role="read_only"), "write_target": ""})
        assert target.is_readable
        assert not target.is_writable

    def test_a_write_only_target_needs_no_read_address(self) -> None:
        target = RouteTarget.model_validate({**_target(role="write_only"), "read_target": ""})
        assert target.is_writable
        assert not target.is_readable


class TestWriteTargetIsExplicit:
    def test_the_happy_path(self) -> None:
        route = _route()
        assert route.write_index_id == "vidx-a"
        assert route.write_target is not None
        assert route.write_target.write_target == "vidx-a-write"

    def test_a_write_index_id_naming_a_non_target_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="is not one of its targets"):
            _route(write_index_id="vidx-typo")

    def test_a_write_index_id_naming_a_read_only_target_is_refused(self) -> None:
        """The precise failure `write_index_id` exists to prevent: a route that
        looks writable and is not."""
        with pytest.raises(ValidationError, match="read_only target"):
            _route(targets=[_target(role="read_only")], write_index_id="vidx-a")

    def test_a_read_only_route_is_valid_and_meaningful(self) -> None:
        """No write target is not an error — it is a query view.

        A cross-index fan-out over several geometries has nothing sensible to write
        to, and that is the point.
        """
        route = _route(
            targets=[_target("vidx-a", role="read_only"), _target("vidx-b", role="read_only")],
            write_index_id=None,
            query_strategy="fan_out_max",
        )
        assert route.write_target is None
        assert len(route.read_targets) == 2

    def test_two_writable_targets_are_allowed_only_with_one_named(self) -> None:
        """Two targets CAN accept writes physically; the field is what makes exactly
        one of them the answer, so writes cannot split."""
        route = _route(
            targets=[_target("vidx-a"), _target("vidx-b", role="write_only")],
            write_index_id="vidx-b",
            query_strategy="single",
        )
        assert route.write_target is not None
        assert route.write_target.index_id == "vidx-b"


class TestSingleStrategyHasOneReadableTarget:
    def test_two_readable_targets_under_single_are_refused(self) -> None:
        """Reading two indexes without fusing them returns whichever the client
        merged first."""
        with pytest.raises(ValidationError, match="2 readable targets"):
            _route(
                targets=[_target("vidx-a"), _target("vidx-b")],
                write_index_id="vidx-a",
                query_strategy="single",
            )

    def test_fan_out_permits_several(self) -> None:
        route = _route(
            targets=[_target("vidx-a"), _target("vidx-b", role="read_only")],
            write_index_id="vidx-a",
            query_strategy="fan_out_rrf",
        )
        assert len(route.read_targets) == 2

    def test_a_second_write_only_target_does_not_count_as_readable(self) -> None:
        """Which is the escape hatch the error message points at."""
        route = _route(
            targets=[_target("vidx-a"), _target("vidx-b", role="write_only")],
            write_index_id="vidx-a",
            query_strategy="single",
        )
        assert len(route.read_targets) == 1

    def test_an_unknown_strategy_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="unknown query_strategy"):
            _route(query_strategy="fan_out")

    def test_fan_out_max_exists_for_shared_vector_spaces(self) -> None:
        """Marengo's families share one cosine space, so scores ARE comparable across
        indexes and max-per-document is exactly equivalent to a single-index query.
        RRF would be strictly worse there — it discards those scores."""
        assert QueryStrategy.FAN_OUT_MAX.value == "fan_out_max"


class TestSelectors:
    def test_the_four_part_selector(self) -> None:
        assert _route().selector == ("video", "visual", "segment", 512)

    def test_the_three_part_selector_drops_dimension(self) -> None:
        assert _route().coarse_selector == ("video", "visual", "segment")

    def test_dimension_must_be_positive(self) -> None:
        with pytest.raises(ValidationError):
            _route(dimension=0)

    @pytest.mark.parametrize(
        "field", ["route_id", "alias", "modality", "representation", "granularity"]
    )
    def test_the_identifying_fields_cannot_be_blank(self, field: str) -> None:
        with pytest.raises(ValidationError):
            _route(**{field: "   "})


class TestResolveRoute:
    def _fleet(self) -> list[VectorRoute]:
        """The four seeded routes, including the two that share a 3-tuple."""
        return [
            _route(),
            _route(
                route_id="vroute-video-visual-segment-shot",
                alias="video-visual-segment-shot",
                dimension=384,
                is_default=False,
            ),
            _route(
                route_id="vroute-image-visual-asset",
                alias="image-visual-asset",
                modality="image",
                granularity="asset",
            ),
            _route(
                route_id="vroute-text-asset",
                alias="text-asset",
                modality="text",
                representation="text",
                granularity="asset",
            ),
        ]

    def test_a_fully_specified_selector_resolves_exactly(self) -> None:
        route = resolve_route(
            self._fleet(),
            modality="video",
            representation="visual",
            granularity="segment",
            dimension=384,
        )
        assert route.alias == "video-visual-segment-shot"

    def test_a_fully_specified_selector_needs_no_default(self) -> None:
        """The whole reason dimension joined the selector: the non-default shot
        route is still reachable."""
        route = resolve_route(
            self._fleet(),
            modality="video",
            representation="visual",
            granularity="segment",
            dimension=384,
        )
        assert route.is_default is False

    def test_an_underspecified_selector_falls_back_to_the_default(self) -> None:
        route = resolve_route(
            self._fleet(), modality="video", representation="visual", granularity="segment"
        )
        assert route.alias == "video-visual-segment"
        assert route.dimension == 512

    def test_a_single_match_needs_no_default(self) -> None:
        route = resolve_route(
            self._fleet(), modality="text", representation="text", granularity="asset"
        )
        assert route.alias == "text-asset"

    def test_a_modality_only_selector_works_when_unambiguous(self) -> None:
        assert resolve_route(self._fleet(), modality="image").alias == "image-visual-asset"

    def test_nothing_matching_raises_and_echoes_the_selector(self) -> None:
        """Never a fallback to a broader selector: a substituted index returns
        plausible, WRONG neighbours."""
        with pytest.raises(RouteNotFoundError, match="audio"):
            resolve_route(self._fleet(), modality="audio")

    def test_a_disabled_route_does_not_resolve(self) -> None:
        routes = [_route(status="disabled")]
        with pytest.raises(RouteNotFoundError):
            resolve_route(routes, modality="video")

    def test_two_defaults_on_one_selector_raise_rather_than_tie_break(self) -> None:
        """THE regression.

        The replaced implementation sorted on `(not is_default, not is_system,
        created_at)` and took the first — resolving a registry mistake by write
        order, so the mistake stayed invisible until vectors were in the wrong graph.
        """
        routes = [
            _route(),
            _route(route_id="vroute-dup", alias="dup", dimension=1024, is_default=True),
        ]
        with pytest.raises(RouteAmbiguousError, match="2 active routes"):
            resolve_route(routes, modality="video", representation="visual", granularity="segment")

    def test_the_ambiguity_error_lists_every_candidate_with_its_dimension(self) -> None:
        """So the caller can retry with `dimension` rather than guess."""
        routes = [
            _route(),
            _route(route_id="vroute-dup", alias="dup", dimension=1024, is_default=True),
        ]
        with pytest.raises(RouteAmbiguousError, match="dim=1024"):
            resolve_route(routes, modality="video")

    def test_no_defaults_among_several_candidates_also_raises(self) -> None:
        routes = [
            _route(is_default=False),
            _route(route_id="vroute-dup", alias="dup", dimension=1024, is_default=False),
        ]
        with pytest.raises(RouteAmbiguousError, match="0 defaults"):
            resolve_route(routes, modality="video")

    def test_a_gap_in_the_selector_is_refused(self) -> None:
        """The composite sort key this mirrors cannot express a gap, and faking it
        with a filter turns a cheap lookup into a partition scan."""
        with pytest.raises(VectorRouteError, match="left to right"):
            resolve_route(self._fleet(), modality="video", granularity="segment")

    def test_dimension_without_granularity_is_refused(self) -> None:
        with pytest.raises(VectorRouteError, match="left to right"):
            resolve_route(self._fleet(), modality="video", representation="visual", dimension=512)

    def test_not_found_and_ambiguous_are_both_route_errors(self) -> None:
        """Callers that only care about "resolution failed" need one except clause."""
        assert issubclass(RouteNotFoundError, VectorRouteError)
        assert issubclass(RouteAmbiguousError, VectorRouteError)


class TestValidateRouteAgainstIndexes:
    class _FakeGeometry:
        def __init__(self, dimension: int) -> None:
            self.dimension = dimension

    class _FakeIndex:
        def __init__(self, dimension: int) -> None:
            self.geometry = TestValidateRouteAgainstIndexes._FakeGeometry(dimension)

    def test_a_route_whose_targets_all_exist_passes(self) -> None:
        validate_route_against_indexes(_route(), {"vidx-a": self._FakeIndex(512)})

    def test_a_target_naming_an_unknown_index_raises(self) -> None:
        """Invariant 1. A route resolving to a nonexistent index fails at the first
        write, long after the typo was made."""
        with pytest.raises(VectorRouteError, match="unknown index"):
            validate_route_against_indexes(_route(), {})

    def test_a_geometry_mismatch_raises(self) -> None:
        """Invariant 5. A route claiming 512 over a 384-d index means one query
        vector cannot address it at all."""
        with pytest.raises(VectorRouteError, match="dimension 512 but target"):
            validate_route_against_indexes(_route(), {"vidx-a": self._FakeIndex(384)})

    def test_every_target_is_checked_not_just_the_first(self) -> None:
        route = _route(
            targets=[_target("vidx-a"), _target("vidx-b", role="read_only")],
            write_index_id="vidx-a",
            query_strategy="fan_out_max",
        )
        with pytest.raises(VectorRouteError, match="vidx-b"):
            validate_route_against_indexes(route, {"vidx-a": self._FakeIndex(512)})


class TestRouteHelpers:
    def test_read_targets_excludes_write_only(self) -> None:
        route = _route(
            targets=[_target("vidx-a"), _target("vidx-b", role="write_only")],
            write_index_id="vidx-a",
        )
        assert [t.index_id for t in route.read_targets] == ["vidx-a"]

    def test_is_active_tracks_status(self) -> None:
        assert _route().is_active
        assert not _route(status="disabled").is_active

    def test_target_roles_cover_the_enum(self) -> None:
        """A role added to the enum without read/write semantics would be silently
        neither readable nor writable."""
        for role in TargetRole:
            target = RouteTarget.model_validate(
                {
                    **_target(role=role.value),
                    "read_target": "r",
                    "write_target": "w",
                }
            )
            assert target.is_readable or target.is_writable


class TestEmbeddingSpace:
    """The fifth selector component: width does not identify a vector space.

    Marengo 3.0 and Marengo 3.5 are both 512-d cosine and are NOT comparable. A
    3.5 query against a 3.0 index ranks confidently and wrongly, so a caller that
    names the space must get that space's route, and one that does not must keep
    getting what it got before the field existed.
    """

    def _fleet(self) -> list[VectorRoute]:
        return [
            _route(embedding_space="marengo-3.0"),
            _route(
                route_id="vroute-m35",
                alias="video-visual-segment-m35",
                embedding_space="marengo-3.5",
                is_default=False,
                targets=[_target("vidx-b")],
                write_index_id="vidx-b",
            ),
        ]

    def test_naming_the_space_resolves_that_space(self) -> None:
        route = resolve_route(
            self._fleet(),
            modality="video",
            representation="visual",
            granularity="segment",
            dimension=512,
            embedding_space="marengo-3.5",
        )
        assert route.alias == "video-visual-segment-m35"

    def test_an_unnamed_space_still_resolves_the_default(self) -> None:
        """Every caller written before the field existed keeps its answer."""
        route = resolve_route(
            self._fleet(),
            modality="video",
            representation="visual",
            granularity="segment",
            dimension=512,
        )
        assert route.alias == "video-visual-segment"

    def test_the_space_filters_at_any_specificity(self) -> None:
        assert (
            resolve_route(self._fleet(), modality="video", embedding_space="marengo-3.5").alias
            == "video-visual-segment-m35"
        )

    def test_an_unknown_space_is_not_substituted(self) -> None:
        with pytest.raises(RouteNotFoundError, match="marengo-9"):
            resolve_route(self._fleet(), modality="video", embedding_space="marengo-9")

    def test_the_five_part_selector_includes_the_space(self) -> None:
        route = _route(embedding_space="marengo-3.5")
        assert route.space_selector == ("video", "visual", "segment", 512, "marengo-3.5")
        assert route.selector == ("video", "visual", "segment", 512)

"""Unit tests for the vector plane API routes.

Route functions are called directly with a patched context and repositories built
*inside* ``mock_aws`` — the repositories are constructed at module import, which is
outside any mock, so injecting them explicitly is both correct and makes each test's
dependency visible.

The assertions that carry weight:

* **Permission gates.** Every route is denied without its scope. This is the gap the
  work closes: the indexes API was API-Gateway-authorizer-only with no per-route
  check and no ``platform.indexes:*`` permission defined anywhere.
* **Geometry is unreachable through PATCH.** Not "validated away" — absent from the
  request model, so a caller cannot express it.
* **A system record refuses deletion.**
* **``resolve`` 404s on a miss, 409s on ambiguity, 400s on a selector gap** — never a
  tie-break, and never a silent broadening.
"""

from __future__ import annotations

import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[3] / "src")
_indexes_src = str(Path(__file__).resolve().parents[3] / "src" / "indexes")
_indexes_api = str(Path(__file__).resolve().parents[3] / "src" / "indexes" / "api")
for p in (_src, _indexes_src, _indexes_api):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ.setdefault("CONFIG_TABLE_NAME", "test-config-table")
os.environ.setdefault("S3_VECTOR_BUCKET_NAME", "test-vector-bucket")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "indexes-vector-api-test")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")

from domain.taxonomy import (  # noqa: E402
    Granularity,
    Modality,
    Representation,
    SimilarityMetric,
)
from domain.vector_index import VectorIndex  # noqa: E402
from domain.vector_route import VectorRoute  # noqa: E402
from infra.vector_index_repository import VectorIndexRepository  # noqa: E402
from infra.vector_route_repository import VectorRouteRepository  # noqa: E402

from shared_utilities.exceptions import ConflictError, ForbiddenError, ValidationError  # noqa: E402

_TABLE = "test-config-table"
_TENANT = "t-test"
_USER = "u-test"

_READ = "platform.indexes:read"
_MANAGE = "platform.indexes:manage"


def _ctx(*granted: str):
    """A request context granting exactly the named permissions."""
    ctx = MagicMock()
    ctx.tenant_id = _TENANT
    ctx.user_id = _USER
    allowed = set(granted)
    ctx.has_permission.side_effect = lambda permission: permission in allowed
    return ctx


def _create_config_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _index(**overrides: object) -> VectorIndex:
    payload: dict = {
        "index_id": "vidx-a",
        "ordinal": 101,
        "slug": "video-visual-segment",
        "modality": "video",
        "representation": "visual",
        "granularity": "segment",
        "geometry": {"dimension": 512, "similarity_metric": "cosine"},
        "backend": "opensearch",
        "opensearch": {
            "concrete_index": "vec-osm-0101-r001",
            "read_alias": "vec-osm-0101-read",
            "write_alias": "vec-osm-0101-write",
        },
        "status": "active",
    }
    payload.update(overrides)
    return VectorIndex.model_validate(payload)


def _route_record(**overrides: object) -> VectorRoute:
    payload: dict = {
        "route_id": "vroute-a",
        "alias": "video-visual-segment",
        "modality": "video",
        "representation": "visual",
        "granularity": "segment",
        "dimension": 512,
        "is_default": True,
        "targets": [
            {
                "index_id": "vidx-a",
                "target_kind": "opensearch_alias",
                "read_target": "vec-osm-0101-read",
                "write_target": "vec-osm-0101-write",
                "role": "read_write",
            }
        ],
        "write_index_id": "vidx-a",
        "query_strategy": "single",
        "status": "active",
    }
    payload.update(overrides)
    return VectorRoute.model_validate(payload)


def _body(**fields: object):
    """A parsed-request stand-in whose attributes are exactly what was passed."""
    body = MagicMock()
    for key, value in fields.items():
        setattr(body, key, value)
    return body


def _payload(response) -> dict:
    """The ``data`` block of a route's ``json_response``.

    ``json_response`` returns a Powertools ``Response`` object — ``.status_code`` and
    ``.body`` — not the dict an API Gateway integration eventually receives.
    """
    return json.loads(response.body)["data"]


# ---------------------------------------------------------------------------
# Permission gates
# ---------------------------------------------------------------------------


class TestEveryRouteIsGated:
    """The gap this work closes.

    Before it, the whole indexes API was API-Gateway-authorizer-only: no per-route
    check, and no ``platform.indexes:*`` permission existed to check against.
    """

    @mock_aws
    @pytest.mark.parametrize(
        ("module", "func", "args"),
        [
            ("routes.vector_indexes", "list_vector_indexes", ()),
            ("routes.vector_indexes", "get_vector_index", ("vidx-a",)),
            ("routes.vector_routes", "list_vector_routes", ()),
            ("routes.vector_routes", "get_vector_route", ("vroute-a",)),
            ("routes.vector_routes", "resolve_vector_route", ()),
            # A k-NN query is a READ that has to be a POST (its body carries the
            # query vector), so it is exactly the route most likely to be gated on
            # the wrong verb.
            ("routes.vector_data", "query_route_vectors", ("video-visual-segment",)),
        ],
    )
    def test_read_routes_require_read(self, module: str, func: str, args: tuple) -> None:
        import importlib

        m = importlib.import_module(module)
        with patch.object(m, "get_current_context", return_value=_ctx()):
            with pytest.raises(ForbiddenError, match=_READ):
                getattr(m, func)(*args)

    @mock_aws
    @pytest.mark.parametrize(
        ("module", "func", "args"),
        [
            ("routes.vector_indexes", "declare_vector_index", ()),
            ("routes.vector_indexes", "update_vector_index", ("vidx-a",)),
            ("routes.vector_indexes", "mint_revision", ("vidx-a",)),
            ("routes.vector_indexes", "retire_vector_index", ("vidx-a",)),
            ("routes.vector_routes", "create_vector_route", ()),
            ("routes.vector_routes", "replace_targets", ("vroute-a",)),
            ("routes.vector_routes", "disable_vector_route", ("vroute-a",)),
        ],
    )
    def test_mutating_routes_require_manage(self, module: str, func: str, args: tuple) -> None:
        import importlib

        m = importlib.import_module(module)
        with patch.object(m, "get_current_context", return_value=_ctx(_READ)):
            with pytest.raises(ForbiddenError, match=_MANAGE):
                getattr(m, func)(*args)

    @mock_aws
    def test_read_does_not_imply_manage(self) -> None:
        """The verb split is the least-privilege property: a pipeline role holding
        only the data-plane scope must not be able to repoint a route."""
        import routes.vector_indexes as m

        with patch.object(m, "get_current_context", return_value=_ctx(_READ)):
            with pytest.raises(ForbiddenError):
                m.declare_vector_index()


# ---------------------------------------------------------------------------
# Vector index routes
# ---------------------------------------------------------------------------


class TestListAndGetIndexes:
    @mock_aws
    def test_list_returns_records_with_derived_write_eligibility(self) -> None:
        """`acceptsWrites` is derived server-side.

        A consumer inferring writability from `status == "active"` would be right
        today and wrong the moment another status joins the writable set.
        """
        _create_config_table()
        import routes.vector_indexes as m

        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(status="draining"), tenant_id=_TENANT)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_READ)),
            patch.object(m, "_repository", repo),
            patch.object(
                m.app, "current_event", create=True, new=MagicMock(query_string_parameters=None)
            ),
        ):
            data = _payload(m.list_vector_indexes())

        assert len(data["items"]) == 1
        item = data["items"][0]
        assert item["isReadable"] is True
        assert item["acceptsWrites"] is False

    @mock_aws
    def test_get_flattens_the_placement_addresses(self) -> None:
        """A caller wants the address; making them branch on which of two placement
        shapes applies would push a backend conditional into every consumer."""
        _create_config_table()
        import routes.vector_indexes as m

        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_READ)),
            patch.object(m, "_repository", repo),
        ):
            data = _payload(m.get_vector_index("vidx-a"))

        assert data["writeAlias"] == "vec-osm-0101-write"
        assert data["readAlias"] == "vec-osm-0101-read"
        assert data["concreteIndex"] == "vec-osm-0101-r001"

    @mock_aws
    def test_the_response_is_camel_case(self) -> None:
        """Storage and domain are snake_case; the API boundary is camelCase, and the
        response models are the only place that translation happens."""
        _create_config_table()
        import routes.vector_indexes as m

        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_READ)),
            patch.object(m, "_repository", repo),
        ):
            data = _payload(m.get_vector_index("vidx-a"))

        assert "indexId" in data
        assert "index_id" not in data
        assert "similarityMetric" in data["geometry"]


class TestDeclareIndex:
    @mock_aws
    def test_a_declaration_lands_as_declared_not_active(self) -> None:
        """The physical index does not exist until the provisioner creates it.

        A record claiming `active` first is a resolvable row pointing at nothing —
        exactly the `default-sys-vector-text` defect this plane replaces.
        """
        _create_config_table()
        import routes.vector_indexes as m

        repo = VectorIndexRepository(_TABLE)
        body = _body(
            slug="video-visual-segment",
            name="Clips",
            description="",
            modality=Modality.VIDEO,
            representation=Representation.VISUAL,
            granularity=Granularity.SEGMENT,
            geometry=_body(
                dimension=512,
                similarityMetric=SimilarityMetric.COSINE,
                engine="faiss",
                method="hnsw",
                parameters={},
            ),
            backend="opensearch",
            embeddingSpace=None,
            shards=2,
            replicas=1,
        )

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(m, "parse_request_body", return_value=body),
            patch.object(m, "_repository", repo),
            patch.object(m, "_assert_metric_supported", MagicMock()),
        ):
            response = m.declare_vector_index()

        assert response.status_code == 201
        assert _payload(response)["status"] == "declared"

    @mock_aws
    def test_the_ordinal_is_server_allocated_above_the_system_range(self) -> None:
        """A caller-chosen ordinal would let two indexes claim one physical
        address."""
        _create_config_table()
        import routes.vector_indexes as m
        from infra.vector_index_repository import SYSTEM_ORDINAL_CEILING

        repo = VectorIndexRepository(_TABLE)
        body = _body(
            slug="image-visual-asset",
            name="Images",
            description="",
            modality=Modality.IMAGE,
            representation=Representation.VISUAL,
            granularity=Granularity.ASSET,
            geometry=_body(
                dimension=512,
                similarityMetric=SimilarityMetric.COSINE,
                engine="faiss",
                method="hnsw",
                parameters={},
            ),
            backend="opensearch",
            embeddingSpace=None,
            shards=1,
            replicas=1,
        )

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(m, "parse_request_body", return_value=body),
            patch.object(m, "_repository", repo),
            patch.object(m, "_assert_metric_supported", MagicMock()),
        ):
            data = _payload(m.declare_vector_index())

        assert data["ordinal"] > SYSTEM_ORDINAL_CEILING
        assert data["isSystem"] is False
        assert data["provisioningMode"] == "admin"

    @mock_aws
    def test_a_slug_disagreeing_with_its_taxonomy_is_refused(self) -> None:
        """The drift protection: a route named for one vector space must not be able
        to point at another."""
        _create_config_table()
        import routes.vector_indexes as m

        body = _body(
            slug="text-asset",
            name="Wrong",
            description="",
            modality=Modality.VIDEO,
            representation=Representation.VISUAL,
            granularity=Granularity.SEGMENT,
            geometry=_body(
                dimension=512,
                similarityMetric=SimilarityMetric.COSINE,
                engine="faiss",
                method="hnsw",
                parameters={},
            ),
            backend="opensearch",
            embeddingSpace=None,
            shards=1,
            replicas=1,
        )

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(m, "parse_request_body", return_value=body),
        ):
            with pytest.raises(ValidationError, match="does not match its taxonomy"):
                m.declare_vector_index()

    @mock_aws
    def test_inner_product_on_s3_vectors_is_refused_at_declaration(self) -> None:
        """S3 Vectors has no inner-product metric.

        Failing here rather than in a Custom Resource an hour later is the whole
        point of resolving the metric at declaration time.
        """
        _create_config_table()
        import routes.vector_indexes as m

        with pytest.raises(ValidationError, match="does not support"):
            m._assert_metric_supported("inner_product", "s3_vector")


class TestGeometryIsNotPatchable:
    """Every geometry field is creation-time-only in OpenSearch.

    Accepting one on PATCH would record a geometry the physical index does not have,
    and every later reader would trust the record over the cluster. This is enforced
    by ABSENCE from the request model, not by validation — the caller cannot express
    it.
    """

    def test_the_update_model_has_no_geometry_field(self) -> None:
        from vector_models import UpdateVectorIndexRequest

        fields = set(UpdateVectorIndexRequest.model_fields)
        assert fields == {"name", "description", "replicas", "version"}
        for forbidden in ("geometry", "dimension", "similarityMetric", "engine", "method"):
            assert forbidden not in fields

    def test_extra_geometry_input_is_rejected_not_ignored(self) -> None:
        """`BaseRequest` forbids extras, so a caller trying to sneak a dimension in
        gets a 400 rather than a silent no-op that looks like success."""
        from pydantic import ValidationError as PydanticValidationError
        from vector_models import UpdateVectorIndexRequest

        with pytest.raises(PydanticValidationError):
            UpdateVectorIndexRequest.model_validate(
                {"name": "New", "version": 1, "geometry": {"dimension": 1024}}
            )

    @mock_aws
    def test_an_empty_patch_is_refused(self) -> None:
        """Otherwise it consumes the caller's version token with nothing to show."""
        _create_config_table()
        import routes.vector_indexes as m

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(
                m,
                "parse_request_body",
                return_value=_body(name=None, description=None, replicas=None, version=1),
            ),
        ):
            with pytest.raises(ValidationError, match="at least one of"):
                m.update_vector_index("vidx-a")

    @mock_aws
    def test_replicas_are_patchable_because_opensearch_accepts_them_live(self) -> None:
        _create_config_table()
        import routes.vector_indexes as m

        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(
                m,
                "parse_request_body",
                return_value=_body(name=None, description=None, replicas=3, version=1),
            ),
            patch.object(m, "_repository", repo),
        ):
            data = _payload(m.update_vector_index("vidx-a"))

        assert data["replicas"] == 3


class TestMintRevision:
    @mock_aws
    def test_a_revision_bumps_the_concrete_index_and_returns_to_declared(self) -> None:
        """The route still points at the old revision until repointed, which is what
        makes the cutover observable rather than instantaneous."""
        _create_config_table()
        import routes.vector_indexes as m

        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(m, "parse_request_body", return_value=_body(geometry=None, version=1)),
            patch.object(m, "_repository", repo),
        ):
            response = m.mint_revision("vidx-a")

        data = _payload(response)
        assert response.status_code == 202
        assert data["revision"] == 2
        assert data["concreteIndex"] == "vec-osm-0101-r002"
        assert data["status"] == "declared"

    @mock_aws
    def test_the_aliases_do_not_change_across_a_revision(self) -> None:
        """THE property the alias pair exists for: the addresses callers hold stay
        valid through a rebuild."""
        _create_config_table()
        import routes.vector_indexes as m

        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(m, "parse_request_body", return_value=_body(geometry=None, version=1)),
            patch.object(m, "_repository", repo),
        ):
            data = _payload(m.mint_revision("vidx-a"))

        assert data["writeAlias"] == "vec-osm-0101-write"
        assert data["readAlias"] == "vec-osm-0101-read"

    @mock_aws
    def test_an_s3_index_has_no_revisions(self) -> None:
        """No alias to repoint means no cutover mechanism, so a geometry change there
        is a new index with a new ordinal."""
        _create_config_table()
        import routes.vector_indexes as m

        repo = VectorIndexRepository(_TABLE)
        repo.put_index(
            _index(
                index_id="vidx-s3",
                ordinal=102,
                backend="s3_vector",
                opensearch=None,
                s3_vector={"index_name": "vec-s3-0102"},
            ),
            tenant_id=_TENANT,
        )

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(m, "parse_request_body", return_value=_body(geometry=None, version=1)),
            patch.object(m, "_repository", repo),
        ):
            with pytest.raises(ValidationError, match="no revisions"):
                m.mint_revision("vidx-s3")


class TestRetireIndex:
    @mock_aws
    def test_a_system_index_cannot_be_retired(self) -> None:
        """System declarations are re-seeded on every deploy, so a retirement here
        would be silently undone."""
        _create_config_table()
        import routes.vector_indexes as m

        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(is_system=True), tenant_id=_TENANT)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(m, "_repository", repo),
        ):
            with pytest.raises(ForbiddenError, match="system index"):
                m.retire_vector_index("vidx-a")

        assert repo.get_index(_TENANT, "vidx-a").status == "active"

    @mock_aws
    def test_a_provisioning_index_cannot_be_retired(self) -> None:
        """Retiring underneath the provisioner would leave a physical index nothing
        references."""
        _create_config_table()
        import routes.vector_indexes as m

        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(status="provisioning"), tenant_id=_TENANT)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(m, "_repository", repo),
        ):
            with pytest.raises(ValidationError, match="can be retired"):
                m.retire_vector_index("vidx-a")

    @mock_aws
    def test_retirement_is_soft(self) -> None:
        _create_config_table()
        import routes.vector_indexes as m

        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(m, "_repository", repo),
        ):
            response = m.retire_vector_index("vidx-a")

        assert response.status_code == 202
        assert repo.get_index(_TENANT, "vidx-a").status == "retired"

    @mock_aws
    def test_an_index_still_targeted_by_an_active_route_cannot_be_retired(self) -> None:
        """Route create checks that its targets exist; nothing checked the
        reverse, so a live index could be retired out from under its routes."""
        _create_config_table()
        import routes.vector_indexes as m

        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)
        routes = VectorRouteRepository(_TABLE)
        routes.put_route(_route_record(), tenant_id=_TENANT)  # targets vidx-a

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(m, "_repository", repo),
            patch.object(m, "_routes", routes),
            pytest.raises(ConflictError, match="vroute-a"),
        ):
            m.retire_vector_index("vidx-a")

        assert repo.get_index(_TENANT, "vidx-a").status != "retired"

    @mock_aws
    def test_a_disabled_route_does_not_block_retirement(self) -> None:
        _create_config_table()
        import routes.vector_indexes as m

        repo = VectorIndexRepository(_TABLE)
        repo.put_index(_index(), tenant_id=_TENANT)
        routes = VectorRouteRepository(_TABLE)
        created = routes.put_route(_route_record(), tenant_id=_TENANT)
        routes.set_status(_TENANT, created.route_id, "disabled", expected_version=created.version)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(m, "_repository", repo),
            patch.object(m, "_routes", routes),
        ):
            response = m.retire_vector_index("vidx-a")

        assert response.status_code == 202


# ---------------------------------------------------------------------------
# Vector route routes
# ---------------------------------------------------------------------------


class TestResolve:
    def _seed(self, routes: VectorRouteRepository) -> None:
        routes.put_route(_route_record(), tenant_id=_TENANT)
        routes.put_route(
            _route_record(
                route_id="vroute-shot",
                alias="video-visual-segment-shot",
                dimension=384,
                is_default=False,
            ),
            tenant_id=_TENANT,
        )

    @mock_aws
    def test_an_underspecified_selector_uses_the_default(self) -> None:
        _create_config_table()
        import routes.vector_routes as m

        routes = VectorRouteRepository(_TABLE)
        self._seed(routes)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_READ)),
            patch.object(m, "_routes", routes),
            patch.object(
                m.app,
                "current_event",
                create=True,
                new=MagicMock(
                    query_string_parameters={
                        "modality": "video",
                        "representation": "visual",
                        "granularity": "segment",
                    }
                ),
            ),
        ):
            data = _payload(m.resolve_vector_route())

        assert data["dimension"] == 512

    @mock_aws
    def test_dimension_reaches_the_non_default_route(self) -> None:
        """The payoff of putting dimension in the selector."""
        _create_config_table()
        import routes.vector_routes as m

        routes = VectorRouteRepository(_TABLE)
        self._seed(routes)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_READ)),
            patch.object(m, "_routes", routes),
            patch.object(
                m.app,
                "current_event",
                create=True,
                new=MagicMock(
                    query_string_parameters={
                        "modality": "video",
                        "representation": "visual",
                        "granularity": "segment",
                        "dimension": "384",
                    }
                ),
            ),
        ):
            data = _payload(m.resolve_vector_route())

        assert data["alias"] == "video-visual-segment-shot"
        assert data["isDefault"] is False

    @mock_aws
    def test_a_miss_is_a_not_found_naming_the_selector(self) -> None:
        """Nothing is substituted for a near miss: a broader selector would return a
        route into a different vector space."""
        from domain.vector_route import RouteNotFoundError

        _create_config_table()
        import routes.vector_routes as m

        routes = VectorRouteRepository(_TABLE)
        self._seed(routes)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_READ)),
            patch.object(m, "_routes", routes),
            patch.object(
                m.app,
                "current_event",
                create=True,
                new=MagicMock(query_string_parameters={"modality": "audio"}),
            ),
        ):
            with pytest.raises(RouteNotFoundError, match="audio"):
                m.resolve_vector_route()

    @mock_aws
    def test_ambiguity_is_a_conflict_not_a_tie_break(self) -> None:
        """THE regression.

        The replaced implementation sorted on `(not is_default, not is_system,
        created_at)` and took the first — resolving a registry mistake by write
        order, invisible until vectors were in the wrong graph.
        """
        from domain.vector_route import RouteAmbiguousError

        _create_config_table()
        import routes.vector_routes as m

        routes = VectorRouteRepository(_TABLE)
        routes.put_route(_route_record(), tenant_id=_TENANT)
        routes.put_route(
            _route_record(route_id="vroute-dup", alias="dup", dimension=1024, is_default=True),
            tenant_id=_TENANT,
        )

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_READ)),
            patch.object(m, "_routes", routes),
            patch.object(
                m.app,
                "current_event",
                create=True,
                new=MagicMock(query_string_parameters={"modality": "video"}),
            ),
        ):
            with pytest.raises(RouteAmbiguousError, match="dim=1024"):
                m.resolve_vector_route()

    @mock_aws
    def test_a_selector_gap_is_a_validation_error_not_a_500(self) -> None:
        """The composite sort key cannot express a gap, and faking it with a filter
        turns a key lookup into a partition scan."""
        _create_config_table()
        import routes.vector_routes as m

        routes = VectorRouteRepository(_TABLE)
        self._seed(routes)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_READ)),
            patch.object(m, "_routes", routes),
            patch.object(
                m.app,
                "current_event",
                create=True,
                new=MagicMock(
                    query_string_parameters={"modality": "video", "granularity": "segment"}
                ),
            ),
        ):
            with pytest.raises(ValidationError, match="left to right"):
                m.resolve_vector_route()

    @mock_aws
    def test_a_missing_modality_is_rejected(self) -> None:
        _create_config_table()
        import routes.vector_routes as m

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_READ)),
            patch.object(
                m.app, "current_event", create=True, new=MagicMock(query_string_parameters={})
            ),
        ):
            with pytest.raises(ValidationError, match="modality"):
                m.resolve_vector_route()

    @mock_aws
    def test_an_unknown_taxonomy_value_is_rejected(self) -> None:
        """Rejecting at the boundary means an unknown value cannot reach a key and
        silently match nothing."""
        _create_config_table()
        import routes.vector_routes as m

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_READ)),
            patch.object(
                m.app,
                "current_event",
                create=True,
                new=MagicMock(query_string_parameters={"modality": "hologram"}),
            ),
        ):
            with pytest.raises(ValidationError, match="modality must be one of"):
                m.resolve_vector_route()

    @mock_aws
    def test_a_non_integer_dimension_is_rejected(self) -> None:
        _create_config_table()
        import routes.vector_routes as m

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_READ)),
            patch.object(
                m.app,
                "current_event",
                create=True,
                new=MagicMock(
                    query_string_parameters={
                        "modality": "video",
                        "representation": "visual",
                        "granularity": "segment",
                        "dimension": "big",
                    }
                ),
            ),
        ):
            with pytest.raises(ValidationError, match="dimension must be an integer"):
                m.resolve_vector_route()


class TestRouteTargetValidation:
    @mock_aws
    def test_a_target_naming_an_unknown_index_is_refused(self) -> None:
        """Invariant 1. A route resolving to a nonexistent index fails at the first
        write, long after the typo."""
        _create_config_table()
        import routes.vector_routes as m

        with (
            patch.object(m, "_indexes", VectorIndexRepository(_TABLE)),
        ):
            with pytest.raises(ValidationError, match="does not exist"):
                m._validate_targets_exist(_TENANT, _route_record())

    @mock_aws
    def test_a_geometry_mismatch_is_refused(self) -> None:
        """Invariant 5. One query vector cannot address targets of differing width."""
        _create_config_table()
        import routes.vector_routes as m

        indexes = VectorIndexRepository(_TABLE)
        indexes.put_index(
            _index(geometry={"dimension": 384, "similarity_metric": "cosine"}),
            tenant_id=_TENANT,
        )

        with patch.object(m, "_indexes", indexes):
            with pytest.raises(ValidationError, match="dimension 512 but target"):
                m._validate_targets_exist(_TENANT, _route_record())

    @mock_aws
    def test_a_second_default_on_one_selector_is_refused_at_create(self) -> None:
        """Invariant 3, enforced at create because the alternative is discovering it
        at resolve time as a 409 — by which point a producer is blocked."""
        _create_config_table()
        import routes.vector_routes as m

        routes = VectorRouteRepository(_TABLE)
        routes.put_route(_route_record(), tenant_id=_TENANT)

        with patch.object(m, "_routes", routes):
            with pytest.raises(ValidationError, match="already the default"):
                m._assert_no_conflicting_default(
                    _TENANT,
                    _route_record(route_id="vroute-second", alias="second", is_default=True),
                )

    @mock_aws
    def test_a_non_default_second_route_is_allowed(self) -> None:
        _create_config_table()
        import routes.vector_routes as m

        routes = VectorRouteRepository(_TABLE)
        routes.put_route(_route_record(), tenant_id=_TENANT)

        with patch.object(m, "_routes", routes):
            m._assert_no_conflicting_default(
                _TENANT,
                _route_record(route_id="vroute-second", alias="second", is_default=False),
            )


class TestDisableRoute:
    @mock_aws
    def test_a_system_route_cannot_be_deleted(self) -> None:
        _create_config_table()
        import routes.vector_routes as m

        routes = VectorRouteRepository(_TABLE)
        routes.put_route(_route_record(is_system=True), tenant_id=_TENANT)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(m, "_routes", routes),
        ):
            with pytest.raises(ForbiddenError, match="system route"):
                m.disable_vector_route("vroute-a")

    @mock_aws
    def test_disabling_keeps_the_mapping_readable(self) -> None:
        """ "What did this used to point at?" stays answerable."""
        _create_config_table()
        import routes.vector_routes as m

        routes = VectorRouteRepository(_TABLE)
        routes.put_route(_route_record(), tenant_id=_TENANT)

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_MANAGE)),
            patch.object(m, "_routes", routes),
        ):
            response = m.disable_vector_route("vroute-a")

        assert response.status_code == 202
        still_there = routes.get_route(_TENANT, "vroute-a")
        assert still_there.status == "disabled"
        assert still_there.targets[0].read_target == "vec-osm-0101-read"


class TestRouteRegistrationOrder:
    def test_vector_resolve_does_not_collide_with_the_route_id_route(self) -> None:
        """`resolve` must not be swallowed by the `{route_id}` path parameter.

        Powertools keeps two registries and consults `_static_routes` before
        `_dynamic_routes`, so a literal path always wins over a path-parameter
        path regardless of registration order. That only holds while
        `vector-routes/resolve` is declared with no path parameter — if it ever
        grows one it lands in `_dynamic_routes` and then registration order
        decides, with `{route_id}` free to claim "resolve" and 404.
        """
        import handler as h

        static = [str(getattr(route, "rule", "")) for route in h.app._static_routes]
        dynamic = [str(getattr(route, "rule", "")) for route in h.app._dynamic_routes]

        assert any("vector-routes/resolve" in path for path in static), (
            f"resolve must be a static route; static routes were {static}"
        )
        assert any("vector-routes/" in path and "resolve" not in path for path in dynamic), (
            f"the route-id route must be dynamic; dynamic routes were {dynamic}"
        )


# ---------------------------------------------------------------------------
# Data plane — POST/DELETE /indexes/vector-routes/<alias>/vectors
# ---------------------------------------------------------------------------

_WRITE = "platform.indexes:write"


def _vector_body(count: int, dim: int = 512):
    """A ``PutVectorsRequest`` stand-in carrying ``count`` vectors of width ``dim``."""
    vectors = []
    for i in range(count):
        item = MagicMock()
        item.model_dump.return_value = {
            "key": f"a-1#seg:{i * 1000}-{(i + 1) * 1000}",
            "vector": [0.01] * dim,
            "metadata": {"asset_id": "a-1"},
        }
        vectors.append(item)
    return _body(vectors=vectors)


@mock_aws
class TestDataPlaneGating:
    """Writes need ``platform.indexes:write`` — not ``manage``, and not ``read``.

    The split is the reason there is one namespace instead of two: a pipeline
    execution role holds ``write`` and can land vectors while being unable to repoint
    a route out from under another writer. A gate that accepted ``manage`` for writes,
    or ``write`` for a repoint, would collapse that distinction silently.
    """

    @pytest.mark.parametrize("func", ["put_route_vectors", "delete_route_vectors"])
    def test_data_routes_require_write(self, func: str) -> None:
        _create_config_table()
        import routes.vector_data as m

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_READ, _MANAGE)),
            pytest.raises(ForbiddenError, match=_WRITE),
        ):
            getattr(m, func)("video-visual-segment")

    def test_write_permission_does_not_grant_a_repoint(self) -> None:
        """The inverse direction, asserted so the split cannot rot to a single scope."""
        _create_config_table()
        import routes.vector_routes as m

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_WRITE)),
            pytest.raises(ForbiddenError, match=_MANAGE),
        ):
            m.replace_targets("vroute-a")


@mock_aws
class TestPutRouteVectors:
    def _wire(self, m, indexes, routes, put_mock):
        """An ``ExitStack`` with the module's repositories and adapter patched.

        Returned as a stack rather than a tuple because ``with (a, *tuple):`` is not
        unpacking — Python parses it as a single tuple expression and fails with
        "'tuple' object does not support the context manager protocol".
        """
        stack = ExitStack()
        stack.enter_context(patch.object(m, "_indexes", indexes))
        stack.enter_context(patch.object(m, "_routes", routes))
        stack.enter_context(patch.object(m, "put_vectors", put_mock))
        return stack

    def test_writes_through_the_alias_and_reports_the_target(self) -> None:
        """The caller names a capability; the response tells it where that landed.

        Echoing back ``indexId`` and ``writeTarget`` is what makes a cutover
        debuggable — otherwise a producer has no way to tell which side of a
        migration its vectors went to.
        """
        table = _create_config_table()
        indexes = VectorIndexRepository(_TABLE)
        routes = VectorRouteRepository(_TABLE)
        indexes.put_index(_index(), tenant_id=_TENANT)
        routes.put_route(_route_record(), tenant_id=_TENANT)
        assert table  # table is created inside mock_aws, before the repositories bind

        import routes.vector_data as m

        put_mock = MagicMock(return_value=3)
        with (
            patch.object(m, "get_current_context", return_value=_ctx(_WRITE)),
            patch.object(m, "parse_request_body", return_value=_vector_body(3)),
            self._wire(m, indexes, routes, put_mock),
        ):
            response = m.put_route_vectors("video-visual-segment")

        assert response.status_code == 200
        data = _payload(response)
        assert data["alias"] == "video-visual-segment"
        assert data["routeId"] == "vroute-a"
        assert data["indexId"] == "vidx-a"
        assert data["writeTarget"] == "vec-osm-0101-write"
        assert data["written"] == 3

    def test_the_adapter_receives_the_resolved_target_not_a_name(self) -> None:
        """``vector_store`` is handed a ``RouteTarget``, which is the whole point.

        A ``(backend, name)`` pair can be assembled inconsistently; a target carries
        its kind, both addresses and its role together, so the dispatch cannot be
        given a backend that disagrees with the name.
        """
        _create_config_table()
        indexes = VectorIndexRepository(_TABLE)
        routes = VectorRouteRepository(_TABLE)
        indexes.put_index(_index(), tenant_id=_TENANT)
        routes.put_route(_route_record(), tenant_id=_TENANT)

        import routes.vector_data as m

        put_mock = MagicMock(return_value=1)
        with (
            patch.object(m, "get_current_context", return_value=_ctx(_WRITE)),
            patch.object(m, "parse_request_body", return_value=_vector_body(1)),
            self._wire(m, indexes, routes, put_mock),
        ):
            m.put_route_vectors("video-visual-segment")

        target = put_mock.call_args.kwargs["target"]
        assert target.target_kind == "opensearch_alias"
        assert target.write_target == "vec-osm-0101-write"
        assert target.index_id == "vidx-a"

    def test_an_unknown_alias_is_a_404(self) -> None:
        from domain.vector_route import RouteNotFoundError

        _create_config_table()
        routes = VectorRouteRepository(_TABLE)
        import routes.vector_data as m

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_WRITE)),
            patch.object(m, "parse_request_body", return_value=_vector_body(1)),
            patch.object(m, "_routes", routes),
            pytest.raises(RouteNotFoundError, match="no-such-alias"),
        ):
            m.put_route_vectors("no-such-alias")

    def test_a_disabled_route_is_not_writable(self) -> None:
        """A disabled route is one that must not accept writes.

        Excluded at the lookup rather than checked here, so every caller inherits it
        instead of each having to remember.
        """
        from domain.vector_route import RouteNotFoundError

        _create_config_table()
        routes = VectorRouteRepository(_TABLE)
        routes.put_route(_route_record(status="disabled"), tenant_id=_TENANT)
        import routes.vector_data as m

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_WRITE)),
            patch.object(m, "parse_request_body", return_value=_vector_body(1)),
            patch.object(m, "_routes", routes),
            pytest.raises(RouteNotFoundError),
        ):
            m.put_route_vectors("video-visual-segment")

    def test_a_non_active_target_index_is_refused(self) -> None:
        """The dangerous status is ``retiring``, not ``declared``.

        A declared index has no physical index, so the write fails loudly. A retiring
        one may still exist — so the write SUCCEEDS against something scheduled for
        deletion and the vectors vanish later with no error anywhere.
        """
        from shared_utilities.exceptions import ConflictError

        _create_config_table()
        indexes = VectorIndexRepository(_TABLE)
        routes = VectorRouteRepository(_TABLE)
        indexes.put_index(_index(status="retiring"), tenant_id=_TENANT)
        routes.put_route(_route_record(), tenant_id=_TENANT)

        import routes.vector_data as m

        put_mock = MagicMock(return_value=1)
        with (
            patch.object(m, "get_current_context", return_value=_ctx(_WRITE)),
            patch.object(m, "parse_request_body", return_value=_vector_body(1)),
            self._wire(m, indexes, routes, put_mock),
            pytest.raises(ConflictError, match="retiring"),
        ):
            m.put_route_vectors("video-visual-segment")

        put_mock.assert_not_called()

    def test_a_width_mismatch_is_refused_before_any_write(self) -> None:
        """A rejected batch writes NOTHING.

        A partial write is the worst outcome available here: it stores a subset that a
        later read cannot distinguish from a complete one, so semantic search simply
        misses those clips forever with no error anywhere.
        """
        from shared_utilities.exceptions import UnprocessableEntityError

        _create_config_table()
        indexes = VectorIndexRepository(_TABLE)
        routes = VectorRouteRepository(_TABLE)
        indexes.put_index(_index(), tenant_id=_TENANT)
        routes.put_route(_route_record(), tenant_id=_TENANT)

        import routes.vector_data as m

        put_mock = MagicMock(return_value=1)
        with (
            patch.object(m, "get_current_context", return_value=_ctx(_WRITE)),
            patch.object(m, "parse_request_body", return_value=_vector_body(2, dim=384)),
            self._wire(m, indexes, routes, put_mock),
            pytest.raises(UnprocessableEntityError, match="dimension 512"),
        ):
            m.put_route_vectors("video-visual-segment")

        put_mock.assert_not_called()

    def test_a_route_whose_write_index_has_no_target_cannot_be_declared(self) -> None:
        """The registry inconsistency is refused at the MODEL, not at write time.

        ``VectorRoute`` already validates that ``write_index_id`` names one of its
        targets, so a route that repointed its targets and not its write pointer
        cannot be stored at all. That is the right place for it: the mistake is made
        during a cutover, and catching it then is far better than catching it on the
        first write afterwards.

        ``vector_data._write_target`` keeps its own check as a backstop for a record
        hydrated from a row written before that validator existed. This test asserts
        the model is the real gate rather than implying the route is.
        """
        with pytest.raises(Exception, match="not one of its targets"):
            _route_record(write_index_id="vidx-gone")

    def test_a_read_only_query_view_refuses_writes(self) -> None:
        """``write_index_id: None`` is legal and means "this is a query view"."""
        from shared_utilities.exceptions import ConflictError

        _create_config_table()
        indexes = VectorIndexRepository(_TABLE)
        routes = VectorRouteRepository(_TABLE)
        indexes.put_index(_index(), tenant_id=_TENANT)
        routes.put_route(_route_record(write_index_id=None), tenant_id=_TENANT)

        import routes.vector_data as m

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_WRITE)),
            patch.object(m, "parse_request_body", return_value=_vector_body(1)),
            patch.object(m, "_indexes", indexes),
            patch.object(m, "_routes", routes),
            pytest.raises(ConflictError, match="read-only query view"),
        ):
            m.put_route_vectors("video-visual-segment")

    def test_embedded_at_is_stamped_server_side(self) -> None:
        """Provenance a caller cannot backdate, and cannot omit."""
        _create_config_table()
        indexes = VectorIndexRepository(_TABLE)
        routes = VectorRouteRepository(_TABLE)
        indexes.put_index(_index(), tenant_id=_TENANT)
        routes.put_route(_route_record(), tenant_id=_TENANT)

        import routes.vector_data as m

        put_mock = MagicMock(return_value=1)
        with (
            patch.object(m, "get_current_context", return_value=_ctx(_WRITE)),
            patch.object(m, "parse_request_body", return_value=_vector_body(1)),
            self._wire(m, indexes, routes, put_mock),
        ):
            m.put_route_vectors("video-visual-segment")

        records = put_mock.call_args.kwargs["records"]
        assert records[0].non_filterable_metadata["embedded_at"]


@mock_aws
class TestDeleteRouteVectors:
    def test_requires_an_asset_id(self) -> None:
        """An absent ``assetId`` with a permissive default is a whole-index wipe.

        So it is a 400. Carried over from the retired implementation, which got this
        right — and worth re-pinning, because the failure mode is silent and total.
        """
        _create_config_table()
        import routes.vector_data as m

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_WRITE)),
            patch.object(
                m.app,
                "current_event",
                MagicMock(query_string_parameters={}),
                create=True,
            ),
            pytest.raises(ValidationError, match="assetId is required"),
        ):
            m.delete_route_vectors("video-visual-segment")

    def test_a_blank_asset_id_is_also_refused(self) -> None:
        """``?assetId=`` is present-but-empty, which a truthiness check would miss."""
        _create_config_table()
        import routes.vector_data as m

        with (
            patch.object(m, "get_current_context", return_value=_ctx(_WRITE)),
            patch.object(
                m.app,
                "current_event",
                MagicMock(query_string_parameters={"assetId": "   "}),
                create=True,
            ),
            pytest.raises(ValidationError, match="assetId is required"),
        ):
            m.delete_route_vectors("video-visual-segment")

    def test_deletes_one_asset_through_the_alias(self) -> None:
        _create_config_table()
        indexes = VectorIndexRepository(_TABLE)
        routes = VectorRouteRepository(_TABLE)
        indexes.put_index(_index(), tenant_id=_TENANT)
        routes.put_route(_route_record(), tenant_id=_TENANT)

        import routes.vector_data as m

        delete_mock = MagicMock(return_value=12)
        with (
            patch.object(m, "get_current_context", return_value=_ctx(_WRITE)),
            patch.object(
                m.app,
                "current_event",
                MagicMock(query_string_parameters={"assetId": "a-1"}),
                create=True,
            ),
            patch.object(m, "_indexes", indexes),
            patch.object(m, "_routes", routes),
            patch.object(m, "delete_asset_vectors", delete_mock),
        ):
            response = m.delete_route_vectors("video-visual-segment")

        assert response.status_code == 200
        data = _payload(response)
        assert data["assetId"] == "a-1"
        assert data["deleted"] == 12
        assert delete_mock.call_args.kwargs["target"].index_id == "vidx-a"
        assert delete_mock.call_args.kwargs["asset_id"] == "a-1"

    def _keyed(self, params: dict[str, str]):
        _create_config_table()
        indexes = VectorIndexRepository(_TABLE)
        routes = VectorRouteRepository(_TABLE)
        indexes.put_index(_index(), tenant_id=_TENANT)
        routes.put_route(_route_record(), tenant_id=_TENANT)

        import routes.vector_data as m

        keyed_mock = MagicMock(return_value=1)
        whole_mock = MagicMock(return_value=12)
        with (
            patch.object(m, "get_current_context", return_value=_ctx(_WRITE)),
            patch.object(
                m.app, "current_event", MagicMock(query_string_parameters=params), create=True
            ),
            patch.object(m, "_indexes", indexes),
            patch.object(m, "_routes", routes),
            patch.object(m, "delete_vector_keys", keyed_mock),
            patch.object(m, "delete_asset_vectors", whole_mock),
        ):
            response = m.delete_route_vectors("video-visual-segment")
        return response, keyed_mock, whole_mock

    def test_keys_narrow_the_delete_to_those_vectors(self) -> None:
        response, keyed_mock, whole_mock = self._keyed(
            {"assetId": "a-1", "keys": "a-1#seg:0-1,a-1#seg:1-2"}
        )
        assert response.status_code == 200
        data = _payload(response)
        assert data["deleted"] == 1 and data["keys"] == 2
        assert keyed_mock.call_args.kwargs["keys"] == ["a-1#seg:0-1", "a-1#seg:1-2"]
        assert keyed_mock.call_args.kwargs["tenant_id"] == _TENANT
        whole_mock.assert_not_called()

    @pytest.mark.parametrize(
        ("keys", "message"),
        [("", "names no key"), ("b-2#seg:0-1", "is not a vector of asset")],
    )
    def test_bad_keys_are_refused(self, keys: str, message: str) -> None:
        with pytest.raises(ValidationError, match=message):
            self._keyed({"assetId": "a-1", "keys": keys})


class TestRetiredSurfaceIsGone:
    """The old plane's vector surface must not still be reachable.

    Deleting the modules is not on its own sufficient: a stale entry in the
    authorizer's route table would gate a path nothing serves, and a stale import in
    the handler would fail at cold start rather than in CI. Both are cheap to assert
    and neither is visible in a passing route test.
    """

    @pytest.mark.parametrize(
        "module",
        ["put_index_vectors", "delete_index_vectors", "resolve_search_index"],
    )
    def test_the_retired_route_modules_are_deleted(self, module: str) -> None:
        routes_dir = Path(__file__).resolve().parents[3] / "src" / "indexes" / "api" / "routes"
        assert not (routes_dir / f"{module}.py").exists(), (
            f"{module}.py still exists; the vector plane replaced it"
        )

    def test_the_handler_does_not_import_them(self) -> None:
        import handler as h

        source = Path(h.__file__).read_text(encoding="utf-8")
        for module in ("put_index_vectors", "delete_index_vectors", "resolve_search_index"):
            assert module not in source, f"handler still imports {module}"

    def test_the_new_data_routes_are_registered(self) -> None:
        import handler as h

        rules = [
            str(getattr(r, "rule", "")) for r in (*h.app._static_routes, *h.app._dynamic_routes)
        ]
        assert any("vector-routes" in r and "/vectors" in r for r in rules), (
            f"no alias-keyed /vectors route registered; rules were {rules}"
        )

    def test_the_data_routes_bind_the_alias_not_a_route_id(self) -> None:
        """Callers address the logical alias, per the API contract.

        Pinned because the two are interchangeable at the path level and only the
        parameter name records which one the handler resolves — resolving a
        ``route_id`` here would defeat the indirection the whole plane exists for.
        """
        import handler as h

        vectors_rules = [
            str(getattr(r, "rule", ""))
            for r in h.app._dynamic_routes
            if "vector-routes" in str(getattr(r, "rule", ""))
            and "/vectors" in str(getattr(r, "rule", ""))
        ]
        assert vectors_rules, "no dynamic /vectors route found"
        for rule in vectors_rules:
            assert "?P<alias>" in rule, f"expected an alias path parameter, got {rule}"

    def test_the_authorizer_gates_the_new_paths_and_not_the_old(self) -> None:
        """The authorizer fails CLOSED on an unmapped route.

        So a missing entry is not a security hole — it is an outage: every call to an
        unlisted route returns "Access denied [FORBIDDEN]". A LEFTOVER entry is the quieter
        problem: it gates a path nothing serves and misleads the next reader.
        """
        auth_src = Path(__file__).resolve().parents[3] / "src" / "auth" / "custom_authorizer"
        source = (auth_src / "route_permissions.py").read_text(encoding="utf-8")

        assert '("POST", "indexes/vector-routes/*/vectors"): "platform.indexes:write"' in source
        assert '("DELETE", "indexes/vector-routes/*/vectors"): "platform.indexes:write"' in source
        assert "indexes/search-indexes/resolve" not in source
        assert "indexes/search-indexes/*/vectors" not in source


class TestTheRetiredSurfaceHasNoRemainingCallers:
    """No shipped template stores vectors through the surface phase 1 retired.

    This REPLACES a ratchet that recorded the gap while it was open. The gap was real:
    the node's own suite passes because it stubs every HTTP response, so a deleted
    endpoint is indistinguishable from a live one, and five shipped templates wired a
    `store-embeddings` that still called `search-indexes/.../vectors`.

    What must hold is that the `store-embeddings` version every shipped template pins
    exists in the tree and calls the vector-route surface, not the retired one, which
    is what this asserts against the node's real handler source.
    """

    @staticmethod
    def _latest_store_nodes() -> dict[str, tuple[str, str]]:
        """``template -> (latest version, its store-node version)``.

        Only the LATEST version of each lineage is checked. Superseded versions are
        history and legitimately still name the old node: a published pipeline version
        is immutable — the seeder skips a version already in the catalog and never
        rewrites it — so re-pointing a shipped pipeline is a NEW version, and the old
        one keeps whatever it shipped with. Asserting over every version would demand
        rewriting history, which the platform does not allow.
        """
        import json

        pipelines = (
            Path(__file__).resolve().parents[4]
            / "extensions"
            / "templates"
            / "resources"
            / "pipelines"
        )

        def version_key(name: str) -> tuple:
            # Numeric-aware so 1.10.0 sorts above 1.9.0 rather than below it.
            return tuple(int(p) if p.isdigit() else 0 for p in name.split("."))

        latest: dict[str, tuple[str, str]] = {}
        for body_path in sorted(pipelines.glob("*/*/body.json")):
            body = json.loads(body_path.read_text(encoding="utf-8"))
            store = [n for n in body.get("nodes", []) if n.get("nodeType") == "store-embeddings"]
            if not store:
                continue
            template, version = body_path.parents[1].name, body_path.parent.name
            current = latest.get(template)
            if current is None or version_key(version) > version_key(current[0]):
                latest[template] = (version, store[0]["version"])
        return latest

    def test_the_latest_version_of_every_pipeline_uses_the_new_node(self) -> None:
        nodes = Path(__file__).resolve().parents[4] / "extensions" / "nodes" / "store-embeddings"
        stale = []
        for template, (version, node_version) in sorted(self._latest_store_nodes().items()):
            handler = nodes / node_version / "src" / "handler.py"
            source = handler.read_text(encoding="utf-8") if handler.is_file() else ""
            if "/search-indexes/" in source or "/vector-routes" not in source:
                stale.append(f"{template}/{version} -> store-embeddings {node_version}")
        assert not stale, (
            f"the newest version of these pipelines pins a store-embeddings that is not "
            f"shipped or still calls search-indexes: {stale}. The vector plane retired those "
            "endpoints, so those pipelines cannot store vectors."
        )

    def test_the_scan_actually_found_the_templates(self) -> None:
        """A guard over an empty list is not a guard."""
        found = self._latest_store_nodes()
        assert len(found) >= 5, f"only found {len(found)} pipelines with a store step: {found}"

    def test_nothing_serves_the_retired_paths(self) -> None:
        """The other half: the API really has stopped serving them."""
        import handler as h

        rules = [
            str(getattr(r, "rule", "")) for r in (*h.app._static_routes, *h.app._dynamic_routes)
        ]
        assert not any("search-indexes" in r and "/vectors" in r for r in rules), (
            f"a search-indexes /vectors route is registered again: {rules}"
        )
        assert not any("search-indexes/resolve" in r for r in rules)


# ---------------------------------------------------------------------------
# Vector query (phase 3 — the read half)
# ---------------------------------------------------------------------------


class TestQueryRouteVectors:
    """`POST /indexes/vector-routes/{alias}/query`.

    The endpoint that makes stored embeddings reachable. Before it the plane could
    only be written to and deleted from, which is why storage had to be verified by
    counting delete-by-query results.
    """

    @mock_aws
    def test_it_queries_the_routes_targets_and_returns_ranked_hits(self) -> None:
        import routes.vector_data as m

        _create_config_table()
        VectorRouteRepository(_TABLE).put_route(_route_record(), tenant_id=_TENANT)

        captured: dict = {}

        def fake_query(**kwargs):
            captured.update(kwargs)
            from infra.vector_store import VectorHit

            return [
                VectorHit(
                    key="a-1:seg-2",
                    score=0.91,
                    asset_id="a-1",
                    segment_id="seg-2",
                    start_ms=6000,
                    end_ms=12000,
                    representation="visual",
                    index_id="vidx-a",
                )
            ]

        with ExitStack() as stack:
            stack.enter_context(patch.object(m, "get_current_context", return_value=_ctx(_READ)))
            stack.enter_context(
                patch.object(
                    m,
                    "parse_request_body",
                    return_value=_body(vector=[0.5] * 512, k=7, asset_ids=[]),
                )
            )
            stack.enter_context(patch.object(m, "query_vectors", side_effect=fake_query))
            response = m.query_route_vectors("video-visual-segment")

        data = _payload(response)
        assert data["alias"] == "video-visual-segment"
        assert data["strategy"] == "single"
        assert data["dimension"] == 512
        assert len(data["hits"]) == 1
        hit = data["hits"][0]
        assert hit["assetId"] == "a-1"
        assert hit["score"] == 0.91
        # Temporal fields are surfaced in BOTH units: ms is what is stored, seconds
        # is what a player seeks to, and making the caller divide is how a
        # milliseconds-as-seconds bug gets written.
        assert hit["startMs"] == 6000
        assert hit["startSeconds"] == 6.0
        assert hit["endSeconds"] == 12.0

        # The route's own targets and strategy are what get queried.
        assert captured["strategy"] == "single"
        assert captured["tenant_id"] == _TENANT
        assert captured["k"] == 7
        assert [t.index_id for t in captured["targets"]] == ["vidx-a"]

    @mock_aws
    def test_a_width_mismatch_is_refused_before_the_backend_is_touched(self) -> None:
        """The failure mode this check exists for is silent.

        A 384-d query against a 512-d index is a perfectly well-formed k-NN query
        that simply matches nothing — no error at any layer. It presents as
        "semantic search returns no results", which is indistinguishable from an
        empty corpus.
        """
        import routes.vector_data as m

        from shared_utilities.exceptions import UnprocessableEntityError

        _create_config_table()
        VectorRouteRepository(_TABLE).put_route(_route_record(), tenant_id=_TENANT)

        with ExitStack() as stack:
            stack.enter_context(patch.object(m, "get_current_context", return_value=_ctx(_READ)))
            stack.enter_context(
                patch.object(
                    m,
                    "parse_request_body",
                    return_value=_body(vector=[0.5] * 384, k=5, asset_ids=[]),
                )
            )
            called = stack.enter_context(patch.object(m, "query_vectors"))
            with pytest.raises(UnprocessableEntityError, match="384 dimensions"):
                m.query_route_vectors("video-visual-segment")

        called.assert_not_called()

    @mock_aws
    def test_a_route_with_no_targets_is_a_conflict(self) -> None:
        """Defense in depth, reached by patching the repository.

        ``VectorRoute`` validation already refuses a route whose ``write_index_id``
        names none of its targets, and a targetless route cannot name one — so this
        state is unreachable through the normal authoring path, and the test has to
        hand the endpoint a rehydrated record to exercise its own guard. The guard
        still earns its place: "the route resolved to no targets" is a provisioning
        fault and must not present as "nothing matched".
        """
        import routes.vector_data as m

        from shared_utilities.exceptions import ConflictError

        _create_config_table()
        targetless = _route_record().model_copy(update={"targets": []})

        with ExitStack() as stack:
            stack.enter_context(patch.object(m, "get_current_context", return_value=_ctx(_READ)))
            stack.enter_context(
                patch.object(
                    m,
                    "parse_request_body",
                    return_value=_body(vector=[0.5] * 512, k=5, asset_ids=[]),
                )
            )
            stack.enter_context(patch.object(m._routes, "find_by_alias", return_value=targetless))
            with pytest.raises(ConflictError, match="no targets"):
                m.query_route_vectors("video-visual-segment")

    @mock_aws
    def test_querying_does_not_require_write(self) -> None:
        """A search-only principal must be able to search.

        Gating the query on ``:write`` would mean every reader needed write standing,
        which is how a read surface ends up handing out write capability.
        """
        import routes.vector_data as m

        _create_config_table()
        VectorRouteRepository(_TABLE).put_route(_route_record(), tenant_id=_TENANT)

        with ExitStack() as stack:
            stack.enter_context(patch.object(m, "get_current_context", return_value=_ctx(_READ)))
            stack.enter_context(
                patch.object(
                    m,
                    "parse_request_body",
                    return_value=_body(vector=[0.5] * 512, k=3, asset_ids=[]),
                )
            )
            stack.enter_context(patch.object(m, "query_vectors", return_value=[]))
            response = m.query_route_vectors("video-visual-segment")

        assert _payload(response)["hits"] == []

    @mock_aws
    def test_it_passes_an_asset_restriction_through(self) -> None:
        import routes.vector_data as m

        _create_config_table()
        VectorRouteRepository(_TABLE).put_route(_route_record(), tenant_id=_TENANT)

        captured: dict = {}

        with ExitStack() as stack:
            stack.enter_context(patch.object(m, "get_current_context", return_value=_ctx(_READ)))
            stack.enter_context(
                patch.object(
                    m,
                    "parse_request_body",
                    return_value=_body(vector=[0.5] * 512, k=3, asset_ids=["a-9"]),
                )
            )
            stack.enter_context(
                patch.object(m, "query_vectors", side_effect=lambda **kw: captured.update(kw) or [])
            )
            m.query_route_vectors("video-visual-segment")

        assert captured["asset_ids"] == ["a-9"]

    @mock_aws
    def test_an_empty_asset_restriction_becomes_none_not_an_empty_list(self) -> None:
        """An empty list must mean "no restriction", not "restrict to nothing".

        Passing `[]` straight through would add a `terms` filter over zero values,
        which matches no document — turning an unrestricted search into one that
        always returns nothing.
        """
        import routes.vector_data as m

        _create_config_table()
        VectorRouteRepository(_TABLE).put_route(_route_record(), tenant_id=_TENANT)

        captured: dict = {}

        with ExitStack() as stack:
            stack.enter_context(patch.object(m, "get_current_context", return_value=_ctx(_READ)))
            stack.enter_context(
                patch.object(
                    m,
                    "parse_request_body",
                    return_value=_body(vector=[0.5] * 512, k=3, asset_ids=[]),
                )
            )
            stack.enter_context(
                patch.object(m, "query_vectors", side_effect=lambda **kw: captured.update(kw) or [])
            )
            m.query_route_vectors("video-visual-segment")

        assert captured["asset_ids"] is None

    @mock_aws
    def test_a_fan_out_route_reports_its_strategy(self) -> None:
        """The strategy is echoed so a caller can tell an exact fan-out from a
        single-target read without re-fetching the route."""
        import routes.vector_data as m

        _create_config_table()
        VectorRouteRepository(_TABLE).put_route(
            _route_record(query_strategy="fan_out_max"), tenant_id=_TENANT
        )

        with ExitStack() as stack:
            stack.enter_context(patch.object(m, "get_current_context", return_value=_ctx(_READ)))
            stack.enter_context(
                patch.object(
                    m,
                    "parse_request_body",
                    return_value=_body(vector=[0.5] * 512, k=3, asset_ids=[]),
                )
            )
            captured: dict = {}
            stack.enter_context(
                patch.object(m, "query_vectors", side_effect=lambda **kw: captured.update(kw) or [])
            )
            response = m.query_route_vectors("video-visual-segment")

        assert _payload(response)["strategy"] == "fan_out_max"
        assert captured["strategy"] == "fan_out_max"

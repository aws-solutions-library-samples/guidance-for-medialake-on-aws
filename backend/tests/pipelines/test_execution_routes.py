"""Unit tests for execution API routes.

Tests get_execution, retry_execution, batch_retry,
and trigger_pipeline routes.

"""

from __future__ import annotations

import json

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

PIPELINES_TABLE = "test-pipelines"
EXECUTIONS_TABLE = "test-executions"
TENANT_ID = "tenant-test"
USER_ID = "user-test"


# ---------------------------------------------------------------------------
# DynamoDB table setup
# ---------------------------------------------------------------------------


def _create_pipelines_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    dynamodb.create_table(
        TableName=PIPELINES_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI2",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _create_executions_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    dynamodb.create_table(
        TableName=EXECUTIONS_TABLE,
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


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _set_context():
    """Set the request context so routes can read tenant_id/user_id."""
    from shared_utilities.request_context import RequestContext, set_request_context

    set_request_context(RequestContext(tenant_id=TENANT_ID, user_id=USER_ID))


def _clear_context():
    from shared_utilities.request_context import clear_request_context

    clear_request_context()


def _make_event(
    method: str,
    path: str,
    body: dict | None = None,
    query_params: dict | None = None,
) -> dict:
    """Build a minimal API Gateway REST event."""
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": _extract_path_params(path),
        "queryStringParameters": query_params,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {},
            "resourcePath": path,
            "httpMethod": method,
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


def _extract_path_params(path: str) -> dict | None:
    parts = path.strip("/").split("/")
    params = {}
    if len(parts) >= 2 and parts[0] == "pipelines":
        if parts[1] == "executions" and len(parts) >= 3:
            params["executionId"] = parts[2]
        elif parts[1] != "executions":
            params["pipelineId"] = parts[1]
    return params if params else None


def _seed_execution(tenant_id, execution_id, pipeline_id, status="failed"):
    """Insert an execution record directly into DynamoDB."""
    from domain.models import Execution, ExecutionStatus
    from infra.repositories import ExecutionRepository

    repo = ExecutionRepository(EXECUTIONS_TABLE)
    execution = Execution(
        execution_id=execution_id,
        tenant_id=tenant_id,
        pipeline_id=pipeline_id,
        pipeline_name="test-pipeline",
        status=ExecutionStatus(status),
        state_machine_arn="arn:aws:states:us-east-1:123456789012:stateMachine:test",
        execution_arn=f"arn:aws:states:us-east-1:123456789012:execution:test:{execution_id}",
        start_time="2023-11-14T22:13:20Z",
    )
    repo.create_execution(tenant_id, execution)
    return execution


def _seed_pipeline(tenant_id, pipeline_id, status="deployed", sfn_arn=None):
    """Insert a pipeline record directly into DynamoDB."""
    from domain.models import (
        DeploymentStatus,
        Pipeline,
        PipelineConfiguration,
        PipelineSettings,
    )
    from infra.repositories import PipelineRepository

    repo = PipelineRepository(PIPELINES_TABLE)
    pipeline = Pipeline(
        pipeline_id=pipeline_id,
        tenant_id=tenant_id,
        name=f"pipeline-{pipeline_id}",
        description="Test pipeline",
        active=True,
        status=DeploymentStatus(status),
        configuration=PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
        state_machine_arn=sfn_arn
        or f"arn:aws:states:us-east-1:123456789012:stateMachine:{pipeline_id}",
        created_by="user-test",
    )
    repo.create(tenant_id, pipeline)
    return pipeline


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def app(monkeypatch):
    """Create a resolver with execution routes registered, backed by moto DynamoDB."""
    monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
    monkeypatch.setenv("EXECUTIONS_TABLE_NAME", EXECUTIONS_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "PostPipeline")

    with mock_aws():
        _create_pipelines_table()
        _create_executions_table()

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        # Reset lazy singletons
        import pipelines.api.routes.batch_retry as br
        import pipelines.api.routes.get_execution as ge
        import pipelines.api.routes.list_executions as le
        import pipelines.api.routes.retry_execution as re_mod
        import pipelines.api.routes.trigger_pipeline as tp
        from pipelines.api.routes.batch_retry import register_batch_retry_route
        from pipelines.api.routes.get_execution import register_get_execution_route
        from pipelines.api.routes.list_executions import (
            register_execution_facets_route,
            register_list_executions_route,
        )
        from pipelines.api.routes.retry_execution import register_retry_execution_route
        from pipelines.api.routes.trigger_pipeline import register_trigger_pipeline_route
        from shared_utilities import register_exception_handlers

        ge._repository = None
        le._repository = None
        re_mod._exec_repository = None
        re_mod._pipe_repository = None
        re_mod._sfn_client = None
        br._exec_repository = None
        br._pipe_repository = None
        br._sfn_client = None
        tp._repository = None
        tp._sfn_client = None

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        # The literal /pipelines/executions/facets path is registered BEFORE the
        # /pipelines/executions/{executionId} wildcard, mirroring handler.py. Reversed,
        # "facets" resolves as an execution id — see
        # TestFacetsRouteOrdering::test_handler_registers_facets_before_the_wildcard.
        register_execution_facets_route(resolver)
        register_get_execution_route(resolver)
        register_list_executions_route(resolver)
        register_retry_execution_route(resolver)
        register_batch_retry_route(resolver)
        register_trigger_pipeline_route(resolver)

        yield resolver

        le._repository = None
        ge._repository = None
        re_mod._exec_repository = None
        re_mod._pipe_repository = None
        re_mod._sfn_client = None
        br._exec_repository = None
        br._pipe_repository = None
        br._sfn_client = None
        tp._repository = None
        tp._sfn_client = None
        _clear_context()


def _resolve(app, event):
    """Resolve an event and return parsed response."""
    _set_context()
    response = app.resolve(event, {})
    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = json.loads(body_str) if body_str and isinstance(body_str, str) else (body_str or {})
    return {"statusCode": status_code, "body": parsed}


# ==================================================================
# GET /pipelines/executions/{executionId}
# ==================================================================


class TestGetExecution:
    def test_get_existing_execution(self, app):
        _seed_execution(TENANT_ID, "exec-001", "pipe-001", "running")

        event = _make_event("GET", "/pipelines/executions/exec-001")
        result = _resolve(app, event)

        assert result["statusCode"] == 200
        assert result["body"]["data"]["executionId"] == "exec-001"
        assert result["body"]["data"]["pipelineId"] == "pipe-001"
        assert result["body"]["data"]["status"] == "running"

    def test_get_nonexistent_returns_404(self, app):
        event = _make_event("GET", "/pipelines/executions/nonexistent")
        result = _resolve(app, event)

        assert result["statusCode"] == 404


# ==================================================================
# Produced[] on detail + include=produced on the asset lens
# ==================================================================


class TestProducedLinkage:
    def _add_produced(self, execution_id: str, refs: list) -> None:
        from infra.repositories import ExecutionRepository

        repo = ExecutionRepository(EXECUTIONS_TABLE)
        for ref in refs:
            repo.add_produced_asset(TENANT_ID, execution_id, ref)

    def _ref(self, **overrides):
        from domain.produced_ref import ProducedAssetRef, ProducedKind

        return ProducedAssetRef(**{"kind": ProducedKind.REPRESENTATION, **overrides})

    def test_detail_exposes_produced_assets(self, app):
        """producedAssets is the ONE produced field, labelled and deep-linkable.

        There used to also be a `produced[]` projection carrying the same fact
        under different key names (`repId` vs `representationId`); a single shape
        means a reader never has to know which surface it came from.
        """
        from domain.produced_ref import ProducedComponentRef, ProducedKind

        _seed_execution(TENANT_ID, "exec-p1", "pipe-001", "succeeded")
        self._add_produced(
            "exec-p1",
            [
                self._ref(
                    asset_id="a1",
                    kind=ProducedKind.VERSION,
                    representation_id="r1",
                    version_id="01VER4",
                    node_run_id="nr-9",
                    step_name="GenerateProxy",
                    purposes=["viewing_proxy"],
                    components=[
                        ProducedComponentRef(component_id="comp-v", kind="video", format="mp4")
                    ],
                ),
                # A net-new asset ref (no representation) is still an artifact.
                self._ref(asset_id="a2", kind=ProducedKind.ASSET),
            ],
        )

        result = _resolve(app, _make_event("GET", "/pipelines/executions/exec-p1"))

        assert result["statusCode"] == 200
        produced = result["body"]["data"]["producedAssets"]
        assert "produced" not in result["body"]["data"]

        by_asset = {ref["assetId"]: ref for ref in produced}
        version_ref = by_asset["a1"]
        assert version_ref["kind"] == "version"
        assert version_ref["representationId"] == "r1"
        assert version_ref["versionId"] == "01VER4"
        assert version_ref["purposes"] == ["viewing_proxy"]
        assert version_ref["stepName"] == "GenerateProxy"
        assert version_ref["components"] == [
            {"componentId": "comp-v", "kind": "video", "format": "mp4"}
        ]

        # A net-new asset has no representation, so a reader renders no rep pill.
        assert by_asset["a2"]["kind"] == "asset"
        assert "representationId" not in by_asset["a2"]

    def test_list_include_produced_requires_asset_lens(self, app):
        result = _resolve(
            app,
            _make_event("GET", "/pipelines/executions", query_params={"include": "produced"}),
        )
        assert result["statusCode"] == 400

    def test_list_unknown_include_rejected(self, app):
        result = _resolve(
            app,
            _make_event(
                "GET",
                "/pipelines/executions",
                query_params={"include": "bogus", "assetId": "a1"},
            ),
        )
        assert result["statusCode"] == 400

    def test_asset_lens_hydrates_produced(self, app, monkeypatch):
        """include=produced attaches per-item producedAssets via DDB point reads.

        Same field name and shape as the detail read — `include` is a cost control
        (whether to pay for the point reads), not a second contract.
        """
        from infra.search_client import ExecutionSummary

        import pipelines.api.routes.list_executions as le

        _seed_execution(TENANT_ID, "exec-p2", "pipe-001", "succeeded")
        self._add_produced(
            "exec-p2",
            [
                self._ref(
                    asset_id="a1", representation_id="r1", version_id="01VER2", node_run_id="nr-1"
                )
            ],
        )

        class _FakeSearchClient:
            def __init__(self, tenant_id):
                assert tenant_id == TENANT_ID

            def search_executions(self, **_kwargs):
                return (
                    [
                        ExecutionSummary(
                            execution_id="exec-p2",
                            tenant_id=TENANT_ID,
                            pipeline_id="pipe-001",
                            pipeline_name="test-pipeline",
                            status="succeeded",
                            involved_assets=["a1"],
                        )
                    ],
                    None,
                )

        monkeypatch.setattr(le, "PipelineSearchClient", _FakeSearchClient)

        result = _resolve(
            app,
            _make_event(
                "GET",
                "/pipelines/executions",
                query_params={"assetId": "a1", "include": "produced"},
            ),
        )

        assert result["statusCode"] == 200
        items = result["body"]["data"]["items"]
        assert items[0]["executionId"] == "exec-p2"
        assert items[0]["producedAssets"] == [
            {
                "assetId": "a1",
                "kind": "representation",
                "representationId": "r1",
                "versionId": "01VER2",
                "nodeRunId": "nr-1",
                # Empty collections are present-but-empty (the fact applies, there
                # just isn't any); absent scalars mean the fact does not apply.
                "purposes": [],
                "components": [],
            }
        ]
        # Byte-identical to what the detail read emits for the same ref — one
        # serializer, so a reader cannot be surprised by the surface it came from.
        detail = _resolve(app, _make_event("GET", "/pipelines/executions/exec-p2"))
        assert detail["body"]["data"]["producedAssets"] == items[0]["producedAssets"]


# ---------------------------------------------------------------------------
# Multi-value status filter — GET /pipelines/executions?status=a,b
# ---------------------------------------------------------------------------


class TestStatusFilterParsing:
    """`status` is comma-separated so a multi-select filter round-trips.

    The Executions Hub and the dashboard Workflow Status widget both offer a
    multi-select; when the route bound a single string every selection past the
    first was silently dropped.
    """

    @staticmethod
    def _capture_filters(app, monkeypatch, query_params):
        """Resolve a list request and return the ExecutionFilters it built."""
        import pipelines.api.routes.list_executions as le

        captured = {}

        class _FakeSearchClient:
            def __init__(self, tenant_id):
                self.tenant_id = tenant_id

            def search_executions(self, **kwargs):
                captured["filters"] = kwargs.get("filters")
                return ([], None)

        monkeypatch.setattr(le, "PipelineSearchClient", _FakeSearchClient)
        result = _resolve(
            app, _make_event("GET", "/pipelines/executions", query_params=query_params)
        )
        assert result["statusCode"] == 200, result["body"]
        return captured["filters"]

    def test_single_status_parses_to_one_element_list(self, app, monkeypatch):
        filters = self._capture_filters(app, monkeypatch, {"status": "failed"})
        assert filters.status == ["failed"]

    def test_comma_separated_statuses_parse_to_a_list(self, app, monkeypatch):
        filters = self._capture_filters(app, monkeypatch, {"status": "failed,timed_out,aborted"})
        assert filters.status == ["failed", "timed_out", "aborted"]

    def test_whitespace_and_empty_segments_are_dropped(self, app, monkeypatch):
        filters = self._capture_filters(app, monkeypatch, {"status": " failed , ,succeeded "})
        assert filters.status == ["failed", "succeeded"]

    def test_absent_status_is_none(self, app, monkeypatch):
        filters = self._capture_filters(app, monkeypatch, None)
        assert filters.status is None

    def test_blank_status_is_none_not_an_empty_match(self, app, monkeypatch):
        """A cleared filter must widen back to "all", not match nothing."""
        filters = self._capture_filters(app, monkeypatch, {"status": ""})
        assert filters.status is None


# ---------------------------------------------------------------------------
# The remaining facets, widened to the same shape as `status`
# ---------------------------------------------------------------------------


class TestFacetFilterParsing:
    """``trigger_source``, ``environment`` and ``pipeline_id`` parse like ``status``.

    The first two were single strings, which is the same latent defect ``status`` had:
    a comma-separated value arrived VERBATIM as one term and matched no run at all —
    worse than dropping the extra selections, because the page comes back empty and
    reads as "there are none".

    ``pipeline_id`` joined them when the Executions Hub gained a pipeline
    multi-select. It behaved differently before — a comma was a 422, not an empty page
    — so its migration gets its own row below rather than being left implicit in the
    parametrised set.

    Parametrised over all three rather than written three times: the claim is that they
    now behave identically to each other and to ``status``, and three copies of these
    rows is where one of them drifts.
    """

    #: (query param, ExecutionFilters attribute). The param and the field differ for
    #: environment — the wire says `environment`, the filter says `environment_slug`.
    FACETS = [
        ("trigger_source", "trigger_source"),
        ("environment", "environment_slug"),
        ("pipeline_id", "pipeline_id"),
    ]

    @staticmethod
    def _capture_filters(app, monkeypatch, query_params):
        import pipelines.api.routes.list_executions as le

        captured = {}

        class _FakeSearchClient:
            def __init__(self, tenant_id):
                self.tenant_id = tenant_id

            def search_executions(self, **kwargs):
                captured["filters"] = kwargs.get("filters")
                return ([], None)

        monkeypatch.setattr(le, "PipelineSearchClient", _FakeSearchClient)
        result = _resolve(
            app, _make_event("GET", "/pipelines/executions", query_params=query_params)
        )
        assert result["statusCode"] == 200, result["body"]
        return captured["filters"]

    @pytest.mark.parametrize(("param", "attr"), FACETS)
    def test_a_single_value_parses_to_a_one_element_list(self, app, monkeypatch, param, attr):
        filters = self._capture_filters(app, monkeypatch, {param: "scheduled"})
        assert getattr(filters, attr) == ["scheduled"]

    @pytest.mark.parametrize(("param", "attr"), FACETS)
    def test_comma_separated_values_parse_to_a_list(self, app, monkeypatch, param, attr):
        filters = self._capture_filters(app, monkeypatch, {param: "scheduled,manual"})
        assert getattr(filters, attr) == ["scheduled", "manual"]

    @pytest.mark.parametrize(("param", "attr"), FACETS)
    def test_whitespace_and_empty_segments_are_dropped(self, app, monkeypatch, param, attr):
        filters = self._capture_filters(app, monkeypatch, {param: " scheduled , ,manual "})
        assert getattr(filters, attr) == ["scheduled", "manual"]

    @pytest.mark.parametrize(("param", "attr"), FACETS)
    def test_blank_is_none_not_an_empty_match(self, app, monkeypatch, param, attr):
        """A cleared filter must widen back to "all", not match nothing."""
        filters = self._capture_filters(app, monkeypatch, {param: ""})
        assert getattr(filters, attr) is None

    @pytest.mark.parametrize(("param", "attr"), FACETS)
    def test_absent_is_none(self, app, monkeypatch, param, attr):
        filters = self._capture_filters(app, monkeypatch, None)
        assert getattr(filters, attr) is None

    def test_a_trigger_source_key_survives_its_own_punctuation(self, app, monkeypatch):
        """A trigger source is `{event source}/{detail-type}` — dots and a slash.

        Only the COMMA splits. Splitting on anything else would shred every real
        value, and these are the values the column's tooltip tells a user to filter on.
        """
        filters = self._capture_filters(
            app,
            monkeypatch,
            {
                "trigger_source": "media-lake.connectors/ObjectIngested,media-lake.assets/AssetCreated"
            },
        )
        assert filters.trigger_source == [
            "media-lake.connectors/ObjectIngested",
            "media-lake.assets/AssetCreated",
        ]

    def test_two_pipeline_ids_now_filter_instead_of_422ing(self, app, monkeypatch):
        """The one behaviour CHANGE in this class, pinned from the caller's side.

        ``pipeline_id=a,b`` used to be a 422. Powertools splits a comma-separated query
        value into a list for EVERY param, not just the ones annotated ``list[str]``;
        the annotation only decides what happens next, and against the old
        ``str | None`` Pydantic refused the list. Rejecting was the right answer while
        the filter was single — better than an empty page reading as "this pipeline has
        never run" — but the Hub's pipeline filter is now a multi-select, so two ids is
        a legitimate request and must narrow to both.
        """
        filters = self._capture_filters(app, monkeypatch, {"pipeline_id": "pipe-1,pipe-2"})
        assert filters.pipeline_id == ["pipe-1", "pipe-2"]

    def test_one_pipeline_id_still_narrows_to_that_pipeline(self, app, monkeypatch):
        """The single-pipeline lenses must be unaffected by the widening.

        ``usePipelineExecutions`` (the canvas Runs dock) and the per-pipeline views send
        exactly one id and expect only that pipeline's runs. A one-element ``terms`` is
        semantically identical to the old ``term``, and this row is what says so — the
        widening is invisible to every caller that was already correct.
        """
        filters = self._capture_filters(app, monkeypatch, {"pipeline_id": "pipe-1"})
        assert filters.pipeline_id == ["pipe-1"]


class TestCleanIsSelfContained:
    """``_clean`` called DIRECTLY, not through the resolver.

    The route tests above prove the end-to-end behaviour, but they prove it about the
    route + Powertools together. These rows are about the function alone, because
    "does `_clean(['a,b'])` return one value or two?" is a fair question to ask of the
    source and the answer used to be "it depends what the framework did first".
    """

    @staticmethod
    def _clean(values):
        from pipelines.api.routes.list_executions import _clean

        # The axis name only shapes the error message; these rows are about the parsing.
        return _clean(values, param="status")

    def test_splits_a_comma_separated_value_it_receives_whole(self):
        assert self._clean(["failed,timed_out"]) == ["failed", "timed_out"]

    def test_handles_an_already_split_list(self):
        """What Powertools actually hands it. Splitting again is a no-op."""
        assert self._clean(["failed", "timed_out"]) == ["failed", "timed_out"]

    def test_handles_a_mix_of_both_shapes(self):
        assert self._clean(["failed", "timed_out,aborted"]) == ["failed", "timed_out", "aborted"]

    def test_trims_and_drops_empty_segments(self):
        assert self._clean([" failed , ,succeeded "]) == ["failed", "succeeded"]

    def test_an_all_empty_value_is_none_not_an_empty_list(self):
        """`{"terms": {...: []}}` matches NO documents, so "cleared" must mean None."""
        assert self._clean([""]) is None
        assert self._clean([" , "]) is None
        assert self._clean([]) is None

    def test_absent_is_none(self):
        assert self._clean(None) is None

    def test_a_trigger_source_key_is_not_shredded(self):
        """Only the comma splits — a real key's dots and slash must survive."""
        assert self._clean(["media-lake.connectors/ObjectIngested"]) == [
            "media-lake.connectors/ObjectIngested"
        ]


class TestFilterValuesAreBounded:
    """An axis becomes a ``terms`` clause, so the value list needs a ceiling.

    Nothing downstream caps it: without this the query grows with whatever the caller
    sends, and the only other bound is API Gateway's query-string limit — an accident of
    transport rather than a decision.
    """

    @staticmethod
    def _clean(values, param="pipeline_id"):
        from pipelines.api.routes.list_executions import _clean

        return _clean(values, param=param)

    @staticmethod
    def _cap():
        from pipelines.api.routes.list_executions import _MAX_FILTER_VALUES

        return _MAX_FILTER_VALUES

    def test_a_selection_at_the_cap_is_accepted(self):
        """The cap is aligned with the facet bucket size, so anything the UI can put in
        front of a user must pass."""
        values = [f"pipe-{i}" for i in range(self._cap())]
        assert self._clean([",".join(values)]) == values

    def test_past_the_cap_is_rejected_rather_than_truncated(self):
        """Truncating would answer a different question than the one asked, and the
        caller could not tell: the page would look like a valid result for their whole
        selection."""
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        values = [f"pipe-{i}" for i in range(self._cap() + 1)]
        with pytest.raises(BadRequestError):
            self._clean([",".join(values)])

    def test_the_error_names_the_offending_axis(self):
        """A request can carry four multi-value axes; "too many values" alone would not
        say which one to shorten."""
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        values = [f"e-{i}" for i in range(self._cap() + 1)]
        with pytest.raises(BadRequestError, match="trigger_source"):
            self._clean([",".join(values)], param="trigger_source")

    def test_the_cap_counts_values_not_query_params(self):
        """Repeated params and comma lists are the same thing by the time we count."""
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        with pytest.raises(BadRequestError):
            self._clean([f"pipe-{i}" for i in range(self._cap() + 1)])


class TestSingleValueParamsRejectAComma:
    """The remaining single-value param is validated as a scalar, so a comma is a 422.

    Powertools splits a comma-separated value for EVERY param regardless of
    annotation, so the list reaches a ``str | None`` parameter and Pydantic refuses
    it. ``runGroupId`` is the only member left: ``pipeline_id`` was widened with the
    Hub's pipeline multi-select and now parses as a list (see
    ``TestFacetFilterParsing``). A run group is one bin launch by construction, so
    there is no multi-select in front of it and rejecting remains the right answer —
    the caller is told, rather than handed an empty page.

    Kept parametrised despite having one member: this is the set of scalar filters, and
    the next one added should land here rather than as a bespoke copy of the body.
    ``correlationId`` / ``causeExecutionId`` / ``rootExecutionId`` (correlation view,
    E-2) joined for the same reason: each names exactly one story, one parent, one root.
    """

    @pytest.mark.parametrize(
        "param",
        ["runGroupId", "correlationId", "causeExecutionId", "rootExecutionId", "fanOutGroupId"],
    )
    def test_a_comma_separated_value_is_rejected(self, app, monkeypatch, param):
        import pipelines.api.routes.list_executions as le

        class _FakeSearchClient:
            def __init__(self, tenant_id):
                self.tenant_id = tenant_id

            def search_executions(self, **kwargs):
                return ([], None)

        monkeypatch.setattr(le, "PipelineSearchClient", _FakeSearchClient)
        result = _resolve(
            app, _make_event("GET", "/pipelines/executions", query_params={param: "a,b"})
        )
        # 422 beats an empty page: a caller sending two ids is told so, rather than
        # reading "this group has no runs".
        assert result["statusCode"] == 422
        assert param in json.dumps(result)


# ---------------------------------------------------------------------------
# GET /pipelines/executions/facets
# ---------------------------------------------------------------------------


class _FacetStub:
    """Search-client stub that records what the facet route asked for."""

    captured: dict = {}

    def __init__(self, tenant_id):
        self.tenant_id = tenant_id
        _FacetStub.captured["tenant_id"] = tenant_id

    def facet_executions(self, **kwargs):
        _FacetStub.captured.update(kwargs)
        from infra.search_client import ExecutionFacet, FacetValue

        return [
            ExecutionFacet(
                axis="status",
                values=[FacetValue(value="failed", count=6)],
            ),
            ExecutionFacet(
                axis="pipeline_id",
                values=[FacetValue(value="pipe-1", count=3, label="Ingest video")],
                truncated=True,
            ),
            ExecutionFacet(axis="trigger_source", values=[]),
            ExecutionFacet(axis="environment", values=[]),
        ]


class TestExecutionFacetsRoute:
    """The endpoint the Hub's filter controls are populated from."""

    @staticmethod
    def _get(app, monkeypatch, query_params=None):
        import pipelines.api.routes.list_executions as le

        _FacetStub.captured = {}
        monkeypatch.setattr(le, "PipelineSearchClient", _FacetStub)
        result = _resolve(
            app,
            _make_event("GET", "/pipelines/executions/facets", query_params=query_params),
        )
        assert result["statusCode"] == 200, result["body"]
        return result["body"]

    def test_the_literal_path_is_not_read_as_an_execution_id(self, app, monkeypatch):
        """The ordering hazard, from the caller's side.

        ``/pipelines/executions/facets`` has the same arity as
        ``/pipelines/executions/{executionId}``, so whichever is registered first wins.
        Registered second, this route is unreachable and the request 404s as a missing
        execution instead.
        """
        body = self._get(app, monkeypatch)
        assert "facets" in body["data"]

    def test_returns_one_group_per_axis_with_counts(self, app, monkeypatch):
        body = self._get(app, monkeypatch)

        by_axis = {group["axis"]: group for group in body["data"]["facets"]}
        assert set(by_axis) == {"status", "pipeline_id", "trigger_source", "environment"}
        assert by_axis["status"]["values"] == [{"value": "failed", "count": 6}]

    def test_axis_names_survive_the_camelcasing_response_boundary(self, app, monkeypatch):
        """THE reason the axis is a field rather than a dict key.

        ``json_response`` camelCases dict KEYS, so an axis used as a key would answer a
        ``?trigger_source=`` query with a ``triggerSource`` group and the client would
        find no options for the axis it asked about. As a value it is untouched.
        """
        body = self._get(app, monkeypatch)

        axes = [group["axis"] for group in body["data"]["facets"]]
        assert "trigger_source" in axes
        assert "pipeline_id" in axes
        assert not any(axis in ("triggerSource", "pipelineId") for axis in axes)

    def test_a_pipeline_value_carries_its_name_as_a_label(self, app, monkeypatch):
        """The id is what gets filtered on; the name is what a human recognises."""
        body = self._get(app, monkeypatch)

        pipelines = next(g for g in body["data"]["facets"] if g["axis"] == "pipeline_id")
        assert pipelines["values"] == [{"value": "pipe-1", "count": 3, "label": "Ingest video"}]

    def test_label_is_omitted_rather_than_null_when_the_value_is_its_own_label(
        self, app, monkeypatch
    ):
        """So the client's "no label" test is the field's absence in both cases."""
        body = self._get(app, monkeypatch)

        statuses = next(g for g in body["data"]["facets"] if g["axis"] == "status")
        assert "label" not in statuses["values"][0]

    def test_truncation_is_reported_per_axis(self, app, monkeypatch):
        """So the UI can admit the list is partial instead of presenting it as the
        complete set."""
        body = self._get(app, monkeypatch)

        by_axis = {group["axis"]: group for group in body["data"]["facets"]}
        assert by_axis["pipeline_id"]["truncated"] is True
        assert by_axis["status"]["truncated"] is False

    # --- the filters, which must mean the same as on the list -------------

    def test_it_accepts_the_same_filter_params_as_the_list(self, app, monkeypatch):
        """Both routes build filters through ``_filters_from_query``, so a filter added
        to one is added to both. Options computed under different predicates than the
        rows are options that yield an empty page."""
        self._get(
            app,
            monkeypatch,
            {
                "status": "failed,timed_out",
                "pipeline_id": "pipe-1,pipe-2",
                "trigger_source": "scheduled",
                "environment": "prod",
                "startTimeAfter": "2024-01-01T00:00:00Z",
                "startTimeBefore": "2024-02-01T00:00:00Z",
                "runGroupId": "grp-1",
                "correlationId": "corr-1",
                "causeExecutionId": "exec-parent",
                "rootExecutionId": "exec-root",
                "fanOutGroupId": "fo_abc",
            },
        )

        filters = _FacetStub.captured["filters"]
        assert filters.status == ["failed", "timed_out"]
        assert filters.pipeline_id == ["pipe-1", "pipe-2"]
        assert filters.trigger_source == ["scheduled"]
        assert filters.environment_slug == ["prod"]
        assert filters.start_time_from == "2024-01-01T00:00:00Z"
        assert filters.start_time_to == "2024-02-01T00:00:00Z"
        assert filters.run_group_id == "grp-1"
        assert filters.correlation_id == "corr-1"
        assert filters.cause_execution_id == "exec-parent"
        assert filters.root_execution_id == "exec-root"
        assert filters.fan_out_group_id == "fo_abc"

    def test_the_free_text_query_is_forwarded(self, app, monkeypatch):
        self._get(app, monkeypatch, {"q": "broken"})

        assert _FacetStub.captured["query"] == "broken"

    def test_the_asset_lens_is_forwarded(self, app, monkeypatch):
        """Same mandatory predicate as the list: an option list is a read."""
        self._get(app, monkeypatch, {"assetId": "asset-1"})

        assert _FacetStub.captured["asset_lens_ids"] == {"asset-1"}

    def test_no_asset_id_means_no_lens_narrowing(self, app, monkeypatch):
        self._get(app, monkeypatch)

        assert _FacetStub.captured["asset_lens_ids"] is None

    def test_test_runs_are_excluded_unless_asked_for(self, app, monkeypatch):
        self._get(app, monkeypatch)
        assert _FacetStub.captured["include_test"] is False

        self._get(app, monkeypatch, {"include_test": "true"})
        assert _FacetStub.captured["include_test"] is True

    def test_the_tenant_comes_from_the_request_context(self, app, monkeypatch):
        """Never from a query param — tenant isolation is not client-supplied."""
        self._get(app, monkeypatch)

        assert _FacetStub.captured["tenant_id"] == TENANT_ID

    # --- degradation ------------------------------------------------------

    def test_search_unavailable_answers_503_in_the_same_shape_as_the_list(self, app, monkeypatch):
        """One degraded shape for the client to recognise, not two."""
        from infra.search_client import SearchUnavailableError

        import pipelines.api.routes.list_executions as le

        class _Down:
            def __init__(self, tenant_id):
                pass

            def facet_executions(self, **kwargs):
                raise SearchUnavailableError()

        monkeypatch.setattr(le, "PipelineSearchClient", _Down)
        result = _resolve(app, _make_event("GET", "/pipelines/executions/facets"))

        assert result["statusCode"] == 503
        assert result["body"]["data"]["error"] == "SEARCH_UNAVAILABLE"
        assert result["body"]["data"]["retryable"] is True


class TestFacetsRouteOrdering:
    """The facets route must be registered before the executionId wildcard.

    Asserted against handler.py's SOURCE because that is where the ordering lives and
    where a regression would be introduced. Resolving a request through the test
    fixture proves the route works in the order the fixture chose; only this pins the
    order the deployed handler actually uses.
    """

    def test_handler_registers_facets_before_the_wildcard(self):
        from pathlib import Path

        source = (Path(__file__).resolve().parents[2] / "src/pipelines/api/handler.py").read_text()

        facets_at = source.index("register_execution_facets_route(app)")
        wildcard_at = source.index("register_get_execution_route(app)")
        assert facets_at < wildcard_at, (
            "register_execution_facets_route must precede register_get_execution_route: "
            "/pipelines/executions/{executionId} would otherwise match 'facets' first "
            "and the facets endpoint would 404 as a missing execution."
        )

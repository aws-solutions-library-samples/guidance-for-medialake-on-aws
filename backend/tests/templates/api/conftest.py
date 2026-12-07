"""Conftest for templates API route tests.

Puts ``backend/src/templates`` and ``backend/src/templates/api`` on ``sys.path``
so the Lambda-style bare imports used by route modules resolve to the templates
service (``from handler import app, tracer``, ``import deps``, ``from rbac import
...``, ``from models import ...``, ``from domain.X``, ``from infra.X``). The
handler is pre-imported so all four route modules register on the shared ``app``
exactly once. Tests drive the full ``handler()`` (the real ``api_middleware``
builds the RequestContext from the event's authorizer claims, so RBAC is
exercised end-to-end) using the ``invoke`` fixture, and run against moto-backed
DynamoDB + S3 via the ``templates_backend`` fixture.

Mirrors ``backend/tests/assets/conftest.py``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

# ---------------------------------------------------------------------------
# 1. sys.path — templates root (for ``domain.*`` / ``infra.*``) + api root
# ---------------------------------------------------------------------------

_BACKEND = Path(__file__).resolve().parents[3]
_TEMPLATES_ROOT = str(_BACKEND / "src" / "templates")
_TEMPLATES_API = str(_BACKEND / "src" / "templates" / "api")
for _p in (_TEMPLATES_ROOT, _TEMPLATES_API):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("TEMPLATES_TABLE_NAME", "test-templates-table")
os.environ.setdefault("TEMPLATE_IMPORTS_TABLE_NAME", "test-template-imports-table")
os.environ.setdefault("TEMPLATES_ARTIFACTS_BUCKET", "test-templates-artifacts")
os.environ.setdefault("TEMPLATES_SEARCH_INDEX", "ml-templates")
os.environ.setdefault("EVENT_BUS_NAME", "test-event-bus")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "templates")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "templates")

# ---------------------------------------------------------------------------
# 2. Drop any FOREIGN bare api modules another domain may have cached, then
#    pre-import the templates handler so its routes register on its own ``app``.
# ---------------------------------------------------------------------------

_API_NORM = os.path.normpath(_TEMPLATES_API)


def _is_templates_api(mod: object) -> bool:
    f = os.path.normpath(getattr(mod, "__file__", "") or "")
    return f.startswith(_API_NORM)


for _name in ("handler", "models", "deps", "rbac", "routes"):
    _m = sys.modules.get(_name)
    if _m is not None and not _is_templates_api(_m):
        sys.modules.pop(_name, None)
for _name in [n for n in sys.modules if n.startswith("routes.")]:
    _m = sys.modules.get(_name)
    if _m is not None and not _is_templates_api(_m):
        sys.modules.pop(_name, None)

import handler as _templates_handler  # noqa: E402

# Alias under the qualified names so test patches (``templates.api.routes.X``)
# and route code (bare ``routes.X``) share one module object.
sys.modules.setdefault("api.handler", _templates_handler)
sys.modules.setdefault("templates.api.handler", _templates_handler)


# ---------------------------------------------------------------------------
# 3. Fixtures
# ---------------------------------------------------------------------------

TABLE_NAME = os.environ["TEMPLATES_TABLE_NAME"]
IMPORTS_TABLE_NAME = os.environ["TEMPLATE_IMPORTS_TABLE_NAME"]
BUCKET = os.environ["TEMPLATES_ARTIFACTS_BUCKET"]


def _create_table() -> None:
    """Base PK/SK plus the single retained GSI4 (the other four are retired)."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    attr = lambda n: {"AttributeName": n, "AttributeType": "S"}  # noqa: E731
    dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[attr("PK"), attr("SK"), attr("GSI4PK"), attr("GSI4SK")],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI4",
                "KeySchema": [
                    {"AttributeName": "GSI4PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI4SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _create_imports_table() -> None:
    """Import-jobs table — base PK/SK only. No GSIs and no Streams, matching."""
    boto3.resource("dynamodb", region_name="us-east-1").create_table(
        TableName=IMPORTS_TABLE_NAME,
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


@pytest.fixture
def lambda_context():
    """Minimal Lambda context for handler invocations."""
    ctx = MagicMock()
    ctx.function_name = "ml2-dev-lambda-templates-api"
    ctx.memory_limit_in_mb = 256
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:templates-api"
    ctx.aws_request_id = "test-request-id"
    ctx.get_remaining_time_in_millis.return_value = 30000
    return ctx


@pytest.fixture
def templates_backend():
    """moto DynamoDB table + S3 bucket, with the lazy infra singletons rebound."""
    with mock_aws():
        _create_table()
        _create_imports_table()
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)

        import infra.artifact_store as art_mod
        import infra.imports_repository as imports_mod
        import infra.repositories as repo_mod

        resource = boto3.resource("dynamodb", region_name="us-east-1")
        repo_mod._dynamodb = resource
        imports_mod._dynamodb = resource
        art_mod._s3 = boto3.client("s3", region_name="us-east-1")
        try:
            yield {
                "table": TABLE_NAME,
                "imports_table": IMPORTS_TABLE_NAME,
                "bucket": BUCKET,
            }
        finally:
            repo_mod._dynamodb = None
            imports_mod._dynamodb = None
            art_mod._s3 = None


@pytest.fixture
def invoke(lambda_context):
    """Return ``invoke(method, path, *, claims=None, body=None, query=None)``.

    ``claims`` is the Cognito authorizer claim dict (``sub`` / ``custom:tenant_id``
    / ``custom:permissions`` / ``cognito:groups``). Omit it to simulate an
    IAM/service-principal call. Returns ``{statusCode, body}``.

    An omitted ``claims`` emits the **custom authorizer's service context**
    (``principalType: service``), which is what a real SigV4 call arrives with. It used
    to emit no authorizer at all — an empty context, a shape API Gateway cannot produce
    for an authorized request — and the publish gate passed it only because that gate
    carried an escape hatch admitting empty contexts. With the hatch closed (a publish
    endpoint should not accept a caller with no stated principal) the fixture has to say
    what it means. ``tenantId`` is deliberately left absent: publish and hydrate read the
    owner tenant from the request body, and injecting one here would change the
    tenant-scoping assertions in these suites rather than the principal check.
    """

    def _invoke(method, path, *, claims=None, body=None, query=None):
        request_context: dict = {
            "stage": "v1",
            "requestId": "test-request-id",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": method,
            "path": path,
            "resourcePath": path,
        }
        if claims is not None:
            request_context["authorizer"] = {"claims": claims}
        else:
            # The shape the custom authorizer emits for an IAM/SigV4 caller.
            request_context["authorizer"] = {
                "principalType": "service",
                "principalId": "templates-service",
                "authStrategy": "iam",
            }
        event = {
            "httpMethod": method,
            "path": path,
            "resource": path,
            "pathParameters": _path_params(path),
            "queryStringParameters": query or None,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps(body) if body is not None else None,
            "isBase64Encoded": False,
            "requestContext": request_context,
            "stageVariables": None,
        }
        resp = _templates_handler.handler(event, lambda_context)
        parsed = json.loads(resp["body"]) if resp.get("body") else {}
        return {"statusCode": resp["statusCode"], "body": parsed}

    return _invoke


def _path_params(path: str) -> dict | None:
    """Best-effort path-parameter extraction matching the route declarations."""
    parts = path.strip("/").split("/")
    params: dict[str, str] = {}
    # /templates/imports/<job_id> — matched before the dynamic template_id branch,
    # or "imports" would be read as a template id.
    if len(parts) >= 3 and parts[1] == "imports":
        return {"job_id": parts[2]}
    # /templates/<template_id>[/versions[/<version>]]
    if (
        len(parts) >= 2
        and parts[0] == "templates"
        and parts[1]
        not in (
            "packages",
            "resources",
            "categories",
            "catalog",
            "imports",
        )
    ):
        params["template_id"] = parts[1]
        if len(parts) >= 4 and parts[2] == "versions":
            params["version"] = parts[3]
    # /templates/packages/<package_id>[/releases/<version>]
    if len(parts) >= 3 and parts[1] == "packages" and parts[2] != "publish":
        params["package_id"] = parts[2]
        if len(parts) >= 5 and parts[3] == "releases":
            params["version"] = parts[4]
    # /templates/resources/<resource_id>[/releases/<version>]
    if len(parts) >= 3 and parts[1] == "resources" and parts[2] != "publish":
        params["resource_id"] = parts[2]
        if len(parts) >= 5 and parts[3] == "releases":
            params["version"] = parts[4]
    return params or None


class FakeOS:
    """Fake OpenSearch client capturing calls and returning canned hits/aggs."""

    def __init__(self, hits=None, aggregations=None) -> None:
        self.searches: list[tuple[str, dict]] = []
        self.indexed: list[tuple[str, str, dict]] = []
        self.deleted: list[tuple[str, str]] = []
        self._hits = hits or []
        self._aggs = aggregations or {}
        self._total: int | None = None

    def set_hits(self, sources: list[dict]) -> None:
        """Seed search hits from a list of ``_source`` browse docs."""
        self._hits = [
            {"_source": s, "sort": [s.get("name", ""), s.get("doc_type", "")]} for s in sources
        ]

    def set_aggregations(self, aggs: dict) -> None:
        self._aggs = aggs

    def search(self, index, body):
        self.searches.append((index, body))
        # A real response carries `hits.total`; the listing reports it as the
        # matched count. A stub that omits it makes every count assertion read 0
        # and pass for the wrong reason.
        total = self._total if self._total is not None else len(self._hits)
        return {
            "hits": {"hits": self._hits, "total": {"value": total, "relation": "eq"}},
            "aggregations": self._aggs,
        }

    def set_total(self, total: int | None) -> None:
        """Override the reported match count independently of the page's hits."""
        self._total = total

    def index(self, index, id, body):  # noqa: A002 - opensearch-py signature
        self.indexed.append((index, id, body))

    def delete(self, index, id):  # noqa: A002
        self.deleted.append((index, id))


def make_claims(*, tenant="t-1", user="u-1", permissions="", groups=""):
    """Build a Cognito authorizer claims dict for a JWT-authenticated user."""
    return {
        "sub": user,
        "custom:tenant_id": tenant,
        "custom:permissions": permissions,
        "cognito:groups": groups,
    }


@pytest.fixture
def claims():
    """Return the :func:`make_claims` builder."""
    return make_claims


@pytest.fixture
def search_stub(monkeypatch):
    """Patch ``deps.search`` to a gateway backed by a :class:`FakeOS`.

    Returns the FakeOS so tests can seed ``set_hits``/``set_aggregations`` and
    assert captured ``searches``/``indexed``/``deleted`` calls.
    """
    import deps
    from infra.search_gateway import TemplatesSearchGateway

    fake = FakeOS()
    monkeypatch.setattr(
        deps, "search", lambda: TemplatesSearchGateway(index_name="ml-templates", client=fake)
    )
    return fake


@pytest.fixture
def independent_submissions(monkeypatch):
    """Let one test submit the same entry several times while earlier jobs are running.

    Tests that exercise the job record itself (the concurrency cap, listing, paging) submit
    one entry repeatedly, and no state machine runs in tests to finish and release each
    job's shared-resource leases. With leases in force, the second submission is
    correctly refused ``TEMPLATE-034``; these tests are not about leases, so the lease
    step is stubbed out for them. Lease behaviour has its own tests.
    """
    import routes.imports as imports_routes  # noqa: PLC0415

    monkeypatch.setattr(imports_routes, "take_leases", lambda *a, **k: [])

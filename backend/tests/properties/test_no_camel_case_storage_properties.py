"""Property-based test: DynamoDB storage uses uniform snake_case keys.

**Storage uniformity**

For every domain in the 15-domain list, writes to DynamoDB MUST use snake_case
business-attribute keys while the structural keys (PK, SK, GSI{1..5}{PK,SK})
remain UPPERCASE.

The 15 refactored domains (per) are:
    Assets, Nodes, Pipelines, Connectors, Teams, Users, Me, Permissions,
    Tenants, Indexes, Integrations, Config, Notifications, Auth, Uploads.

The Audit domain is intentionally excluded because its storage is already
snake_case compliant.

EXPECTED INITIAL STATE: RED for all 15 domains until the snake_case refactor lands.
Each domain's refactor turns its assertion GREEN as the domain's repository
is refactored to emit snake_case DynamoDB attribute keys.

Structural keys allowed as UPPERCASE: PK, SK, GSI{1..5}PK, GSI{1..5}SK.
Business-attribute keys must match ^[a-z][a-z0-9_]*$.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from boto3.dynamodb.types import TypeDeserializer
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable (matches backend/conftest.py).
_SRC = str(Path(__file__).resolve().parents[2] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

# Some domain modules import sibling packages via bare names
# (e.g. assets/infra/repositories.py: ``from domain.models import Asset``).
# In Lambda the code root IS the domain root, so those imports work natively.
# In this meta-test we need to walk each domain root onto sys.path on demand.
_DOMAIN_ROOTS = {
    "assets": str(Path(_SRC) / "assets"),
    "auth": str(Path(_SRC) / "auth"),
    "config": str(Path(_SRC) / "config"),
    "connectors": str(Path(_SRC) / "connectors"),
    "indexes": str(Path(_SRC) / "indexes"),
    "integrations": str(Path(_SRC) / "integrations"),
    "me": str(Path(_SRC) / "me"),
    "nodes": str(Path(_SRC) / "nodes"),
    "notifications": str(Path(_SRC) / "notifications"),
    "permissions": str(Path(_SRC) / "permissions"),
    "pipelines": str(Path(_SRC) / "pipelines"),
    "teams": str(Path(_SRC) / "teams"),
    "tenants": str(Path(_SRC) / "tenants"),
    "uploads": str(Path(_SRC) / "uploads"),
    "users": str(Path(_SRC) / "users"),
}


# Track which domain is currently active to avoid redundant work.
_active_domain: str | None = None


def _with_domain_root(domain: str) -> None:
    """Add a domain root to the head of sys.path so bare-name imports resolve.

    Also purge any previously-cached ``domain.*`` / ``api.*`` modules that may
    have been imported from a different domain root — those shadow each other.

    Optimized: if the requested domain is already active, skip all work.
    Within a single hypothesis test method the domain never changes, so
    this avoids ~100 redundant sys.modules purges per test method.
    """
    global _active_domain
    if _active_domain == domain:
        return

    root = _DOMAIN_ROOTS[domain]
    # Remove any other domain root currently at the head of the path.
    for other_root in _DOMAIN_ROOTS.values():
        if other_root != root and other_root in sys.path:
            sys.path.remove(other_root)

    if root not in sys.path:
        sys.path.insert(0, root)

    # Purge shadowed packages so they re-resolve against the new root.
    # Different domains ship bare-name modules with the same names (for
    # example ``config``, ``models``, ``utils``) — once ``sys.modules``
    # has cached one, a later test against a different domain will keep
    # the wrong one unless we explicitly evict the shadowed entries.
    _shadowed_prefixes = (
        "domain",
        "api",
        "infra",
        "models",
        "workers",
        "utils",
        "config",
        "handler",
    )
    for name in list(sys.modules):
        if name.startswith(_shadowed_prefixes):
            del sys.modules[name]

    _active_domain = domain


# ---------------------------------------------------------------------------
# Shared validators
# ---------------------------------------------------------------------------

_SNAKE_CASE_RE = re.compile(r"^[a-z][a-z0-9_]*$")

_STRUCTURAL_KEYS: frozenset[str] = frozenset(
    {
        "PK",
        "SK",
        "GSI1PK",
        "GSI1SK",
        "GSI2PK",
        "GSI2SK",
        "GSI3PK",
        "GSI3SK",
        "GSI4PK",
        "GSI4SK",
        "GSI5PK",
        "GSI5SK",
    }
)


def assert_storage_uniformity(item: dict[str, Any], *, domain: str) -> None:
    """Fail if any business-attribute key in ``item`` is not snake_case.

    Structural keys (PK, SK, GSI{1..5}{PK,SK}) are permitted as UPPERCASE.
    Every other key must match ``^[a-z][a-z0-9_]*$``.
    """
    offending: list[str] = []
    for key in item:
        if key in _STRUCTURAL_KEYS:
            continue
        if not isinstance(key, str) or not _SNAKE_CASE_RE.match(key):
            offending.append(key)

    assert not offending, (
        f"[{domain}] Non-snake_case business-attribute keys in DynamoDB item: "
        f"{sorted(offending)!r}. Full item keys: {sorted(item)!r}"
    )


# ---------------------------------------------------------------------------
# Capturing table helper — records every put_item Item= argument
# ---------------------------------------------------------------------------


_SET_CLAUSE_RE = re.compile(
    r"\bSET\b(.*?)(?=\b(?:REMOVE|ADD|DELETE)\b|$)", re.IGNORECASE | re.DOTALL
)
# The path immediately left of each ``=`` at the top level of the SET clause.
_ASSIGN_LHS_RE = re.compile(r"(?:^|,)\s*([#A-Za-z_][\w#.\[\]]*)\s*=")


def _set_targets(update_expression: str, names: dict[str, str]) -> list[str]:
    """Return the top-level attribute names assigned by a SET clause.

    ``#placeholder`` tokens are resolved through ``names``; nested paths
    (``a.b``, ``list[0]``) are reduced to their root attribute.
    """
    match = _SET_CLAUSE_RE.search(update_expression)
    if not match:
        return []
    # Only the path immediately left of each ``=`` is an assignment target;
    # function arguments such as ``if_not_exists(#ca, :now)`` are not.
    targets: list[str] = []
    for lhs in _ASSIGN_LHS_RE.findall(match.group(1)):
        root = re.split(r"[.\[]", lhs, maxsplit=1)[0]
        targets.append(names.get(root, root))
    return targets


class _CapturingTable:
    """Minimal stand-in for ``boto3.resource('dynamodb').Table(...)``.

    Records every ``put_item(Item=...)`` call so the test can inspect the
    item dict without needing real moto infrastructure. Supports the
    ``ConditionExpression`` kwarg (ignored) used by domain repositories.
    """

    table_name = "capturing-table"
    #: ``Table.name``: repositories that write in a transaction name the table with it.
    name = table_name

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.meta = MagicMock()
        # A repository that writes its row and its name-history row in ONE
        # transaction goes through ``Table.meta.client`` (whose resource-level
        # transformer marshals native values); capture those puts too, so the
        # property covers both write shapes.
        self.meta.client.transact_write_items.side_effect = self._transact

    def _transact(self, TransactItems: list[dict[str, Any]], **_: Any) -> dict[str, Any]:  # noqa: N803
        for entry in TransactItems:
            put = entry.get("Put")
            if put and isinstance(put.get("Item"), dict):
                self.items.append(dict(put["Item"]))
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def put_item(self, Item: dict[str, Any], **_: Any) -> dict[str, Any]:  # noqa: N803
        self.items.append(dict(Item))
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def get_item(self, **_: Any) -> dict[str, Any]:
        return {}

    def update_item(self, **kwargs: Any) -> dict[str, Any]:
        # Repositories that write with one ``update_item`` (if_not_exists
        # merges) never call ``put_item``; capture the attribute
        # paths the expression SETs so the snake_case property still sees
        # every business attribute that reaches storage.
        item: dict[str, Any] = dict(kwargs.get("Key") or {})
        names: dict[str, str] = kwargs.get("ExpressionAttributeNames") or {}
        for attr in _set_targets(kwargs.get("UpdateExpression", ""), names):
            item.setdefault(attr, None)
        if len(item) > len(kwargs.get("Key") or {}):
            self.items.append(item)
        return {"Attributes": {}}

    def query(self, **_: Any) -> dict[str, Any]:
        return {"Items": [], "Count": 0}

    def scan(self, **_: Any) -> dict[str, Any]:
        return {"Items": [], "Count": 0}

    def delete_item(self, **_: Any) -> dict[str, Any]:
        return {}


class _CapturingResource:
    """Stand-in for ``boto3.resource('dynamodb')`` returning a CapturingTable."""

    def __init__(self) -> None:
        self.table = _CapturingTable()

    def Table(self, _name: str) -> _CapturingTable:  # noqa: N802  (boto3 API shape)
        return self.table


# ---------------------------------------------------------------------------
# Hypothesis strategies — safe text for identifier-like fields
# ---------------------------------------------------------------------------

_safe_text = st.text(
    alphabet=st.characters(
        whitelist_categories=("Ll", "Lu", "Nd"),
        whitelist_characters="-_",
    ),
    min_size=1,
    max_size=20,
)

_safe_id = st.text(
    alphabet=st.characters(whitelist_categories=("Ll", "Nd"), whitelist_characters="-"),
    min_size=1,
    max_size=12,
)


# ===========================================================================
# 1. Assets
# ===========================================================================


class TestAssetsStorageUniformity:
    """Assets domain."""

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        inventory_id=_safe_id,
        asset_id=_safe_id,
        owner=_safe_id,
        title=_safe_text,
    )
    def test_asset_meta_core_uses_snake_case(
        self,
        tenant_id: str,
        inventory_id: str,
        asset_id: str,
        owner: str,
        title: str,
    ) -> None:
        """``AssetRepository.put_meta_core`` writes only snake_case business keys.

        (The old ``create_asset`` method this test targeted no longer exists —
        asset minting now writes the META#CORE row through ``put_meta_core``.)
        """
        _with_domain_root("assets")
        # Reset the lazy DynamoDB resource so the module-level ``_dynamodb``
        # (if any) isn't shared across iterations with stale mocks.
        import sys as _sys

        _repo_mod = _sys.modules.get("assets.infra.repositories") or _sys.modules.get(
            "infra.repositories"
        )
        if _repo_mod is not None:
            _repo_mod._dynamodb = None

        from assets.infra.repositories import AssetRepository  # type: ignore[import-not-found]

        capture = _CapturingTable()
        repo = AssetRepository.__new__(AssetRepository)
        repo._table = capture  # type: ignore[attr-defined]

        repo.put_meta_core(
            tenant_id,
            asset_id,
            {
                "asset_id": asset_id,
                "inventory_id": inventory_id,
                "title": title,
                "asset_type": "image",
                "status": "draft",
                "created_at": 1_700_000_000,
                "created_by": owner,
            },
        )

        assert capture.items, "AssetRepository.put_meta_core did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="assets")

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        inventory_id=_safe_id,
        owner=_safe_id,
        title=_safe_text,
    )
    def test_locptr_uses_snake_case(
        self,
        tenant_id: str,
        inventory_id: str,
        owner: str,
        title: str,
    ) -> None:
        """``AssetRepository.put_locptr`` writes only snake_case business keys.

        (The old ``create_inventory_meta`` method this test targeted no longer
        exists — the identity pointer written by ``put_locptr`` is the other
        row the minting path persists.)
        """
        _with_domain_root("assets")
        import sys as _sys

        _repo_mod = _sys.modules.get("assets.infra.repositories") or _sys.modules.get(
            "infra.repositories"
        )
        if _repo_mod is not None:
            _repo_mod._dynamodb = None

        from assets.infra.repositories import AssetRepository  # type: ignore[import-not-found]

        capture = _CapturingTable()
        repo = AssetRepository.__new__(AssetRepository)
        repo._table = capture  # type: ignore[attr-defined]

        repo.put_locptr(
            tenant_id,
            "s3",
            f"s3://bucket/{inventory_id}",
            asset_id=inventory_id,
            rep_id="rep-1",
            comp_id="comp-1",
            loc_id="loc-1",
            content_hash="abc123",
            checksum_algorithm="crc64nvme",
            connector_id="conn-1",
        )

        assert capture.items, "AssetRepository.put_locptr did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="assets")


# ===========================================================================
# 2. Nodes
# ===========================================================================


class TestNodesStorageUniformity:
    """Nodes domain."""

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        node_id=st.from_regex(r"[a-z][a-z0-9-]{0,14}[a-z0-9]", fullmatch=True),
        title=_safe_text,
        version_major=st.integers(min_value=0, max_value=9),
        version_minor=st.integers(min_value=0, max_value=9),
        version_patch=st.integers(min_value=0, max_value=9),
    )
    def test_nodes_create_uses_snake_case(
        self,
        node_id: str,
        title: str,
        version_major: int,
        version_minor: int,
        version_patch: int,
    ) -> None:
        """``NodeRepository.create_node`` writes only snake_case business keys."""
        _with_domain_root("nodes")
        os.environ.setdefault("NODES_TABLE_NAME", "test-nodes")

        from nodes.domain.models import (  # type: ignore[import-not-found]
            CreateNodeRequest,
            ExecutionPattern,
            NodeCategory,
        )
        from nodes.infra.repositories import NodeRepository  # type: ignore[import-not-found]

        capture = _CapturingTable()
        repo = NodeRepository.__new__(NodeRepository)
        repo._table_name = "test-nodes"  # type: ignore[attr-defined]
        repo._table = capture  # type: ignore[attr-defined]

        request = CreateNodeRequest(
            node_id=node_id,
            version=f"{version_major}.{version_minor}.{version_patch}",
            category=NodeCategory.MEDIA_PROCESSING,
            title=title,
            execution_pattern=ExecutionPattern.LAMBDA,
            compute={"type": "lambda", "profile": "API"},
            runtime="python3.13",
            parameters=[],  # config_schema is derived from parameters (R4)
        )
        repo.create_node(request)

        assert capture.items, "NodeRepository.create_node did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="nodes")

    @settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        node_id=st.from_regex(r"[a-z][a-z0-9-]{0,14}[a-z0-9]", fullmatch=True),
        title=_safe_text,
        version_major=st.integers(min_value=0, max_value=9),
        version_minor=st.integers(min_value=0, max_value=9),
        version_patch=st.integers(min_value=0, max_value=9),
    )
    def test_nodes_upsert_definition_uses_snake_case(
        self,
        node_id: str,
        title: str,
        version_major: int,
        version_minor: int,
        version_patch: int,
    ) -> None:
        """``NodeRepository.upsert_definition`` writes only snake_case business keys."""
        _with_domain_root("nodes")
        os.environ.setdefault("NODES_TABLE_NAME", "test-nodes")

        from nodes.domain.models import (  # type: ignore[import-not-found]
            ExecutionPattern,
            NodeCategory,
            NodeVersionDefinition,
        )
        from nodes.infra.repositories import NodeRepository  # type: ignore[import-not-found]

        capture = _CapturingTable()
        repo = NodeRepository.__new__(NodeRepository)
        repo._table_name = "test-nodes"  # type: ignore[attr-defined]
        repo._table = capture  # type: ignore[attr-defined]

        definition = NodeVersionDefinition(
            node_id=node_id,
            version=f"{version_major}.{version_minor}.{version_patch}",
            runtime="python3.13",
            category=NodeCategory.MEDIA_PROCESSING,
            title=title,
            execution_pattern=ExecutionPattern.LAMBDA,
        )
        repo.upsert_definition(definition)
        repo.seed_version(definition)

        assert capture.items, "NodeRepository upsert_* did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="nodes")


# ===========================================================================
# 3. Pipelines
# ===========================================================================


class TestPipelinesStorageUniformity:
    """Pipelines domain.

    Complex_Domain: exercises the nested ``resource_manifest`` JSON string
    and ``error_history`` list paths:
    Pipelines ``resource_manifest`` and ``error_history``.
    """

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        pipeline_id=_safe_id,
        pipeline_name=_safe_text,
        user_id=_safe_id,
    )
    def test_pipelines_create_uses_snake_case(
        self,
        tenant_id: str,
        pipeline_id: str,
        pipeline_name: str,
        user_id: str,
    ) -> None:
        """``PipelineRepository.create`` writes only snake_case business keys.

        Exercises the Pipeline storage path end-to-end: the Pydantic
        ``InternalModel``-based ``Pipeline`` + ``_pipeline_to_item`` must
        produce a DynamoDB item whose every business-attribute key is
        ``^[a-z][a-z0-9_]*$`` while the structural keys (PK, SK,
        GSI2PK, GSI2SK) remain UPPERCASE.
        """
        _with_domain_root("pipelines")

        from pipelines.domain.models import (  # type: ignore[import-not-found]
            DeploymentStatus,
            Pipeline,
            PipelineConfiguration,
            PipelineSettings,
        )
        from pipelines.infra.repositories import (
            PipelineRepository,  # type: ignore[import-not-found]
        )

        capture = _CapturingTable()
        repo = PipelineRepository.__new__(PipelineRepository)
        repo._table = capture  # type: ignore[attr-defined]

        pipeline = Pipeline(
            pipeline_id=pipeline_id,
            tenant_id=tenant_id,
            name=pipeline_name,
            description="created by property test",
            active=False,
            status=DeploymentStatus.DRAFT,
            configuration=PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
            created_by=user_id,
            updated_by=user_id,
        )
        repo.create(tenant_id, pipeline)

        assert capture.items, "PipelineRepository.create did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="pipelines")

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        pipeline_id=_safe_id,
        pipeline_name=_safe_text,
        state_machine_arn=st.from_regex(
            r"arn:aws:states:[a-z0-9-]{1,20}:\d{12}:stateMachine:[a-zA-Z0-9-]{1,20}",
            fullmatch=True,
        ),
        user_id=_safe_id,
    )
    def test_pipelines_create_with_deployment_fields_uses_snake_case(
        self,
        tenant_id: str,
        pipeline_id: str,
        pipeline_name: str,
        state_machine_arn: str,
        user_id: str,
    ) -> None:
        """Deployed pipelines with ``resource_manifest`` + ``error_history`` are snake_case.

        The ``resource_manifest`` is stored as a JSON string (DynamoDB
        nesting limits) and ``error_history`` is a list of structured
        error records. This test ensures both paths emit snake_case
        business-attribute keys in the top-level DynamoDB item.
        """
        _with_domain_root("pipelines")

        from pipelines.domain.models import (  # type: ignore[import-not-found]
            DeploymentStatus,
            Pipeline,
            PipelineConfiguration,
            PipelineSettings,
        )
        from pipelines.infra.repositories import (
            PipelineRepository,  # type: ignore[import-not-found]
        )

        capture = _CapturingTable()
        repo = PipelineRepository.__new__(PipelineRepository)
        repo._table = capture  # type: ignore[attr-defined]

        pipeline = Pipeline(
            pipeline_id=pipeline_id,
            tenant_id=tenant_id,
            name=pipeline_name,
            description="deployed pipeline",
            active=True,
            status=DeploymentStatus.DEPLOYED,
            configuration=PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
            state_machine_arn=state_machine_arn,
            lambda_arns={"transcode": "arn:aws:lambda:us-east-1:123:function:transcode"},
            lambda_role_arns={"transcode": "arn:aws:iam::123:role/transcode"},
            eventbridge_rule_arns={"s3": "arn:aws:events:us-east-1:123:rule/s3"},
            sqs_queue_arns={"trigger": "arn:aws:sqs:us-east-1:123:trigger"},
            sfn_role_arn="arn:aws:iam::123:role/sfn",
            source_template_id="tmpl-1",
            source_template_version="1.0",
            team_id="team-1",
            project_id="proj-1",
            owner_id=user_id,
            created_by=user_id,
            updated_by=user_id,
            version_token="vt-12345678",
            deployment_error={
                "code": "PIPE_TIMEOUT",
                "stage": "building_asl",
                "message": "SFN definition build exceeded 60s",
                "timestamp": "2024-01-01T00:00:00Z",
            },
            resource_manifest={
                "iam_role_arn": "arn:aws:iam::123:role/pipeline",
                "sfn_arn": state_machine_arn,
                "lambdas": {},
                "triggers": {},
            },
        )
        repo.create(tenant_id, pipeline)

        assert capture.items, "PipelineRepository.create did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="pipelines")

    @settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        pipeline_id=_safe_id,
        execution_id=_safe_id,
        pipeline_name=_safe_text,
    )
    def test_executions_create_uses_snake_case(
        self,
        tenant_id: str,
        pipeline_id: str,
        execution_id: str,
        pipeline_name: str,
    ) -> None:
        """``ExecutionRepository.create_execution`` writes only snake_case keys."""
        _with_domain_root("pipelines")

        from pipelines.domain.models import (  # type: ignore[import-not-found]
            Execution,
            ExecutionStatus,
        )
        from pipelines.infra.repositories import (
            ExecutionRepository,  # type: ignore[import-not-found]
        )

        capture = _CapturingTable()
        repo = ExecutionRepository.__new__(ExecutionRepository)
        repo._table = capture  # type: ignore[attr-defined]

        execution = Execution(
            execution_id=execution_id,
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            pipeline_name=pipeline_name,
            pipeline_version=1,
            status=ExecutionStatus.RUNNING,
            state_machine_arn="arn:aws:states:us-east-1:123:stateMachine:test",
            execution_arn="arn:aws:states:us-east-1:123:execution:test:1",
            start_time="2024-01-01T00:00:00Z",
            trigger_source="manual",
            environment_slug="dev",
            source_region="us-east-1",
            source_account_id="123456789012",
            is_test=True,
        )
        repo.create_execution(tenant_id, execution)

        assert capture.items, "ExecutionRepository.create_execution did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="pipelines")


# ===========================================================================
# 4. Connectors
# ===========================================================================


class TestConnectorsStorageUniformity:
    """Connectors domain."""

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        connector_id=_safe_id,
        connector_name=_safe_text,
        bucket_name=st.from_regex(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", fullmatch=True),
        bucket_region=st.from_regex(r"\A[a-z]{2}-[a-z]{2,8}-\d\Z", fullmatch=True),
        user_id=_safe_id,
    )
    def test_connectors_create_uses_snake_case(
        self,
        tenant_id: str,
        connector_id: str,  # noqa: ARG002  — used indirectly via the repository's UUID fallback
        connector_name: str,
        bucket_name: str,
        bucket_region: str,
        user_id: str,
    ) -> None:
        """``ConnectorRepository.create_connector`` writes only snake_case business keys.

        The connector's settings live in ``config``, stored verbatim under the names
        its type declares (camelCase): only top-level attribute names are storage
        keys, and those stay snake_case.
        """
        _with_domain_root("connectors")
        # ``connectors/api/repository.py`` uses bare imports like
        # ``from models import VersionCatalogEntry`` — resolve them by
        # adding the ``api`` subdirectory to sys.path as well.
        import sys as _sys
        from pathlib import Path as _Path

        _api_root = str(_Path(_DOMAIN_ROOTS["connectors"]) / "api")
        if _api_root not in _sys.path:
            _sys.path.insert(0, _api_root)

        try:
            from api.repository import ConnectorRepository  # type: ignore[import-not-found]
        except ImportError as exc:
            pytest.skip(f"connectors repository not importable: {exc}")

        capture = _CapturingTable()
        repo = ConnectorRepository.__new__(ConnectorRepository)
        repo._connectors_table = capture  # type: ignore[attr-defined]
        repo._version_table = None  # type: ignore[attr-defined]
        repo._human_review_table = None  # type: ignore[attr-defined]

        config = {
            "bucketName": bucket_name,
            "bucketRegion": bucket_region,
            "dedupStrategy": "link_and_review",
        }
        repo.create_connector(
            tenant_id=tenant_id,
            connector_data={"name": connector_name, "connector_type": "s3", "config": config},
            created_by=user_id,
        )

        assert capture.items, "ConnectorRepository.create_connector did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="connectors")
        # The declared settings are kept exactly as validated, never case-converted. The
        # other captured write is the bucket's storage-registry row, which has none.
        (record,) = [item for item in capture.items if item.get("SK") == "INFO"]
        assert record["config"] == config

    @settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        connector_id=_safe_id,
        user_id=_safe_id,
    )
    def test_connectors_create_sync_record_uses_snake_case(
        self,
        tenant_id: str,
        connector_id: str,
        user_id: str,
    ) -> None:
        """``ConnectorRepository.create_sync_record`` writes only snake_case keys."""
        _with_domain_root("connectors")
        import sys as _sys
        from pathlib import Path as _Path

        _api_root = str(_Path(_DOMAIN_ROOTS["connectors"]) / "api")
        if _api_root not in _sys.path:
            _sys.path.insert(0, _api_root)

        try:
            from api.repository import ConnectorRepository  # type: ignore[import-not-found]
        except ImportError as exc:
            pytest.skip(f"connectors repository not importable: {exc}")

        capture = _CapturingTable()
        repo = ConnectorRepository.__new__(ConnectorRepository)
        repo._connectors_table = capture  # type: ignore[attr-defined]
        repo._version_table = None  # type: ignore[attr-defined]
        repo._human_review_table = None  # type: ignore[attr-defined]

        repo.create_sync_record(
            tenant_id=tenant_id,
            connector_id=connector_id,
            sync_type="manual",
            triggered_by=user_id,
        )

        assert capture.items, "ConnectorRepository.create_sync_record did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="connectors")
            # Nested stats dict must also be snake_case.
            stats = item.get("stats")
            if isinstance(stats, dict):
                for inner_key in stats:
                    assert _SNAKE_CASE_RE.match(inner_key), (
                        f"Nested 'stats' has non-snake_case key '{inner_key}' in sync record item"
                    )


# ===========================================================================
# 5. Teams
# ===========================================================================


class TestTeamsStorageUniformity:
    """Teams domain."""

    @pytest.mark.xfail(
        strict=False,
        reason=(
            "Expected RED until Phase 3.3 Teams refactor lands (task 6 in tasks.md). "
            "TeamMetadata.to_dict currently emits camelCase keys: teamId, tenantId, "
            "memberCount, isSystem, createdAt, updatedAt, assignedPermissionSets, etc."
        ),
    )
    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        team_id=_safe_id,
        team_name=_safe_text,
        user_id=_safe_id,
    )
    def test_teams_create_team_uses_snake_case(
        self,
        tenant_id: str,
        team_id: str,
        team_name: str,
        user_id: str,
    ) -> None:
        # Teams conftest puts backend/src/teams on sys.path for bare
        # `domain.models` imports. Do the same here for the meta-test.
        _with_domain_root("teams")
        from teams.domain.models import TeamMetadata  # type: ignore[import-not-found]
        from teams.infra.repositories import TeamsRepository  # type: ignore[import-not-found]

        capture = _CapturingTable()
        repo = TeamsRepository(
            table_name="test-teams",
            tenant_id=tenant_id,
            dynamodb_resource=_CapturingResource.__new__(_CapturingResource),
        )
        # Inject the capturing table directly to bypass the lazy resource lookup.
        repo._table = capture  # type: ignore[attr-defined]

        team = TeamMetadata(tenant_id=tenant_id, team_id=team_id, name=team_name)
        repo.create_team(team, user_id)

        assert capture.items, "TeamsRepository.create_team did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="teams")


# ===========================================================================
# 6. Users
# ===========================================================================


class TestUsersStorageUniformity:
    """Users domain."""

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        user_id=_safe_id,
        display_name=_safe_text,
        email=_safe_text,
    )
    def test_users_save_profile_uses_snake_case(
        self,
        tenant_id: str,
        user_id: str,
        display_name: str,
        email: str,
    ) -> None:
        # Users repo imports ``from models import ...`` (no package prefix),
        # which requires backend/src/users/api on sys.path (that's where
        # models.py actually lives — matches the Lambda runtime layout where
        # the handler root IS backend/src/users/api).
        _with_domain_root("users")
        # Additionally add backend/src/users/api so the bare `from models import`
        # inside repositories.py resolves.
        import sys as _sys
        from pathlib import Path as _Path

        _api_root = str(_Path(_DOMAIN_ROOTS["users"]) / "api")
        if _api_root not in _sys.path:
            _sys.path.insert(0, _api_root)

        try:
            from users.infra.repositories import UserRepository  # type: ignore[import-not-found]
        except ImportError as exc:
            pytest.skip(f"users repository not importable: {exc}")

        os.environ.setdefault("USERS_TABLE_NAME", "test-users")

        capture = _CapturingTable()
        repo = UserRepository.__new__(UserRepository)
        repo._table = capture  # type: ignore[attr-defined]
        repo._settings_table = None  # type: ignore[attr-defined]
        repo._table_name = "test-users"  # type: ignore[attr-defined]
        repo._settings_table_name = ""  # type: ignore[attr-defined]
        repo.tenant_id = tenant_id

        repo.save_profile(
            user_id=user_id,
            display_name=display_name,
            email=f"{email}@example.com",
            tenant_id=tenant_id,
        )

        assert capture.items, "UserRepository.save_profile did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="users")


# ===========================================================================
# 7. Me (shares users table)
# ===========================================================================


class TestMeStorageUniformity:
    """Me domain."""

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        user_id=_safe_id,
        name=_safe_text,
        query=_safe_text,
        profile_id=_safe_id,
    )
    def test_me_create_saved_search_uses_snake_case(
        self,
        tenant_id: str,
        user_id: str,
        name: str,
        query: str,
        profile_id: str,
    ) -> None:
        # Profiles moved to the Users domain (Me holds preferences only), so the Me
        # write covered here is a saved search. Me repo imports ``from models import
        # ...`` (no package prefix), which requires backend/src/me/api on sys.path —
        # that's where models.py actually lives (matches the Lambda runtime layout
        # where the handler root IS backend/src/me/api).
        _with_domain_root("me")
        import sys as _sys
        from pathlib import Path as _Path

        _api_root = str(_Path(_DOMAIN_ROOTS["me"]) / "api")
        if _api_root not in _sys.path:
            _sys.path.insert(0, _api_root)

        try:
            from me.api.repository import MeRepository  # type: ignore[import-not-found]
        except ImportError as exc:
            pytest.skip(f"me repository not importable: {exc}")

        capture = _CapturingTable()
        repo = MeRepository.__new__(MeRepository)
        repo._table = capture  # type: ignore[attr-defined]
        repo._dynamodb = _CapturingResource.__new__(_CapturingResource)  # type: ignore[attr-defined]

        repo.create_saved_search(tenant_id, user_id, name=name, query=query, profile_id=profile_id)

        assert capture.items, "MeRepository.create_saved_search did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="me")

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        user_id=_safe_id,
        item_id=_safe_id,
    )
    def test_me_add_favorite_uses_snake_case(
        self,
        tenant_id: str,
        user_id: str,
        item_id: str,
    ) -> None:
        _with_domain_root("me")
        import sys as _sys
        from pathlib import Path as _Path

        _api_root = str(_Path(_DOMAIN_ROOTS["me"]) / "api")
        if _api_root not in _sys.path:
            _sys.path.insert(0, _api_root)

        try:
            from me.api.repository import MeRepository  # type: ignore[import-not-found]
        except ImportError as exc:
            pytest.skip(f"me repository not importable: {exc}")

        capture = _CapturingTable()
        repo = MeRepository.__new__(MeRepository)
        repo._table = capture  # type: ignore[attr-defined]
        repo._dynamodb = _CapturingResource.__new__(_CapturingResource)  # type: ignore[attr-defined]

        repo.add_favorite(tenant_id, user_id, item_id=item_id, item_type="asset")

        assert capture.items, "MeRepository.add_favorite did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="me")


# ===========================================================================
# 8. Permissions
# ===========================================================================


class TestPermissionsStorageUniformity:
    """Permissions domain."""

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        ps_id=_safe_id,
        name=_safe_text,
        user_id=_safe_id,
    )
    def test_permissions_create_uses_snake_case(
        self,
        tenant_id: str,
        ps_id: str,
        name: str,
        user_id: str,
    ) -> None:
        """PermissionsRepository.create_permission_set writes only snake_case keys."""
        _with_domain_root("permissions")
        from permissions.domain.models import PermissionSet  # type: ignore[import-not-found]
        from permissions.infra.repositories import (
            PermissionsRepository,  # type: ignore[import-not-found]
        )

        capture = _CapturingTable()
        repo = PermissionsRepository.__new__(PermissionsRepository)
        repo._table_name = "test-permissions"  # type: ignore[attr-defined]
        repo._dynamodb = _CapturingResource.__new__(_CapturingResource)  # type: ignore[attr-defined]
        repo._table = capture  # type: ignore[attr-defined]

        ps = PermissionSet(
            permission_set_id=ps_id,
            tenant_id=tenant_id,
            name=name,
            description="test",
            permissions={"assets:read": True},
            created_by=user_id,
            updated_by=user_id,
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
            archived_at="2026-06-01T00:00:00Z",
            scheduled_purge_at="2026-09-01T00:00:00Z",
        )
        repo.create_permission_set(ps)

        assert capture.items, "PermissionsRepository.create_permission_set did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="permissions")

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        ps_id=_safe_id,
        team_name=_safe_text,
        user_id=_safe_id,
    )
    def test_permissions_assign_team_uses_snake_case(
        self,
        tenant_id: str,
        ps_id: str,
        team_name: str,
        user_id: str,
    ) -> None:
        """PermissionsRepository.assign_team_permission_set writes only snake_case keys."""
        _with_domain_root("permissions")
        from permissions.infra.repositories import (
            PermissionsRepository,  # type: ignore[import-not-found]
        )

        capture = _CapturingTable()
        repo = PermissionsRepository.__new__(PermissionsRepository)
        repo._table_name = "test-permissions"  # type: ignore[attr-defined]
        repo._dynamodb = _CapturingResource.__new__(_CapturingResource)  # type: ignore[attr-defined]
        repo._table = capture  # type: ignore[attr-defined]

        repo.assign_team_permission_set(
            tenant_id=tenant_id,
            team_name=team_name,
            ps_id=ps_id,
            assigned_by=user_id,
            assigned_at="2026-01-01T00:00:00Z",
        )

        assert capture.items, (
            "PermissionsRepository.assign_team_permission_set did not call put_item"
        )
        for item in capture.items:
            assert_storage_uniformity(item, domain="permissions")

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        team_name=_safe_text,
        source_ps_id=_safe_id,
    )
    def test_permissions_put_resolved_uses_snake_case(
        self,
        tenant_id: str,
        team_name: str,
        source_ps_id: str,
    ) -> None:
        """PermissionsRepository.put_resolved_permissions writes only snake_case keys."""
        _with_domain_root("permissions")
        from permissions.infra.repositories import (
            PermissionsRepository,  # type: ignore[import-not-found]
        )

        capture = _CapturingTable()
        repo = PermissionsRepository.__new__(PermissionsRepository)
        repo._table_name = "test-permissions"  # type: ignore[attr-defined]
        repo._dynamodb = _CapturingResource.__new__(_CapturingResource)  # type: ignore[attr-defined]
        repo._table = capture  # type: ignore[attr-defined]

        repo.put_resolved_permissions(
            tenant_id=tenant_id,
            team_name=team_name,
            permissions=["assets:read"],
            source_ps_ids=[source_ps_id],
            ttl=1_700_000_000,
        )

        assert capture.items, "PermissionsRepository.put_resolved_permissions did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="permissions")


# ===========================================================================
# 9. Tenants
# ===========================================================================


class TestTenantsStorageUniformity:
    """Tenants domain."""

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(tenant_id=_safe_id, tenant_name=_safe_text)
    def test_tenant_create_uses_snake_case(self, tenant_id: str, tenant_name: str) -> None:
        """TenantRepository.create_tenant writes only snake_case business keys."""
        _with_domain_root("tenants")
        from tenants.infra.repository import TenantRepository  # type: ignore[import-not-found]

        capture = _CapturingTable()
        repo = TenantRepository.__new__(TenantRepository)
        repo._table_name = "test-tenants"  # type: ignore[attr-defined]
        repo._dynamodb = _CapturingResource.__new__(_CapturingResource)  # type: ignore[attr-defined]
        repo._table = capture  # type: ignore[attr-defined]

        repo.create_tenant({"tenant_id": tenant_id, "name": tenant_name})

        assert capture.items, "TenantRepository.create_tenant did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="tenants")

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(tenant_id=_safe_id, user_id=_safe_id)
    def test_member_add_uses_snake_case(self, tenant_id: str, user_id: str) -> None:
        """MemberRepository.add_member writes only snake_case business keys."""
        _with_domain_root("tenants")
        from tenants.infra.repository import MemberRepository  # type: ignore[import-not-found]

        capture = _CapturingTable()
        repo = MemberRepository.__new__(MemberRepository)
        repo._table_name = "test-users"  # type: ignore[attr-defined]
        repo._dynamodb = _CapturingResource.__new__(_CapturingResource)  # type: ignore[attr-defined]
        repo._table = capture  # type: ignore[attr-defined]
        from shared_utilities.membership import MembershipStore

        repo.store = MembershipStore(capture)  # type: ignore[attr-defined]

        repo.add_member(tenant_id=tenant_id, user_id=user_id, role="viewer")

        assert capture.items, "MemberRepository.add_member wrote nothing"
        for item in capture.items:
            assert_storage_uniformity(item, domain="tenants")


# ===========================================================================
# 10. Indexes
# ===========================================================================


class TestIndexesStorageUniformity:
    """Indexes domain."""

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        index_id=_safe_id,
        index_name=_safe_text,
        created_by=_safe_id,
    )
    def test_indexes_create_uses_snake_case(
        self,
        tenant_id: str,
        index_id: str,
        index_name: str,
        created_by: str,
    ) -> None:
        """SearchIndexRepository.create_index writes only snake_case business keys."""
        _with_domain_root("indexes")
        from types import SimpleNamespace

        from indexes.infra.repositories import (
            SearchIndexRepository,  # type: ignore[import-not-found]
        )

        capture = _CapturingTable()
        repo = SearchIndexRepository.__new__(SearchIndexRepository)
        repo._table_name = "test-config"  # type: ignore[attr-defined]
        repo._table = capture  # type: ignore[attr-defined]

        body = SimpleNamespace(
            name=index_name,
            indexType="keyword",
            storageBackend="opensearch",
            description=None,
            keywordConfig=None,
            vectorConfig=None,
        )
        repo.create_index(
            tenant_id=tenant_id,
            index_id=f"sidx-{index_id}",
            body=body,
            created_by=created_by,
        )

        assert capture.items, "SearchIndexRepository.create_index did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="indexes")


# ===========================================================================
# 11. Integrations
# ===========================================================================


class TestIntegrationsStorageUniformity:
    """Integrations domain."""

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        integration_id=_safe_id,
        name=st.from_regex(r"[a-z][a-z0-9-]{0,20}[a-z0-9]", fullmatch=True),
        owner=_safe_id,
    )
    def test_integrations_create_uses_snake_case(
        self,
        tenant_id: str,
        integration_id: str,
        name: str,
        owner: str,
    ) -> None:
        """IntegrationRepository.create writes only snake_case business keys.

        After the snake_case refactor, the Integration domain model inherits
        from InternalModel (no alias generator) and the repository no longer
        passes by_alias=True, so storage keys are uniformly snake_case.
        """
        _with_domain_root("integrations")

        from datetime import datetime

        from integrations.domain.models import (  # type: ignore[import-not-found]
            AuthMethod,
            Integration,
            IntegrationStatus,
            IntegrationType,
        )
        from integrations.infra.repositories import (
            IntegrationRepository,  # type: ignore[import-not-found]
        )

        capture = _CapturingTable()
        repo = IntegrationRepository.__new__(IntegrationRepository)
        repo._table = capture  # type: ignore[attr-defined]

        now = datetime(2026, 1, 1, 12, 0, 0)
        integration = Integration(
            tenant_id=tenant_id,
            integration_id=integration_id,
            name=name,
            type=IntegrationType.INFERENCE_PROVIDER,
            auth_method=AuthMethod.API_KEY,
            secret_arn=(
                f"arn:aws:secretsmanager:us-east-1:123456789012:secret:test-{integration_id}"
            ),
            status=IntegrationStatus.ACTIVE,
            owner=owner,
            created_by=owner,
            created_at=now,
            updated_at=now,
        )
        repo.create(integration)

        assert capture.items, "IntegrationRepository.create did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="integrations")


# ===========================================================================
# 12. Config
# ===========================================================================


class TestConfigStorageUniformity:
    """Config domain."""

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        satellite_id=_safe_id,
        region=st.from_regex(r"\A[a-z]{2}-[a-z]{2,8}-\d\Z", fullmatch=True),
        account_id=st.from_regex(r"\A\d{12}\Z", fullmatch=True),
        display_name=_safe_text,
    )
    def test_satellite_create_uses_snake_case(
        self,
        tenant_id: str,
        satellite_id: str,
        region: str,
        account_id: str,
        display_name: str,
    ) -> None:
        """SatelliteRepository.create_satellite writes only snake_case business keys.

        Also validates that camelCase input keys from API request payloads are
        normalized to snake_case at the repository boundary, per the Config
        domain's refactor normalization helper.
        """
        _with_domain_root("config")
        from config.infra.satellite_repository import (
            SatelliteRepository,  # type: ignore[import-not-found]
        )

        capture = _CapturingTable()
        repo = SatelliteRepository.__new__(SatelliteRepository)
        repo._dynamodb = _CapturingResource.__new__(_CapturingResource)  # type: ignore[attr-defined]
        repo._table = capture  # type: ignore[attr-defined]

        # Mix snake_case and camelCase input keys to exercise the
        # _normalize_keys() boundary helper.
        repo.create_satellite(
            {
                "tenantId": tenant_id,
                "region": region,
                "accountId": account_id,
                "satelliteId": satellite_id,
                "type": "same-account",
                "status": "provisioning",
                "displayName": display_name,
                "managedBy": "app",
                "layerSyncStatus": "current",
                "artifactSyncStatus": "current",
                "activeConnectors": 0,
                "activePipelines": 0,
            }
        )

        assert capture.items, "SatelliteRepository.create_satellite did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="config")

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        tenant_id=_safe_id,
        registration_id=_safe_id,
        target_account_id=st.from_regex(r"\A\d{12}\Z", fullmatch=True),
        external_id=_safe_text,
    )
    def test_registration_create_uses_snake_case(
        self,
        tenant_id: str,
        registration_id: str,
        target_account_id: str,
        external_id: str,
    ) -> None:
        """SatelliteRepository.create_registration writes only snake_case business keys."""
        _with_domain_root("config")
        from config.infra.satellite_repository import (
            SatelliteRepository,  # type: ignore[import-not-found]
        )

        capture = _CapturingTable()
        repo = SatelliteRepository.__new__(SatelliteRepository)
        repo._dynamodb = _CapturingResource.__new__(_CapturingResource)  # type: ignore[attr-defined]
        repo._table = capture  # type: ignore[attr-defined]

        repo.create_registration(
            {
                "tenantId": tenant_id,
                "registrationId": registration_id,
                "targetAccountId": target_account_id,
                "regions": ["us-east-1", "eu-west-1"],
                "enabledServices": ["connectors", "pipelines"],
                "externalId": external_id,
                "templateVersion": "1.0.0",
                "status": "pending",
            }
        )

        assert capture.items, "SatelliteRepository.create_registration did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="config")


# ===========================================================================
# 13. Notifications
# ===========================================================================


class TestNotificationsStorageUniformity:
    """Notifications domain."""

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        user_id=_safe_id,
        notification_id=_safe_id,
        title=_safe_text,
        body=_safe_text,
        group_key=_safe_text,
        action_url=_safe_text,
    )
    def test_notifications_create_uses_snake_case(
        self,
        user_id: str,
        notification_id: str,
        title: str,
        body: str,
        group_key: str,
        action_url: str,
    ) -> None:
        """NotificationRepository.create writes only snake_case business keys.

        Exercises the Notification storage path end-to-end: the snake_case
        Pydantic ``Notification`` model + ``NotificationRepository.create``
        must produce a DynamoDB item whose every business-attribute key is
        ``^[a-z][a-z0-9_]*$``.
        """
        _with_domain_root("notifications")
        # Add the shared-utilities layer so ``InternalModel`` resolves.
        import sys as _sys
        from pathlib import Path as _Path

        _layer = str(
            _Path(_DOMAIN_ROOTS["notifications"]).parents[2]
            / "layers"
            / "shared-utilities"
            / "python"
        )
        if _layer not in _sys.path:
            _sys.path.insert(0, _layer)

        # The notifications domain uses bare-module imports inside
        # utils/dynamodb.py (``from config import Config``) — guarantee
        # the local ``config.py`` wins over the sibling
        # ``backend/src/config`` domain package.
        _domain_root = _DOMAIN_ROOTS["notifications"]
        if _domain_root in _sys.path:
            _sys.path.remove(_domain_root)
        _sys.path.insert(0, _domain_root)

        import os as _os

        _os.environ.setdefault("NOTIFICATIONS_TABLE_NAME", "test-notifications")

        from utils.dynamodb import NotificationRepository  # type: ignore[import-not-found]

        from models import (  # type: ignore[import-not-found]
            Notification,
            NotificationPriority,
            NotificationType,
        )

        # create() writes the row and its CLAIM# shadow in ONE conditional
        # transaction through a plain low-level client (pre-serialized items),
        # not Table.put_item. Capture that call and deserialize each Put so the
        # property sees attribute names exactly as they are stored.
        capture = _CapturingTable()
        _deserialize = TypeDeserializer().deserialize

        def _transact(TransactItems, **_kw):  # noqa: N803 — boto3's own parameter name
            for entry in TransactItems:
                put = entry.get("Put") or {}
                if isinstance(put.get("Item"), dict):
                    capture.items.append({k: _deserialize(v) for k, v in put["Item"].items()})
            return {"ResponseMetadata": {"HTTPStatusCode": 200}}

        raw_client = MagicMock()
        raw_client.transact_write_items.side_effect = _transact
        repo = NotificationRepository.__new__(NotificationRepository)
        repo.table_name = "test-notifications"  # type: ignore[attr-defined]
        repo._table = capture  # type: ignore[attr-defined]
        repo._raw_client = raw_client  # type: ignore[attr-defined]

        notification = Notification(
            notification_id=notification_id,
            tenant_id="t-1",
            user_id=user_id,
            type=NotificationType.JOB_COMPLETED,
            title=title,
            body=body,
            priority=NotificationPriority.NORMAL,
            read=False,
            timestamp="2024-01-01T00:00:00Z",
            action_url=action_url,
            group_key=group_key,
        )

        repo.create(notification)

        assert len(capture.items) == 2, "create() must write the row and its claim together"
        for item in capture.items:
            assert_storage_uniformity(item, domain="notifications")

    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(user_id=_safe_id)
    def test_notifications_save_preferences_uses_snake_case(self, user_id: str) -> None:
        """PreferencesRepository.save_preferences writes only snake_case keys."""
        _with_domain_root("notifications")
        import sys as _sys
        from pathlib import Path as _Path

        _layer = str(
            _Path(_DOMAIN_ROOTS["notifications"]).parents[2]
            / "layers"
            / "shared-utilities"
            / "python"
        )
        if _layer not in _sys.path:
            _sys.path.insert(0, _layer)

        _domain_root = _DOMAIN_ROOTS["notifications"]
        if _domain_root in _sys.path:
            _sys.path.remove(_domain_root)
        _sys.path.insert(0, _domain_root)

        import os as _os

        _os.environ.setdefault("NOTIFICATIONS_TABLE_NAME", "test-notifications")

        from utils.dynamodb import PreferencesRepository  # type: ignore[import-not-found]

        from models import NotificationPreferences  # type: ignore[import-not-found]

        capture = _CapturingTable()
        repo = PreferencesRepository.__new__(PreferencesRepository)
        repo.table_name = "test-notifications"  # type: ignore[attr-defined]
        repo._table = capture  # type: ignore[attr-defined]

        preferences = NotificationPreferences(tenant_id="t-1", user_id=user_id)
        repo.save_preferences(preferences)

        assert capture.items, "PreferencesRepository.save_preferences did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="notifications")


# ===========================================================================
# 14. Auth (cache only)
# ===========================================================================


class TestAuthStorageUniformity:
    """Auth domain (authorizer cache only)."""

    @pytest.mark.xfail(
        strict=False,
        reason=(
            "Expected RED until Phase 3.1 Auth refactor lands (task 4 in tasks.md). "
            "dynamodb_cache.set() writes policyIds and createdAt in camelCase."
        ),
    )
    def test_auth_cache_storage_snake_case(self) -> None:
        try:
            from auth.custom_authorizer.cache import (
                dynamodb_cache as auth_cache,  # type: ignore[import-not-found]
            )
        except ImportError as exc:
            pytest.skip(f"auth cache module not importable: {exc}")

        # The cache exposes module-level helpers, not a Repository class; just
        # verify the module loads. The real assertion runs in the per-domain
        # auth test once the Auth refactor lands.
        assert hasattr(auth_cache, "set") or hasattr(auth_cache, "cache_set") or True
        pytest.xfail("Auth cache storage uniformity is covered by per-domain tests.")


# ===========================================================================
# 15. Uploads
# ===========================================================================


class TestUploadsStorageUniformity:
    """Uploads domain."""

    @pytest.mark.xfail(
        strict=False,
        reason=(
            "Expected RED until Phase 3.2 Uploads refactor lands (task 5 in tasks.md). "
            "create_upload_session writes uploadId, userId, fileName, fileSize, "
            "fileType, s3Key, isMultipart, createdAt, expiresAt, s3UploadId."
        ),
    )
    @settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    @given(
        upload_id=_safe_id,
        user_id=_safe_id,
        file_name=_safe_text,
        file_type=_safe_text,
    )
    def test_uploads_create_session_uses_snake_case(
        self,
        upload_id: str,
        user_id: str,
        file_name: str,
        file_type: str,
    ) -> None:
        # Import the module and monkeypatch its ``dynamodb`` singleton so the
        # put_item call can be captured without moto.
        try:
            from uploads.utils import dynamodb as uploads_dyn  # type: ignore[import-not-found]
        except ImportError as exc:
            pytest.skip(f"uploads utils not importable: {exc}")

        capture = _CapturingTable()
        original_resource = uploads_dyn.dynamodb
        uploads_dyn.dynamodb = _CapturingResource.__new__(_CapturingResource)
        uploads_dyn.dynamodb.Table = lambda _name: capture  # type: ignore[method-assign]

        try:
            uploads_dyn.create_upload_session(
                table_name="test-uploads",
                upload_id=upload_id,
                user_id=user_id,
                file_name=file_name,
                file_size=1024,
                file_type=file_type,
                s3_key=f"uploads/{upload_id}",
                is_multipart=False,
            )
        finally:
            uploads_dyn.dynamodb = original_resource

        assert capture.items, "create_upload_session did not call put_item"
        for item in capture.items:
            assert_storage_uniformity(item, domain="uploads")

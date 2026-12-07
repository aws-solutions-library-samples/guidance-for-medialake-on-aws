"""OpenSearch service constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

# =============================================================================
# Shared schema loader — single source of truth with the backend runtime


def _load_pipeline_search_mappings() -> ModuleType:
    """Load the backend's canonical pipeline index schemas by file path.

    ``backend/src/pipelines/infra/search_mappings.py`` is deliberately
    dependency-free (stdlib only) so CDK can execute it at synth time without
    the Lambda runtime deps. Loading the SAME module the indexers use at
    runtime means the deploy-time provisioner and the runtime search client
    cannot drift apart — a bare/bodyless index registration here is how the
    July 2026 environment rebuild ended up with dynamic-mapped pipeline
    indexes and silently-empty term-filtered queries.
    """
    return _load_backend_module("search_mappings.py", "pipelines_search_mappings")


def _load_playback_mappings() -> ModuleType:
    """Load the Playback state/event schemas (same single-source discipline).

    ``backend/src/pipelines/infra/playback_mappings.py`` carries the strict
    mappings, ISM policy, and alias names for the Playback state index and the
    event stream.
    """
    return _load_backend_module("playback_mappings.py", "pipelines_playback_mappings")


def _exec_registered(spec: importlib.machinery.ModuleSpec, module: ModuleType) -> None:
    """Execute a standalone-loaded module with it registered in ``sys.modules``.

    ``@dataclass`` and ``StrEnum`` both resolve their defining module through
    ``sys.modules[cls.__module__]`` **while the class body is executing**. A module
    loaded by ``spec_from_file_location`` is not registered, so
    ``sys.modules.get(cls.__module__)`` returns ``None`` and the class body dies with
    ``AttributeError: 'NoneType' object has no attribute '__dict__'`` — a message that
    names neither the module nor the decorator.

    This bit when ``search_mappings.py`` gained a dataclass. Because these
    loaders run at **import time** of ``constants``, the failure was not a test problem:
    it made ``constants`` unimportable and would have broken ``cdk synth`` outright. Any
    of the five modules loaded this way can grow a dataclass or an enum at any time, so
    the registration belongs here rather than in a note asking authors not to.

    The entry is removed afterwards. Leaving it would shadow the real module for anything
    that later imports it by that name, giving two module objects with the same name and
    different identities.
    """
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)  # type: ignore[union-attr]
    finally:
        sys.modules.pop(spec.name, None)


def _load_backend_module(filename: str, module_name: str) -> ModuleType:
    path = (
        Path(__file__).resolve().parents[3] / "backend" / "src" / "pipelines" / "infra" / filename
    )
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError(f"Cannot load pipeline schema module from {path}")
    module = importlib.util.module_from_spec(spec)
    _exec_registered(spec, module)
    return module


def _load_models_search_mappings() -> ModuleType:
    """Load the Models Service's canonical index schema by file path.

    Same single-source-of-truth pattern as the pipeline mappings: the module is
    dependency-free and shared with the models search indexer, so the
    deploy-time template and the runtime document shape cannot drift. Without
    it, ``models-0001`` was dynamic-mapped — the search client's ``id`` sort
    400ed on every query and search silently degraded to a DynamoDB list.
    """
    path = (
        Path(__file__).resolve().parents[3]
        / "backend"
        / "src"
        / "models"
        / "workers"
        / "models_search_indexer"
        / "search_mappings.py"
    )
    spec = importlib.util.spec_from_file_location("models_search_mappings", path)
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError(f"Cannot load models search mappings from {path}")
    module = importlib.util.module_from_spec(spec)
    _exec_registered(spec, module)
    return module


@contextmanager
def _layer_submodules_importable() -> Iterator[None]:
    """Make the layer's submodules importable WITHOUT its package init, temporarily.

    The invocation mapping modules do ``from shared_utilities.invocation_index import ...``,
    because the OpenSearch mapping is a restatement of the conformed contract rather than a
    per-domain decision. That import is correct at Lambda runtime, where the layer ships
    alongside its dependencies.

    It is NOT safe here. Importing the submodule normally executes
    ``shared_utilities/__init__.py`` first, and that re-exports the whole layer — including
    modules that import ``aws_lambda_powertools`` and ``boto3``. Infra's own virtualenv
    happens to have those, so it worked in tests and at synth; a bare interpreter does not.
    A deploy-time build that read ``constants`` on a CodeBuild image with nothing
    pip-installed (the former ONNX artifact build) failed on exactly this, with
    ``exit status 1`` and no traceback surviving the rollback.

    A MINIMAL stand-in package is registered for the duration: a module object carrying only
    ``__path__``, which is all the import system needs to resolve
    ``shared_utilities.invocation_index`` as a submodule. The real ``__init__`` never runs.

    WHY IT IS REMOVED AGAIN
    -----------------------
    Leaving it registered poisons every later import of the REAL package in the same
    process — ``from shared_utilities import get_current_context`` fails with "unknown
    location", because the stub has no contents. That is not hypothetical: it broke
    ``tests/unit/test_shared_utilities_request_context.py`` on the first attempt, and only
    when the whole suite ran in one process, since alone it imports the real package first.

    So the previous binding is restored on the way out, and an already-imported real package
    is left strictly alone.
    """
    existing = sys.modules.get("shared_utilities")
    if existing is not None and hasattr(existing, "__file__") and existing.__file__:
        # The real package is already loaded — nothing to arrange, and replacing it would
        # break whatever is using it.
        yield
        return

    layer = Path(__file__).resolve().parents[3] / "layers" / "shared-utilities" / "python"
    package_dir = layer / "shared_utilities"
    if not package_dir.is_dir():  # pragma: no cover - defensive
        raise ImportError(f"shared-utilities layer not found at {package_dir}")

    if str(layer) not in sys.path:
        sys.path.insert(0, str(layer))

    stub = ModuleType("shared_utilities")
    # __path__ is what makes this a PACKAGE to the import system. Without it,
    # `shared_utilities.invocation_index` raises ModuleNotFoundError even though the file
    # is right there.
    stub.__path__ = [str(package_dir)]  # type: ignore[attr-defined]
    sys.modules["shared_utilities"] = stub
    try:
        yield
    finally:
        if existing is not None:
            sys.modules["shared_utilities"] = existing
        else:
            sys.modules.pop("shared_utilities", None)


def _load_invocations_mappings(domain: str) -> ModuleType:
    """Load a domain's invocations index schema and ISM builder by file path.

    Same single-source discipline as the loaders above, and the same consequence if it
    were copied: the mapping is ``dynamic: strict``, so a template that drifted from the
    document the indexer writes would not mis-map the field — it would REJECT the write
    outright, and the fast tier would silently stop receiving invocations while the
    durable export kept them.

    Parameterised by domain because every surface that records invocations gets its own
    stream: the owner's directive is that OpenSearch indexes are per domain, and sharing
    one would also make one domain's write volume determine another's rollover point.
    """
    path = (
        Path(__file__).resolve().parents[3]
        / "backend"
        / "src"
        / domain
        / "workers"
        / "invocations_indexer"
        / "invocations_mappings.py"
    )
    spec = importlib.util.spec_from_file_location(f"{domain}_invocations_mappings", path)
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError(f"Cannot load {domain} invocations mappings from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    with _layer_submodules_importable():
        spec.loader.exec_module(module)
    return module


def _load_agents_cost_mappings() -> ModuleType:
    """Load the agents cost-fact schema and ISM builder by file path.

    Same single-source discipline as the pipeline and models mappings: the module
    is dependency-free and is the one place the cost document shape is declared,
    so the deploy-time template and the archiver's flattened output cannot drift.
    A dynamically-mapped cost index infers ``amount`` from whichever fact arrives
    first — an unpriced null or an integer zero — and every aggregation after
    that is wrong or silently truncating.
    """
    path = (
        Path(__file__).resolve().parents[3]
        / "backend"
        / "src"
        / "agents"
        / "infra"
        / "cost_mappings.py"
    )
    spec = importlib.util.spec_from_file_location("agents_cost_mappings", path)
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError(f"Cannot load agents cost mappings from {path}")
    module = importlib.util.module_from_spec(spec)
    _exec_registered(spec, module)
    return module


def _load_templates_search_mappings() -> ModuleType:
    """Load the Templates Service's canonical ``ml-templates`` schema by file path.

    Same single-source-of-truth pattern as the pipeline and models mappings: the
    module is dependency-free and shared with the templates search gateway, so
    the deploy-time index and the runtime schema cannot drift. Without it,
    ``ml-templates`` was provisioned from a bare ``{"name": ...}`` entry —
    dynamic-mapped — and every catalog facet aggregation 400ed into the
    permanently degraded DynamoDB listing (found live on a dev environment).
    """
    path = (
        Path(__file__).resolve().parents[3]
        / "backend"
        / "src"
        / "templates"
        / "infra"
        / "search_mappings.py"
    )
    spec = importlib.util.spec_from_file_location("templates_search_mappings", path)
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError(f"Cannot load templates search mappings from {path}")
    module = importlib.util.module_from_spec(spec)
    _exec_registered(spec, module)
    return module


# Loader results, bound ONCE at import. The merge of origin/main into feat/persona
# dropped this entire block while keeping every reference to it, which made
# `infra.constants` unimportable (NameError on _pipeline_mappings). Restored as
# main's superset: both lineages needed the first four, main added the agents-cost
# and search-projection modules.
_pipeline_mappings = _load_pipeline_search_mappings()
_playback_mappings = _load_playback_mappings()
_agents_cost_mappings = _load_agents_cost_mappings()
_models_mappings = _load_models_search_mappings()
_models_invocations_mappings = _load_invocations_mappings("models")
_agents_invocations_mappings = _load_invocations_mappings("agents")
_templates_mappings = _load_templates_search_mappings()

#: Index pattern for the search-telemetry stream, at module level.
#:
#: Duplicated onto ``OpenSearch`` as a class attribute for callers that read constants off the
#: class. It lives here because ``search_telemetry_ism_policy_body`` needs it at CALL time, and a
#: ``staticmethod`` defined in a class body cannot see class-level names then.
_SEARCH_TELEMETRY_INDEX_PATTERN = "search-telemetry-*"


class OpenSearch:
    DOMAIN_NAME = "search"
    ENGINE_VERSION = "OPENSEARCH_3_3"
    CATEGORY_ACTIVITY_AUDIT = "activity-audit"
    CATEGORY_ASSETS = "assets"
    CATEGORY_SEARCH = "search"
    CATEGORY_COLLECTIONS = "collections"
    CATEGORY_CONNECTORS = "connectors"
    CATEGORY_CHAT = "chat"
    CATEGORY_PIPELINES = "pipelines"
    CATEGORY_PIPELINES_PLAYBACK_WRITER = "pipelines-playback-writer"
    CATEGORY_PIPELINES_PLAYBACK_REPLAY = "pipelines-playback-replay"
    CATEGORY_PIPELINES_PLAYBACK_REBUILD = "pipelines-playback-rebuild"
    CATEGORY_PIPELINES_PLAYBACK_COVERAGE = "pipelines-playback-coverage"
    CATEGORY_PIPELINES_EXECUTION_ARCHIVER = "pipelines-execution-archiver"
    CATEGORY_NODES = "nodes"
    CATEGORY_MODELS = "models"
    CATEGORY_AGENTS = "agents"
    CATEGORY_TEMPLATES = "templates"
    CATEGORY_ENTITIES = "entities"
    CATEGORY_REVIEWS = "reviews"
    CATEGORY_CONSOLE = "console"
    INDEX_ML_PIPELINES = _pipeline_mappings.INDEX_PIPELINES
    INDEX_MODELS = _models_mappings.INDEX_MODELS
    INDEX_ML_TEMPLATES = _templates_mappings.INDEX_TEMPLATES
    INDEX_REVIEWS = "reviews-0001"

    #: Collections projection (fed by the collections index worker off DynamoDB
    #: Streams). The ``collections`` FGAC category / ``collections-*`` pattern is
    #: registered in ``DataPlaneStack``.
    INDEX_COLLECTIONS = "collections-0001"
    COLLECTIONS_INDEX_TEMPLATE = "collections-template"

    #: Explicit mapping for the collections projection. ``dynamic: False`` on
    #: purpose: the worker projects a known field set, and a dynamically mapped
    #: index silently maps whatever a future field happens to look like — which
    #: is how a keyword filter starts missing documents.
    #:
    #: ``shared_with_users`` / ``shared_with_teams`` are deliberately NOT
    #: projected: they are the access-control list, and the API never returns
    #: them either. Only the flattened ``shared_with`` nested array is indexed,
    #: which is what a "shared with me" query needs.
    COLLECTIONS_TEMPLATE_BODY: dict = {
        "index_patterns": ["collections-*"],
        "template": {
            "settings": {
                "number_of_shards": 1,
                "number_of_replicas": 1,
                "index.refresh_interval": "1s",
                "index.mapping.nested_fields.limit": 50,
            },
            "mappings": {
                "dynamic": False,
                "properties": {
                    "collection_id": {"type": "keyword"},
                    "tenant_id": {"type": "keyword"},
                    "name": {
                        "type": "text",
                        "fields": {
                            "keyword": {"type": "keyword", "ignore_above": 256},
                            "suggest": {"type": "completion"},
                        },
                    },
                    "description": {"type": "text"},
                    "collection_type_id": {"type": "keyword"},
                    # Ownership is user XOR team; both are filterable.
                    "owner_id": {"type": "keyword"},
                    "owner_team_id": {"type": "keyword"},
                    "parent_collection_id": {"type": "keyword"},
                    # Denormalized ancestor path — enables subtree queries
                    # without a recursive walk.
                    "ancestor_ids": {"type": "keyword"},
                    "membership_type": {"type": "keyword"},
                    "asset_count": {"type": "integer"},
                    "sub_collection_count": {"type": "integer"},
                    "status": {"type": "keyword"},
                    "tags": {"type": "keyword"},
                    "cover_image_asset_id": {"type": "keyword"},
                    "color": {"type": "keyword"},
                    "schema_id": {"type": "keyword"},
                    # Type-specific metadata: stored and queryable, but not
                    # dynamically mapped field-by-field.
                    "metadata": {"type": "object", "enabled": True},
                    #: Denormalised read authorization. Every principal that may read
                    #: this collection through a grant that CANNOT expire: the owner, the
                    #: owning team, and every share with no ``expiresAt``. Prefixed
                    #: (``user:`` / ``team:``) so a team id can never be matched by a
                    #: user id that happens to be equal.
                    #:
                    #: This is what keeps the read query cheap: the common case is one
                    #: ``terms`` filter instead of a nested query per share kind. It is
                    #: maintained by the index worker from the same record the ACL lives
                    #: on, so it cannot drift from the source of truth without the
                    #: document being rewritten.
                    #:
                    #: Time-bounded shares are deliberately NOT in here — a flat list
                    #: cannot express "until". Those stay in ``sharedWith`` and are
                    #: matched with an expiry range, because a principal that has to
                    #: disappear at a wall-clock time cannot be denormalised without a
                    #: re-index at that instant, and a stale entry would be a leak.
                    "readable_by": {"type": "keyword"},
                    #: True when at least one grant carries an ``expiresAt``. Lets the
                    #: query skip the nested clause entirely for the overwhelming
                    #: majority of collections, which have no expiring shares at all.
                    "has_expiring_shares": {"type": "boolean"},
                    "sharedWith": {
                        "type": "nested",
                        "properties": {
                            "principalId": {"type": "keyword"},
                            "principalType": {"type": "keyword"},
                            "permission": {"type": "keyword"},
                            "expiresAt": {"type": "date"},
                        },
                    },
                    "creation_context": {
                        "properties": {
                            "source": {"type": "keyword"},
                            "pipeline_id": {"type": "keyword"},
                            "pipeline_name": {
                                "type": "text",
                                "fields": {"keyword": {"type": "keyword"}},
                            },
                            "execution_id": {"type": "keyword"},
                            "node_id": {"type": "keyword"},
                        }
                    },
                    "created_at": {"type": "date"},
                    "created_by": {"type": "keyword"},
                    "updated_at": {"type": "date"},
                    "updated_by": {"type": "keyword"},
                    "deleted_at": {"type": "date"},
                    "scheduled_purge_at": {"type": "date"},
                    "version": {"type": "integer"},
                },
            },
        },
    }

    REVIEWS_INDEX_TEMPLATE = "reviews-template"
    PIPELINES_INDEX_TEMPLATE = _pipeline_mappings.TEMPLATE_PIPELINES
    PIPELINES_TEMPLATE_BODY: dict = _pipeline_mappings.index_template_body(
        _pipeline_mappings.INDEX_PIPELINES, _pipeline_mappings.PIPELINES_MAPPING
    )
    PIPELINES_INDEX_BODY: dict = _pipeline_mappings.PIPELINES_MAPPING
    PLAYBACK_STATE_INDEX = _playback_mappings.STATE_INDEX
    PLAYBACK_STATE_WRITE_ALIAS = _playback_mappings.STATE_WRITE_ALIAS
    PLAYBACK_STATE_READ_ALIAS = _playback_mappings.STATE_READ_ALIAS
    PLAYBACK_STATE_TEMPLATE = _playback_mappings.STATE_TEMPLATE
    PLAYBACK_STATE_PATTERN = _playback_mappings.STATE_PATTERN
    PLAYBACK_EVENTS_WRITE_ALIAS = _playback_mappings.EVENTS_WRITE_ALIAS
    PLAYBACK_EVENTS_READ_ALIAS = _playback_mappings.EVENTS_READ_ALIAS
    PLAYBACK_EVENTS_INITIAL_INDEX = _playback_mappings.EVENTS_INITIAL_INDEX
    PLAYBACK_EVENTS_TEMPLATE = _playback_mappings.EVENTS_TEMPLATE
    PLAYBACK_EVENTS_ISM_POLICY = _playback_mappings.EVENTS_ISM_POLICY
    PLAYBACK_EVENTS_PATTERN = _playback_mappings.EVENTS_PATTERN
    PLAYBACK_STATE_TEMPLATE_BODY: dict = _playback_mappings.index_template_body(
        [_playback_mappings.STATE_PATTERN], _playback_mappings.STATE_MAPPING
    )
    PLAYBACK_EVENTS_TEMPLATE_BODY: dict = _playback_mappings.index_template_body(
        [_playback_mappings.EVENTS_PATTERN], _playback_mappings.EVENTS_MAPPING
    )
    PLAYBACK_EVENTS_ISM_POLICY_BODY: dict = _playback_mappings.EVENTS_ISM_POLICY_BODY
    AGENT_COST_INITIAL_INDEX = _agents_cost_mappings.COST_INITIAL_INDEX
    AGENT_COST_PATTERN = _agents_cost_mappings.COST_PATTERN
    AGENT_COST_WRITE_ALIAS = _agents_cost_mappings.COST_WRITE_ALIAS
    AGENT_COST_READ_ALIAS = _agents_cost_mappings.COST_READ_ALIAS
    AGENT_COST_TEMPLATE = _agents_cost_mappings.COST_TEMPLATE
    AGENT_COST_ISM_POLICY = _agents_cost_mappings.COST_ISM_POLICY
    AGENT_COST_TEMPLATE_BODY: dict = _agents_cost_mappings.cost_index_template_body()

    @staticmethod
    def agent_cost_ism_policy_body(*, hot_days: int, total_days: int) -> dict:
        """ISM body for the cost stream, with config-supplied durations.

        Raises ``ValueError`` when ``total_days <= hot_days`` — the warm state
        would have no window to exist in. Enforced in ``cost_ism_policy_body``,
        the one place that consumes both values, so every caller is covered.
        """
        # Explicitly typed: cold/cost mappings are loaded by file path, so mypy
        # sees the module as untyped and the return as Any.
        body: dict = _agents_cost_mappings.cost_ism_policy_body(
            hot_days=hot_days, total_days=total_days
        )
        return body

    # Model invocations fast tier. Unlike the cost stream above, its durable
    # counterpart is written CONTINUOUSLY from the same DynamoDB stream rather than
    # at TTL expiry, so the Iceberg row exists long before an index here ages out.
    MODEL_INVOCATIONS_INITIAL_INDEX = _models_invocations_mappings.INVOCATIONS_INITIAL_INDEX
    MODEL_INVOCATIONS_PATTERN = _models_invocations_mappings.INVOCATIONS_PATTERN
    MODEL_INVOCATIONS_WRITE_ALIAS = _models_invocations_mappings.INVOCATIONS_WRITE_ALIAS
    MODEL_INVOCATIONS_READ_ALIAS = _models_invocations_mappings.INVOCATIONS_READ_ALIAS
    MODEL_INVOCATIONS_TEMPLATE = _models_invocations_mappings.INVOCATIONS_TEMPLATE
    MODEL_INVOCATIONS_ISM_POLICY = _models_invocations_mappings.INVOCATIONS_ISM_POLICY
    MODEL_INVOCATIONS_TEMPLATE_BODY: dict = (
        _models_invocations_mappings.invocations_index_template_body()
    )

    @staticmethod
    def model_invocations_ism_policy_body(*, hot_days: int, total_days: int) -> dict:
        """ISM body for the invocations stream, with config-supplied durations.

        Raises ``ValueError`` when ``total_days <= hot_days``, for the same reason
        the cost stream does: the warm state would have no window to exist in.
        """
        body: dict = _models_invocations_mappings.invocations_ism_policy_body(
            hot_days=hot_days, total_days=total_days
        )
        return body

    # --- Agent invocations -------------------------------------------------
    #
    # A stream of its own, not a shard of the models one. Per-domain indexes are the
    # owner's directive, and sharing would also make one domain's write volume determine
    # the other's rollover point — so a busy Models day would age out Agents history.
    AGENT_INVOCATIONS_INITIAL_INDEX = _agents_invocations_mappings.INVOCATIONS_INITIAL_INDEX
    AGENT_INVOCATIONS_PATTERN = _agents_invocations_mappings.INVOCATIONS_PATTERN
    AGENT_INVOCATIONS_WRITE_ALIAS = _agents_invocations_mappings.INVOCATIONS_WRITE_ALIAS
    AGENT_INVOCATIONS_READ_ALIAS = _agents_invocations_mappings.INVOCATIONS_READ_ALIAS
    AGENT_INVOCATIONS_TEMPLATE = _agents_invocations_mappings.INVOCATIONS_TEMPLATE
    AGENT_INVOCATIONS_ISM_POLICY = _agents_invocations_mappings.INVOCATIONS_ISM_POLICY
    AGENT_INVOCATIONS_TEMPLATE_BODY: dict = (
        _agents_invocations_mappings.invocations_index_template_body()
    )

    @staticmethod
    def agent_invocations_ism_policy_body(*, hot_days: int, total_days: int) -> dict:
        """ISM body for the agent invocations stream, with config-supplied durations."""
        body: dict = _agents_invocations_mappings.invocations_ism_policy_body(
            hot_days=hot_days, total_days=total_days
        )
        return body

    MODELS_INDEX_TEMPLATE = _models_mappings.TEMPLATE_MODELS
    MODELS_TEMPLATE_BODY: dict = _models_mappings.index_template_body(
        _models_mappings.INDEX_MODELS, _models_mappings.MODELS_MAPPING
    )
    MODELS_INDEX_BODY: dict = _models_mappings.MODELS_MAPPING
    TEMPLATES_INDEX_TEMPLATE = _templates_mappings.TEMPLATE_TEMPLATES
    TEMPLATES_TEMPLATE_BODY: dict = _templates_mappings.index_template_body(
        _templates_mappings.INDEX_TEMPLATES, _templates_mappings.TEMPLATES_MAPPING
    )
    TEMPLATES_INDEX_BODY: dict = _templates_mappings.TEMPLATES_MAPPING
    DYNAMIC_KEYWORD_PATTERN = "*-keyword-*"
    #: `DYNAMIC_VECTOR_PATTERN = "*-vector-*"` was here and is REMOVED (vector plane
    #: step 1.7). The vector plane owns its own FGAC category (`Vectors.CATEGORY_VECTORS`,
    #: `vec-osm-*`), and `search` now gets read-only on `vec-osm-*-read` instead. Leaving
    #: the old pattern on `search` would keep granting the query-serving role
    #: `create_index` + `manage` on every index whose name happens to contain
    #: "-vector-", which is the least-privilege hole splitting the categories closed.
    DYNAMIC_INDEX_WRITE_ACTIONS = ["create_index", "manage", "write", "read"]
    DEFAULT_DYNAMO_RETENTION_DAYS = 90
    ACTIVITY_LOGS_ISM_POLICY = "activity-logs-policy"
    ACTIVITY_LOGS_TEMPLATE = "activity-logs-template"
    ACTIVITY_LOGS_WRITE_ALIAS = "activity-logs-write"
    ACTIVITY_LOGS_READ_ALIAS = "activity-logs-read"
    ACTIVITY_LOGS_INITIAL_INDEX = "activity-logs-000001"
    ACTIVITY_LOGS_INDEX_PATTERN = "activity-logs-*"
    AUDIT_LOGS_ISM_POLICY = "audit-logs-policy"
    AUDIT_LOGS_TEMPLATE = "audit-logs-template"
    AUDIT_LOGS_WRITE_ALIAS = "audit-logs-write"
    AUDIT_LOGS_READ_ALIAS = "audit-logs-read"
    AUDIT_LOGS_INITIAL_INDEX = "audit-logs-000001"
    AUDIT_LOGS_INDEX_PATTERN = "audit-logs-*"
    #: Detail-type the audit indexing worker publishes on a fine-grained-access
    #: denial (``FgacDenial`` in ``backend/src/audit/domain/events.py``). The audit
    #: capture rule excludes it so it cannot feed the queue its publisher reads.
    EVENT_TYPE_FGAC_DENIAL = "FgacDenial"
    ENV_AUDIT_LOGS_WRITE_ALIAS = "AUDIT_LOGS_WRITE_ALIAS"
    ENV_AUDIT_LOGS_READ_ALIAS = "AUDIT_LOGS_READ_ALIAS"
    ENV_ACTIVITY_LOGS_WRITE_ALIAS = "ACTIVITY_LOGS_WRITE_ALIAS"
    ENV_ACTIVITY_LOGS_READ_ALIAS = "ACTIVITY_LOGS_READ_ALIAS"
    ACTIVITY_LOGS_ISM_POLICY_BODY: dict = {
        "policy": {
            "description": "Manages activity-logs rollover, read-only transition, and deletion",
            "default_state": "hot",
            "states": [
                {
                    "name": "hot",
                    "actions": [
                        {
                            "rollover": {
                                "min_index_age": "90d",
                                "min_size": "50gb",
                                "min_doc_count": 100_000_000,
                            }
                        }
                    ],
                    "transitions": [
                        {
                            "state_name": "read_only",
                            "conditions": {"min_index_age": "90d"},
                        }
                    ],
                },
                {
                    "name": "read_only",
                    "actions": [
                        {"read_only": {}},
                        {"force_merge": {"max_num_segments": 1}},
                    ],
                    "transitions": [
                        {
                            "state_name": "delete",
                            "conditions": {"min_index_age": "180d"},
                        }
                    ],
                },
                {
                    "name": "delete",
                    "actions": [{"delete": {}}],
                    "transitions": [],
                },
            ],
            "ism_template": [{"index_patterns": ["activity-logs-*"], "priority": 100}],
        }
    }
    #: Default days an audit-logs index stays hot (writable) before it rolls over.
    AUDIT_LOGS_DEFAULT_HOT_DAYS = 90
    #: Default index age at which an audit-logs index is deleted. Per-environment
    #: override: ``audit.index_retention_days`` in ``deploy-config.yaml``.
    AUDIT_LOGS_DEFAULT_TOTAL_DAYS = 180
    #: Default lifetime of an audit record in DynamoDB (its TTL), in days.
    AUDIT_RECORD_DEFAULT_RETENTION_DAYS = 90

    @staticmethod
    def audit_logs_ism_policy_body(*, hot_days: int, total_days: int) -> dict:
        """Rollover and retention for the searchable audit stream.

        A function because audit retention is a per-deployment compliance choice,
        configured as ``audit.index_hot_days`` / ``audit.index_retention_days``.
        Both are ``min_index_age``, so retention is measured from an index's
        creation: the oldest events in an index that rolled early on size are kept
        slightly longer than ``total_days``, never less. ISM snapshots a policy onto
        an index when it starts managing it, so a change applies from the next index.

        Raises ``ValueError`` when ``total_days <= hot_days``: the index being
        written to would be deleted.
        """
        if total_days <= hot_days:
            raise ValueError(
                f"audit index retention ({total_days}d) must exceed its hot phase ({hot_days}d)"
            )
        return {
            "policy": {
                "description": "Manages audit-logs rollover, read-only transition, and deletion",
                "default_state": "hot",
                "states": [
                    {
                        "name": "hot",
                        "actions": [
                            {
                                "rollover": {
                                    "min_index_age": f"{hot_days}d",
                                    "min_size": "50gb",
                                    "min_doc_count": 100_000_000,
                                }
                            }
                        ],
                        "transitions": [
                            {
                                "state_name": "read_only",
                                "conditions": {"min_index_age": f"{hot_days}d"},
                            }
                        ],
                    },
                    {
                        "name": "read_only",
                        "actions": [
                            {"read_only": {}},
                            {"force_merge": {"max_num_segments": 1}},
                        ],
                        "transitions": [
                            {
                                "state_name": "delete",
                                "conditions": {"min_index_age": f"{total_days}d"},
                            }
                        ],
                    },
                    {
                        "name": "delete",
                        "actions": [{"delete": {}}],
                        "transitions": [],
                    },
                ],
                "ism_template": [{"index_patterns": ["audit-logs-*"], "priority": 100}],
            }
        }

    ACTIVITY_LOGS_TEMPLATE_BODY: dict = {
        "index_patterns": ["activity-logs-*"],
        "template": {
            "settings": {
                "number_of_shards": 1,
                "number_of_replicas": 1,
                "index.plugins.index_state_management.rollover_alias": "activity-logs-write",
                "index.codec": "zstd_no_dict",
                "index.refresh_interval": "30s",
            },
            "mappings": {
                "dynamic": "strict",
                "properties": {
                    "event_id": {"type": "keyword"},
                    "tenant_id": {"type": "keyword"},
                    "actor_id": {"type": "keyword"},
                    "actor_type": {"type": "keyword"},
                    "action_type": {"type": "keyword"},
                    "resource_id": {"type": "keyword"},
                    "resource_type": {"type": "keyword"},
                    "source": {"type": "keyword"},
                    "detail_type": {"type": "keyword"},
                    "outcome": {"type": "keyword"},
                    "description": {"type": "text"},
                    # Every event type's payload, minus the fields promoted above. Not
                    # mapped field by field: dynamically mapped, the field count became
                    # the union of every detail shape and crossed the 1,000-field limit,
                    # after which every event carrying a new key was rejected with 400
                    # and cycled through the retry queue. Kept in `_source`; nothing
                    # filters on a `metadata.*` path. Same decision as audit-logs `detail`.
                    "metadata": {"type": "object", "dynamic": False},
                    "timestamp": {"type": "date"},
                    "ingested_at": {"type": "date"},
                    "ip_address": {"type": "ip"},
                    "user_agent": {"type": "text"},
                },
            },
            # Carry the READ alias onto every rollover-minted index — see the
            # matching note on AUDIT_LOGS_TEMPLATE_BODY below. Read-alias-only:
            # ISM owns `activity-logs-write` via `rollover_alias`; declaring the
            # write alias here would break rollover with two write indices.
            "aliases": {
                "activity-logs-read": {},
            },
        },
        "priority": 200,
        "composed_of": [],
    }
    AUDIT_LOGS_TEMPLATE_BODY: dict = {
        "index_patterns": ["audit-logs-*"],
        "template": {
            "settings": {
                "number_of_shards": 1,
                "number_of_replicas": 1,
                "index.plugins.index_state_management.rollover_alias": "audit-logs-write",
                "index.codec": "zstd_no_dict",
                "index.refresh_interval": "30s",
            },
            "mappings": {
                "dynamic": "strict",
                "properties": {
                    "event_id": {"type": "keyword"},
                    "tenant_id": {"type": "keyword"},
                    "source": {"type": "keyword"},
                    "detail_type": {"type": "keyword"},
                    # `dynamic: False`, not True: `detail` is every event type's raw
                    # payload, and dynamically mapping it made the index's field count
                    # the UNION of every detail shape ever published. It crossed
                    # OpenSearch's 1,000-field limit on a test deployment when schema
                    # `BlockVersionPublished` events (249 distinct paths each) arrived,
                    # and from then on EVERY event carrying a not-yet-mapped path was
                    # rejected with 400 "Limit of total fields [1000] has been
                    # exceeded" and cycled through the retry queue.
                    #
                    # Nothing queries `detail.*` here: both read gateways filter on the
                    # top-level fields below (performed_by/severity are promoted for
                    # exactly that reason), and the single-event read comes from the
                    # DynamoDB record. With `dynamic: False` the payload is kept whole
                    # in `_source` and simply not indexed field by field. `dynamic` is
                    # an updatable mapping parameter, so the provisioner's per-deploy
                    # put_mapping converges a live write index without a rollover.
                    "detail": {"type": "object", "dynamic": False},
                    # Promoted OUT of `detail` to the top level by the index worker
                    # so the audit query gateway can filter on them (actor +
                    # severity). They MUST be declared here: the mapping is
                    # `dynamic: strict`, so an undeclared top-level field does not
                    # get ignored — OpenSearch rejects the whole document with 400
                    # and the audit trail loses exactly the events that carry an
                    # actor, which is every security-relevant one.
                    "performed_by": {"type": "keyword"},
                    "severity": {"type": "keyword"},
                    "timestamp": {"type": "date"},
                    "ingested_at": {"type": "date"},
                    "source_region": {"type": "keyword"},
                    "source_account_id": {"type": "keyword"},
                },
            },
            # Carry the READ alias onto every index minted from this template,
            # including rollover targets. Without this block a rollover (manual
            # or ISM-driven) leaves the read alias on the OLD index: the write
            # alias moves to `audit-logs-000002` but `audit-logs-read` stays on
            # `-000001`, so every event written after the rollover is invisible
            # to the audit query gateway (search_gateway.py searches the READ
            # alias only). A plain read alias legitimately fans out across all
            # generations; reads then span old + new.
            #
            # ONLY the read alias belongs here. Do NOT add `audit-logs-write`:
            # ISM owns the write alias via the `rollover_alias` setting above,
            # and a template that stamped `{"is_write_index": true}` onto every
            # new index would give the stream two write indices and break
            # rollover outright. The initial index's write alias is set once, in
            # create_rollover_index (provisioner/indices.py).
            "aliases": {
                "audit-logs-read": {},
            },
        },
        "priority": 200,
        "composed_of": [],
    }
    SEARCH_TELEMETRY_ISM_POLICY = "search-telemetry-policy"
    SEARCH_TELEMETRY_TEMPLATE = "search-telemetry-template"
    SEARCH_TELEMETRY_WRITE_ALIAS = "search-telemetry-write"
    SEARCH_TELEMETRY_READ_ALIAS = "search-telemetry-read"
    SEARCH_TELEMETRY_INITIAL_INDEX = "search-telemetry-000001"
    SEARCH_TELEMETRY_INDEX_PATTERN = _SEARCH_TELEMETRY_INDEX_PATTERN
    ENV_SEARCH_TELEMETRY_WRITE_ALIAS = "SEARCH_TELEMETRY_WRITE_ALIAS"
    #: Default days in the ISM hot state before the telemetry stream rolls over.
    #:
    #: Paired with the total below: a one-year window wants LARGER indices, not merely more of
    #: them, so the hot phase grows with the retention rather than staying at the 30d a
    #: three-month window used.
    SEARCH_TELEMETRY_DEFAULT_HOT_DAYS = 90
    #: Default index age at which a telemetry index is deleted.
    #:
    #: **One year, because this stream is training data for this deployment, not only a
    #: quality-measurement window.** That is an explicit owner decision (2026-08-29) and it
    #: reverses the earlier default of 90d, so the reasoning for both is worth keeping:
    #:
    #: - As a *measurement* window, short is better and 90d was deliberately shorter than
    #:   audit-logs' 180d. An implicit relevance judgement describes a corpus, a ranking
    #:   configuration and a search-profile revision that age out, so grading against
    #:   six-month-old clicks argues about a system that no longer exists.
    #: - As *fine-tuning* data the trade inverts: a ranking model wants a long, dense history,
    #:   and the window can only be widened BEFORE the data ages out. ISM snapshots its policy
    #:   onto an index when it begins managing it, so raising this later does not resurrect what
    #:   an earlier index already deleted. That asymmetry is why the decision was taken up front.
    #:
    #: Consequence to be aware of: telemetry now outlives audit-logs (180d). That is intentional
    #: and is no longer the invariant it was — see `TestSearchTelemetryStream` for the assertion
    #: that replaced it. Storage is one impression per search plus one document per click.
    #:
    #: **Still a DEFAULT, not a policy.** Per-environment override remains
    #: ``search_telemetry.retention_total_days`` in ``deploy-config.yaml``, so an environment that
    #: only wants a measurement window can shorten it without editing code.
    SEARCH_TELEMETRY_DEFAULT_TOTAL_DAYS = 365

    @staticmethod
    def search_telemetry_ism_policy_body(
        hot_days: int = SEARCH_TELEMETRY_DEFAULT_HOT_DAYS,
        total_days: int = SEARCH_TELEMETRY_DEFAULT_TOTAL_DAYS,
    ) -> dict:
        """Rollover + retention for the query → impression → click stream.

        A FUNCTION rather than a constant because retention is a per-environment decision. The
        defaults keep a telemetry stream a quality-measurement window; a deployment fine-tuning a
        ranking model on this data wants a much longer one, and that is a config edit rather than
        a fork.

        ``hot_days`` is when the index rolls; ``total_days`` is when it is deleted. Both are
        expressed as ``min_index_age``, so the retention floor is ``total_days`` from an index's
        CREATION — not from an event's timestamp. An index that rolled early on size therefore
        holds its oldest events slightly longer than ``total_days``, never less.

        It rolls on volume more eagerly than the audit stream: an impression per search is a far
        higher write rate than an audit event per privileged action, and one enormous shard is
        what makes a later reindex or export impossible.
        """
        return {
            "policy": {
                "description": (
                    "Manages search-telemetry rollover and deletion "
                    f"(PLAN.md Phase 0; delete at {total_days}d)"
                ),
                "default_state": "hot",
                "states": [
                    {
                        "name": "hot",
                        "actions": [
                            {
                                "rollover": {
                                    "min_index_age": f"{hot_days}d",
                                    "min_size": "20gb",
                                    "min_doc_count": 50_000_000,
                                }
                            }
                        ],
                        "transitions": [
                            {
                                "state_name": "read_only",
                                "conditions": {"min_index_age": f"{hot_days}d"},
                            }
                        ],
                    },
                    {
                        "name": "read_only",
                        "actions": [
                            {"read_only": {}},
                            {"force_merge": {"max_num_segments": 1}},
                        ],
                        "transitions": [
                            {
                                "state_name": "delete",
                                "conditions": {"min_index_age": f"{total_days}d"},
                            }
                        ],
                    },
                    {"name": "delete", "actions": [{"delete": {}}], "transitions": []},
                ],
                "ism_template": [
                    {"index_patterns": [_SEARCH_TELEMETRY_INDEX_PATTERN], "priority": 100}
                ],
            }
        }

    #: The default-retention policy body, for callers with no environment config to consult.
    #: Every deploy path goes through :meth:`search_telemetry_ism_policy_body` with the
    #: environment's configured values; this exists so a test or a tool can reference the
    #: shipped default without re-deriving it.
    SEARCH_TELEMETRY_ISM_POLICY_BODY: dict = search_telemetry_ism_policy_body.__func__()  # type: ignore[attr-defined]
    #: The query → impression → click document (search PLAN.md).
    #:
    #: `dynamic: strict`, like audit-logs, and for the reason recorded there: an undeclared
    #: top-level field is not ignored, it makes OpenSearch reject the whole document with a 400.
    #: On a telemetry stream that fails silently — the write is fire-and-forget — so the events
    #: that carry a new field are exactly the ones that vanish.
    #:
    #: **The stage summary is declared field by field rather than as a `dynamic: true` blob.**
    #: The full `searchPlan` is large and evolves per revision; letting it map dynamically would
    #: grow the field count without bound on the one index whose write rate is highest. These are
    #: the summary axes Phase 0 names — channels hit, fusion strategy, rerank applied, diversity
    #: suppressions — plus the degradation kinds, which is what tells a poor result from a
    #: degraded one when the data is finally read.
    SEARCH_TELEMETRY_TEMPLATE_BODY: dict = {
        "index_patterns": [SEARCH_TELEMETRY_INDEX_PATTERN],
        "template": {
            "settings": {
                "number_of_shards": 1,
                "number_of_replicas": 1,
                "index.plugins.index_state_management.rollover_alias": (
                    SEARCH_TELEMETRY_WRITE_ALIAS
                ),
                "index.codec": "zstd_no_dict",
                # Telemetry is written and read in bulk analysis, never read back to serve a
                # request, so there is nothing waiting on a 1s refresh.
                "index.refresh_interval": "30s",
            },
            "mappings": {
                "dynamic": "strict",
                "properties": {
                    "event_id": {"type": "keyword"},
                    "tenant_id": {"type": "keyword"},
                    "user_id": {"type": "keyword"},
                    # `impression` | `click`. The join axis is `impression_id`, minted by the
                    # CLIENT so a click is recordable even if the impression write is still in
                    # flight or failed — a server-issued id would make the click depend on it.
                    "kind": {"type": "keyword"},
                    "impression_id": {"type": "keyword"},
                    "occurred_at": {"type": "date"},
                    "ingested_at": {"type": "date"},
                    # --- Reformulation (search PLAN.md Phase 0's last collection gap) ---
                    #
                    # "Search effectiveness — lower reformulation is better" needs consecutive
                    # queries linked into a chain. These three are what make that chain readable
                    # without inferring it from timestamps, which cannot distinguish two users
                    # searching at once from one user rephrasing.
                    #
                    # `search_session_id` is minted per browser TAB (sessionStorage), so it
                    # survives a reload. It carries no tenant, so an analysis MUST group by
                    # `(tenant_id, search_session_id)` — which it already must for everything
                    # else. A tenant switch inside one tab therefore continues the id, which is
                    # why `query_sequence` is for ORDERING and not for counting: count the
                    # documents in a chain instead.
                    "search_session_id": {"type": "keyword"},
                    "query_sequence": {"type": "integer"},
                    # The preceding query in the chain, stored on the document rather than left
                    # to a self-join. Same argument as the flattened stage summary above: this is
                    # the highest-write-rate index in the product, and a self-join over a time
                    # series to recover the ONE pair that reformulation is about costs far more
                    # than a keyword field. `text` too, because classifying a reformulation
                    # (narrowing, widening, respelling) reads the words.
                    "previous_query": {
                        "type": "text",
                        "fields": {"keyword": {"type": "keyword", "ignore_above": 256}},
                    },
                    # `text` AND `keyword`: grading needs to read the query, and aggregating
                    # "top zero-result queries" needs to group on it exactly.
                    "query": {
                        "type": "text",
                        "fields": {"keyword": {"type": "keyword", "ignore_above": 256}},
                    },
                    "profile_id": {"type": "keyword"},
                    "profile_revision": {"type": "integer"},
                    "search_mode": {"type": "keyword"},
                    "semantic_requested": {"type": "boolean"},
                    "semantic_applied": {"type": "boolean"},
                    "sort_field": {"type": "keyword"},
                    "sort_order": {"type": "keyword"},
                    "pagination_regime": {"type": "keyword"},
                    "filter_field_ids": {"type": "keyword"},
                    "channels_dispatched": {"type": "keyword"},
                    "channels_skipped": {"type": "keyword"},
                    "fusion_strategy": {"type": "keyword"},
                    # --- Routing (search plan Phase 4 R3) ---
                    # Which weights ordered the page and what the intent router did, so routing
                    # modes can be compared from impressions. `channel_weights` is stored, not
                    # indexed: its keys are tenant channel ids, and dynamic keys in a strict,
                    # high-write index would be a mapping explosion.
                    "routing_mode": {"type": "keyword"},
                    "weight_source": {"type": "keyword"},
                    "channel_weights": {"type": "object", "enabled": False},
                    "router_outcome": {"type": "keyword"},
                    "router_skip_reason": {"type": "keyword"},
                    "router_latency_ms": {"type": "integer"},
                    "rerank_applied": {"type": "boolean"},
                    "diversity_suppressed": {"type": "integer"},
                    "degradation_kinds": {"type": "keyword"},
                    "matched_documents": {"type": "long"},
                    # --- Scope (search plan) ---
                    #
                    # What the page searched (`assets` | `entities` | `all`), where that came
                    # from (`query` | `url` | `profile` | `unavailable`), how this search was
                    # reached (`new` | `edit` | `refine` | `replay` | `profile-change`), and
                    # whether the client had to drop result rows of a kind its rail does not
                    # render. Recorded so the scope fixes can be judged on deployed behaviour.
                    "scope": {"type": "keyword"},
                    "scope_source": {"type": "keyword"},
                    "transition_origin": {"type": "keyword"},
                    "rail_rows_removed": {"type": "integer"},
                    # Impression only. `nested` rather than `object`: the whole point of Phase 0
                    # is that a click is joinable to a POSITION, and a flat object array would
                    # cross-match doc_id from one row with position from another.
                    "rows": {
                        "type": "nested",
                        "properties": {
                            "doc_id": {"type": "keyword"},
                            "position": {"type": "integer"},
                            "document_kind": {"type": "keyword"},
                        },
                    },
                    "row_count": {"type": "integer"},
                    # Click only.
                    "doc_id": {"type": "keyword"},
                    "position": {"type": "integer"},
                    "document_kind": {"type": "keyword"},
                },
            },
        },
        "priority": 200,
        "composed_of": [],
    }
    REVIEWS_TEMPLATE_BODY: dict = {
        "index_patterns": ["reviews-*"],
        "template": {
            "settings": {
                "number_of_shards": 1,
                "number_of_replicas": 1,
                "index.refresh_interval": "1s",
            },
            "mappings": {
                "dynamic": False,
                "properties": {
                    "id": {"type": "keyword"},
                    "tenant_id": {"type": "keyword"},
                    # Free-text searchable title with a keyword sub-field for
                    # exact match / sort.
                    "title": {
                        "type": "text",
                        "fields": {"keyword": {"type": "keyword", "ignore_above": 256}},
                    },
                    "type_id": {"type": "keyword"},
                    "mode": {"type": "keyword"},
                    "status": {"type": "keyword"},
                    # Priority split: ordinal (P0..P3) sorts correctly as a
                    # keyword; label is for display/filter facets.
                    "priority_ordinal": {"type": "keyword"},
                    "priority_label": {"type": "keyword"},
                    "due_at": {"type": "date"},
                    "is_overdue": {"type": "boolean"},
                    "requested_by": {"type": "keyword"},
                    "created_by_type": {"type": "keyword"},
                    "queue_id": {"type": "keyword"},
                    "assignees": {"type": "keyword"},
                    "unassigned": {"type": "boolean"},
                    "claim_user_id": {"type": "keyword"},
                    "mentioned_users": {"type": "keyword"},
                    "asset_ids": {"type": "keyword"},
                    "revision_cycle": {"type": "integer"},
                    "created_at": {"type": "date"},
                    "updated_at": {"type": "date"},
                    "decided_by": {"type": "keyword"},
                    "decision": {"type": "keyword"},
                    # SLA-breach reassignment flag — filterable chip facet.
                    "needs_staffing": {"type": "boolean"},
                    # Reviewer instructions — free-text searchable.
                    "instructions": {"type": "text"},
                    # EXT-1 segment projection.
                    "has_segments": {"type": "boolean"},
                    "segment_labels": {"type": "keyword"},
                    # person-faces the identity.proposal kind (identity queue filter).
                    "proposal_kind": {"type": "keyword"},
                    "purpose": {"type": "keyword"},
                    # The identity.proposal payload, for rendering the queue: stored only.
                    "identity_proposal": {"type": "object", "enabled": False},
                    # Per-segment decision map: stored for rendering, not queried.
                    "segment_states": {"type": "object", "enabled": False},
                },
            },
        },
        "priority": 200,
        "composed_of": [],
    }
    # ── Entity Activity (change history; plan 2026-11-14) ───────────────
    #: One document per entity Activity row, written only by the Activity relay and
    #: read only by the Entity Service. Deliberately NOT under ``entities-*``: the
    #: search service's FGAC category reads that pattern, and Activity must only be
    #: readable through the Entity Service, which applies per-kind permissions.
    INDEX_ENTITY_ACTIVITY = "entity-activity-0001"
    #: Stable aliases over the concrete revision: the relay and purge write the WRITE
    #: alias, the API and the projection verifier read the READ alias, so a new index
    #: revision is swapped in by repointing the aliases with no code change. Both match
    #: ``ENTITY_ACTIVITY_INDEX_PATTERN``, so the existing IAM and FGAC grants cover them.
    ENTITY_ACTIVITY_READ_ALIAS = "entity-activity-read"
    ENTITY_ACTIVITY_WRITE_ALIAS = "entity-activity-write"
    ENTITY_ACTIVITY_INDEX_PATTERN = "entity-activity-*"
    ENTITY_ACTIVITY_INDEX_TEMPLATE = "entity-activity-template"
    ENTITY_ACTIVITY_TEMPLATE_BODY: dict = {
        "index_patterns": ["entity-activity-*"],
        "template": {
            "settings": {
                "number_of_shards": 1,
                "number_of_replicas": 1,
                "index.refresh_interval": "1s",
            },
            "mappings": {
                "dynamic": False,
                "properties": {
                    "tenantId": {"type": "keyword"},
                    "entityId": {"type": "keyword"},
                    "activityId": {"type": "keyword"},
                    "operationId": {"type": "keyword"},
                    "kind": {"type": "keyword"},
                    "role": {"type": "keyword"},
                    "occurredAt": {"type": "date", "format": "strict_date_optional_time_nanos"},
                    "actorType": {"type": "keyword"},
                    "actor": {
                        "properties": {"type": {"type": "keyword"}, "id": {"type": "keyword"}}
                    },
                    "coreVersion": {"type": "integer"},
                    "fromVersion": {"type": "integer"},
                    "toVersion": {"type": "integer"},
                    "changedFields": {"type": "keyword"},
                    "namespace": {"type": "keyword"},
                    "batchId": {"type": "keyword"},
                    "batchSequence": {"type": "integer"},
                    "runId": {"type": "keyword"},
                    "relatedIds": {"type": "keyword"},
                    # Rendered, never queried.
                    "related": {"type": "object", "enabled": False},
                    "details": {"type": "object", "enabled": False},
                    "provenance": {"type": "object", "enabled": False},
                },
            },
        },
        "priority": 200,
        "composed_of": [],
    }

    # ── Entity vectors (semantic entity search) ─────────────────────────────
    #: Entity name/description/alias embeddings for ``GET /entities/search/semantic``.
    #: They lived on the Neptune Analytics ``Entity`` vertex; Neptune Database has no
    #: vector index, so they are an OpenSearch k-NN projection written by the
    #: entity embedding worker. One document per entity, id ``{tenant_id}:{entity_id}``.
    #:
    #: Named under ``entities-*`` on purpose: the ``entities`` FGAC category and the
    #: entity API's IAM grant already cover that pattern, so no new privilege is
    #: minted for the index.
    INDEX_ENTITY_VECTORS = "entities-vectors-0001"
    ENTITY_VECTORS_INDEX_TEMPLATE = "entities-vectors-template"

    #: Bedrock model and output width. Titan Text Embeddings V2 returns 1024
    #: dimensions by default (256/512/1024 are accepted); the old graph code expected
    #: 1536, which is the G1 model's width, so every V2 embedding was rejected. The
    #: dimension is fixed at index creation, so the worker and the query both request
    #: it explicitly rather than relying on the model default.
    ENTITY_EMBEDDING_MODEL_ID = "amazon.titan-embed-text-v2:0"
    ENTITY_EMBEDDING_DIMENSION = 1024
    #: The worker asks Titan for normalized vectors, so cosine and inner product
    #: rank identically; cosine is declared because it stays correct if that ever
    #: changes.
    ENTITY_EMBEDDING_SPACE_TYPE = "cosinesimil"

    ENTITY_VECTORS_TEMPLATE_BODY: dict = {
        "index_patterns": ["entities-vectors-*"],
        "template": {
            "settings": {
                # Everything under ``index.knn`` and the vector mapping is
                # creation-time-only: a change needs a new ``entities-vectors-NNNN``.
                "index": {
                    "knn": True,
                    "knn.algo_param.ef_search": 512,
                    "number_of_shards": 1,
                    "number_of_replicas": 1,
                    "refresh_interval": "1s",
                },
            },
            "mappings": {
                # Closed schema: an undeclared field is a bug and the write fails.
                "dynamic": "strict",
                "properties": {
                    "entity_id": {"type": "keyword"},
                    "tenant_id": {"type": "keyword"},
                    "entity_type_id": {"type": "keyword"},
                    "name": {"type": "keyword", "ignore_above": 512},
                    "lifecycle_state": {"type": "keyword"},
                    "model_id": {"type": "keyword"},
                    # sha256 of model + width + input text; lets the worker skip
                    # Bedrock when an update did not change the embedded text.
                    "text_hash": {"type": "keyword", "index": False},
                    "embedded_at": {"type": "date"},
                    "embedding": {
                        "type": "knn_vector",
                        "dimension": ENTITY_EMBEDDING_DIMENSION,
                        "method": {
                            "name": "hnsw",
                            "engine": "faiss",
                            "space_type": ENTITY_EMBEDDING_SPACE_TYPE,
                            "parameters": {"m": 16, "ef_construction": 256},
                        },
                    },
                },
            },
        },
        # Above the generic ``entities-*`` template (100); composable templates do
        # not merge, so without this the generic, non-k-NN mapping would win.
        "priority": 200,
        "composed_of": [],
    }


#: The audit-logs policy at the shipped defaults. Kept as a constant for callers
#: and tests that compare against the default policy.
OpenSearch.AUDIT_LOGS_ISM_POLICY_BODY = OpenSearch.audit_logs_ism_policy_body(
    hot_days=OpenSearch.AUDIT_LOGS_DEFAULT_HOT_DAYS,
    total_days=OpenSearch.AUDIT_LOGS_DEFAULT_TOTAL_DAYS,
)

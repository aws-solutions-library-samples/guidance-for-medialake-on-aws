"""Shared test fixtures for entities tests."""

import importlib
import importlib.util
import os
import sys
from unittest.mock import MagicMock

import pytest

# Add the entities domain root to sys.path so that absolute intra-package
# imports resolve correctly in tests.
_ENTITIES_ROOT = os.path.join(os.path.dirname(__file__), "..", "..", "src", "entities")
_ENTITIES_ROOT = os.path.normpath(_ENTITIES_ROOT)
if _ENTITIES_ROOT not in sys.path:
    sys.path.insert(0, _ENTITIES_ROOT)

# Also add backend/src/entities/api/ so that ``from handler import app`` and
# ``from routes import ...`` and ``from models import ...`` inside route
# modules resolve — in Lambda the API root IS the handler code root, so
# bare imports work natively.
_ENTITIES_API_ROOT = os.path.join(_ENTITIES_ROOT, "api")
if _ENTITIES_API_ROOT not in sys.path:
    sys.path.insert(0, _ENTITIES_API_ROOT)

# Ensure neptune_client layer is importable (Lambda layer dependency)
if importlib.util.find_spec("neptune_client") is None:
    _neptune_layer = os.path.normpath(
        os.path.join(
            os.path.dirname(__file__), "..", "..", "..", "layers", "neptune-client", "python"
        )
    )
    if _neptune_layer not in sys.path:
        sys.path.insert(0, _neptune_layer)

# Default env vars needed by worker / API modules when they load.
os.environ.setdefault("ENVIRONMENT", "dev")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "entities")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "entities")
os.environ.setdefault(
    "NEPTUNE_ENDPOINT", "ml2-test-neptune.cluster-test.us-east-1.neptune.amazonaws.com"
)
os.environ.setdefault("NEPTUNE_PORT", "8182")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")


def _alias_api_modules() -> None:
    """Alias bare ``handler``/``routes``/``models`` to their ``api.*`` names.

    Route modules do ``from handler import app`` and ``from routes import ...``,
    which in Lambda resolve to top-level modules because the API root is the
    handler code root. In tests, however, files do ``import api.handler`` and
    ``@patch("api.routes.get_entity_graph._gateway")``, which Python resolves
    as ``api.handler``, ``api.routes.get_entity_graph``, etc.

    Without explicit aliasing, the route modules end up registering against a
    *different* ``APIGatewayRestResolver`` instance than the one the test
    invokes, and every request returns 404. We pre-load the bare module names
    once and alias them into the ``api.*`` namespace so that both import
    paths resolve to the same module objects.
    """
    # Pre-load the bare top-level modules first; this triggers route
    # registration on the bare handler's ``app``.
    bare_handler = importlib.import_module("handler")
    bare_models = importlib.import_module("models")
    bare_routes = importlib.import_module("routes")
    bare_get = importlib.import_module("routes.get_entity_graph")
    bare_semantic = importlib.import_module("routes.search_entities_semantic")
    bare_provenance = importlib.import_module("routes.provenance")
    bare_lineage_traverse = importlib.import_module("routes.lineage_traverse")

    # Alias them under ``api.*`` so test code that imports ``api.handler``
    # or patches ``api.routes.get_entity_graph._gateway`` reaches the same
    # module objects (and therefore the same ``app`` and ``_gateway``).
    api_pkg = importlib.import_module("api")
    sys.modules.setdefault("api.handler", bare_handler)
    sys.modules.setdefault("api.models", bare_models)
    sys.modules.setdefault("api.routes", bare_routes)
    sys.modules.setdefault("api.routes.get_entity_graph", bare_get)
    sys.modules.setdefault("api.routes.search_entities_semantic", bare_semantic)
    sys.modules.setdefault("api.routes.provenance", bare_provenance)
    sys.modules.setdefault("api.routes.lineage_traverse", bare_lineage_traverse)
    api_pkg.handler = bare_handler
    api_pkg.models = bare_models
    api_pkg.routes = bare_routes
    bare_routes.get_entity_graph = bare_get
    bare_routes.search_entities_semantic = bare_semantic
    bare_routes.provenance = bare_provenance
    bare_routes.lineage_traverse = bare_lineage_traverse


# Alias modules eagerly at conftest load time so test-file module-level
# imports (``import api.handler``) see the unified module set.
_alias_api_modules()


@pytest.fixture
def lambda_context():
    """Create a mock Lambda context for handler invocations."""
    ctx = MagicMock()
    ctx.function_name = "test-graph-sync-worker"
    ctx.memory_limit_in_mb = 1024
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:test"
    ctx.aws_request_id = "test-request-id"
    ctx.get_remaining_time_in_millis.return_value = 300000
    return ctx


@pytest.fixture(autouse=True)
def _reset_service_url_cache():
    """Clear ``shared_utilities.service_urls``' memoized base URL around every test.

    ``get_base_url()`` resolves ``PLATFORM_API_BASE_URL`` ONCE and caches it for the life of
    the container, which is right in a Lambda and wrong in a test process: the first test to
    touch it would pin the value for every test after, so a suite that sets the variable per
    case would read whichever case ran first. Reset on the way in AND out so a test that sets
    it cannot leak into one that asserts the unconfigured behaviour.

    Autouse and in the domain's conftest rather than repeated per file, because the gateways
    that read it are spread across ``infra/`` and ``workers/`` and the failure it prevents is
    order-dependent — the kind that passes alone and fails in the suite.
    """
    try:
        from shared_utilities import service_urls
    except ImportError:  # pragma: no cover - layer absent in a narrow unit run
        yield
        return
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


@pytest.fixture(autouse=True)
def _cursor_signing_key(monkeypatch):
    """A fixed cursor-signing key, so list routes sign cursors without Secrets Manager.

    ``tests/entities/infra/test_cursors.py`` exercises the real key loading.
    """
    try:
        from infra import cursors
    except ImportError:  # pragma: no cover - suites that never import the entities infra
        return
    monkeypatch.setattr(cursors, "_keys", lambda: [b"test-cursor-key"])


class FakeClusterIndex:
    """An in-memory S3 Vectors cluster index: cosine, tenant-filtered."""

    def __init__(self) -> None:
        self.vectors: dict[str, dict] = {}
        self.calls: list[tuple] = []

    @staticmethod
    def _cos(a, b) -> float:
        import math

        na = math.sqrt(sum(x * x for x in a)) or 1.0
        nb = math.sqrt(sum(x * x for x in b)) or 1.0
        return sum(x * y for x, y in zip(a, b, strict=False)) / (na * nb)

    def put_vectors(self, *, vectorBucketName, indexName, vectors):  # noqa: N803
        self.calls.append(("put", indexName, tuple(v["key"] for v in vectors)))
        for vector in vectors:
            self.vectors[vector["key"]] = vector
        return {}

    def delete_vectors(self, *, vectorBucketName, indexName, keys):  # noqa: N803
        self.calls.append(("delete", indexName, tuple(keys)))
        for key in keys:
            self.vectors.pop(key, None)
        return {}

    def query_vectors(self, *, vectorBucketName, indexName, queryVector, topK, filter, **_):  # noqa: N803, A002
        self.calls.append(("query", indexName))
        hits = [
            {"key": key, "metadata": v["metadata"],
             "distance": 1.0 - self._cos(queryVector["float32"], v["data"]["float32"])}
            for key, v in self.vectors.items()
            if v["metadata"].get("tenant_id") == filter.get("tenant_id")
        ]  # fmt: skip
        hits.sort(key=lambda h: h["distance"])
        return {"vectors": hits[:topK]}

    def list_vectors(self, **_kwargs):
        return {"vectors": [{"key": k, "metadata": v["metadata"]} for k, v in self.vectors.items()]}


class _NullVoiceRegistry:
    """A voice registry with no rows, for suites that exercise the voice paths only."""

    def person_clusters(self, *_a, **_k):
        return []

    def members(self, *_a, **_k):
        return []

    def contributions(self, *_a, **_k):
        return []

    def asset_pointers(self, *_a, **_k):
        return []

    def clusters(self, *_a, **_k):
        return iter(())

    def delete_prefixes(self, *_a, **_k):
        return 0

    def get_cluster(self, *_a, **_k):
        return None

    def __getattr__(self, _name):
        return lambda *_a, **_k: None


@pytest.fixture(autouse=True)
def _voice_registry_isolation(monkeypatch):
    """No test reaches a real voice registry or cluster index by accident.

    The lifecycle (detach, erasure, purge, merge) now also walks the registry. A
    suite that tests alone gets an empty registry; a suite that tests the registry asks
    for :func:`voice_registry`, which replaces this with moto-backed rows.
    """
    try:
        from infra import voice_cluster_vectors, voice_lifecycle
    except ImportError:  # pragma: no cover - suites that never import the entities infra
        yield None
        return
    index = FakeClusterIndex()
    monkeypatch.setattr(voice_cluster_vectors, "_client", index)
    monkeypatch.setattr(voice_lifecycle, "_registry_repo", _NullVoiceRegistry())
    if not os.environ.get("S3_VECTOR_BUCKET_NAME"):
        monkeypatch.setenv("S3_VECTOR_BUCKET_NAME", "test-vector-bucket")
    yield index


@pytest.fixture()
def voice_registry(monkeypatch, _voice_registry_isolation):
    """The voice registry on moto DynamoDB, with the in-memory cluster index.

    Yields ``(repo, index)``. Every boto3 cache the registry, the entity repository and
    the Activity writer keep is reset, so each test gets its own tables.
    """
    from moto import mock_aws

    from tests._support.entity_tables import create_entity_tables

    with mock_aws():
        from infra import (
            entity_writes,
            identity_proposals_repository,
            identity_repository,
            proposal_outbox,
            repositories,
            voice_lifecycle,
            voice_registry_repository,
        )

        monkeypatch.setattr(proposal_outbox, "_resource", None)
        monkeypatch.setattr(identity_proposals_repository, "_resource", None)
        monkeypatch.setattr(voice_registry_repository, "_resource", None)
        monkeypatch.setattr(voice_registry_repository, "_plain_client", None)
        monkeypatch.setattr(identity_repository, "_resource", None)
        monkeypatch.setattr(identity_repository, "_dynamodb_client", None)
        monkeypatch.setattr(repositories, "_dynamodb_resource", None)
        monkeypatch.setattr(repositories, "_dynamodb_client", None)
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        create_entity_tables(monkeypatch)
        repo = voice_registry_repository.VoiceRegistryRepository()
        monkeypatch.setattr(voice_lifecycle, "_registry_repo", repo)
        yield repo, _voice_registry_isolation


class FakeFaceRekognition:
    """An in-memory registry collection (person-faces): crop keys map to people.

    ``person_of_crop`` decides which "person" a crop shows; a search answers every stored
    vector of the same person at ``similarity`` (default 99) and others at 50.
    """

    def __init__(self) -> None:
        self.faces: dict[str, dict[str, str]] = {}
        self.person_of_crop: dict[str, str] = {}
        self.similarity = 99.0
        self.deleted: list[str] = []
        self._n = 0

    def _person(self, key: str) -> str:
        stored = key.rsplit("/", 1)[-1].removesuffix(".jpg")
        if stored in self.faces:
            # A registry crop (tenants/{t}/face-clusters/{G}/{faceId}.jpg).
            return self.faces[stored]["person"]
        return self.person_of_crop.get(key, key.rsplit("/", 1)[0])

    def index_cluster_face(self, collection_id: str, *, bucket: str, key: str, cluster_id: str):
        from infra.rekognition import FaceIndexResult

        self._n += 1
        face_id = f"face-{self._n}"
        self.faces[face_id] = {"person": self._person(key), "cluster": cluster_id}
        return FaceIndexResult(face_id=face_id, face_model_version="7.0", bounding_box={})

    def search_faces(
        self, collection_id: str, *, bucket: str, key: str, max_faces: int, threshold: float
    ):
        person = self._person(key)
        hits = [
            {"face_id": fid, "similarity": self.similarity if row["person"] == person else 50.0}
            for fid, row in self.faces.items()
        ]
        return sorted(
            (h for h in hits if h["similarity"] >= threshold), key=lambda h: -h["similarity"]
        )[:max_faces]

    def compare_faces(self, *, bucket: str, source_key: str, target_key: str) -> float:
        return self.similarity if self._person(source_key) == self._person(target_key) else 0.0

    def delete_faces(self, collection_id: str, face_ids: list[str]) -> list[str]:
        gone = [f for f in face_ids if self.faces.pop(f, None) is not None]
        self.deleted.extend(gone)
        return gone

    def create_collection(self, collection_id: str):
        return {
            "face_model_version": "7.0",
            "arn": f"arn:aws:rekognition:::collection/{collection_id}",
        }

    def delete_collection(self, collection_id: str) -> bool:
        return True

    def list_collection_faces(self, collection_id: str):
        return [{"face_id": f, "external_image_id": r["cluster"]} for f, r in self.faces.items()]


@pytest.fixture()
def face_registry(voice_registry, monkeypatch):
    """The face-cluster registry on moto DynamoDB with :class:`FakeFaceRekognition`.

    Yields ``(repo, rekognition)``. S3 copies and deletes of registry crops are no-ops.
    """
    from infra import face_cluster_provisioner, face_lifecycle, face_registry_ops
    from infra import face_registry_repository as frr

    monkeypatch.setattr(frr, "_resource", None)
    monkeypatch.setattr(frr, "_plain_client", None)
    monkeypatch.setattr(face_cluster_provisioner, "_resource", None)
    monkeypatch.setenv("RESOURCE_PREFIX", "ml2")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("DERIVED_BUCKET", "derived")
    rekognition = FakeFaceRekognition()
    monkeypatch.setattr(face_registry_ops, "_rekognition", rekognition)
    monkeypatch.setattr(face_cluster_provisioner, "_rekognition", rekognition)
    s3 = MagicMock()
    # An empty, untruncated listing: a bare MagicMock page reads as truncated forever, so
    # the tenant purge's crop-prefix walk would never end.
    s3.list_objects_v2.return_value = {"Contents": [], "IsTruncated": False}
    monkeypatch.setattr(face_registry_ops, "_s3", lambda: s3)
    repo = frr.FaceRegistryRepository()
    monkeypatch.setattr(face_lifecycle, "_repo", repo)
    yield repo, rekognition

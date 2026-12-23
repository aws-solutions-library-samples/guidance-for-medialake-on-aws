"""Tests for the scaffolded example content under ``extensions/templates/``.

every example manifest conforms to the
TemplatePackage / StandaloneResource source schemas and validates against the
exported JSON Schema; the package references (never embeds) four resources; the
declared edge set is exactly pipeline->{prompt, schema} + prompt->schema and is
acyclic; the Slack node integration requirement carries all four fields; and the
example package publishes cleanly via the publisher (moto).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import boto3
import jsonschema
import pytest
import yaml
from moto import mock_aws

from tests._support.node_manifests import make_release

_BACKEND = Path(__file__).resolve().parents[2]
_REPO = Path(__file__).resolve().parents[3]
_EXT = _REPO / "extensions" / "templates"
_SCHEMA_FILE = _REPO / "docs" / "api" / "templates-manifests.schema.json"


def _latest_version_dir(parent: Path) -> Path:
    """The highest SemVer-named subdirectory of ``parent``.

    Resolved rather than hardcoded: pinning a literal version here made this file
    fail every time the example package shipped a fix (``1.2.0`` → ``1.3.0`` →
    ``1.3.1``), which is noise that says nothing about the code under test. The
    assertions below are about the CURRENT example package, so that is what it
    should load.
    """
    versions = [p for p in parent.iterdir() if p.is_dir() and (p / "manifest.yaml").is_file()]
    assert versions, f"no versioned manifest directories under {parent}"
    return max(versions, key=lambda p: tuple(int(n) for n in p.name.split(".")))


_PACKAGE = _latest_version_dir(_EXT / "packages" / "sports-review-suite") / "manifest.yaml"
_PACKAGE_VERSION = _PACKAGE.parent.name

_src = str(_BACKEND / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.dependency_graph import Edge, find_cycle, topological_order
from templates.domain.manifests import (
    StandaloneResourceSource,
    TemplatePackageSource,
    decode_resource_body,
    parse_source_manifest,
)
from tests.shipped_templates import package_resource_manifests, resource_dir

TABLE_NAME = "test-templates-table"
BUCKET = "test-artifacts-bucket"


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def _manifest_paths() -> list[Path]:
    return sorted(_EXT.rglob("manifest.yaml"))


def _resource_manifests() -> list[Path]:
    return sorted((_EXT / "resources").rglob("manifest.yaml"))


def _package() -> TemplatePackageSource:
    pkg = parse_source_manifest(_load(_PACKAGE))
    assert isinstance(pkg, TemplatePackageSource)
    return pkg


def _package_edges(pkg: TemplatePackageSource) -> list[tuple[str, str, str]]:
    return [
        (resource.logical_id, dep.target, dep.type)
        for resource in pkg.spec.resources
        for dep in resource.dependencies
    ]


# ---------------------------------------------------------------------------
# Manifest conformance
# ---------------------------------------------------------------------------


class TestManifestConformance:
    @pytest.fixture(scope="class")
    def schema(self) -> dict:
        return json.loads(_SCHEMA_FILE.read_text())

    def test_example_content_exists(self) -> None:
        paths = _manifest_paths()
        resources = _resource_manifests()
        packages = sorted((_EXT / "packages").rglob("manifest.yaml"))
        # Structural invariant (not a brittle census — default pipelines and
        # template versions are added routinely): every manifest is either a
        # package or a standalone resource, and the required examples are present.
        assert len(paths) == len(packages) + len(resources)
        assert _PACKAGE in packages
        package_ids = {p.parent.parent.name for p in packages}
        assert "starter-skill-pack" in package_ids
        resource_ids = {p.parent.parent.name for p in resources}
        assert {
            "default-video-pipeline",
            "default-image-pipeline",
            "product-shot-enrichment",
            "skill-asset-triage",
        } <= resource_ids

    @pytest.mark.parametrize("path", _manifest_paths(), ids=lambda p: str(p.relative_to(_EXT)))
    def test_manifest_validates(self, path: Path, schema: dict) -> None:
        data = _load(path)
        # Pydantic source-model validation (discriminated on ``kind``)
        parse_source_manifest(data)
        # Exported JSON Schema validation (used by source-repo CI)
        jsonschema.validate(instance=data, schema=schema)

    def test_every_resource_kind_is_represented(self) -> None:
        kinds = [_load(p)["metadata"]["kind"] for p in _resource_manifests()]
        # Every kind stays represented (exact counts grow as default pipelines /
        # versions are added — set membership is the invariant). ``skill`` joined
        # with the starter skill pack; ``entity-view`` with the seeded
        # Default Entity Pages.
        assert set(kinds) == {"agent", "pipeline", "prompt", "schema", "skill", "entity-view"}

    def test_the_shipped_kinds_are_exactly_the_closed_kind_set(self) -> None:
        """The stronger version of the assertion above: a kind that exists in the
        enum but ships no content is a destination nothing exercises, and a kind
        that ships content without being in the enum cannot be planned at all.

        ``node`` is the one deliberate absence — nodes are built and published by
        their own build stack, not authored under ``extensions/templates/``.
        """
        from templates.domain.manifests import ResourceKind

        shipped = {_load(p)["metadata"]["kind"] for p in _resource_manifests()}
        assert shipped <= {k.value for k in ResourceKind}
        assert {k.value for k in ResourceKind} - shipped == {"node"}


# ---------------------------------------------------------------------------
# Package shape
# ---------------------------------------------------------------------------


class TestPackageShape:
    def test_references_not_embed(self) -> None:
        pkg = _package()
        assert len(pkg.spec.resources) == 4
        for resource in pkg.spec.resources:
            assert resource.resource_ref  # references by id
            assert not hasattr(resource, "body")  # never embeds a body

    def test_edge_set_is_exact_and_typed(self) -> None:
        edges = _package_edges(_package())
        assert {(f, t) for f, t, _ in edges} == {
            ("pipeline.review.main", "prompt.review.system"),
            ("pipeline.review.main", "schema.review.output"),
            ("prompt.review.system", "schema.review.output"),
        }
        assert all(edge_type == "references" for _, _, edge_type in edges)

    def test_graph_is_acyclic_with_prerequisite_order(self) -> None:
        pkg = _package()
        node_ids = [r.logical_id for r in pkg.spec.resources]
        edges = [Edge(f, t, typ) for f, t, typ in _package_edges(pkg)]
        assert find_cycle(node_ids, edges) == []
        order = topological_order(node_ids, edges)
        # prerequisites first: schema before prompt before pipeline
        assert order.index("schema.review.output") < order.index("prompt.review.system")
        assert order.index("prompt.review.system") < order.index("pipeline.review.main")

    def test_the_package_asks_for_no_integration_bindings(self) -> None:
        """1.3.0 dropped the Slack requirement, which is why this package can import
        unattended.

        1.2.0 declared a REQUIRED Slack binding on a ``slack-message`` node — and no
        Slack node ships in the catalog at all. So the import parked forever waiting
        for a credential to feed a node that could never deploy. Removed rather than
        stubbed: a package should not ask for a credential it has nothing to use with.

        An empty list here is what makes the plan's ``would_park`` false, so the
        submitted job runs straight through to creation with nobody present.
        """
        pkg = _package()
        assert pkg.spec.node_requirements == []


# ---------------------------------------------------------------------------
# End-to-end publish (the example is the import fixture)
# ---------------------------------------------------------------------------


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


class _FakeSearch:
    def __init__(self) -> None:
        self.upserts: list[dict] = []

    def upsert(self, doc: dict) -> None:
        self.upserts.append(doc)


@pytest.fixture
def publisher():
    with mock_aws():
        _create_table()
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)

        import templates.infra.artifact_store as art_mod
        import templates.infra.repositories as repo_mod

        repo_mod._dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        art_mod._s3 = boto3.client("s3", region_name="us-east-1")

        from templates.infra.artifact_store import S3ArtifactStore
        from templates.infra.publisher import Publisher
        from templates.infra.repositories import TemplatesRepository

        repo = TemplatesRepository(TABLE_NAME)
        pub = Publisher(
            repo,
            S3ArtifactStore(BUCKET),
            _FakeSearch(),
            event_publisher=lambda e: None,
            now=lambda: "2026-01-01T00:00:00Z",
        )
        yield pub, repo


#: The one test that publishes the WHOLE shipped catalog through the real publisher,
#: which is the only place every shipped body meets the security scan and the hydration
#: gate before a deployment's seeder does. Its runtime grows with the catalog: about 25 s
#: run alone locally, and past the default 120 s hang guard on a contended CI runner once
#: the library reached ~580 resource versions. The other publish fixtures publish only
#: what their package references (`tests.shipped_templates.package_resource_manifests`).
@pytest.mark.timeout(600)
def test_example_package_publishes_cleanly(publisher) -> None:
    pub, repo = publisher

    available: dict[str, set[str]] = {}
    for manifest_path in _resource_manifests():
        data = _load(manifest_path)
        manifest = parse_source_manifest(data)
        assert isinstance(manifest, StandaloneResourceSource)
        body_path = manifest_path.parent / data["spec"]["body"]["path"]
        pub.publish_standalone_resource(manifest, body_path.read_bytes(), release=make_release())
        # Accumulate, never overwrite: a resource may ship several versions and the
        # publisher resolves a SemVer range across all of them. Overwriting left
        # exactly one candidate per resource, so range resolution was never
        # actually exercised.
        available.setdefault(manifest.metadata.standalone_resource_id, set()).add(
            manifest.spec.declared_version
        )

    release = pub.publish_package(
        _package(), version=_PACKAGE_VERSION, available_resources=available, release=make_release()
    )

    resolved = {r.resource_logical_id: r.resource_version for r in release.resolved_resources}
    # Every entry resolves to the HIGHEST available release matching its declared
    # range. The pipeline writes the namespace the schema's block claims, by name; the
    # agent body creates an agents API `Agent` plus its first `AgentVersion`; the
    # pipeline's analyze-image foundation model is a declared variable.
    assert resolved == {
        "schema.review.output": "1.0.0",
        "prompt.review.system": "1.0.0",
        "agent.review.assistant": "1.0.0",
        "pipeline.review.main": "1.0.0",
    }
    assert release.required_integrations == []
    assert len(repo.list_dependency_edges("sports-review-suite", _PACKAGE_VERSION)) == 3
    assert repo.get_package("sports-review-suite").latest_release_version == _PACKAGE_VERSION


# ---------------------------------------------------------------------------
# The whole point of the package: schema + prompt + pipeline land together
# ---------------------------------------------------------------------------


def test_every_shipped_schema_declares_its_family_and_plane() -> None:
    """What replaces the variant declaration.

    V1's create route was the ONLY record of a schema's scope and grain — ``SchemaCreateRequest``
    carried neither and forbade extras — which is how six of the seven schema types came to import
    mis-filed. V2 has ONE create route and the BODY carries ``scope`` and ``plane``, so the same
    question is now answered where it is read: an undeclared scope defaults to ``asset`` on the
    request model, which for an entity type or a relationship is silently the wrong family.
    """
    schemas = [
        (path, data)
        for path, data in ((p, _load(p)) for p in _resource_manifests())
        if data["metadata"]["kind"] == "schema"
    ]
    assert schemas, "the catalog ships at least one schema-kind resource"

    for path, data in schemas:
        assert data["metadata"].get("variant") is None, (
            f"{path.relative_to(_EXT)} still declares metadata.variant. V2 has one create "
            "route, so a variant selects nothing and `validate_variant_declaration` refuses it."
        )
        body = decode_resource_body(
            (path.parent / data["spec"]["body"]["path"]).read_bytes(),
            data["spec"]["body"]["content_type"],
        )
        assert body.get("scope") in {"asset", "entity", "collection", "relationship"}, (
            f"{path.relative_to(_EXT)} declares scope {body.get('scope')!r}"
        )
        assert body.get("plane") in {"asset", "segment"}, (
            f"{path.relative_to(_EXT)} declares plane {body.get('plane')!r}"
        )


def test_more_than_one_schema_family_is_actually_exercised() -> None:
    """The regression guard, ported. With a hardcoded route every schema was a segment schema;
    the V2 equivalent risk is a catalog where every block is asset-scoped, which would leave the
    scope/plane pairing untested against real manifests.
    """
    families = set()
    for path in _resource_manifests():
        data = _load(path)
        if data["metadata"]["kind"] != "schema":
            continue
        body = decode_resource_body(
            (path.parent / data["spec"]["body"]["path"]).read_bytes(),
            data["spec"]["body"]["content_type"],
        )
        families.add((body.get("scope"), body.get("plane")))
    assert len(families) >= 3, (
        f"every shipped schema is one of {families} — the shipped catalog should exercise the "
        "entity, relationship and segment shapes, or the pairing rules are untested by real "
        "manifests"
    )


def test_an_entity_type_schema_carries_its_family_and_key_policy() -> None:
    """An entity type is the case a hardcoded ``segment-schemas`` route could never serve.

    Under V1 that was because it carries a ``presentation`` block, which the Schema service
    refused (SCHEMA-026) on any asset-scoped sub-collection. Under V2 it is more direct: it is
    ``scope=entity``, and a key policy is only legal on a keyed scope.
    """
    path = resource_dir("review-subject-entity-type", "1.0.0") / "manifest.yaml"
    data = _load(path)
    manifest = parse_source_manifest(data)
    assert isinstance(manifest, StandaloneResourceSource)
    assert manifest.metadata.variant is None

    body = json.loads((path.parent / "body.json").read_text())
    assert body["namespace"] == "entity.review-subject"
    assert body["scope"] == "entity"
    assert body["plane"] == "asset"

    # The key policy names a field the body declares — the Episodic failure, in V2 spelling.
    declared = {f["name"] for f in body["fields"]}
    assert set(body["keyPolicy"]) <= declared, (
        f"keyPolicy {body['keyPolicy']} names fields the body does not declare"
    )
    # Presentation carries the type DEFAULTS a block owns: icon/color plus the
    # entity/collection type-default half (pluralDisplayName, listColumns, facetOrder, and the
    # title, subtitle and thumbnail jobs on fieldDisplay entries) — restored after
    # the V1 retirement's narrow record silently dropped them. Full page
    # COMPOSITION (sections, arrangements, relationship renderers) still
    # belongs to `entity-views`; a schema body carrying any of that is wrong.
    allowed = {
        "icon",
        "color",
        "pluralDisplayName",
        "listColumns",
        "facetOrder",
        "fieldDisplay",
        "unnamedKeys",
    }
    assert set(body.get("presentation") or {}) <= allowed


def _resolved_bodies(pub, repo) -> dict[str, tuple[str, dict]]:
    """Publish the package's resources, then return the package's resolved bodies.

    Returns ``{logical_id: (destination, decoded_body)}`` — the authored document
    each resource would be created from, read back through the same catalog + S3
    path the import engine reads. Every version of each referenced resource is
    published, so resolution sees every candidate; the rest of the catalog is not,
    because :func:`test_example_package_publishes_cleanly` already publishes it once.
    """
    from templates.domain.import_plan import destination_for_kind
    from templates.domain.manifests import decode_resource_body

    available: dict[str, set[str]] = {}
    for manifest_path in package_resource_manifests(_load(_PACKAGE)):
        data = _load(manifest_path)
        manifest = parse_source_manifest(data)
        assert isinstance(manifest, StandaloneResourceSource)
        body_path = manifest_path.parent / data["spec"]["body"]["path"]
        pub.publish_standalone_resource(manifest, body_path.read_bytes(), release=make_release())
        # Accumulate, never overwrite: a resource may ship several versions and the
        # publisher resolves a SemVer range across all of them. Overwriting left
        # exactly one candidate per resource, so range resolution was never
        # actually exercised.
        available.setdefault(manifest.metadata.standalone_resource_id, set()).add(
            manifest.spec.declared_version
        )

    release = pub.publish_package(
        _package(), version=_PACKAGE_VERSION, available_resources=available, release=make_release()
    )

    s3 = boto3.client("s3", region_name="us-east-1")
    out: dict[str, tuple[str, dict]] = {}
    for entry in release.resolved_resources:
        record = repo.get_standalone_release(entry.standalone_resource_id, entry.resource_version)
        raw = s3.get_object(Bucket=BUCKET, Key=record.snapshot_s3_key)["Body"].read()
        out[entry.resource_logical_id] = (
            destination_for_kind(entry.kind),
            decode_resource_body(raw, record.content_type or None),
        )
    return out


def test_the_schema_prompt_and_pipeline_bodies_satisfy_their_real_contracts(publisher) -> None:
    """The package's three service-backed kinds each validate against the owning
    domain's OWN request model — the check that no templates-side fake can make.

    This is the end-to-end claim in the only form a unit suite can hold it: the
    bodies the engine would send are the documents the Schema and Prompts services
    actually accept, addressed at the routes the specs name.
    """
    from prompts.api.models import CreatePromptRequest
    from templates.infra.destinations import DESTINATION_SPECS

    pub, repo = publisher
    bodies = _resolved_bodies(pub, repo)

    # --- schema -----------------------------------------------------------
    #
    # Checked structurally rather than against the owning model, and the reason is the
    # aliasing this suite already documents: V2's `CreateBlockRequest` lives in the route
    # module `schema.api.routes.blocks`, whose bare `domain.*` imports resolve to
    # `templates.domain` here. The full model + semantic check runs where `domain` binds
    # correctly: `backend/tests/schema/test_shipped_block_bodies_are_creatable.py`.
    destination, body = bodies["schema.review.output"]
    assert destination == "schemas"
    assert body["namespace"] == "analysis.sports-review"
    assert (body["scope"], body["plane"]) == ("asset", "asset")
    assert body["isOutputContract"] is True
    # `confidence` arrived in 1.4.1 as an optional field, which is the whole point: the
    # Schema service's breaking-change detection sees an addition and nothing removed or
    # narrowed, so it publishes a new MINOR version rather than forcing a MAJOR that
    # would strand pinned consumers.
    assert {f["name"] for f in body["fields"]} == {
        "summary",
        "rating",
        "highlights",
        "confidence",
        "reviewedBy",
    }
    # The create hop must not receive the version's keys: `CreateBlockRequest` forbids extras.
    assert set(DESTINATION_SPECS["schemas"].seed_body_fields) & set(body) == {"fields"}

    # --- prompt -----------------------------------------------------------
    destination, body = bodies["prompt.review.system"]
    assert destination == "prompts"
    prompt_req = CreatePromptRequest.model_validate(
        {**body, DESTINATION_SPECS["prompts"].name_field: "Review System Prompt"}
    )
    assert prompt_req.name == "Review System Prompt"
    # v3: the body places the image analyze-image supplies as `{{media image}}`, and the
    # output is JSON against the sibling schema block; the derived needs (an image input,
    # a JSON answer) are what the fit check reads to gate the destination.
    assert prompt_req.draft.produces == "json"
    assert "{{media image}}" in prompt_req.draft.body
    assert [v.name for v in prompt_req.draft.variables if v.type == "image"] == ["image"]
    assert prompt_req.draft.output is not None and prompt_req.draft.output.block is not None

    # --- pipeline ---------------------------------------------------------
    # `CreatePipelineRequest` cannot be imported here (its route module uses bare
    # `domain.*` imports that collide with this suite's aliasing), so assert the
    # shape the engine's explicit pipelines branch builds from this body.
    destination, body = bodies["pipeline.review.main"]
    assert destination == "pipelines"
    assert {"nodes", "edges"} <= set(body)


def test_the_pipeline_references_its_prompt_and_leaves_its_own_syntax_alone(
    publisher,
) -> None:
    """Sibling-reference rebinding end to end on the real graph.

    The pipeline points at the prompt by plan logical id, because the real id does not
    exist until the import creates it — a prompt id is a service-minted ULID. It names
    the schema's namespace literally: a namespace is the name the schema's block claims,
    fixed by the schema, and a ref would resolve to the block id, which no block claims
    as a namespace (the write would be refused). The package declares both dependencies,
    which is what puts them on earlier plan levels and so orders both creation and
    activation.

    It simultaneously proves the discriminator: the same body is full of
    ``{{nodes.manual_trigger.output.asset_id}}``, the PIPELINE's own render-time
    syntax, which must survive untouched. An earlier design used dottedness to spot a
    resource reference and would have claimed every one of those.
    """
    from templates.domain.resource_refs import resolve_resource_refs, resource_ref_names

    pub, repo = publisher
    bodies = _resolved_bodies(pub, repo)
    _, pipeline_body = bodies["pipeline.review.main"]

    declared = {r.logical_id for r in _package().spec.resources}
    referenced = resource_ref_names(pipeline_body)
    assert referenced == {"prompt.review.system"}
    assert referenced <= declared

    # Both are created first, because the package says the pipeline references them.
    edges = {(src, dst) for src, dst, _ in _package_edges(_package())}
    assert ("pipeline.review.main", "prompt.review.system") in edges
    assert ("pipeline.review.main", "schema.review.output") in edges

    rebound = resolve_resource_refs(
        pipeline_body,
        {
            "prompt.review.system": "01JQ8ZK3MW9TXVYB2N4P6R8SQD",
            "schema.review.output": "blk-9f1c4e0a-7b21-4d3e-9c8a-2f5b6d0e1a34",
        },
    )
    by_alias = {n["alias"]: n for n in rebound["nodes"]}

    # The prompt id lands in the analyze node's prompt reference.
    assert by_alias["run_review"]["configuration"]["prompt"]["promptId"] == (
        "01JQ8ZK3MW9TXVYB2N4P6R8SQD"
    )
    # The current major's range: an imported prompt is published at the template's
    # version (4.0.0) and carries only the reserved `latest` label, so a `production`
    # label would fail at execution and an older range would not resolve.
    assert by_alias["run_review"]["configuration"]["prompt"]["range"] == "^1"
    assert "alias" not in by_alias["run_review"]["configuration"]["prompt"]

    # The write names the namespace the schema's block claims, never the block's id.
    _, schema_body = bodies["schema.review.output"]
    write_config = by_alias["write_review"]["configuration"]
    assert write_config["namespace"] == schema_body["namespace"] == "analysis.sports-review"
    assert write_config["grain"] == "asset"

    # And the pipeline's own render-time syntax is untouched in both nodes.
    assert by_alias["run_review"]["configuration"]["assetId"] == (
        "{{nodes.manual_trigger.output.asset_id}}"
    )
    assert write_config["assetId"] == "{{nodes.manual_trigger.output.asset_id}}"

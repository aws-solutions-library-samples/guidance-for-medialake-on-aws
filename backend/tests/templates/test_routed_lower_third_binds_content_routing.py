"""The routed lower-third consumer binds to the Content Routing schema at import.

``news-interview-lower-third-routed-pipeline`` starts only once Content Routing has written
its namespace on the asset. The trigger compares ``detail.namespace`` exactly
(``pipelines/domain/trigger_conditions.py``), and the Content Routing Pipeline writes the
namespace as ``{{ref:schema.content.routing}}``, the schema's runtime id (its block id). A
consumer that waited for a placeholder variable nothing wrote installed dormant, so it waits
for the same ref, and News Persona Package carries the schema so the ref resolves within its
own import (adopted when Content Routing Suite already installed it, created otherwise). The
package also carries the Content Routing Pipeline, so it works without the suite. The checks
are about the published OUTCOME:

* the package resolves the routed consumer and the Content Routing schema;
* the import asks for no routing namespace and does not park;
* the schema is planned below the consumer, so its runtime id exists when the consumer is
  created;
* rendered with the schema's block id, the consumer's routing condition names that block
  id, which is exactly what the rendered producer writes, from the suite or from the
  package alone;
* on its own the template cannot resolve the ref (TEMPLATE-004).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from moto import mock_aws

from tests.shipped_templates import package_resource_manifests

_BACKEND = Path(__file__).resolve().parents[2]
_REPO = Path(__file__).resolve().parents[3]
_EXT = _REPO / "extensions" / "templates"

_src = str(_BACKEND / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.body_render import RenderInputs, render_destination_body
from templates.domain.import_plan import build_plan
from templates.domain.manifests import (
    StandaloneResourceSource,
    TemplatePackageSource,
    parse_source_manifest,
)
from templates.domain.resource_refs import (
    UnresolvedResourceReferenceError,
    resolve_resource_refs,
    resource_ref_names,
)
from templates.infra.plan_loader import load_plan_source

TABLE_NAME = "test-templates-table"
BUCKET = "test-artifacts-bucket"

PACKAGE = "news-persona-package"
SUITE = "content-routing-suite"

ROUTED_LOGICAL = "pipeline.news.interview.lower_third_routed"
ROUTED_REF = "news-interview-lower-third-routed-pipeline"
PRODUCER_LOGICAL = "pipeline.content.routing"
PRODUCER_REF = "content-routing-pipeline"
SCHEMA_LOGICAL = "schema.content.routing"
SCHEMA_TOKEN = "{{ref:schema.content.routing}}"
#: The prompts the routed body binds: the two extraction prompts, and the live chain's
#: summary prompt its summary step sends each interview to.
PROMPT_REFS = {
    "prompt.dialogue.extraction",
    "prompt.lower_third.extraction",
    "prompt.interview.summary_live",
}
#: The routed consumer the package resolves. It starts only on the editorial domains in
#: ``lower_third_routed_editorial_domains`` (default ``["news"]``) and checks names with web
#: search.
ROUTED_NEWEST = "1.0.0"
#: The web classification prompt the web search binds.
WEB_REFS = {"prompt.entity.web_classification"}
DOMAINS_VARIABLE = "lower_third_routed_editorial_domains"

#: The Content Routing schema's block id on a test deployment, where setting the routed consumer's
#: namespace to it by hand made the pipeline run end to end.
BLOCK_ID = "blk-11a67036-c752-48e8-8051-0c797a187d40"


def _semver(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in name.split("."))


def _newest_version(parent: Path) -> str:
    versions = [p.name for p in parent.iterdir() if p.is_dir() and (p / "manifest.yaml").is_file()]
    assert versions, f"no versioned manifest directories under {parent}"
    return max(versions, key=_semver)


def _create_table() -> None:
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
    def upsert(self, doc: dict) -> None:  # noqa: ARG002
        return None


def _release_for(version_dir: Path):
    from shared_utilities.release import parse_release_record

    return parse_release_record(yaml.safe_load((version_dir / "release.yaml").read_text()))


@pytest.fixture(scope="module")
def published():
    """Both packages' resources, then both packages, through the real publish gates."""
    newest = {pkg: _newest_version(_EXT / "packages" / pkg) for pkg in (PACKAGE, SUITE)}
    package_data = {
        pkg: yaml.safe_load((_EXT / "packages" / pkg / version / "manifest.yaml").read_text())
        for pkg, version in newest.items()
    }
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
        publisher = Publisher(
            repo,
            S3ArtifactStore(BUCKET),
            _FakeSearch(),
            event_publisher=lambda e: None,
            now=lambda: "2026-01-01T00:00:00Z",
        )

        available: dict[str, set[str]] = {}
        for manifest_path in package_resource_manifests(*package_data.values()):
            data = yaml.safe_load(manifest_path.read_text())
            manifest = parse_source_manifest(data)
            assert isinstance(manifest, StandaloneResourceSource)
            body = (manifest_path.parent / data["spec"]["body"]["path"]).read_bytes()
            publisher.publish_standalone_resource(
                manifest, body, release=_release_for(manifest_path.parent)
            )
            available.setdefault(manifest.metadata.standalone_resource_id, set()).add(
                manifest.spec.declared_version
            )

        releases = {}
        for pkg, version in newest.items():
            package = parse_source_manifest(package_data[pkg])
            assert isinstance(package, TemplatePackageSource)
            releases[pkg] = (
                publisher.publish_package(
                    package,
                    version=version,
                    available_resources=available,
                    release=_release_for(_EXT / "packages" / pkg / version),
                ),
                version,
            )
        yield repo, releases


def _plan(repo, package_id: str, version: str):
    loaded = load_plan_source(
        repo, plane="package", entry_id=package_id, version=version, tenant_id="t-import"
    )
    return build_plan(loaded.source)


def _resolved(release) -> dict[str, str]:
    return {r.resource_logical_id: r.resource_version for r in release.resolved_resources}


def _dir(resource_ref: str, version: str) -> Path:
    return _EXT / "resources" / "pipelines" / resource_ref / version


def _body(resource_ref: str, version: str) -> dict[str, Any]:
    return json.loads((_dir(resource_ref, version) / "body.json").read_text())


def _created_first(plan, logical_id: str) -> set[str]:
    level = {r.resource_logical_id: r.level for r in plan.resources}
    return {lid for lid, lvl in level.items() if lvl < level[logical_id]}


def _render(plan, release, logical_id: str, resource_ref: str) -> dict[str, Any]:
    """The destination payload the import would POST, with the schema's runtime id set to
    BLOCK_ID and every other resource planned below it given a stand-in runtime id."""
    version = _resolved(release)[logical_id]
    directory = _dir(resource_ref, version)
    manifest = yaml.safe_load((directory / "manifest.yaml").read_text())
    declared = [
        {
            "name": v["name"],
            "default": v.get("default"),
            "has_default": "default" in v,
            "substitute_into": v.get("substitute_into"),
        }
        for v in manifest["spec"].get("variables") or []
    ]
    siblings = {lid: f"runtime-{lid}" for lid in _created_first(plan, logical_id)} | {
        SCHEMA_LOGICAL: BLOCK_ID
    }
    return render_destination_body(
        (directory / "body.json").read_bytes(),
        RenderInputs(
            resource_logical_id=logical_id,
            destination="pipelines",
            source_resource_id=resource_ref,
            resolved_version=version,
            content_type="application/json",
            declared_variables=declared,
            sibling_runtime_ids=siblings,
        ),
        expected_checksum=None,
    )


def _routing_condition(nodes: list[dict[str, Any]]) -> dict[str, Any]:
    [trigger] = [n for n in nodes if n["instanceId"] == "n_asset_ready"]
    [routing] = [c for c in trigger["configuration"]["conditions"] if c["id"] == "routing"]
    return routing


def test_the_package_resolves_the_routed_consumer_and_the_routing_schema(published) -> None:
    _repo, releases = published
    release, _ = releases[PACKAGE]
    resolved = _resolved(release)
    assert resolved[ROUTED_LOGICAL] == ROUTED_NEWEST
    assert resolved[SCHEMA_LOGICAL] == "1.0.0"


def test_the_import_asks_for_no_routing_namespace(published) -> None:
    repo, releases = published
    _release, version = releases[PACKAGE]
    plan = _plan(repo, PACKAGE, version)
    names = {v.name for v in plan.variables}
    assert "content_routing_namespace_id" not in names, names
    # The domain filter is asked for, with a default, so it never parks the import.
    assert DOMAINS_VARIABLE in names, names
    assert plan.missing_variables == ()
    assert not plan.would_park


def test_the_routing_schema_is_planned_before_the_routed_consumer(published) -> None:
    repo, releases = published
    release, version = releases[PACKAGE]
    plan = _plan(repo, PACKAGE, version)
    level = {r.resource_logical_id: r.level for r in plan.resources}
    assert level[SCHEMA_LOGICAL] < level[ROUTED_LOGICAL], level

    body = _body(ROUTED_REF, _resolved(release)[ROUTED_LOGICAL])
    refs = resource_ref_names(body)
    assert refs == PROMPT_REFS | {SCHEMA_LOGICAL} | WEB_REFS
    assert refs <= _created_first(plan, ROUTED_LOGICAL)


def test_the_routing_condition_binds_to_the_schema_block_id(published) -> None:
    repo, releases = published
    release, version = releases[PACKAGE]
    payload = _render(_plan(repo, PACKAGE, version), release, ROUTED_LOGICAL, ROUTED_REF)

    routing = _routing_condition(payload["configuration"]["nodes"])
    assert routing["namespace"] == BLOCK_ID
    # Whole-value substitution keeps the list: the trigger starts only on news.
    assert routing["where"] == [{"field": "editorialDomain", "op": "in", "values": ["news"]}]
    text = json.dumps(payload)
    assert "{{ref:" not in text
    assert "${" not in text


def test_the_producer_writes_the_namespace_the_consumer_waits_for(published) -> None:
    """Equal strings are a match: the trigger compares ``detail.namespace`` exactly."""
    repo, releases = published
    suite_release, suite_version = releases[SUITE]
    raw = _body(PRODUCER_REF, _resolved(suite_release)[PRODUCER_LOGICAL])
    writers = [
        n["instanceId"]
        for n in raw["nodes"]
        if (n.get("configuration") or {}).get("namespace") == SCHEMA_TOKEN
    ]
    assert writers, "the Content Routing Pipeline no longer writes the schema's namespace"

    producer = _render(
        _plan(repo, SUITE, suite_version), suite_release, PRODUCER_LOGICAL, PRODUCER_REF
    )
    written = {
        n["instanceId"]: n["configuration"]["namespace"]
        for n in producer["configuration"]["nodes"]
        if n["instanceId"] in writers
    }
    assert written == dict.fromkeys(writers, BLOCK_ID)

    release, version = releases[PACKAGE]
    consumer = _render(_plan(repo, PACKAGE, version), release, ROUTED_LOGICAL, ROUTED_REF)
    awaited = _routing_condition(consumer["configuration"]["nodes"])["namespace"]
    assert set(written.values()) == {awaited}


def test_the_package_alone_carries_the_producer_its_consumer_waits_for(published) -> None:
    """Without Content Routing Suite: the package's own routing pipeline writes the block id
    its consumer waits for, both rendered from the package's one import."""
    repo, releases = published
    release, version = releases[PACKAGE]
    plan = _plan(repo, PACKAGE, version)
    assert _resolved(release)[PRODUCER_LOGICAL]
    level = {r.resource_logical_id: r.level for r in plan.resources}
    assert level[PRODUCER_LOGICAL] < level[ROUTED_LOGICAL], level

    producer = _render(plan, release, PRODUCER_LOGICAL, PRODUCER_REF)
    raw = _body(PRODUCER_REF, _resolved(release)[PRODUCER_LOGICAL])
    writers = {
        n["instanceId"]
        for n in raw["nodes"]
        if (n.get("configuration") or {}).get("namespace") == SCHEMA_TOKEN
    }
    written = {
        n["configuration"]["namespace"]
        for n in producer["configuration"]["nodes"]
        if n["instanceId"] in writers
    }
    consumer = _render(plan, release, ROUTED_LOGICAL, ROUTED_REF)
    awaited = _routing_condition(consumer["configuration"]["nodes"])["namespace"]
    assert written == {awaited} == {BLOCK_ID}


def test_on_its_own_the_routed_template_cannot_resolve_its_ref(published) -> None:
    """A standalone import has created nothing else in its job (TEMPLATE-004)."""
    _repo, releases = published
    release, _ = releases[PACKAGE]
    with pytest.raises(UnresolvedResourceReferenceError) as exc:
        resolve_resource_refs(_body(ROUTED_REF, _resolved(release)[ROUTED_LOGICAL]), {})
    missing = set(exc.value.missing)
    assert SCHEMA_LOGICAL in missing
    assert missing == PROMPT_REFS | {SCHEMA_LOGICAL} | WEB_REFS


def test_only_the_routed_consumer_filters_an_asset_conditions_trigger() -> None:
    """``where`` on an asset-conditions condition filters the start.

    A trigger that ignored it would change behaviour silently, so only the routed
    consumer's newest body is meant to carry one.
    """
    found: set[str] = set()
    pipelines = _EXT / "resources" / "pipelines"
    for resource in sorted(p for p in pipelines.iterdir() if p.is_dir()):
        versions = [p for p in resource.iterdir() if (p / "body.json").is_file()]
        if not versions:
            continue
        newest = max(versions, key=lambda p: _semver(p.name))
        body = json.loads((newest / "body.json").read_text())
        for node in body.get("nodes") or []:
            if node.get("nodeType") != "asset-conditions-trigger":
                continue
            conditions = (node.get("configuration") or {}).get("conditions") or []
            if any("where" in c for c in conditions if isinstance(c, dict)):
                found.add(resource.name)
    assert found == {ROUTED_REF, "news-person-faces-pipeline"}, found

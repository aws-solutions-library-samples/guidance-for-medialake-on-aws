"""The news persona native diarization suite, published the way the seeder publishes.

The standalone ``news-persona-native-diarization-async-pipeline`` binds its prompt as
``{{ref:<logical id>}}``. A ref resolves only against the runtime ids of resources the SAME
import job created (``resolve_resource_refs`` fed by the import task's
``_created_runtime_ids``), so a standalone import of the template fails TEMPLATE-004 even
with the prompt installed. The suite is how the template is installed. The checks are about
the published OUTCOME:

* the suite resolves its pipeline and the Analysis Audio Pipeline to their newest releases;
* the import asks for nothing (display names only, each with a default) and does not park;
* every ref the resolved body makes is satisfied by a resource planned at a LOWER level,
  which is exactly what the import task substitutes at create time;
* the WAV producer is planned before the pipeline that starts on its WAV.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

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

PRODUCER_LOGICAL = "pipeline.audio.analysis"
PRODUCER_REF = "analysis-audio-pipeline"

#: package_id -> (pipeline logical id, pipeline resource id, the prompt logical ids it binds)
SUITES = {
    "news-persona-native-diarization-async-suite": (
        "pipeline.news.persona.native_diarization.async",
        "news-persona-native-diarization-async-pipeline",
        {"prompt.dialogue.extraction"},
    ),
}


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
    """The suite's resources, then the suite, through the real publish gates."""
    newest = {package_id: _newest_version(_EXT / "packages" / package_id) for package_id in SUITES}
    package_data = {
        package_id: yaml.safe_load(
            (_EXT / "packages" / package_id / version / "manifest.yaml").read_text()
        )
        for package_id, version in newest.items()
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
        for package_id, version in newest.items():
            package = parse_source_manifest(package_data[package_id])
            assert isinstance(package, TemplatePackageSource)
            releases[package_id] = (
                publisher.publish_package(
                    package,
                    version=version,
                    available_resources=available,
                    release=_release_for(_EXT / "packages" / package_id / version),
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


def _body(resource_ref: str, version: str) -> dict:
    path = _EXT / "resources" / "pipelines" / resource_ref / version / "body.json"
    return json.loads(path.read_text())


@pytest.mark.parametrize("package_id", sorted(SUITES))
def test_each_suite_resolves_its_pipeline_and_the_wav_producer_to_the_newest(
    published, package_id
) -> None:
    _repo, releases = published
    release, _ = releases[package_id]
    resolved = _resolved(release)
    pipeline_logical, pipeline_ref, _ = SUITES[package_id]
    assert resolved[pipeline_logical] == _newest_version(
        _EXT / "resources" / "pipelines" / pipeline_ref
    )
    assert resolved[PRODUCER_LOGICAL] == _newest_version(
        _EXT / "resources" / "pipelines" / PRODUCER_REF
    )


@pytest.mark.parametrize("package_id", sorted(SUITES))
def test_the_import_asks_for_nothing(published, package_id) -> None:
    repo, releases = published
    _release, version = releases[package_id]
    plan = _plan(repo, package_id, version)
    names = {v.name for v in plan.variables}
    assert names == {"pipeline_name", "analysis_audio_pipeline_name"}, names
    for v in plan.variables:
        assert v.substitute_into == "display_name", v.name
        assert v.has_default and not v.required, v.name
    assert plan.missing_variables == ()
    assert not plan.would_park


@pytest.mark.parametrize("package_id", sorted(SUITES))
def test_every_ref_the_body_makes_is_created_before_the_pipeline(published, package_id) -> None:
    """The import substitutes each ``{{ref:}}`` with the runtime id of a resource this job
    has already created. Resources at a lower plan level are created first, so the refs of
    the RESOLVED body must all name logical ids planned below the pipeline."""
    repo, releases = published
    release, version = releases[package_id]
    plan = _plan(repo, package_id, version)
    level = {r.resource_logical_id: r.level for r in plan.resources}
    pipeline_logical, pipeline_ref, prompts = SUITES[package_id]
    body = _body(pipeline_ref, _resolved(release)[pipeline_logical])

    assert resource_ref_names(body) == prompts
    created_first = {lid for lid, lvl in level.items() if lvl < level[pipeline_logical]}
    assert prompts <= created_first, (prompts, level)
    resolved = resolve_resource_refs(
        body, {lid: f"runtime-{lid}" for lid in created_first}, ref=pipeline_ref
    )
    assert not resource_ref_names(resolved)


@pytest.mark.parametrize("package_id", sorted(SUITES))
def test_on_its_own_the_template_cannot_resolve_its_refs(published, package_id) -> None:
    """Why the suites exist: a standalone import has created nothing else in its job."""
    _repo, releases = published
    release, _ = releases[package_id]
    pipeline_logical, pipeline_ref, prompts = SUITES[package_id]
    with pytest.raises(UnresolvedResourceReferenceError) as exc:
        resolve_resource_refs(_body(pipeline_ref, _resolved(release)[pipeline_logical]), {})
    assert set(exc.value.missing) == prompts


@pytest.mark.parametrize("package_id", sorted(SUITES))
def test_the_wav_producer_is_planned_before_the_pipeline(published, package_id) -> None:
    repo, releases = published
    _release, version = releases[package_id]
    plan = _plan(repo, package_id, version)
    level = {r.resource_logical_id: r.level for r in plan.resources}
    pipeline_logical = SUITES[package_id][0]
    assert level[PRODUCER_LOGICAL] < level[pipeline_logical], level
    pipeline = next(r for r in plan.resources if r.resource_logical_id == pipeline_logical)
    assert PRODUCER_LOGICAL in pipeline.depends_on


def test_each_suite_carries_one_news_persona_pipeline_of_its_own(published) -> None:
    """A suite holding two of these pipelines would share the `pipeline_name` variable, and
    two of the pipelines on one tenant would write two interview graphs per video."""
    _repo, releases = published
    refs = []
    for release, _ in releases.values():
        news = {
            r.standalone_resource_id
            for r in release.resolved_resources
            if r.standalone_resource_id.startswith("news-persona-native-diarization")
        }
        assert len(news) == 1, news
        refs.extend(news)
    assert sorted(refs) == sorted(ref for _, ref, _ in SUITES.values())

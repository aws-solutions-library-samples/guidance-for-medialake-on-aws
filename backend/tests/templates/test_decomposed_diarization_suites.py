"""The three decomposed diarization suites — published the way the seeder publishes.

Three MUTUALLY EXCLUSIVE complete suites (producer only;
producer + interview extraction; producer + interview + lower-third), each carrying the
producer. What an installer gets is decided at publish (range resolution is frozen into
the release), so the assertions are about the published OUTCOME, not the manifest text:

* every suite resolves the producer and the consumer to their newest releases;
* the variable surface is display names ONLY, one per pipeline, distinct across the
  pipelines in a suite — none of the legacy m2cv6 account values;
* an import needs nothing supplied (it does not park);
* the producer is planned at a LOWER level than its consumer (install order), because
  the consumer `depends_on` it.
"""

from __future__ import annotations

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
from templates.infra.plan_loader import load_plan_source

TABLE_NAME = "test-templates-table"
BUCKET = "test-artifacts-bucket"

PRODUCER_LOGICAL = "pipeline.diarization.native"
PRODUCER_REF = "native-diarization-pipeline"

#: The producer's word-alignment batch size and fan-out width. Body variables with
#: defaults, carried by every suite that ships the producer.
ALIGNMENT_VARIABLES = ("alignment_batch_seconds", "alignment_max_concurrency")

#: news-person-faces-pipeline (news-persona-package 5.7.0 on): its frame sampling and
#: fan-out widths, and whether the celebrity vote runs as evidence. Body variables with
#: defaults. faces_editorial_domains went with 1.0.6 (news-persona-package 5.9.0), which
#: starts on the interviews-committed marker alone.
PERSON_FACES_VARIABLES = (
    "frame_fps",
    "extract_window_seconds",
    "extract_concurrency",
    "max_concurrency",
    "face_celebrity_evidence",
)

#: package_id -> (consumer logical id, consumer resource id, expected display-name vars)
#:
#: Every suite also carries the Analysis Audio Pipeline: native diarization starts on the
#: WAV it registers, so a suite without it would never diarize.
SUITES = {
    "native-diarization-suite": (
        None,
        None,
        {"diarization_pipeline_name", "analysis_audio_pipeline_name", *ALIGNMENT_VARIABLES},
    ),
    "news-interview-extraction-suite": (
        "pipeline.news.interview.extraction",
        "news-interview-extraction-pipeline",
        {
            "diarization_pipeline_name",
            "interview_pipeline_name",
            "analysis_audio_pipeline_name",
            *ALIGNMENT_VARIABLES,
        },
    ),
    # One lower-third consumer, the content-routed one, and the Content Routing Pipeline it
    # waits for.
    "news-persona-package": (
        "pipeline.news.interview.lower_third_routed",
        "news-interview-lower-third-routed-pipeline",
        {
            "diarization_pipeline_name",
            "analysis_audio_pipeline_name",
            "content_routing_pipeline_name",
            # Where its interviews go (A/B) and the model of its four model calls.
            "lower_third_interview_lane",
            "lower_third_publish_mode",
            "lower_third_model_id",
            "lower_third_routed_pipeline_name",
            "lower_third_routed_producer_label",
            # Which routed content starts it.
            "lower_third_routed_editorial_domains",
            # Whether each interview and participant gets a summary description.
            "lower_third_interview_summaries",
            # The web classifier's model, the partition's effort and the lane for the rest
            # of the programme.
            "lower_third_classifier_model_id",
            "lower_third_partition_reasoning_effort",
            "lower_third_segment_lane",
            # person-resolution: the queue for pairs of people to compare (empty means
            # the Identity queue).
            "person_merge_review_queue_id",
            *ALIGNMENT_VARIABLES,
            # 5.7.0: the person faces pipeline.
            "person_faces_pipeline_name",
            *PERSON_FACES_VARIABLES,
        },
    ),
}

#: Body variables a suite may declare beside its display names: each has a default that
#: keeps the shipped behaviour, so the import still needs nothing supplied.
AB_LANE_VARIABLES = {
    "lower_third_interview_lane",
    "lower_third_publish_mode",
    "lower_third_producer_label",
    "lower_third_model_id",
    "lower_third_routed_producer_label",
    "lower_third_routed_editorial_domains",
    "lower_third_interview_summaries",
    "lower_third_classifier_model_id",
    "lower_third_partition_reasoning_effort",
    "lower_third_segment_lane",
    "person_merge_review_queue_id",
    *ALIGNMENT_VARIABLES,
    *PERSON_FACES_VARIABLES,
}

LEGACY_M2CV6_VARIABLES = {
    "media2cloud_v6_ingest_bucket_name",
    "media2cloud_v6_proxy_bucket_name",
    "media2cloud_v6_speech_diarization_step_function_name",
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


def _release_for(version_dir):
    """The version directory's own ``release.yaml`` as a ``ReleaseRecord``.

    Every shipped version ships one, so a publish in a test can carry the same provenance
    the real publisher does instead of a stand-in that could drift from the schema.
    """
    from shared_utilities.release import parse_release_record

    return parse_release_record(yaml.safe_load((version_dir / "release.yaml").read_text()))


@pytest.fixture(scope="module")
def published():
    """Every version of the suites' resources, then all three suites, through the real gates.

    Only what the suites reference is published: resolution never reads the rest of the
    catalog, and publishing all of it cost this fixture minutes in CI.
    """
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
            # `release` became required with the release-provenance work (R2/). Read the
            # version directory's OWN release.yaml rather than a synthetic record, so this
            # exercises the provenance the catalog will actually serve.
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
            package_dir = _EXT / "packages" / package_id / version
            releases[package_id] = (
                publisher.publish_package(
                    package,
                    version=version,
                    available_resources=available,
                    release=_release_for(package_dir),
                ),
                version,
            )
        yield repo, releases


def _plan(repo, package_id: str, version: str):
    loaded = load_plan_source(
        repo, plane="package", entry_id=package_id, version=version, tenant_id="t-import"
    )
    return build_plan(loaded.source)


@pytest.mark.parametrize("package_id", sorted(SUITES))
def test_every_suite_resolves_the_producer_contract_version(published, package_id) -> None:
    _repo, releases = published
    release, _ = releases[package_id]
    resolved = {r.resource_logical_id: r.resource_version for r in release.resolved_resources}
    assert resolved[PRODUCER_LOGICAL] == _newest_version(
        _EXT / "resources/pipelines" / PRODUCER_REF
    )


@pytest.mark.parametrize("package_id", sorted(k for k, v in SUITES.items() if v[0]))
def test_consumer_suites_resolve_the_newest_consumer(published, package_id) -> None:
    _repo, releases = published
    release, _ = releases[package_id]
    consumer_logical, consumer_ref, _ = SUITES[package_id]
    resolved = {r.resource_logical_id: r.resource_version for r in release.resolved_resources}
    assert resolved[consumer_logical] == _newest_version(
        _EXT / "resources/pipelines" / consumer_ref
    )


@pytest.mark.parametrize("package_id", sorted(SUITES))
def test_the_variable_surface_is_distinct_display_names_and_nothing_external(
    published, package_id
) -> None:
    repo, releases = published
    _release, version = releases[package_id]
    plan = _plan(repo, package_id, version)

    names = {v.name for v in plan.variables}
    assert names == SUITES[package_id][2], names
    assert not names & LEGACY_M2CV6_VARIABLES
    for v in plan.variables:
        if v.name not in AB_LANE_VARIABLES:
            assert v.substitute_into == "display_name", v.name
        assert v.has_default and not v.required, v.name
    # Nothing to supply: the import does not park.
    assert plan.missing_variables == ()
    assert not plan.would_park


@pytest.mark.parametrize("package_id", sorted(k for k, v in SUITES.items() if v[0]))
def test_the_producer_is_planned_before_its_consumer(published, package_id) -> None:
    """`depends_on` is an ordering edge: the producer's level is strictly lower."""
    repo, releases = published
    _release, version = releases[package_id]
    plan = _plan(repo, package_id, version)
    level = {r.resource_logical_id: r.level for r in plan.resources}
    consumer_logical = SUITES[package_id][0]
    assert level[PRODUCER_LOGICAL] < level[consumer_logical], level
    consumer = next(r for r in plan.resources if r.resource_logical_id == consumer_logical)
    assert PRODUCER_LOGICAL in consumer.depends_on


def test_the_three_suites_all_carry_the_producer_and_no_two_share_a_consumer(published) -> None:
    """Mutually exclusive by construction: each is complete, and picking two would
    instantiate the producer twice (adoption is keyed by package entry).

    Two news consumers: the extraction suite's, and the news-persona-package's one
    lower-third consumer, the content-routed one. The package's third news pipeline, the
    person faces pipeline, consumes the routed consumer's lane, not the producer's; it is
    counted here because it is a ``pipeline.news.`` resource."""
    _repo, releases = published
    consumers = []
    for package_id, (release, _) in releases.items():
        logical_ids = {r.resource_logical_id for r in release.resolved_resources}
        assert PRODUCER_LOGICAL in logical_ids, package_id
        consumers.extend(lid for lid in logical_ids if lid.startswith("pipeline.news."))
    assert len(consumers) == len(set(consumers)) == 3


def test_the_news_persona_package_plans_the_interview_page_after_its_consumer(published) -> None:
    """The page is created in a wave of its own, after the package's last pipeline.

    A page created in the same wave as its entity type's neighbours can be refused with
    ENTITYVIEW-002: the entities domain learns about a new type through a projection, and
    the view's create can land inside that lag. The package carries an ordering-only edge
    from the page to the consumer (the create that runs last).
    """
    repo, releases = published
    _release, version = releases["news-persona-package"]
    plan = _plan(repo, "news-persona-package", version)
    level = {r.resource_logical_id: r.level for r in plan.resources}
    consumer_logical = SUITES["news-persona-package"][0]
    assert level["view.interview"] > level[consumer_logical] > level[PRODUCER_LOGICAL], level
    view = next(r for r in plan.resources if r.resource_logical_id == "view.interview")
    assert consumer_logical in view.depends_on
    # The routed consumer is the only lower-third create.
    assert "pipeline.news.interview.lower_third" not in level, level

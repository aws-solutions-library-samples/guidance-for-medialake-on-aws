"""The platform skills are Agent Skills directories (amendment 2026-11-10).

Each seeded skill is ``bundle/skills/<name>/SKILL.md`` plus optional
``references/``. The bundle reads them with the same parser the API uses, so a
seeded skill obeys the same rules as an authored one. A skill the bundle no
longer carries (collection-management) is listed under ``retiredSkills`` and the
seeder retires it.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SEEDER_DIR = REPO_ROOT / "infra" / "custom_resources" / "platform_seeder"
SKILLS_DIR = SEEDER_DIR / "bundle" / "skills"
for _p in (REPO_ROOT / "backend" / "src" / "agents",):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from domain import skill_md  # noqa: E402


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def bundle():
    return _load("_platform_seed_bundle_skills", SEEDER_DIR / "bundle.py").build_bundle()


def test_every_skill_is_a_valid_skill_md_directory():
    names = sorted(p.name for p in SKILLS_DIR.iterdir() if p.is_dir())
    assert names == [
        "asset-discovery",
        "graph-search",
        "pipeline-authoring",
        "pipeline-troubleshooting",
    ]
    assert not list(SKILLS_DIR.glob("*.md"))
    for name in names:
        parsed = skill_md.parse((SKILLS_DIR / name / "SKILL.md").read_text())
        assert parsed.name == name
        assert "Use when" in parsed.description
        refs = [
            {"path": f"references/{p.name}", "content": p.read_text()}
            for p in sorted((SKILLS_DIR / name / "references").glob("*"))
        ]
        skill_md.check_references(refs)
        for ref in refs:
            assert ref["path"] in parsed.instructions, (name, ref["path"])
        assert skill_md.warnings(parsed.instructions) == []


def test_the_bundle_carries_the_skill_md_fields(bundle):
    skills = {s["skillId"]: s for s in bundle["skills"]}
    assert set(skills) == {
        "asset-discovery",
        "graph-search",
        "pipeline-authoring",
        "pipeline-troubleshooting",
    }
    discovery = skills["asset-discovery"]["version"]
    assert discovery["version"] == "2.4.1"
    assert discovery["description"].startswith("Find and inspect media assets")
    assert discovery["references"][0]["path"] == "references/search-filters.md"
    assert discovery["requestedToolIds"] == [
        "medialake-api___search_assets",
        "medialake-api___get_asset",
        "medialake-api___list_asset_segments",
    ]
    assert discovery["license"] == "Apache-2.0"
    assert bundle["retiredSkills"] == ["collection-management"]
    refs = bundle["interfaceAgent"]["version"]["skillRefs"]
    assert refs == [
        {"skillId": "asset-discovery", "version": "2.4.1"},
        {"skillId": "graph-search", "version": "1.2.1"},
        {"skillId": "pipeline-authoring", "version": "4.3.3"},
        {"skillId": "pipeline-troubleshooting", "version": "1.1.2"},
    ]
    assert bundle["interfaceAgent"]["version"]["version"] == "3.12.0"


def test_an_allowed_tool_outside_the_gateway_spec_is_refused(tmp_path):
    module = _load("_platform_seed_bundle_bad", SEEDER_DIR / "bundle.py")
    import shutil

    copy = tmp_path / "bundle"
    shutil.copytree(SEEDER_DIR / "bundle", copy)
    md = copy / "skills" / "asset-discovery" / "SKILL.md"
    md.write_text(
        md.read_text().replace("medialake-api___get_asset ", "medialake-api___no_such_tool ", 1)
    )
    with pytest.raises(ValueError, match="no_such_tool"):
        module.build_bundle(bundle_dir=copy)


def test_the_troubleshooting_skill_reads_the_runs_records(bundle):
    """The assistant used to guess at a failure; the skill makes it read the step first."""
    skills = {s["skillId"]: s for s in bundle["skills"]}
    version = skills["pipeline-troubleshooting"]["version"]
    assert version["version"] == "1.1.2"
    for tool in (
        "get_run_group",
        "list_execution_steps",
        "get_step_documents",
        "get_step_logs",
        "search_execution_logs",
        "get_execution_snapshot",
        "get_node_version",
    ):
        assert f"medialake-api___{tool}" in version["requestedToolIds"], tool
        assert f"medialake-api___{tool}" in version["instructions"], tool
    assert [r["path"] for r in version["references"]] == ["references/failures.md"]
    text = version["instructions"]
    assert "Never offer a guess" in text
    for step in ("canvas_apply_edits", "canvas_save", "canvas_deploy", "bin_run_pipeline"):
        assert step in text, step
    authoring = skills["pipeline-authoring"]["version"]
    assert "pipeline-troubleshooting" in authoring["description"]
    assert "pipeline-troubleshooting" in bundle["interfaceAgent"]["version"]["instructions"]


def test_authoring_checks_models_templates_and_representations(bundle):
    """Found in the test deployment chat campaign: deployed pipelines that failed on their first run."""
    skills = {s["skillId"]: s for s in bundle["skills"]}
    a = skills["pipeline-authoring"]["version"]
    for tool in (
        "list_selectable_models",
        "search_pipeline_templates",
        "get_pipeline_template",
        "list_review_types",
        "get_asset",
    ):
        assert f"medialake-api___{tool}" in a["requestedToolIds"], tool
    blocks = {r["path"]: r["content"] for r in a["references"]}["references/building-blocks.md"]
    # The workaround of reading the original is gone: the default pipelines make proxies.
    reps = blocks[blocks.index("## Representations") : blocks.index("## Frames and contact sheets")]
    assert "source/original" not in reps and "proxy/viewing" in reps
    for needle in (
        "list_selectable_models",
        "search_pipeline_templates",
        "proxy/viewing",
        "frames_prefix",
        "list_review_types",
        "connector-ingest-trigger",
        "transcribe-submit",
        "transcribe-speech",
        "analysis_json",
    ):
        assert needle in blocks, needle
    assert "references/building-blocks.md" in a["instructions"]


def test_graph_search_reads_the_schema_and_asks_on_ambiguity(bundle):
    """Multi-hop questions (two people together, and where) go through one graph plan."""
    skills = {s["skillId"]: s for s in bundle["skills"]}
    version = skills["graph-search"]["version"]
    assert version["version"] == "1.2.1"
    for tool in ("get_graph_schema", "search_graph", "list_entity_relationships", "get_playback"):
        assert f"medialake-api___{tool}" in version["requestedToolIds"], tool
        assert f"medialake-api___{tool}" in version["instructions"], tool
    assert [r["path"] for r in version["references"]] == ["references/plans.md"]
    text = version["instructions"]
    assert "needs_clarification" in text and "Do not pick one yourself" in text
    assert "graph-search" in skills["asset-discovery"]["version"]["description"]
    assert "graph-search" in bundle["interfaceAgent"]["version"]["instructions"]


def test_graph_search_covers_what_dev_runs_got_wrong(bundle):
    """Rules from scenario runs on a dev stack (graph-search 1.0 baseline).

    Topic questions went to keyword search; a duplicate record of a person lost moments;
    a three-hop answer showed an asset card and never named the topics it found; a
    relaxed search for two people who never meet was presented next to the "no".
    """
    skills = {s["skillId"]: s for s in bundle["skills"]}
    graph = skills["graph-search"]["version"]
    text = graph["instructions"]
    assert "topic" in graph["description"] and "interviewed" in graph["description"]
    assert "includeSimilar" in text and "which names you joined" in text
    assert "reachedBy" in text
    assert "never as together" in text
    assert "Reuse the entity ids" in text
    assert "only `entities` and `hops`" in text and "never replaces the answer" in text
    # Viewpoint timelines: one batch read, ordered by recorded date, people kept apart.
    assert "medialake-api___resolve_refs" in graph["requestedToolIds"]
    assert "Do not call get_asset once per asset" in text and "recorded date" in text
    assert "Never give an interviewer's view as the interviewee's" in text
    assert "plus `withAny` the interviewers" in text
    # The turn ended on a card with no answer (test deployment, twice under two skills).
    assert (
        "A card or a player you showed is never the answer"
        in bundle["interfaceAgent"]["version"]["instructions"]
    )
    plans = graph["references"][0]["content"]
    assert '"includeSimilar": true' in plans and '"about-topic"' in plans
    discovery = skills["asset-discovery"]["version"]
    assert "topic" in discovery["description"] and "graph-search" in discovery["instructions"]
    assert "named topic" in bundle["interfaceAgent"]["version"]["instructions"]

"""Guard the hydrated pipelines' connector-ingest trigger filters.

A ``connector-ingest-trigger`` becomes an EventBridge rule that matches
``detail.asset_sub_type`` against the configured ``asset_sub_types`` list by exact
string equality. The connector sets that field from ``classification["format"]``,
and the classifier's ``_format_from`` always reduces a MIME type to its **subtype
tail** — ``application/pdf`` becomes ``pdf``.

So a configured filter value containing ``/`` can never match anything, and the
pipeline silently never fires. That is exactly what had happened to the document and
office pipelines: they filtered on ``application/pdf`` / ``application/msword`` and
so produced no proxies at all, while the blend pipeline worked purely because
``blender_project`` happens to contain no slash.

These tests encode that invariant so the failure mode cannot come back silently.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from tests._support.node_manifests import hydrated_pipelines
from tests.shipped_templates import resource_dir

_REPO = Path(__file__).resolve().parents[3]
_RESOURCES = _REPO / "extensions" / "templates" / "resources"

_CLASSIFIER = sorted((_REPO / "extensions" / "connectors" / "s3").glob("*/src/classifier.py"))[-1]


def _hydrated_templates() -> list[tuple[str, str]]:
    """The (template_id, version) pairs the PipelineHydrationStack instantiates — derived (R6)."""
    pairs = hydrated_pipelines()
    assert pairs, "derivation produced no hydrated pipelines"
    return pairs


def _trigger_configs(template_id: str, version: str) -> list[dict]:
    body = json.loads((resource_dir(template_id, version) / "body.json").read_text())
    return [n["configuration"] for n in body["nodes"] if n.get("category") == "trigger"]


HYDRATED = _hydrated_templates()


def test_hydration_registry_parsed():
    assert len(HYDRATED) >= 7, HYDRATED


@pytest.mark.parametrize(("template_id", "version"), HYDRATED)
def test_hydrated_template_directory_exists(template_id, version):
    directory = resource_dir(template_id, version)
    assert (directory / "body.json").is_file(), directory
    assert (directory / "manifest.yaml").is_file(), directory


@pytest.mark.parametrize(("template_id", "version"), HYDRATED)
def test_manifest_declares_its_own_version_and_path(template_id, version):
    manifest = yaml.safe_load((resource_dir(template_id, version) / "manifest.yaml").read_text())
    assert manifest["spec"]["declared_version"] == version
    assert manifest["spec"]["source"]["repo_path"].endswith(f"{template_id}/{version}")


@pytest.mark.parametrize(("template_id", "version"), HYDRATED)
def test_asset_sub_type_filters_are_matchable(template_id, version):
    """No filter value may contain '/' — classification.format never does."""
    for config in _trigger_configs(template_id, version):
        for value in config.get("asset_sub_types") or []:
            assert "/" not in value, (
                f"{template_id}@{version}: asset_sub_types entry {value!r} contains "
                "'/', but detail.asset_sub_type carries classification['format'], "
                "which is always a MIME subtype TAIL. This rule can never match."
            )


@pytest.mark.parametrize(("template_id", "version"), HYDRATED)
def test_asset_types_use_the_closed_media_type_vocabulary(template_id, version):
    allowed = {
        "video",
        "audio",
        "image",
        "timed_text",
        "document",
        "project",
        "model",
        "data",
        "archive",
        "other",
    }
    for config in _trigger_configs(template_id, version):
        for value in config.get("asset_types") or []:
            assert value in allowed, f"{template_id}@{version}: unknown asset_type {value!r}"


def test_document_and_office_filters_match_what_the_classifier_emits():
    """Positive check against the classifier's own EXTENSION_MAP subtypes."""
    classifier_src = _CLASSIFIER.read_text()
    extension_map = dict(
        re.findall(r'"\.([a-z0-9]+)":\s*\("document",\s*"([^"]+)"\)', classifier_src)
    )
    assert extension_map, "failed to parse document entries from EXTENSION_MAP"

    def emitted_format(extension: str) -> str:
        subtype = extension_map[extension]
        return subtype.rsplit("/", 1)[-1].lower()

    document_filters = set()
    for template_id, version in HYDRATED:
        if template_id not in ("default-document-pipeline", "default-office-pipeline"):
            continue
        for config in _trigger_configs(template_id, version):
            document_filters.update(config.get("asset_sub_types") or [])

    # Every document-ish extension the classifier claims must be routable by one
    # of the two document-family pipelines.
    for extension in ("pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx"):
        if extension in extension_map:
            assert emitted_format(extension) in document_filters, (
                f".{extension} emits asset_sub_type "
                f"{emitted_format(extension)!r}, which no document/office pipeline "
                "filter matches"
            )


def test_ai_is_routable_as_a_document():
    """.ai is a PDF container, so it must ride the document pipeline."""
    classifier_src = _CLASSIFIER.read_text()
    match = re.search(r'"\.ai":\s*\("(\w+)",\s*"([^"]+)"\)', classifier_src)
    assert match, ".ai missing from EXTENSION_MAP"
    media_type, subtype = match.groups()
    assert media_type == "document", f".ai should be a document, got {media_type!r}"

    emitted = subtype.rsplit("/", 1)[-1].lower()
    document_filters = set()
    for template_id, version in HYDRATED:
        if template_id == "default-document-pipeline":
            for config in _trigger_configs(template_id, version):
                document_filters.update(config.get("asset_sub_types") or [])
    assert emitted in document_filters, (
        f".ai emits asset_sub_type {emitted!r}, not matched by {document_filters}"
    )

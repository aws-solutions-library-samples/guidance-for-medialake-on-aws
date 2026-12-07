"""The NEWEST version of every shipped pipeline must resolve a source that exists.

`mediaconvert-submit` offers two source modes and both are valid config, so nothing static
rejects either. But they are not interchangeable for a connector-ingested asset:

``asset_service`` resolves via ``AssetAccessor.asset_uri``, which is
``s3://{content_bucket}/tenants/{tenant_id}/assets/{asset_id}`` — the canonical location
for an asset the platform stores itself. An asset ingested through a connector has its
bytes in the CONNECTOR bucket, and that canonical key does not exist. Verified against a
deployment: ``tenants/<tenant-id>/assets/<asset-id>`` for a connector-ingested asset is a 404
in both the infrastructure and media-assets buckets, so the MediaConvert job is submitted
against a missing input.

``upstream`` takes the URI the trigger already carries, which is the bucket the bytes are
actually in.

Nothing else encodes the rule, so a pipeline that chose `asset_service` would look correct
and fail only on a connector-ingested asset.

Scoped to the NEWEST version of each lineage on purpose: published releases are immutable,
so an older version keeping `asset_service` is a historical fact, not a defect to correct.

Reads the CANONICAL sources under ``extensions/templates/resources/pipelines/``, not
``infra/custom_resources/seed_platform_templates/catalog/`` — the latter is the bundle the
seeder generates at synth and is gitignored, so a test pointed at it passes or fails
depending on whether someone has run a synth.

"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

CATALOG = (
    Path(__file__).resolve().parents[3] / "extensions" / "templates" / "resources" / "pipelines"
)

#: The mode that resolves through the asset service's canonical key.
ASSET_SERVICE = "asset_service"


def _version_key(name: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in name.split("."):
        digits = "".join(c for c in chunk if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _lineages() -> list[tuple[str, str, Path]]:
    """Every shipped resource with its highest version directory."""
    found: list[tuple[str, str, Path]] = []
    if not CATALOG.exists():  # pragma: no cover - repo layout guard
        return found
    for resource in sorted(CATALOG.iterdir()):
        if not resource.is_dir():
            continue
        versions = [d for d in resource.iterdir() if d.is_dir() and (d / "body.json").exists()]
        if not versions:
            continue
        newest = max(versions, key=lambda d: _version_key(d.name))
        found.append((resource.name, newest.name, newest / "body.json"))
    return found


def _source_modes(body_path: Path) -> list[tuple[str, str]]:
    body = json.loads(body_path.read_text(encoding="utf-8"))
    modes: list[tuple[str, str]] = []
    for node in body.get("nodes", []):
        config = node.get("configuration") or {}
        node_input = config.get("input")
        if isinstance(node_input, dict) and "source_mode" in node_input:
            modes.append((node["instanceId"], node_input["source_mode"]))
    return modes


LINEAGES = _lineages()


def test_the_catalog_is_discoverable() -> None:
    """If this fails the parametrization below is silently empty."""
    assert LINEAGES, f"no shipped pipeline bodies found under {CATALOG}"


@pytest.mark.parametrize(
    ("resource", "version", "body_path"),
    LINEAGES,
    ids=[f"{name}@{ver}" for name, ver, _ in LINEAGES],
)
def test_the_newest_version_does_not_resolve_through_the_asset_service(
    resource: str, version: str, body_path: Path
) -> None:
    offenders = [inst for inst, mode in _source_modes(body_path) if mode == ASSET_SERVICE]
    assert not offenders, (
        f"{resource}@{version} still resolves its source through the asset service on "
        f"{offenders}. For a connector-ingested asset that builds "
        "s3://{content_bucket}/tenants/{tenant}/assets/{asset_id}, which does not exist, "
        "so MediaConvert is submitted against a missing input. Publish a new version with "
        "source_mode 'upstream' and no asset_rendition."
    )


@pytest.mark.parametrize(
    ("resource", "version", "body_path"),
    LINEAGES,
    ids=[f"{name}@{ver}" for name, ver, _ in LINEAGES],
)
def test_an_upstream_source_carries_no_asset_rendition(
    resource: str, version: str, body_path: Path
) -> None:
    """`asset_rendition` only means anything to the asset-service path. Left behind on an
    upstream node it is dead config that reads as though a rendition were being selected.
    """
    body = json.loads(body_path.read_text(encoding="utf-8"))
    for node in body.get("nodes", []):
        node_input = (node.get("configuration") or {}).get("input")
        if not isinstance(node_input, dict):
            continue
        if node_input.get("source_mode") == "upstream":
            assert "asset_rendition" not in node_input, (
                f"{resource}@{version} node {node['instanceId']} is upstream-sourced but "
                "still carries asset_rendition"
            )


def test_both_migrated_lineages_are_present() -> None:
    """Names the lineages this rule was written for, so bumping either version is a
    visible change rather than a quietly narrower test sweep.

    Both have moved PAST the choice this module polices. Their newest versions run
    no ``mediaconvert-submit`` at all: ``frame-extract-plan`` declares
    ``consumes.subject`` and resolves the ``proxy/viewing`` the default video pipeline
    already registered, so there is no ``source_mode`` to get wrong. The parameterized
    check above therefore passes them trivially, and that is the intended end state — the
    safest version of "which source mode?" is not having to answer it.

    The guard is kept because it still binds every OTHER lineage, including
    ``default-video-pipeline``, which legitimately does transcode.
    """
    newest = {name: ver for name, ver, _ in LINEAGES}
    assert newest.get("person-identity-pipeline") == "1.0.0"
    assert newest.get("face-appearances-video-pipeline") == "1.0.0"

    # The stronger property, now that these two no longer choose a source mode at all.
    for name in ("person-identity-pipeline", "face-appearances-video-pipeline"):
        body_path = next(path for res, _ver, path in LINEAGES if res == name)
        body = json.loads(body_path.read_text(encoding="utf-8"))
        types = {node.get("nodeType") for node in body.get("nodes", [])}
        assert "mediaconvert-submit" not in types, (
            f"{name} reintroduced mediaconvert-submit; it should resolve the asset's "
            "existing proxy through frame-extract-plan instead of transcoding its own"
        )

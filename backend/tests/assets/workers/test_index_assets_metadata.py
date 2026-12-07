"""Asset namespace metadata must reach the search document.

`AssetIndexDocument` carried no `metadata` at all, and `get_asset_tree`
deliberately EXCLUDES `META#NS#` rows (filtered by `entity_type`), so the asset
indexer never saw namespace metadata. The consequence was not merely "those fields
are unsearchable": because `validate_binding` gate 3 requires a binding's physical
target to exist in the projection mapping, and nothing was ever projected there,
the ~31 declared-only asset fields **could not be bound at all**. The Search
Profile editor offered them, correctly marked unbound, with no path to ever bind
them.

**Approved versions only**, mirroring the segment plane: the alias row names the
`production` version, and a candidate reaching search would make unapproved
metadata searchable — the same rule C.5/D.2 apply to segments.
"""

from __future__ import annotations

from workers.index_assets.logic import build_namespace_metadata


class _FakeRepo:
    def __init__(self, aliases: list[dict], versions: dict[tuple[str, int], dict]):
        self._aliases = aliases
        self._versions = versions
        self.version_reads: list[tuple[str, int]] = []

    def list_meta_aliases(self, tenant_id, asset_id):  # noqa: ARG002
        return list(self._aliases)

    def get_meta_version(self, tenant_id, asset_id, namespace, version):  # noqa: ARG002
        self.version_reads.append((namespace, version))
        return self._versions.get((namespace, version))


def _alias(namespace: str, production: int | None = None, candidate: int | None = None) -> dict:
    row: dict = {"namespace": namespace}
    if production is not None:
        row["production"] = production
    if candidate is not None:
        row["candidate"] = candidate
    return row


class TestNamespaceMetadataProjection:
    def test_the_production_version_payload_is_projected_under_its_namespace(self):
        repo = _FakeRepo(
            aliases=[_alias("technical", production=2)],
            versions={("technical", 2): {"value": {"general": {"duration_seconds": 5.041}}}},
        )
        metadata = build_namespace_metadata(repo, "t1", "a1")
        assert metadata == {"technical": {"general": {"duration_seconds": 5.041}}}

    def test_the_candidate_version_is_never_projected(self):
        """A candidate reaching search makes unapproved metadata searchable, which
        is what C.5/D.2 prohibit on the segment plane for the same reason."""
        repo = _FakeRepo(
            aliases=[_alias("technical", candidate=3)],
            versions={("technical", 3): {"value": {"secret": "unapproved"}}},
        )
        assert build_namespace_metadata(repo, "t1", "a1") == {}
        assert repo.version_reads == []

    def test_a_namespace_with_both_projects_only_production(self):
        repo = _FakeRepo(
            aliases=[_alias("technical", production=1, candidate=2)],
            versions={
                ("technical", 1): {"value": {"approved": True}},
                ("technical", 2): {"value": {"approved": False}},
            },
        )
        metadata = build_namespace_metadata(repo, "t1", "a1")
        assert metadata == {"technical": {"approved": True}}
        assert repo.version_reads == [("technical", 1)]

    def test_several_namespaces_are_each_keyed_separately(self):
        """Keyed by namespace so two namespaces declaring the same field name
        cannot collide — `duration` means different things in different lanes."""
        repo = _FakeRepo(
            aliases=[_alias("technical", production=1), _alias("rights", production=1)],
            versions={
                ("technical", 1): {"value": {"format": "MPEG Audio"}},
                ("rights", 1): {"value": {"licence": "internal"}},
            },
        )
        metadata = build_namespace_metadata(repo, "t1", "a1")
        assert metadata["technical"]["format"] == "MPEG Audio"
        assert metadata["rights"]["licence"] == "internal"

    def test_a_missing_version_row_is_skipped_not_fatal(self):
        """An alias pointing at a deleted version must not fail the whole index —
        the rest of the asset is still worth making searchable."""
        repo = _FakeRepo(aliases=[_alias("technical", production=9)], versions={})
        assert build_namespace_metadata(repo, "t1", "a1") == {}

    def test_an_empty_payload_is_omitted(self):
        repo = _FakeRepo(
            aliases=[_alias("technical", production=1)],
            versions={("technical", 1): {"value": {}}},
        )
        assert build_namespace_metadata(repo, "t1", "a1") == {}

    def test_a_repository_failure_degrades_to_no_metadata(self):
        """Enrichment must never fail indexing: the asset's core facets are more
        valuable searchable-without-metadata than not searchable at all."""

        class _Broken:
            def list_meta_aliases(self, *a, **k):
                raise RuntimeError("dynamo down")

        assert build_namespace_metadata(_Broken(), "t1", "a1") == {}

    def test_an_alias_row_without_a_namespace_is_ignored(self):
        repo = _FakeRepo(aliases=[{"production": 1}], versions={})
        assert build_namespace_metadata(repo, "t1", "a1") == {}


class TestDocumentCarriesMetadata:
    def test_the_document_model_has_a_metadata_field(self):
        """The mapping declared a `metadata` object all along; the document never
        populated it, so the block existed and was always empty."""
        from workers.index_assets.models import AssetIndexDocument

        doc = AssetIndexDocument(
            asset_id="a1", tenant_id="t1", title="t", asset_type="video", status="active"
        )
        assert doc.metadata == {}

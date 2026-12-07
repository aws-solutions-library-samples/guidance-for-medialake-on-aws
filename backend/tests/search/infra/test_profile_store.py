"""Profile store round-trip tests.

The store is the only thing that turns an in-memory profile into a durable one,
so a lossy round-trip would silently drop a binding — and a dropped binding is
invisible until a facet renders empty. These tests pin that every field survives.

They also pin the domain boundary: this store must read and write ONLY the
search-owned table. Cross-domain data goes through the owning service's API with
SigV4, never a direct table read.
"""

from __future__ import annotations

import boto3
import pytest
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.profile import (
    ChannelKind,
    FacetBinding,
    InlineCommand,
    KeywordFieldBinding,
    ProfileStatus,
    RankingRule,
    ScopeFilter,
    SearchChannel,
    SearchProfile,
    SortBinding,
    SyntaxPolicy,
)
from moto import mock_aws

TABLE = "search-config-test"


@pytest.fixture
def store(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("SEARCH_CONFIG_TABLE_NAME", TABLE)
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        from infra import profile_store

        # Reset the module-level resource so it binds to the mocked account.
        profile_store._dynamodb = None
        yield profile_store
        profile_store._dynamodb = None


def _rich_profile() -> SearchProfile:
    """A profile exercising every collection field, so loss is detectable."""
    return SearchProfile(
        profile_id="sp-editorial",
        tenant_id="t-1",
        name="Editorial Discovery",
        revision=3,
        status=ProfileStatus.PUBLISHED_DEGRADED,
        description="Find the right asset",
        icon="film",
        allow_user_selection=True,
        selection_permission="search.profile.editorial",
        allow_user_default=True,
        targets=("assets", "segments"),
        # Sorted, because the store sorts on read: a DynamoDB map has no order, and
        # an unordered tuple would make the emitted query body differ run to run for
        # one stored profile.
        # Deliberately NOT the defaults: a field dropped by the writer or the reader comes
        # back as its default, so a profile built from defaults cannot detect the loss.
        merge_moments=True,
        max_moment_span_seconds=12.5,
        show_semantic_toggle=True,
        syntax=SyntaxPolicy(implicit_operator="and", max_terms=15, max_or_groups=4),
        # A lexical AND a vector channel, so the pair derives to `hybrid` and the
        # vector-only fields are exercised too. `search_mode` is no longer stored — it
        # follows from these — so the round-trip must reproduce the CHANNELS
        # for the mode to come back right.
        channels=(
            SearchChannel(
                channel_id="assets",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(
                    KeywordFieldBinding(field_id="fld-a-title", boost=4.0, highlight=True),
                    KeywordFieldBinding(field_id="fld-a-tags", boost=2.5, required=True),
                ),
                namespaces=("technical", "editorial"),
                retrieve_depth=250,
            ),
            SearchChannel(
                channel_id="vectors:clip",
                projection="asset",
                kind=ChannelKind.VECTOR,
                route_alias="video-visual-segment",
                index_id="idx-clip-1",
                embedding_set_id="es-1",
                model_id="clip",
                model_version="2",
                dimensions=512,
                modalities=("image",),
                representation_ids=("rep-proxy",),
            ),
        ),
        scope_filters=(
            ScopeFilter(
                filter_id="sf-song",
                field_id="fld-a-sectionType",
                operator="equals",
                value="song",
            ),
        ),
        facets=(
            FacetBinding(field_id="fld-a-status"),
            FacetBinding(field_id="fld-a-duration", control="range", required=True),
        ),
        sorts=(SortBinding(field_id="fld-a-title", default_order="asc"),),
        inline_commands=(
            InlineCommand(
                command_id="rights",
                label="Rights",
                field_ids=("fld-a-territory", "fld-a-status"),
                aliases=("license", "usage"),
                icon="shield",
                priority=10,
            ),
        ),
        ranking_rules=(
            RankingRule(
                rule_id="r1",
                field_id="fld-a-status",
                operator="equals",
                value="production",
                boost=1.25,
            ),
        ),
        suggest_field_ids=("fld-a-status",),
    )


class TestProfileRoundTrip:
    def test_every_field_survives(self, store):
        original = _rich_profile()
        store.put_profile(original)
        loaded = store.get_profile("t-1", "sp-editorial")

        assert loaded == original, "round-trip must be lossless"

    def test_a_vector_channels_route_alias_survives(self, store):
        """Losing it makes the channel unqueryable, and silently.

        The route alias is a vector channel's only address. A serializer that
        dropped it would store a channel that still derives the profile's mode to
        ``hybrid`` and still offers the Semantic toggle, while the query path has
        nothing to call — so the profile would advertise a capability it lost in
        transit. Asserted by name rather than relying on the lossless-round-trip
        test alone, because that test's failure would not say which field went
        missing.
        """
        store.put_profile(_rich_profile())
        loaded = store.get_profile("t-1", "sp-editorial")

        vector = next(c for c in loaded.channels if c.is_vector)
        assert vector.route_alias == "video-visual-segment"
        assert vector.model_id == "clip"
        assert vector.dimensions == 512

    def test_boost_precision_survives(self, store):
        """Boosts go through DynamoDB as strings; a float cast bug would silently
        reweight relevance."""
        store.put_profile(_rich_profile())
        loaded = store.get_profile("t-1", "sp-editorial")
        assert [b.boost for b in loaded.keyword_fields] == [4.0, 2.5]

    def test_the_moment_span_survives_as_a_float(self, store):
        """Stored as a string, because DynamoDB rejects Python floats outright. A
        ``Decimal`` leaking back would make the merge comparison raise instead of
        merging, and a lost span would silently re-tune it to the 30 s default."""
        store.put_profile(_rich_profile())

        loaded = store.get_profile("t-1", "sp-editorial")

        assert loaded.max_moment_span_seconds == 12.5
        assert isinstance(loaded.max_moment_span_seconds, float)

    def test_merging_switched_off_round_trips_as_off(self, store):
        """The dangerous direction. ``bool(item.get("merge_moments", True))`` defaults to
        True, so a writer that omitted the flag would silently switch merging back ON for
        every profile that turned it off — and the only symptom is fewer rows."""
        store.put_profile(
            SearchProfile(
                profile_id="sp-nomerge", tenant_id="t-1", name="No merge", merge_moments=False
            )
        )

        assert store.get_profile("t-1", "sp-nomerge").merge_moments is False

    def test_a_row_without_the_merge_attributes_reads_as_the_default(self, store):
        """A profile stored before the merge policy existed. It must come back merging
        with the default span — never merging with a span of ``0``, which would leave the
        feature on and inert."""
        from domain.profile import DEFAULT_MAX_MOMENT_SPAN_SECONDS

        store.put_profile(SearchProfile(profile_id="sp-legacy", tenant_id="t-1", name="Legacy"))
        store._table().update_item(
            Key={"PK": "TENANT#t-1", "SK": "SEARCHPROFILE#sp-legacy"},
            UpdateExpression="REMOVE merge_moments, max_moment_span_seconds",
        )

        loaded = store.get_profile("t-1", "sp-legacy")

        assert loaded.merge_moments is True
        assert loaded.max_moment_span_seconds == DEFAULT_MAX_MOMENT_SPAN_SECONDS

    def test_missing_profile_returns_none(self, store):
        assert store.get_profile("t-1", "nope") is None

    def test_require_profile_raises(self, store):
        from shared_utilities.exceptions import NotFoundError

        with pytest.raises(NotFoundError):
            store.require_profile("t-1", "nope")

    def test_tenant_isolation(self, store):
        store.put_profile(_rich_profile())
        assert store.get_profile("t-OTHER", "sp-editorial") is None
        assert store.list_profiles("t-OTHER") == []


class TestOptimisticConcurrency:
    def test_create_twice_conflicts(self, store):
        from shared_utilities.exceptions import ConflictError

        store.put_profile(_rich_profile())
        with pytest.raises(ConflictError):
            store.put_profile(_rich_profile())

    def test_stale_revision_is_rejected(self, store):
        """An edit built from a stale read must not clobber a concurrent publish."""
        from shared_utilities.exceptions import ConflictError

        store.put_profile(_rich_profile())  # revision 3
        with pytest.raises(ConflictError):
            store.put_profile(_rich_profile(), expected_revision=99)

    def test_correct_revision_succeeds(self, store):
        store.put_profile(_rich_profile())
        updated = SearchProfile(**{**_rich_profile().__dict__, "revision": 4, "name": "Renamed"})
        store.put_profile(updated, expected_revision=3)
        assert store.get_profile("t-1", "sp-editorial").name == "Renamed"


class TestListing:
    def test_lists_and_filters_by_status(self, store):
        store.put_profile(_rich_profile())
        draft = SearchProfile(
            profile_id="sp-draft", tenant_id="t-1", name="Draft", status=ProfileStatus.DRAFT
        )
        store.put_profile(draft)

        assert {p.profile_id for p in store.list_profiles("t-1")} == {
            "sp-editorial",
            "sp-draft",
        }
        assert [p.profile_id for p in store.list_profiles("t-1", status="draft")] == ["sp-draft"]

    def test_default_pointer_row_is_not_listed_as_a_profile(self, store):
        """The pointer shares the SEARCHPROFILE# prefix; leaking it would surface a
        phantom profile with no configuration."""
        store.put_profile(_rich_profile())
        store.set_default_profile("t-1", "sp-editorial")
        assert [p.profile_id for p in store.list_profiles("t-1")] == ["sp-editorial"]

    def test_listing_follows_every_page(self, store, monkeypatch):
        """A single query returns at most 1 MB, so the listing must page.

        A truncated list does not read as a paging bug: a profile simply appears
        missing from the settings surface, or a default cannot be resolved.
        """
        store.put_profile(_rich_profile())
        second = SearchProfile(
            profile_id="sp-second", tenant_id="t-1", name="Second", status=ProfileStatus.DRAFT
        )
        store.put_profile(second)

        # One row per page, so a non-paging implementation returns exactly one profile.
        real_table = store._table()
        calls: list[dict | None] = []

        class _OnePerPage:
            def query(self, **kwargs):
                start = kwargs.pop("ExclusiveStartKey", None)
                calls.append(start)
                # Delegate WITHOUT the cursor and slice here: the real table honours
                # ExclusiveStartKey itself, so passing it through would advance twice.
                items = real_table.query(**kwargs).get("Items", [])
                offset = 0
                if start is not None:
                    offset = next(
                        (i + 1 for i, it in enumerate(items) if it["SK"] == start["SK"]),
                        len(items),
                    )
                page = items[offset : offset + 1]
                out: dict = {"Items": page}
                if page and offset + 1 < len(items):
                    out["LastEvaluatedKey"] = {"PK": page[0]["PK"], "SK": page[0]["SK"]}
                return out

        monkeypatch.setattr(store, "_table", lambda: _OnePerPage())

        assert {p.profile_id for p in store.list_profiles("t-1")} == {
            "sp-editorial",
            "sp-second",
        }
        # Proof it actually paged rather than getting lucky on a single call.
        assert len(calls) > 1 and calls[0] is None and calls[1] is not None

    def test_delete_removes(self, store):
        store.put_profile(_rich_profile())
        store.delete_profile("t-1", "sp-editorial")
        assert store.get_profile("t-1", "sp-editorial") is None


class TestDefaultPointer:
    def test_set_and_get(self, store):
        store.set_default_profile("t-1", "sp-editorial")
        assert store.get_default_profile_id("t-1") == "sp-editorial"

    def test_repointing_is_single_valued(self, store):
        """A pointer row rather than a per-profile flag: repointing cannot leave two
        defaults, which a partial multi-write update could."""
        store.set_default_profile("t-1", "sp-a")
        store.set_default_profile("t-1", "sp-b")
        assert store.get_default_profile_id("t-1") == "sp-b"

    def test_absent_default_is_none(self, store):
        assert store.get_default_profile_id("t-1") is None


class TestBindingProjection:
    def _projection(self, revision=1) -> BindingProjection:
        return BindingProjection(
            projection="asset",
            revision=revision,
            manifest_hash=f"sha256:hash{revision}",
            bindings={
                "fld-a-title": FieldBinding(
                    field_id="fld-a-title",
                    projection="asset",
                    projection_revision=revision,
                    mapping_type="text",
                    sort_mapping_type="keyword",
                    source_path="payload.label",
                    normalizer="identifierCanonicalV1",
                    logical_name="title",
                    operation_fields={
                        Operation.KEYWORD: "title",
                        Operation.FACET: "title.keyword",
                        Operation.SORT: "title.keyword",
                    },
                )
            },
        )

    def test_round_trip_preserves_per_operation_fields(self, store):
        """Per-operation targets are the whole Bug 1c/1d fix; collapsing them to one
        physical field would reintroduce the bug at the storage layer."""
        store.put_binding_projection("t-1", self._projection())
        loaded = store.get_binding_projection("t-1", "asset", 1)

        assert loaded.manifest_hash == "sha256:hash1"
        binding = loaded.bindings["fld-a-title"]
        assert binding.field_for(Operation.KEYWORD) == "title"
        assert binding.field_for(Operation.FACET) == "title.keyword"
        assert binding.field_for(Operation.SORT) == "title.keyword"
        assert binding.field_for(Operation.FILTER) is None

    def test_round_trip_preserves_sort_mapping_type(self, store):
        store.put_binding_projection("t-1", self._projection())
        loaded = store.get_binding_projection("t-1", "asset", 1)
        assert loaded.bindings["fld-a-title"].unmapped_type() == "keyword"

    def test_round_trip_preserves_indexer_metadata(self, store):
        store.put_binding_projection("t-1", self._projection())
        b = store.get_binding_projection("t-1", "asset", 1).bindings["fld-a-title"]
        assert b.source_path == "payload.label"
        assert b.normalizer == "identifierCanonicalV1"

    def test_latest_returns_the_highest_revision(self, store):
        store.put_binding_projection("t-1", self._projection(1))
        store.put_binding_projection("t-1", self._projection(2))
        store.put_binding_projection("t-1", self._projection(10))
        latest = store.latest_binding_projection("t-1", "asset")
        assert latest.revision == 10, "zero-padded SK must sort numerically, not lexically"

    def test_missing_projection_is_none(self, store):
        assert store.latest_binding_projection("t-1", "asset") is None
        assert store.get_binding_projection("t-1", "asset", 7) is None

    def test_projection_is_tenant_scoped(self, store):
        store.put_binding_projection("t-1", self._projection())
        assert store.latest_binding_projection("t-OTHER", "asset") is None


class TestDomainBoundary:
    def test_store_uses_the_search_owned_table_env_var(self, store):
        """Profiles are search's own data. Reading another domain's table directly
        is forbidden — cross-domain access goes through that service's API."""
        assert store.SEARCH_CONFIG_TABLE_ENV_VAR == "SEARCH_CONFIG_TABLE_NAME"

    def test_no_foreign_table_env_var_is_referenced(self):
        import inspect

        from infra import profile_store

        source = inspect.getsource(profile_store)
        for foreign in ("CONFIG_TABLE_NAME", "SCHEMA_TABLE_NAME", "ASSETS_TABLE_NAME"):
            if foreign == "SEARCH_CONFIG_TABLE_NAME":
                continue
            # SEARCH_CONFIG_TABLE_NAME legitimately contains CONFIG_TABLE_NAME as a
            # substring, so compare on the quoted literal.
            assert f'"{foreign}"' not in source, foreign

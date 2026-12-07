"""The two ``SearchProfile`` definitions are a MIRROR, and drift between them is silent.

``config`` owns authoring and ``search`` owns execution, and the two domains must not
import each other — so the profile model exists twice, in
``config/domain/search_profile.py`` and ``search/domain/profile.py``. Nothing at runtime
compares them. A field added to one side only fails in the most misleading way available:
the profile publishes, the event carries the value, and the query path reads its own
default instead. Search then executes a profile that is not the one on screen, and every
symptom looks like a relevance problem.

That is not hypothetical — a profile field has to be threaded through SIX places (both
domains, both DynamoDB repositories, the config API wire, and the projection worker), and
five of the six fail quietly. Most of these tests read the source rather than importing it:
``src/config`` shadows the stdlib ``collections`` package, so the config modules cannot be
imported in the same process, and comparing the parsed definitions is what makes the
assertion about the REAL modules instead of a copy that can drift too.

Source comparison cannot answer whether the two gates DECIDE the same thing, though, and a
mirror that reads correctly while deciding differently is the drift with no symptom at all.
:class:`TestTheTwoGatesDecideTheSame` therefore runs each side in its own subprocess — one
interpreter per domain being the only way both can be imported — and compares the verdicts.

"""

from __future__ import annotations

import ast
import json
import pathlib
import subprocess
import sys

import pytest

_SRC = pathlib.Path(__file__).resolve().parents[3] / "src"
SEARCH_PROFILE = _SRC / "search" / "domain" / "profile.py"
CONFIG_PROFILE = _SRC / "config" / "domain" / "search_profile.py"

#: The two DynamoDB repositories — points 3 and 4 of the six.
#:
#: They write the SAME table from two domains, so a field one serializes and the other
#: drops is lost on whichever write happened last: an operator's edit through Config
#: would erase a value the search projection had put there, or vice versa.
SEARCH_REPO = _SRC / "search" / "infra" / "profile_store.py"
CONFIG_REPO = _SRC / "config" / "infra" / "search_profile_repository.py"

#: Fields the AUTHORING side is allowed to have on its own.
#:
#: Editorial bookkeeping that execution has no use for. Anything else appearing only on
#: one side is drift, so this list stays short and every entry is deliberate.
CONFIG_ONLY_FIELDS = frozenset({"updated_at"})

#: Constants that must agree by VALUE, not merely exist.
#:
#: A ceiling of 600 on the authoring side and 3600 on the execution side would let a
#: profile publish and then merge an asset's whole timeline into one row.
MIRRORED_CONSTANTS = (
    "DEFAULT_MAX_MOMENT_SPAN_SECONDS",
    "MAX_MOMENT_SPAN_CEILING_SECONDS",
    # Adjacency merging is what makes fixed-width clip vectors usable, and its two
    # thresholds decide how many rows one asset yields. A default epsilon of 0.05 on one
    # side and 0 on the other would have the authoring page offer a feature the query
    # path had switched off — and the symptom is "too many near-identical results",
    # which reads as a relevance problem rather than a drift.
    "DEFAULT_MOMENT_ADJACENCY_SCORE_EPSILON",
    "MAX_MOMENT_ADJACENCY_SCORE_EPSILON",
    "DEFAULT_MOMENT_ADJACENCY_GAP_SECONDS",
    "MAX_MOMENT_ADJACENCY_GAP_SECONDS",
    # The pre-fusion clip budget. A default of 15 on one side and 1 on the other would
    # publish a profile whose vector lanes retrieve one clip per asset — semantic search
    # would look enabled and return one moment per programme.
    "DEFAULT_MAX_CLIPS_PER_ASSET",
    "MAX_CLIPS_PER_ASSET_CEILING",
    # A budget of 1024 on one side and 4096 on the other would publish a profile that
    # 400s every multi-term query it serves.
    "MAX_CLAUSE_BUDGET",
    "KEYWORD_QUERY_MAPPING_TYPE",
    "MIN_KEYWORD_WEIGHT",
    # A default `rrf_k` of 60 on one side and 10 on the other would make a profile fuse
    # differently depending on which side filled in the absent value, and RRF is more
    # sensitive to k than its reputation suggests. A depth ceiling that differed would
    # publish a profile whose fused set the query path then refuses to materialize.
    "DEFAULT_RRF_K",
    "DEFAULT_FUSION_DEPTH",
    "MAX_FUSION_DEPTH",
    # A cap of 3 on one side and 5 on the other applies a policy the operator did not
    # publish.
    "DEFAULT_MAX_ROWS_PER_ASSET",
    # A rerank depth that differed would publish a profile whose reranked window the query
    # path then reads at another size, and `rerankedThrough` would name a depth the stage
    # never reached. A differing timeout would make the same profile degrade on one side's
    # budget and not the other's, which reads as an intermittent provider.
    "DEFAULT_RERANK_DEPTH",
    "DEFAULT_RERANK_TIMEOUT_MS",
    # The capability string crosses a SERVICE boundary. Two spellings would make the gate
    # pass on the config side and the Models Service refuse the same reference at query
    # time — a profile that publishes clean and cannot rerank.
    "RERANK_CAPABILITY",
)


def _tree(path: pathlib.Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _profile_fields(path: pathlib.Path) -> dict[str, str]:
    """Field name -> unparsed default, for the ``SearchProfile`` dataclass."""
    node = next(
        n
        for n in ast.walk(_tree(path))
        if isinstance(n, ast.ClassDef) and n.name == "SearchProfile"
    )
    return {
        stmt.target.id: (ast.unparse(stmt.value) if stmt.value is not None else "")
        for stmt in node.body
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
    }


def _constants(path: pathlib.Path) -> dict[str, object]:
    values: dict[str, object] = {}
    for stmt in _tree(path).body:
        target = None
        if isinstance(stmt, ast.Assign) and isinstance(stmt.targets[0], ast.Name):
            target = stmt.targets[0].id
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            target = stmt.target.id
        if target in MIRRORED_CONSTANTS:
            values[target] = ast.literal_eval(stmt.value)
    return values


@pytest.fixture(scope="module")
def search_fields() -> dict[str, str]:
    return _profile_fields(SEARCH_PROFILE)


@pytest.fixture(scope="module")
def config_fields() -> dict[str, str]:
    return _profile_fields(CONFIG_PROFILE)


class TestTheProfileModelsAgree:
    def test_every_execution_field_exists_on_the_authoring_side(self, search_fields, config_fields):
        """A field search reads but config cannot author is unreachable: it publishes as
        its default forever, and no error says so."""
        missing = sorted(set(search_fields) - set(config_fields))
        assert not missing, f"authoring cannot set: {missing}"

    def test_the_authoring_side_adds_only_known_fields(self, search_fields, config_fields):
        """The inverse drift: a field authored and stored but never executed. The UI
        shows the operator a control that changes nothing."""
        extra = sorted(set(config_fields) - set(search_fields) - CONFIG_ONLY_FIELDS)
        assert not extra, f"authored but never executed: {extra}"

    def test_shared_fields_carry_identical_defaults(self, search_fields, config_fields):
        """Different defaults are the worst case of all: an older stored profile that
        omits the field resolves to one value at publish and another at query time, so
        the profile behaves differently depending on which side you ask."""
        differing = {
            name: (search_fields[name], config_fields[name])
            for name in set(search_fields) & set(config_fields)
            if search_fields[name] != config_fields[name]
        }
        assert not differing, f"defaults diverge: {differing}"


class TestTheMergePolicyIsMirrored:
    """Plan G's fields specifically — the most recent thing threaded through the mirror."""

    @pytest.mark.parametrize("field", ["merge_moments", "max_moment_span_seconds"])
    def test_both_sides_declare_the_field(self, field, search_fields, config_fields):
        assert field in search_fields
        assert field in config_fields

    def test_the_span_constants_agree_by_value(self):
        assert _constants(SEARCH_PROFILE) == _constants(CONFIG_PROFILE)

    def test_both_constants_are_actually_present(self):
        """A parity test that compares two empty dicts passes forever."""
        assert set(_constants(SEARCH_PROFILE)) == set(MIRRORED_CONSTANTS)

    @pytest.mark.parametrize(
        "reason",
        [
            "momentSpanNotPositive",
            "momentSpanExceedsCeiling",
            # A NaN defeats every range check above — `<` and `>` are both False against
            # it — so it needs its own gate, and it needs it on BOTH doors for the same
            # reason the span does. `str(nan)` round-trips through DynamoDB as `'nan'`, so
            # a projected profile can carry one into the merge, where `int(nan * 1000)`
            # raises and every search on that profile 500s.
            "momentMergeSettingNotFinite",
        ],
    )
    @pytest.mark.parametrize("path", [SEARCH_PROFILE, CONFIG_PROFILE], ids=["search", "config"])
    def test_both_sides_block_on_the_same_reasons(self, path, reason):
        """The gate has to exist on the side that PUBLISHES (config) and on the side that
        re-validates a projected profile (search). A gate on one side only means an
        unvalidated span reaches the merge by whichever door lacks it."""
        assert reason in path.read_text(encoding="utf-8")

    @pytest.mark.parametrize("path", [SEARCH_REPO, CONFIG_REPO], ids=["search", "config"])
    @pytest.mark.parametrize("field", ["merge_moments", "max_moment_span_seconds"])
    def test_both_repositories_write_and_read_the_field(self, path, field):
        """Two writers, one table. A field the config repository omits is REMOVED from the
        row the next time an operator saves a draft, so the policy silently reverts to its
        default — and only for profiles that have been edited since.
        """
        source = path.read_text(encoding="utf-8")
        written = (
            f'"{field}": profile.{field}' in source
            # A float is stored as a string, because DynamoDB rejects Python floats.
            or f'"{field}": str(profile.{field})' in source
        )
        assert written, "not serialized on write"
        assert f'item.get("{field}"' in source, "not read back"

    @pytest.mark.parametrize("path", [SEARCH_REPO, CONFIG_REPO], ids=["search", "config"])
    def test_both_repositories_default_a_missing_span_to_the_default(self, path):
        """``float(item.get(...) or 0)`` would leave merging on and inert. The two readers
        must also agree with each other: a row written before the policy existed has to
        mean the same thing whichever domain reads it."""
        source = path.read_text(encoding="utf-8")
        assert 'item.get("max_moment_span_seconds") or DEFAULT_MAX_MOMENT_SPAN_SECONDS' in source
        assert 'bool(item.get("merge_moments", True))' in source, "must default to ON"

    @pytest.mark.parametrize("path", [SEARCH_PROFILE, CONFIG_PROFILE], ids=["search", "config"])
    def test_the_gate_is_wired_into_validation_not_merely_defined(self, path):
        """A validator nobody calls is the same as no validator, and it still reads as
        covered."""
        source = path.read_text(encoding="utf-8")
        assert "def _validate_moment_merge(" in source
        calls = source.count("_validate_moment_merge(")
        assert calls >= 2, "defined but never invoked"


class TestExecutableViewCarriesEveryField:
    """``executable_view`` rebuilds the profile FIELD BY FIELD, so a field it forgets is
    silently reset to its default at query time while the stored document still shows the
    operator's value.

    Found the hard way: ``fusion`` was added to the dataclass, both repositories and both
    wires, and each of those had a test — but ``executable_view`` omitted it, so a profile
    with ``depth: 500`` executed at 300 and nothing anywhere said so. That constructor is
    the one place where "I added the field" and "the field survives" come apart, which is
    why this compares the dataclass against the call rather than listing fields by hand.
    """

    #: Fields the view deliberately does not pass through verbatim.
    #:
    #: Each is either recomputed (``status``), trimmed against the bindings, or an output
    #: of the validation the view performs (``degradations``). Anything NOT listed here
    #: must be carried across unchanged.
    DERIVED_OR_TRIMMED = frozenset(
        {
            "status",
            "degradations",
            "channels",
            "scope_filters",
            "facets",
            "sorts",
            "inline_commands",
            "ranking_rules",
            "suggest_field_ids",
            "show_semantic_toggle",
            "updated_at",
        }
    )

    @pytest.mark.parametrize("path", [SEARCH_PROFILE, CONFIG_PROFILE], ids=["search", "config"])
    def test_every_plain_field_is_passed_through(self, path):
        source = path.read_text(encoding="utf-8")
        call = source.split("trimmed = SearchProfile(", 1)[1]
        missing = [
            name
            for name in _profile_fields(path)
            if name not in self.DERIVED_OR_TRIMMED and f"{name}=" not in call
        ]
        assert not missing, (
            f"{missing} declared on SearchProfile but never passed to executable_view's "
            "reconstruction — each would silently revert to its default at query time"
        )


class TestTheFusionSettingsAreMirrored:
    """The fusion block. Authoring gates it; the query path executes it."""

    def test_both_sides_declare_the_field(self, search_fields, config_fields):
        assert "fusion" in search_fields
        assert "fusion" in config_fields

    @pytest.mark.parametrize(
        "declaration",
        [
            "class FusionSettings:",
            "class FusionStrategy(StrEnum):",
            "class Normalization(StrEnum):",
            "class Combination(StrEnum):",
        ],
    )
    @pytest.mark.parametrize("path", [SEARCH_PROFILE, CONFIG_PROFILE], ids=["search", "config"])
    def test_both_sides_declare_the_vocabulary(self, path, declaration):
        assert declaration in path.read_text(encoding="utf-8")

    def test_both_sides_declare_the_diversity_cap(self, search_fields, config_fields):
        assert "max_rows_per_asset" in search_fields
        assert "max_rows_per_asset" in config_fields

    def test_both_sides_declare_the_rerank_block(self, search_fields, config_fields):
        """One side without it publishes a profile whose rerank settings the other drops on
        read — the stage would silently disappear between authoring and execution."""
        assert "rerank" in search_fields
        assert "rerank" in config_fields

    @pytest.mark.parametrize(
        "reason",
        [
            "maxRowsPerAssetNotPositive",
            "rrfKNotPositive",
            "fusionDepthNotPositive",
            "fusionDepthExceedsCeiling",
            "channelWeightUnknownChannel",
            "fusionStrategyNotExecutable",
            "rerankModelNotSet",
            "rerankDepthNotPositive",
            "rerankDepthExceedsFusionDepth",
            "rerankTimeoutNotPositive",
        ],
    )
    @pytest.mark.parametrize("path", [SEARCH_PROFILE, CONFIG_PROFILE], ids=["search", "config"])
    def test_both_sides_block_on_the_same_reasons(self, path, reason):
        """A gate on the authoring side only means a projected profile re-validated by
        Search publishes through the door that lacks it."""
        assert reason in path.read_text(encoding="utf-8")

    @pytest.mark.parametrize("path", [SEARCH_PROFILE, CONFIG_PROFILE], ids=["search", "config"])
    def test_the_gate_is_wired_into_validation_not_merely_defined(self, path):
        source = path.read_text(encoding="utf-8")
        assert "def _validate_fusion(" in source
        assert source.count("_validate_fusion(") >= 2, "defined but never invoked"

    @pytest.mark.parametrize("path", [SEARCH_REPO, CONFIG_REPO], ids=["search", "config"])
    def test_both_repositories_write_and_read_the_block(self, path):
        """Two writers, one table. A block the config repository omits is REMOVED from the
        row the next time an operator saves a draft, so fusion silently reverts to its
        defaults — and only for profiles edited since."""
        source = path.read_text(encoding="utf-8")
        assert '"fusion": {' in source, "not serialized on write"
        assert 'fusion=_fusion_from_item(item.get("fusion"))' in source, "not read back"

    @pytest.mark.parametrize("path", [SEARCH_REPO, CONFIG_REPO], ids=["search", "config"])
    def test_both_readers_default_rather_than_clamp(self, path):
        """Defaulting an unreadable value keeps a profile readable; CLAMPING an
        out-of-range one would invent a setting the operator never chose and report
        nothing. The gates are what reject a bad range, so the reader must not quietly
        make it valid."""
        source = path.read_text(encoding="utf-8")
        assert "def _fusion_from_item(" in source
        assert "min(" not in source.split("def _fusion_from_item(")[1]
        assert "max(" not in source.split("def _fusion_from_item(")[1]

    @pytest.mark.parametrize("path", [SEARCH_REPO, CONFIG_REPO], ids=["search", "config"])
    def test_both_repositories_carry_the_diversity_cap(self, path):
        """Two writers, one table: a column the config repository omits is REMOVED from the
        row the next time an operator saves a draft."""
        source = path.read_text(encoding="utf-8")
        assert '"max_rows_per_asset": profile.max_rows_per_asset' in source
        assert 'item.get("max_rows_per_asset")' in source

    @pytest.mark.parametrize("path", [SEARCH_REPO, CONFIG_REPO], ids=["search", "config"])
    def test_weights_are_stringified_for_dynamodb(self, path):
        """DynamoDB rejects Python floats outright, and a fusion weight is the one input
        here that is naturally fractional — an unstringified weight fails the write."""
        source = path.read_text(encoding="utf-8")
        assert "str(k): str(v)" in source


#: Runs one mirrored ``validate_profile`` over a fixed set of profiles and reports what
#: it decided, as JSON.
#:
#: A subprocess per side because the two domains cannot share an interpreter: both are
#: rooted at their own ``src/{domain}`` directory and both expose a package called
#: ``domain``, so importing one makes the other unreachable. That is the same constraint
#: the rest of this module works around by reading source — but source cannot answer
#: "do these two gates DECIDE the same thing", and a mirror that reads identically while
#: deciding differently (``>`` against ``>=``, a block downgraded to a degradation) is
#: precisely the drift with no symptom at authoring time.
_PROBE = """
import importlib, json, sys
root, profile_module, binding_module = sys.argv[1:4]
sys.path.insert(0, root)
p = importlib.import_module(profile_module)
b = importlib.import_module(binding_module)

TITLE, OTHER = "fld-title", "fld-other"


def field(field_id, mapping, target):
    return b.FieldBinding(
        field_id=field_id,
        projection="asset",
        projection_revision=1,
        mapping_type=mapping,
        operation_fields={b.Operation.KEYWORD: target},
    )


def bindings(extra=None):
    # A BindingSet over one projection: the probe's profiles declare one channel, and the
    # set is what `validate_profile` takes now — a channel's keyword fields resolve in ITS
    # OWN projection, so a bare BindingProjection cannot answer the question any more.
    bound = {TITLE: field(TITLE, "text", "title")}
    if extra is not None:
        bound[OTHER] = extra
    return b.BindingSet(
        {
            "asset": b.BindingProjection(
                projection="asset", revision=1, manifest_hash="h", bindings=bound
            )
        }
    )


def profile(field_ids, max_terms=20, **policy):
    # Keyword fields live on a lexical CHANNEL now (SPEC). Both sides must agree on
    # that shape too, which is exactly what this probe compares.
    return p.SearchProfile(
        profile_id="sp",
        tenant_id="t-1",
        name="T",
        channels=(
            p.SearchChannel(
                channel_id="assets",
                projection="asset",
                kind=p.ChannelKind.LEXICAL,
                keyword_fields=tuple(p.KeywordFieldBinding(field_id=f) for f in field_ids),
            ),
        ),
        syntax=p.SyntaxPolicy(max_terms=max_terms),
        **policy,
    )


BUDGET = p.MAX_CLAUSE_BUDGET
CASES = {
    "analyzed text publishes": (profile([TITLE]), bindings()),
    "keyword mapping blocks": (profile([TITLE, OTHER]), bindings(field(OTHER, "keyword", "o"))),
    "keyword subfield blocks": (profile([TITLE, OTHER]), bindings(field(OTHER, "text", "o.keyword"))),
    "unbound is only unbound": (profile([TITLE, OTHER]), bindings()),
    "budget breach blocks": (profile([TITLE, OTHER], max_terms=BUDGET), bindings(field(OTHER, "text", "o"))),
    "budget boundary publishes": (profile([TITLE], max_terms=BUDGET), bindings()),
    # The merge gate rides along: it is mirrored the same way, and a span validated on
    # one side only lets a profile through whichever door lacks the check.
    "zero merge span blocks": (profile([TITLE], max_moment_span_seconds=0.0), bindings()),
    "span past the ceiling blocks": (
        profile([TITLE], max_moment_span_seconds=p.MAX_MOMENT_SPAN_CEILING_SECONDS + 1),
        bindings(),
    ),
    # The fusion gate rides along for the same reason. Reading identically is not enough:
    # `>` against `>=`, or a block downgraded to a degradation, would let a profile publish
    # through whichever door is laxer and then fuse differently from what was validated.
    "default fusion publishes": (profile([TITLE]), bindings()),
    "zero rrf_k blocks": (profile([TITLE], fusion=p.FusionSettings(rrf_k=0)), bindings()),
    "unused rrf_k is not gated": (
        profile(
            [TITLE],
            fusion=p.FusionSettings(strategy=p.FusionStrategy.CONVEX_COMBINATION, rrf_k=0),
        ),
        bindings(),
    ),
    "zero depth blocks": (profile([TITLE], fusion=p.FusionSettings(depth=0)), bindings()),
    "depth past the ceiling blocks": (
        profile([TITLE], fusion=p.FusionSettings(depth=p.MAX_FUSION_DEPTH + 1)),
        bindings(),
    ),
    "depth at the ceiling publishes": (
        profile([TITLE], fusion=p.FusionSettings(depth=p.MAX_FUSION_DEPTH)),
        bindings(),
    ),
    "weight on an undeclared channel blocks": (
        profile([TITLE], fusion=p.FusionSettings(channel_weights={"nope": 2.0})),
        bindings(),
    ),
    "weight on a declared channel publishes": (
        profile([TITLE], fusion=p.FusionSettings(channel_weights={"assets": 2.0})),
        bindings(),
    ),
    "zero diversity cap blocks": (profile([TITLE], max_rows_per_asset=0), bindings()),
    "a cap of one publishes": (profile([TITLE], max_rows_per_asset=1), bindings()),
    # The rerank gates ride along on the same argument as fusion's: both sides must refuse
    # the same configurations, or a profile publishes through whichever door is laxer and
    # then reranks — or fails to — differently from what was validated.
    "rerank off publishes": (profile([TITLE]), bindings()),
    "rerank on with no model blocks": (
        profile([TITLE], rerank=p.RerankSettings(enabled=True)),
        bindings(),
    ),
    "rerank on with a model publishes": (
        profile([TITLE], rerank=p.RerankSettings(enabled=True, model_ref="mdl-rr")),
        bindings(),
    ),
    "zero rerank depth blocks": (
        profile([TITLE], rerank=p.RerankSettings(enabled=True, model_ref="mdl-rr", depth=0)),
        bindings(),
    ),
    "rerank deeper than the fused set blocks": (
        profile(
            [TITLE],
            fusion=p.FusionSettings(depth=50),
            rerank=p.RerankSettings(enabled=True, model_ref="mdl-rr", depth=51),
        ),
        bindings(),
    ),
    "rerank at the fused depth publishes": (
        profile(
            [TITLE],
            fusion=p.FusionSettings(depth=50),
            rerank=p.RerankSettings(enabled=True, model_ref="mdl-rr", depth=50),
        ),
        bindings(),
    ),
    "zero rerank timeout blocks": (
        profile(
            [TITLE], rerank=p.RerankSettings(enabled=True, model_ref="mdl-rr", timeout_ms=0)
        ),
        bindings(),
    ),
    # A depth past the fused set is only gated when the stage is ON, on the `rrf_k`
    # precedent: refusing an edit over a number no query path reads would block a profile
    # for a value that cannot affect it.
    "an off stage is not gated on its depth": (
        profile(
            [TITLE],
            fusion=p.FusionSettings(depth=50),
            rerank=p.RerankSettings(enabled=False, depth=9_999),
        ),
        bindings(),
    ),
}

decisions = {}
for name, (prof, bound) in CASES.items():
    status, degradations = p.validate_profile(prof, bindings=bound)
    decisions[name] = [status.value, sorted({d.reason for d in degradations})]
print(json.dumps(decisions))
"""


def _decisions(root: str, profile_module: str, binding_module: str) -> dict:
    completed = subprocess.run(
        [sys.executable, "-c", _PROBE, str(_SRC / root), profile_module, binding_module],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    return json.loads(completed.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def search_decisions() -> dict:
    return _decisions("search", "domain.profile", "domain.field_binding")


@pytest.fixture(scope="module")
def config_decisions() -> dict:
    return _decisions("config", "domain.search_profile", "domain.search_binding")


class TestTheTwoGatesDecideTheSame:
    """Executed parity, not textual parity.

    Every other test here compares SOURCE. This one runs both gates over the same
    profiles and compares the verdicts, which is the only way to catch a mirror that
    reads correctly and decides differently — the exact failure the module docstring
    describes: the profile publishes through one door and the other door's rules were
    never applied.
    """

    def test_every_profile_gets_the_same_verdict_from_both_sides(
        self, search_decisions, config_decisions
    ):
        differing = {
            name: (search_decisions[name], config_decisions[name])
            for name in search_decisions
            if search_decisions[name] != config_decisions[name]
        }
        assert not differing, f"the mirrors disagree: {differing}"

    def test_the_probe_actually_exercised_the_gate(self, search_decisions):
        """A probe that silently published everything would make the comparison above
        pass forever. These are the two verdicts the epic exists to produce."""
        assert search_decisions["keyword mapping blocks"] == [
            "blocked",
            ["keywordFieldNotAnalyzed"],
        ]
        assert search_decisions["budget breach blocks"] == ["blocked", ["clauseBudgetExceeded"]]
        assert search_decisions["analyzed text publishes"] == ["published", []]


class TestTheKeywordCapacityGateIsMirrored:
    """Plan E2/E3. Both failures are a 400 on the whole search, so a gate missing from
    either side means a profile can be published through one door that no query can
    serve — and the error the user sees names the cluster, not the profile."""

    @pytest.mark.parametrize("reason", ["keywordFieldNotAnalyzed", "clauseBudgetExceeded"])
    @pytest.mark.parametrize("path", [SEARCH_PROFILE, CONFIG_PROFILE], ids=["search", "config"])
    def test_both_sides_block_on_the_same_reasons(self, path, reason):
        assert reason in path.read_text(encoding="utf-8")

    @pytest.mark.parametrize("path", [SEARCH_PROFILE, CONFIG_PROFILE], ids=["search", "config"])
    def test_the_gate_is_wired_into_validation_not_merely_defined(self, path):
        source = path.read_text(encoding="utf-8")
        assert "def _validate_keyword_capacity(" in source
        assert source.count("_validate_keyword_capacity(") >= 2, "defined but never invoked"


def _channel_fields(path: pathlib.Path) -> dict[str, str]:
    """Field name -> unparsed default, for the ``SearchChannel`` dataclass."""
    node = next(
        n
        for n in ast.walk(_tree(path))
        if isinstance(n, ast.ClassDef) and n.name == "SearchChannel"
    )
    return {
        stmt.target.id: (ast.unparse(stmt.value) if stmt.value is not None else "")
        for stmt in node.body
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
    }


class TestTheChannelModelsAgree:
    """``SearchChannel`` is mirrored too, and its executable-view rebuild is the place a new
    channel field goes missing: ``route_alias`` and ``provider_id`` were each dropped there in
    turn, and the channel ``syntax`` override would revert the entity lane to
    implicit AND the same way."""

    def test_both_sides_declare_the_same_channel_fields(self):
        assert _channel_fields(SEARCH_PROFILE) == _channel_fields(CONFIG_PROFILE)

    @pytest.mark.parametrize("path", [SEARCH_PROFILE, CONFIG_PROFILE], ids=["search", "config"])
    def test_the_executable_view_rebuilds_every_channel_field(self, path):
        source = path.read_text(encoding="utf-8")
        view = source.split("def executable_view(", 1)[1]
        rebuild = view.split("SearchChannel(", 1)[1].split("for c in profile.channels", 1)[0]
        missing = [name for name in _channel_fields(path) if f"{name}=" not in rebuild]
        assert not missing, (
            f"{missing} declared on SearchChannel but not carried by executable_view's channel "
            "rebuild — each would be silently nulled on the executable profile"
        )


class TestTheScopePolicyIsMirrored:
    """Both twins declare the same scope vocabulary and policy defaults,
    or a profile would publish under one reading and execute under another."""

    @staticmethod
    def _class_source(path, name):
        tree = _tree(path)
        node = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == name)
        return ast.unparse(node)

    @pytest.mark.parametrize("name", ["SearchScope", "ScopePolicy", "EntitySettings"])
    def test_identical_on_both_sides(self, name):
        def strip(src):
            # Docstrings may word things for their own side; the CODE must agree.
            return "\n".join(
                line for line in ast.unparse(_strip_docstrings(ast.parse(src))).splitlines()
            )

        assert strip(self._class_source(SEARCH_PROFILE, name)) == strip(
            self._class_source(CONFIG_PROFILE, name)
        )

    @pytest.mark.parametrize("path", [SEARCH_PROFILE, CONFIG_PROFILE], ids=["search", "config"])
    def test_the_gate_is_wired(self, path):
        source = path.read_text(encoding="utf-8")
        assert "_validate_scope(profile)" in source.split("def validate_profile(", 1)[1]


def _strip_docstrings(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(
                getattr(first, "value", None), ast.Constant
            ):
                node.body = node.body[1:] or [ast.Pass()]
    return tree

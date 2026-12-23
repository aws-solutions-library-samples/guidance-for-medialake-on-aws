"""A malformed policy body is refused 503, not a 500 on every write to the namespace.

Raised in review. Before the granularity policy existed, `_gate_cfg_from_config` used only
`.get()` and `bool()`, so it could not raise and needed no arm in the fail-closed
taxonomy. `_granularity_from_config` then added `int()`, `float()` and an iteration over
`textFields` — and it runs OUTSIDE the request try/except in `_fetch_config`.

So a 2xx body the projection cannot coerce (`"targetDurationMs": "20s"`, a
non-iterable `textFields`) escaped `resolve()` entirely and surfaced as a 500. The
blast radius is the point: every write resolves its gate config first, so ONE bad
field blocked every write to that namespace — a much worse outcome than the
misconfigured policy itself.

The namespace rule has three answers, and a body that cannot be coerced belongs with the
unreadable one:
  authoritative 404      -> 422 no block
  block, no usable major -> 422 no usable major
  5xx/timeout/auth/etc.  -> 503 unavailable
  2xx, uncoercible body  -> 503 unavailable   <- this file
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from shared_utilities.namespace_governance import NamespaceNoUsableMajor
from shared_utilities.schema_client import SchemaUnavailableError

_src = str(Path(__file__).resolve().parents[3] / "src")
_assets_src = str(Path(__file__).resolve().parents[3] / "src" / "assets")
for _p in (_src, _assets_src):
    if _p not in sys.path:
        sys.path.insert(0, _p)


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _Client:
    def __init__(self, payload):
        self._payload = payload

    def get(self, _path, **_kwargs):
        return _Resp(self._payload)


@pytest.fixture
def resolver_module():
    from infra import namespace_config_resolver

    return namespace_config_resolver


def _fetch(resolver_module, granularity):
    """Resolve one namespace whose config carries `granularity`."""
    return _fetch_config(resolver_module, {"granularity": granularity})


def _fetch_active_major(resolver_module, active_major, block_id="blk-1"):
    """Resolve one namespace whose config carries `activeMajor` (and a block id)."""
    return _fetch_config(resolver_module, {"blockId": block_id, "activeMajor": active_major})


def _fetch_config(resolver_module, extra_config):
    mod = resolver_module
    # The V2 block-config wire shape: the four promotion inputs are NESTED under
    # `promotionPolicy`, where V1's namespace config returned them flat.
    base = {"promotionPolicy": {"writeMode": "direct"}, "versioningEnabled": True}
    # A block with a usable major, unless the case under test says otherwise.
    base.setdefault("blockId", "blk-1")
    if "activeMajor" not in extra_config and "resolvableMajor" not in extra_config:
        base["resolvableMajor"] = 1
    payload = {"data": {**base, **extra_config}}
    # The shared SchemaClient's injected-client seam.
    resolver = mod.NamespaceConfigWriteModeResolver(http_client=_Client(payload), ttl_seconds=0)
    return mod.NamespaceConfigWriteModeResolver._fetch_config(resolver, "audio.transcript")


class TestAnUncoercibleBodyIsUnavailable:
    @pytest.mark.parametrize(
        "granularity",
        [
            pytest.param({"enabled": True, "targetDurationMs": "20s"}, id="non-numeric-target"),
            pytest.param({"enabled": True, "phrasePaddingMs": "lots"}, id="non-numeric-padding"),
            pytest.param({"enabled": True, "inclusionThreshold": "high"}, id="non-numeric-float"),
            pytest.param({"enabled": True, "policyVersion": "one"}, id="non-numeric-version"),
            pytest.param({"enabled": True, "textFields": 42}, id="non-iterable-textFields"),
            # `.items()` on a non-mapping raises AttributeError, which the caller's
            # `except (TypeError, ValueError)` does not catch — so these escaped as a 500 on
            # every write to the namespace. A LIST is the plausible mistake, because every
            # other role field IS a list.
            pytest.param(
                {"enabled": True, "aggregateFields": ["duration"]},
                id="aggregateFields-is-a-list",
            ),
            pytest.param(
                {"enabled": True, "aggregateFields": "mean"},
                id="aggregateFields-is-a-string",
            ),
            # A non-mapping policy raises AttributeError on `.get`, not
            # TypeError/ValueError, so it needed its own guard to reach the
            # fail-closed arm rather than escaping as a 500.
            pytest.param("enabled", id="policy-is-a-string"),
            pytest.param([{"enabled": True}], id="policy-is-a-list"),
            pytest.param(42, id="policy-is-a-number"),
        ],
    )
    def test_it_is_a_503_instead_of_a_500(self, resolver_module, granularity):
        with pytest.raises(SchemaUnavailableError):
            _fetch(resolver_module, granularity)

    def test_a_well_formed_policy_still_resolves(self, resolver_module):
        """The guard must not swallow a policy that is merely switched off or valid."""
        cfg = _fetch(
            resolver_module,
            {"enabled": True, "targetDurationMs": 20000, "phrasePaddingMs": 5000},
        )
        assert cfg["granularity"]["target_duration_ms"] == 20000
        assert cfg["granularity"]["phrase_padding_ms"] == 5000

    def test_a_well_formed_aggregate_map_still_resolves(self, resolver_module):
        """The new guard must not refuse the shape it exists to protect."""
        cfg = _fetch(
            resolver_module,
            {"enabled": True, "aggregateFields": {"confidence": "mean"}},
        )
        assert cfg["granularity"]["aggregate_fields"] == {"confidence": "mean"}

    def test_absent_aggregate_fields_are_an_authoritative_none(self, resolver_module):
        """A lane with no numeric multi-valued field needs no aggregate roles, so absence is
        a real answer and must not fail closed."""
        cfg = _fetch(resolver_module, {"enabled": True})
        assert cfg["granularity"]["aggregate_fields"] == {}

    def test_an_absent_policy_is_not_a_failure(self, resolver_module):
        cfg = _fetch(resolver_module, None)
        assert cfg["granularity"] is None


class TestAMalformedActiveMajorIsUnavailable:
    """`activeMajor` is what replaced V1's `schemaBindings`, and it is the new trust boundary.

    V1 asked each namespace to carry an explicit binding list, and the hazard was that
    `config.get("schemaBindings") or []` let any truthy non-list through — a bare string then
    stamped a committed version "compliant" on nothing but truthiness. V2 has no such list: a
    namespace IS a block, so the binding is derived from `blockId` + `activeMajor`.

    The failure mode therefore moved rather than disappeared. A non-integer `activeMajor`
    would be carried into a validator as the major to resolve, so it is refused here — and it
    must fail CLOSED, because unlike a malformed chunk policy this one feeds "compliant",
    which is a promotion-gate input.
    """

    @pytest.mark.parametrize(
        "active_major",
        [
            pytest.param("2", id="major-is-a-string"),
            pytest.param("latest", id="major-is-a-word"),
            pytest.param(1.5, id="major-is-a-float"),
            pytest.param({"major": 2}, id="major-is-a-dict"),
            pytest.param([2], id="major-is-a-list"),
            # `True` is an int in Python, so a bool would otherwise pass the isinstance
            # check and resolve as major 1.
            pytest.param(True, id="major-is-a-bool"),
        ],
    )
    def test_it_is_a_503_instead_of_a_500(self, resolver_module, active_major):
        with pytest.raises(SchemaUnavailableError):
            _fetch_active_major(resolver_module, active_major)

    def test_an_active_major_becomes_the_one_binding(self, resolver_module):
        cfg = _fetch_active_major(resolver_module, 3, block_id="blk-technical-audio")
        assert cfg["schema_bindings"] == [{"schemaId": "blk-technical-audio", "major": 3}]

    def test_no_active_major_is_refused_422(self, resolver_module):
        """A block whose only major is a draft has no contract to validate against.

        The write is refused 422 (no usable major); it is neither written unvalidated nor a 503.
        """
        with pytest.raises(NamespaceNoUsableMajor):
            _fetch_active_major(resolver_module, None)

    def test_a_deprecated_only_block_binds_to_its_resolvable_major(self, resolver_module):
        """lifecycle.json: deprecated is resolvable, writes are existing-assignments-only.

        The Schema service reports the newest deprecated major as ``resolvableMajor`` while
        ``activeMajor`` stays None. Binding to it is what lets the validator's SCHEMA-017
        rule run; binding to nothing (what this did) wrote the lane unvalidated.
        """
        cfg = _fetch_config(
            resolver_module,
            {"blockId": "blk-technical-audio", "activeMajor": None, "resolvableMajor": 2},
        )
        assert cfg["schema_bindings"] == [{"schemaId": "blk-technical-audio", "major": 2}]

    def test_the_resolvable_major_wins_when_both_are_present(self, resolver_module):
        cfg = _fetch_config(
            resolver_module,
            {"blockId": "blk-technical-audio", "activeMajor": 3, "resolvableMajor": 3},
        )
        assert cfg["schema_bindings"] == [{"schemaId": "blk-technical-audio", "major": 3}]

    def test_a_malformed_resolvable_major_is_unavailable(self, resolver_module):
        with pytest.raises(SchemaUnavailableError):
            _fetch_config(
                resolver_module,
                {"blockId": "blk-technical-audio", "activeMajor": None, "resolvableMajor": "2"},
            )

    def test_a_major_without_a_block_id_is_refused_422(self, resolver_module):
        """Half a binding is not a binding.

        A major with no block to apply it to cannot be resolved, so the namespace has no usable
        block rather than a lookup against an empty id.
        """
        resolver = resolver_module.NamespaceConfigWriteModeResolver(
            http_client=_Client({"data": {"activeMajor": 2}}), ttl_seconds=0
        )
        with pytest.raises(NamespaceNoUsableMajor):
            resolver._fetch_config("audio.transcript")


class TestAMalformedPromotionPolicyIsUnavailable:
    """The promotion inputs moved into a sub-mapping, so the sub-mapping is now coercible input.

    A non-mapping `promotionPolicy` would raise `AttributeError` on a chained `.get()`, and
    `AttributeError` is not in the caught set — so it would have surfaced as a 500 on every
    write to the namespace rather than as a 503.
    """

    @pytest.mark.parametrize(
        "promotion",
        [
            pytest.param("direct", id="policy-is-a-string"),
            pytest.param(42, id="policy-is-a-number"),
            pytest.param(["direct"], id="policy-is-a-list"),
        ],
    )
    def test_it_is_a_503_instead_of_a_500(self, resolver_module, promotion):
        with pytest.raises(SchemaUnavailableError):
            _fetch_config(resolver_module, {"promotionPolicy": promotion})

    def test_an_absent_promotion_policy_defaults_to_direct(self, resolver_module):
        """An ungoverned block returns defaults, not an absent policy — but be tolerant.

        A missing sub-mapping is read as "no promotion governance", which is `direct`, matching
        what the by-id config route returns for a block with no stored config row.
        """
        cfg = _fetch_config(resolver_module, {"promotionPolicy": None})
        assert cfg["write_mode"] == "direct"

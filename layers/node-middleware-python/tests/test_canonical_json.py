"""Canonical JSON + digest identity set.

Covers:

* Serializer rules (key ordering, null handling, minified output,
  string escapes, ECMAScript number form).
* Cross-runtime conformance vectors (``contracts/replay/canonical-json-vectors.json``)
  — the Python serializer must reproduce every vector byte-for-byte
  (AR-P2-4; the JS side asserts the same file).
* The digest derivation matrix (NFR-P2-4): config perturbation → digest
  change; ephemeral-field change → no change; input order independence.
* CRC64NVME read-verbatim helpers + absent-checksum handling.
* Property-based cross-checks (hypothesis) that canonicalization is
  deterministic and key-order independent.

"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from medialake_node_core.canonical_json import (
    EPHEMERAL_FIELDS,
    canonical_json,
    checksum_key,
    declared_input_set_digest,
    drop_ephemeral,
    normalize_inline_input,
    normalize_s3_input,
    read_checksum_verbatim,
    resolved_step_config_digest,
    sha256_digest,
    step_digest,
    step_replay_key,
)

_VECTORS_PATH = (
    Path(__file__).resolve().parents[2].parent
    / "contracts"
    / "replay"
    / "canonical-json-vectors.json"
)


# ---------------------------------------------------------------------------
# Serializer rules
# ---------------------------------------------------------------------------


class TestCanonicalSerializer:
    def test_keys_sorted_at_every_depth(self):
        value = {"b": {"z": 1, "a": 2}, "a": 0}
        assert canonical_json(value) == '{"a":0,"b":{"a":2,"z":1}}'

    def test_output_minified(self):
        assert " " not in canonical_json({"a": [1, 2], "b": {"c": 3}})

    def test_null_object_values_omitted(self):
        assert canonical_json({"a": None, "b": 1}) == '{"b":1}'

    def test_null_preserved_in_arrays(self):
        assert canonical_json([1, None, "x"]) == '[1,null,"x"]'

    def test_booleans_stay_booleans(self):
        assert canonical_json({"t": True, "f": False}) == '{"f":false,"t":true}'

    def test_unicode_kept_raw(self):
        # ensure_ascii would emit é — the JS twin emits raw UTF-8.
        assert canonical_json({"k": "café"}) == '{"k":"café"}'

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (0.1, "0.1"),
            (1.5e16, "15000000000000000"),
            (1e21, "1e+21"),
            (1e-7, "1e-7"),
            (0.000001, "0.000001"),
            (1.0, "1"),
            (-0.0, "0"),
            (250000000000000000000.0, "250000000000000000000"),
            (2.5e21, "2.5e+21"),
            (1.234e-7, "1.234e-7"),
            (3.141592653589793, "3.141592653589793"),
        ],
    )
    def test_ecmascript_number_form(self, value: float, expected: str):
        assert canonical_json(value) == expected

    def test_nan_and_infinity_rejected(self):
        with pytest.raises(ValueError):
            canonical_json(math.nan)
        with pytest.raises(ValueError):
            canonical_json(math.inf)

    def test_non_json_types_rejected(self):
        with pytest.raises(TypeError):
            canonical_json({"a": {1, 2}})
        with pytest.raises(TypeError):
            canonical_json({1: "non-string-key"})

    def test_string_escapes_match_json_stringify(self):
        assert canonical_json('tab\there "q" b\\s') == '"tab\\there \\"q\\" b\\\\s"'
        assert canonical_json("line1\nline2") == '"line1\\nline2"'


# ---------------------------------------------------------------------------
# Cross-runtime conformance vectors (AR-P2-4)
# ---------------------------------------------------------------------------


class TestConformanceVectors:
    @pytest.fixture(scope="class")
    def vectors(self) -> list[dict]:
        doc = json.loads(_VECTORS_PATH.read_text(encoding="utf-8"))
        assert doc["vectors"], "vectors file must not be empty"
        return doc["vectors"]

    def test_every_vector_serializes_byte_identically(self, vectors: list[dict]):
        for vector in vectors:
            assert canonical_json(vector["input"]) == vector["canonical"], vector["name"]

    def test_every_vector_digest_matches(self, vectors: list[dict]):
        for vector in vectors:
            assert sha256_digest(vector["input"]) == vector["sha256"], vector["name"]


# ---------------------------------------------------------------------------
# Digest derivation matrix (NFR-P2-4)
# ---------------------------------------------------------------------------

_BASE_CONFIG = {
    "output_format": "mp4",
    "resolution": {"width": 1280, "height": 720},
    "bitrate_kbps": 2500,
}


class TestDigestMatrix:
    def test_config_perturbation_changes_digest(self):
        perturbed = {**_BASE_CONFIG, "bitrate_kbps": 2501}
        assert resolved_step_config_digest(_BASE_CONFIG) != resolved_step_config_digest(perturbed)

    def test_ephemeral_field_change_does_not_change_digest(self):
        with_ephemeral = {**_BASE_CONFIG, "correlation_id": "abc", "retryCount": 3}
        assert resolved_step_config_digest(_BASE_CONFIG) == resolved_step_config_digest(
            with_ephemeral
        )

    def test_nested_ephemeral_fields_dropped(self):
        nested = {"outer": {"traceId": "t-1", "keep": 1}}
        assert drop_ephemeral(nested) == {"outer": {"keep": 1}}

    def test_key_order_independence(self):
        a = {"x": 1, "y": {"m": 2, "n": 3}}
        b = {"y": {"n": 3, "m": 2}, "x": 1}
        assert sha256_digest(a) == sha256_digest(b)

    def test_input_order_independence(self):
        s3 = normalize_s3_input(
            role="source_video",
            s3_uri="s3://b/k.mov",
            checksum={"algorithm": "CRC64NVME", "value": "v1"},
            content_type="video/quicktime",
        )
        inline = normalize_inline_input(role="overlay", value={"text": "hi"})
        assert declared_input_set_digest([s3, inline]) == declared_input_set_digest([inline, s3])

    def test_input_content_change_changes_digest(self):
        mk = lambda value: normalize_s3_input(  # noqa: E731
            role="src",
            s3_uri="s3://b/k",
            checksum={"algorithm": "CRC64NVME", "value": value},
        )
        assert declared_input_set_digest([mk("v1")]) != declared_input_set_digest([mk("v2")])

    def test_inline_value_digest_is_canonical(self):
        one = normalize_inline_input(role="r", value={"a": 1, "b": 2})
        two = normalize_inline_input(role="r", value={"b": 2, "a": 1})
        assert one["valueDigest"] == two["valueDigest"]

    def test_code_digest_change_changes_step_digest(self):
        kwargs = dict(
            step_name="proxy-transcode",
            node_id="proxy-transcode",
            node_version="v4.0.0",
            runtime="python3.13",
            handler_identity="handler.execute",
        )
        d1 = step_digest(code_package_digest="sha256:aaa", **kwargs)
        d2 = step_digest(code_package_digest="sha256:bbb", **kwargs)
        assert d1 != d2

    def test_step_replay_key_sensitive_to_every_component(self):
        base = dict(
            tenant_id="t1",
            environment_id="prod",
            asset_id="asset-1",
            asset_checksum="CRC64NVME:abc",
            pipeline_digest="sha256:p",
            step_name="s",
            step_digest="sha256:sd",
            resolved_step_config_digest="sha256:cfg",
            declared_input_set_digest="sha256:in",
            allow_reuse=True,
        )
        baseline = step_replay_key(**base)
        for field, new_value in [
            ("tenant_id", "t2"),
            ("environment_id", "dev"),
            ("asset_id", "asset-2"),
            ("asset_checksum", "CRC64NVME:xyz"),
            ("pipeline_digest", "sha256:q"),
            ("step_name", "s2"),
            ("step_digest", "sha256:sd2"),
            ("resolved_step_config_digest", "sha256:cfg2"),
            ("declared_input_set_digest", "sha256:in2"),
            ("allow_reuse", False),
        ]:
            assert step_replay_key(**{**base, field: new_value}) != baseline, field

    def test_digest_format(self):
        digest = sha256_digest({"a": 1})
        assert digest.startswith("sha256:")
        assert len(digest) == len("sha256:") + 64


# ---------------------------------------------------------------------------
# CRC64NVME read-verbatim
# ---------------------------------------------------------------------------


class TestChecksumVerbatim:
    def test_reads_checksum_object_verbatim(self):
        component = {"checksum": {"algorithm": "CRC64NVME", "value": "AbC/12=="}}
        checksum = read_checksum_verbatim(component)
        assert checksum == {"algorithm": "CRC64NVME", "value": "AbC/12=="}
        assert checksum_key(checksum) == "CRC64NVME:AbC/12=="

    def test_reads_flat_checksum_value(self):
        assert read_checksum_verbatim({"checksum_value": "zZz"}) == {
            "algorithm": "CRC64NVME",
            "value": "zZz",
        }

    def test_absent_checksum_returns_none(self):
        # Reuse is never decided against an absent checksum — the
        # caller marks the step non-reusable when this returns None.
        assert read_checksum_verbatim({}) is None
        assert read_checksum_verbatim({"checksum": {}}) is None
        assert read_checksum_verbatim({"checksum": {"algorithm": "CRC64NVME"}}) is None

    def test_value_never_re_encoded(self):
        # A padded base64-looking value must round-trip untouched.
        raw = "3q2+7w=="
        checksum = read_checksum_verbatim({"checksum": {"value": raw}})
        assert checksum["value"] == raw


# ---------------------------------------------------------------------------
# Property-based (hypothesis)
# ---------------------------------------------------------------------------

_json_scalars = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(2**53), max_value=2**53),
    st.floats(allow_nan=False, allow_infinity=False),
    st.text(max_size=40),
)

_json_values = st.recursive(
    _json_scalars,
    lambda children: st.one_of(
        st.lists(children, max_size=5),
        st.dictionaries(st.text(max_size=10), children, max_size=5),
    ),
    max_leaves=25,
)


class TestProperties:
    @settings(max_examples=200, deadline=None)
    @given(_json_values)
    def test_canonicalization_is_deterministic(self, value):
        assert canonical_json(value) == canonical_json(value)

    @settings(max_examples=200, deadline=None)
    @given(st.dictionaries(st.text(max_size=10), _json_scalars, max_size=8))
    def test_key_insertion_order_never_matters(self, mapping):
        reordered = dict(reversed(list(mapping.items())))
        assert canonical_json(mapping) == canonical_json(reordered)

    @settings(max_examples=200, deadline=None)
    @given(_json_values)
    def test_output_parses_back_to_equivalent_value(self, value):
        parsed = json.loads(canonical_json(value))
        # Round-trip modulo dropped null object values.
        assert canonical_json(parsed) == canonical_json(value)

    @settings(max_examples=100, deadline=None)
    @given(st.dictionaries(st.sampled_from(sorted(EPHEMERAL_FIELDS)), st.integers(), max_size=5))
    def test_ephemeral_only_configs_digest_like_empty(self, ephemeral_config):
        assert resolved_step_config_digest(ephemeral_config) == resolved_step_config_digest({})

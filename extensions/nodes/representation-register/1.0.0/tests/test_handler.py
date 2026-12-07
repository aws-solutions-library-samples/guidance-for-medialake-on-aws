"""Unit tests for the representation-register pipeline node.

Tests:
- promote mode: resolves source_original rep, calls reclassify_representation,
  returns new purposes list.
- derive mode: resolves input rep, calls register_representation with
  derived_from set, returns new representationId.
- Missing mode config raises ValueError.
- Missing asset_id in inputs raises ValueError.
- PurposeForbidden propagated from reclassify_representation.

Requirements validated: promote (5.1), derive (5.2)
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import (
    InvalidModeError,
    handler,
)

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass
class FakeAssetAccessor:
    """Fake asset accessor for testing promote and derive paths."""

    # Preset resolve return values keyed by asset_id
    resolve_responses: dict = field(default_factory=dict)
    # Preset reclassify return value
    reclassify_response: dict = field(
        default_factory=lambda: {
            "asset_id": "asset-aaa",
            "representation_id": "rep-src",
            "purposes": ["source/original", "source/original"],
            "version_id": "ver-2",
            "technical_changed": False,
        }
    )
    # Preset register_representation return value
    register_response: dict = field(
        default_factory=lambda: {
            "asset_id": "asset-aaa",
            "representation_id": "rep-new-123",
            "purposes": ["proxy/editing"],
        }
    )
    # Track calls
    reclassify_calls: list = field(default_factory=list)
    register_calls: list = field(default_factory=list)
    resolve_calls: list = field(default_factory=list)

    # Optional errors to raise
    reclassify_error: Exception | None = None
    register_error: Exception | None = None
    resolve_error: Exception | None = None

    def resolve_subject(self, asset_id: str, *, accepts: list[str], **kwargs):
        """Return a ResolvedSubject, or raise the way the real resolver does."""
        from node_middleware.assets import ResolvedComponent, ResolvedSubject

        self.resolve_calls.append({"asset_id": asset_id, "accepts": list(accepts), **kwargs})
        if self.resolve_error:
            raise self.resolve_error
        for purpose in accepts:
            key = (asset_id, purpose)
            if key in self.resolve_responses:
                return self.resolve_responses[key]
        return ResolvedSubject(
            asset_id=asset_id,
            representation_id="rep-src-001",
            purpose=accepts[0],
            purpose_requested=list(accepts),
            structure="single_file",
            primary_component_id="comp-1",
            components=[
                ResolvedComponent(
                    component_id="comp-1",
                    role="primary",
                    uri="s3://content-bucket/tenants/t-abc123/assets/asset-aaa/original.mov",
                )
            ],
            _signed=True,
        )

    def reclassify_representation(
        self,
        *,
        asset_id: str,
        representation_id: str,
        add_purposes: list[str],
        remove_purposes=None,
        technical=None,
        status=None,
    ) -> dict:
        self.reclassify_calls.append(
            {
                "asset_id": asset_id,
                "representation_id": representation_id,
                "add_purposes": add_purposes,
                "remove_purposes": remove_purposes,
                "technical": technical,
                "status": status,
            }
        )
        if self.reclassify_error:
            raise self.reclassify_error
        return self.reclassify_response

    def register_representation(
        self,
        asset_id: str,
        *,
        purposes: list[str],
        structure: str,
        technical: dict,
        derived_from: dict | None,
        components: list[dict],
        size_bytes: int | None = None,
        representation_id: str | None = None,
        require_pending_tag_clear: bool = False,
    ) -> dict:
        self.register_calls.append(
            {
                "asset_id": asset_id,
                "purposes": purposes,
                "structure": structure,
                "technical": technical,
                "derived_from": derived_from,
                "components": components,
                "size_bytes": size_bytes,
                "representation_id": representation_id,
                "require_pending_tag_clear": require_pending_tag_clear,
            }
        )
        if self.register_error:
            raise self.register_error
        return self.register_response


@dataclass
class FakeNodeContext:
    """Fake NodeContext for testing."""

    pipeline_id: str = "pipe-def456"
    execution_id: str = "exec-ghi789"
    correlation_id: str = "corr-jkl012"
    tenant_id: str = "t-abc123"
    node_id: str = "representation-register"
    instance_id: str = "n_rep_register"
    version: str = "1.0.0"
    retry_attempt: int = 0
    parent_pipeline_id: str | None = None
    parent_execution_id: str | None = None
    config: dict = field(default_factory=dict)
    assets: Any = None
    s3: Any = None
    time: Any = None
    events: Any = None
    http: Any = None
    logger: Any = None
    data_bucket: str = "mlake-dev-pipeline-data"
    execution_prefix: str = "executions/t-abc123/pipe-def456/exec-ghi789/"


@dataclass
class FakeNodeInput:
    """Fake NodeInput for testing."""

    data: dict = field(default_factory=dict)
    source_instance_id: str = "n_upstream"
    source_handle: str = ""
    artifacts: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_promote_ctx(assets=None, extra_config=None):
    """Build a FakeNodeContext configured for promote mode."""
    config = {
        "mode": "promote",
        "assetId": "asset-aaa",
        "addPurposes": ["source/original"],
    }
    if extra_config:
        config.update(extra_config)
    return FakeNodeContext(
        assets=assets or FakeAssetAccessor(),
        config=config,
        logger=MagicMock(),
    )


def make_derive_ctx(assets=None, extra_config=None):
    """Build a FakeNodeContext configured for derive mode."""
    config = {
        "mode": "derive",
        "assetId": "asset-aaa",
        "outputPurposes": ["proxy/editing"],
        "outputStructure": "single_file",
        "outputTechnical": {"codec": "H264", "bitrate_kbps": 3000},
        "outputComponents": [
            {"role": "primary", "uri": "s3://bucket/tenants/t/assets/a/proxy.mp4"}
        ],
    }
    if extra_config:
        config.update(extra_config)
    return FakeNodeContext(
        assets=assets or FakeAssetAccessor(),
        config=config,
        logger=MagicMock(),
    )


def make_inputs(asset_id="asset-aaa"):
    """Build a FakeNodeInput with an asset_id in data."""
    return FakeNodeInput(data={"asset_id": asset_id})


# ---------------------------------------------------------------------------
# Tests: promote mode
# ---------------------------------------------------------------------------


class TestPromoteMode:
    """Tests for promote mode (metadata-only reclassification)."""

    def test_promote_calls_reclassify_with_correct_args(self):
        """Promote mode calls reclassify_representation with add_purposes from config."""
        assets = FakeAssetAccessor()
        ctx = make_promote_ctx(assets=assets)
        inputs = make_inputs()

        handler.__wrapped__(ctx, inputs)

        assert len(assets.reclassify_calls) == 1
        call = assets.reclassify_calls[0]
        assert call["asset_id"] == "asset-aaa"
        assert call["representation_id"] == "rep-src-001"  # from resolve()
        assert call["add_purposes"] == ["source/original"]

    def test_promote_resolves_source_original_purpose(self):
        """Promote mode calls resolve with purpose='source_original'."""
        assets = FakeAssetAccessor()
        ctx = make_promote_ctx(assets=assets)
        inputs = make_inputs()

        handler.__wrapped__(ctx, inputs)

        assert len(assets.resolve_calls) == 1
        call = assets.resolve_calls[0]
        assert call["asset_id"] == "asset-aaa"
        assert call["accepts"] == ["source/original"]

    def test_promote_returns_new_purposes(self):
        """Promote mode returns the updated purposes list from reclassify."""
        from node_middleware.assets import ResolvedComponent, ResolvedSubject

        assets = FakeAssetAccessor(
            resolve_responses={
                ("asset-aaa", "source/original"): ResolvedSubject(
                    asset_id="asset-aaa",
                    representation_id="rep-src-001",
                    purpose="source/original",
                    purpose_requested=["source/original"],
                    structure="single_file",
                    primary_component_id="comp-1",
                    components=[
                        ResolvedComponent(
                            component_id="comp-1",
                            role="primary",
                            uri="s3://bucket/original.mov",
                        )
                    ],
                    _signed=True,
                )
            },
            reclassify_response={
                "asset_id": "asset-aaa",
                "representation_id": "rep-src-001",
                "purposes": ["source/original", "source/original"],
                "version_id": "ver-2",
                "technical_changed": False,
            },
        )
        ctx = make_promote_ctx(assets=assets)
        inputs = make_inputs()

        result = handler.__wrapped__(ctx, inputs)

        assert result.data["mode"] == "promote"
        assert result.data["asset_id"] == "asset-aaa"
        assert result.data["representation_id"] == "rep-src-001"
        assert "source/original" in result.data["purposes"]
        assert "source/original" in result.data["purposes"]

    def test_promote_does_not_call_register(self):
        """Promote mode must not call register_representation."""
        assets = FakeAssetAccessor()
        ctx = make_promote_ctx(assets=assets)
        inputs = make_inputs()

        handler.__wrapped__(ctx, inputs)

        assert len(assets.register_calls) == 0

    def test_promote_passes_technical_when_configured(self):
        """When technicalOverride is set in config, it is forwarded to reclassify."""
        assets = FakeAssetAccessor()
        ctx = make_promote_ctx(
            assets=assets,
            extra_config={"technicalOverride": {"duration_seconds": 120.5}},
        )
        inputs = make_inputs()

        handler.__wrapped__(ctx, inputs)

        call = assets.reclassify_calls[0]
        assert call["technical"] == {"duration_seconds": 120.5}

    def test_promote_propagates_purpose_forbidden(self):
        """PurposeForbidden raised by reclassify propagates to caller."""
        from node_middleware.assets import PurposeForbidden

        assets = FakeAssetAccessor(
            reclassify_error=PurposeForbidden("master not allowed on source_original")
        )
        ctx = make_promote_ctx(assets=assets)
        inputs = make_inputs()

        with pytest.raises(PurposeForbidden, match="master not allowed"):
            handler.__wrapped__(ctx, inputs)

    def test_promote_uses_asset_id_from_config(self):
        """Asset ID is read from ctx.config['assetId'] (pre-resolved by preflight)."""
        assets = FakeAssetAccessor()
        ctx = make_promote_ctx(assets=assets, extra_config={"assetId": "asset-bbb"})
        inputs = make_inputs(asset_id="asset-bbb")

        handler.__wrapped__(ctx, inputs)

        call = assets.resolve_calls[0]
        assert call["asset_id"] == "asset-bbb"


# ---------------------------------------------------------------------------
# Tests: derive mode
# ---------------------------------------------------------------------------


class TestDeriveMode:
    """Tests for derive mode (register new representation with bytes)."""

    def test_derive_calls_register_representation(self):
        """Derive mode calls register_representation with all required fields."""
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(assets=assets)
        inputs = make_inputs()

        handler.__wrapped__(ctx, inputs)

        assert len(assets.register_calls) == 1

    def test_derive_sets_derived_from(self):
        """Derive mode passes derived_from with the source representation_id."""
        from node_middleware.assets import ResolvedComponent, ResolvedSubject

        assets = FakeAssetAccessor(
            resolve_responses={
                ("asset-aaa", "source/original"): ResolvedSubject(
                    asset_id="asset-aaa",
                    representation_id="rep-src-999",
                    purpose="source/original",
                    purpose_requested=["source/original"],
                    structure="single_file",
                    primary_component_id="comp-1",
                    components=[
                        ResolvedComponent(
                            component_id="comp-1",
                            role="primary",
                            uri="s3://bucket/original.mov",
                        )
                    ],
                    _signed=True,
                )
            }
        )
        ctx = make_derive_ctx(assets=assets)
        inputs = make_inputs()

        handler.__wrapped__(ctx, inputs)

        call = assets.register_calls[0]
        assert call["derived_from"] == {"representationId": "rep-src-999"}
        # Without an explicit pointer the node resolved source/original itself.
        assert assets.resolve_calls[0]["accepts"] == ["source/original"]

    # --- 1.2.0: explicit identity and lineage -------------------------------

    def test_explicit_derived_from_skips_the_source_resolve(self):
        """Lineage names the representation that was actually read (the presign
        step's id), so a derivative of a proxy no longer claims the master as parent."""
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(
            assets=assets, extra_config={"derivedFromRepresentationId": "rep-proxy-7"}
        )

        result = handler.__wrapped__(ctx, make_inputs())

        assert assets.resolve_calls == []
        assert assets.register_calls[0]["derived_from"] == {"representationId": "rep-proxy-7"}
        assert result.data["derived_from_representation_id"] == "rep-proxy-7"
        assert result.data["source_representation_id"] == "rep-proxy-7"  # 1.1.0 alias

    def test_derived_from_resolves_a_node_output_reference(self):
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={
                "derivedFromRepresentationId": "{{nodes.n_presign.output.representation_id}}"
            },
        )
        inputs = FakeNodeInput(data={"asset_id": "asset-aaa", "representation_id": "rep-signed"})

        handler.__wrapped__(ctx, inputs)

        assert assets.resolve_calls == []
        assert assets.register_calls[0]["derived_from"] == {"representationId": "rep-signed"}

    def test_unresolved_derived_from_falls_back_to_source_original(self):
        """An upstream that never emitted the field leaves a '{{...}}' literal: that is
        absent, not a pointer, so the 1.1.0 fallback applies."""
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={"derivedFromRepresentationId": "{{nodes.n_x.output.missing}}"},
        )

        handler.__wrapped__(ctx, FakeNodeInput(data={"asset_id": "asset-aaa"}))

        assert assets.resolve_calls[0]["accepts"] == ["source/original"]
        assert assets.register_calls[0]["derived_from"] == {"representationId": "rep-src-001"}

    def test_output_representation_id_is_passed_through(self):
        """The producer's deterministic id reaches the catalog untouched."""
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={"outputRepresentationId": "{{nodes.n_norm.output.representation_id}}"},
        )
        inputs = FakeNodeInput(data={"asset_id": "asset-aaa", "representation_id": "rep-det-abc"})

        handler.__wrapped__(ctx, inputs)

        assert assets.register_calls[0]["representation_id"] == "rep-det-abc"

    def test_no_output_representation_id_lets_the_catalog_mint(self):
        assets = FakeAssetAccessor()
        handler.__wrapped__(make_derive_ctx(assets=assets), make_inputs())
        assert assets.register_calls[0]["representation_id"] is None

    @pytest.mark.parametrize(
        ("response", "outcome"),
        [
            ({"version_id": "ver-1", "created": True, "superseded_from": None}, "created"),
            ({"version_id": "ver-3", "created": False, "superseded_from": None}, "reaffirmed"),
            ({"version_id": "ver-4", "created": False, "superseded_from": "ver-3"}, "superseded"),
            ({}, "created"),  # an Asset Service predating the outcome fields
        ],
    )
    def test_outcome_reports_what_the_catalog_did(self, response, outcome):
        assets = FakeAssetAccessor(
            register_response={
                "asset_id": "asset-aaa",
                "representation_id": "rep-det-abc",
                "purposes": ["analysis/speech"],
                **response,
            }
        )
        result = handler.__wrapped__(make_derive_ctx(assets=assets), make_inputs())

        assert result.data["outcome"] == outcome
        assert result.data["version_id"] == response.get("version_id")
        assert result.data["superseded_from"] == response.get("superseded_from")

    def test_derive_returns_new_representation_id(self):
        """Derive mode returns the representationId from register_representation."""
        assets = FakeAssetAccessor(
            register_response={
                "asset_id": "asset-aaa",
                "representation_id": "rep-new-456",
                "purposes": ["proxy/editing"],
            }
        )
        ctx = make_derive_ctx(assets=assets)
        inputs = make_inputs()

        result = handler.__wrapped__(ctx, inputs)

        assert result.data["mode"] == "derive"
        assert result.data["representation_id"] == "rep-new-456"
        assert result.data["asset_id"] == "asset-aaa"
        assert result.data["purposes"] == ["proxy/editing"]

    def test_derive_uses_output_purposes_from_config(self):
        """Derive mode passes outputPurposes from config to register_representation."""
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={"outputPurposes": ["web_proxy", "mobile_proxy"]},
        )
        inputs = make_inputs()

        handler.__wrapped__(ctx, inputs)

        call = assets.register_calls[0]
        assert call["purposes"] == ["web_proxy", "mobile_proxy"]

    def test_derive_uses_output_structure_from_config(self):
        """Derive mode passes outputStructure from config to register_representation."""
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={"outputStructure": "adaptive_manifest"},
        )
        inputs = make_inputs()

        handler.__wrapped__(ctx, inputs)

        call = assets.register_calls[0]
        assert call["structure"] == "adaptive_manifest"

    def test_derive_uses_output_components_from_config(self):
        """Derive mode passes outputComponents from config to register_representation."""
        components = [
            {"role": "primary", "uri": "s3://bucket/a.mp4"},
            {"role": "secondary", "uri": "s3://bucket/b.mp4"},
        ]
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={"outputComponents": components},
        )
        inputs = make_inputs()

        handler.__wrapped__(ctx, inputs)

        call = assets.register_calls[0]
        assert call["components"] == components

    def test_derive_resolves_output_components_node_ref(self):
        """A {{nodes.*.output.*}} outputComponents ref resolves from upstream output."""
        components = [
            {
                "kind": "video",
                "format": "mp4",
                "locations": [
                    {"provider": "s3", "uri": "s3://derived/proxy.mp4", "origin": "managed"}
                ],
            }
        ]
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={"outputComponents": "{{nodes.n_s3copy.output.copied.components}}"},
        )
        inputs = FakeNodeInput(data={"asset_id": "asset-aaa", "copied": {"components": components}})

        handler.__wrapped__(ctx, inputs)

        call = assets.register_calls[0]
        assert call["components"] == components

    def test_derive_resolves_output_technical_node_ref(self):
        """A {{nodes.*.output.*}} outputTechnical ref resolves from upstream output."""
        technical = {"codec": "H264", "duration_seconds": 12.0}
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={"outputTechnical": "{{nodes.n_s3copy.output.technical}}"},
        )
        inputs = FakeNodeInput(data={"asset_id": "asset-aaa", "technical": technical})

        handler.__wrapped__(ctx, inputs)

        call = assets.register_calls[0]
        assert call["technical"] == technical

    def test_derive_forwards_resolved_size_bytes(self):
        """The measured size reaches the Asset Service.

        Every pipeline-produced representation used to record size_bytes=None,
        because the middleware client had no way to send a size — while the
        encoders already HeadObject their output and stashed the number in
        `technical` under three different key names. This is the plumbing that was
        missing; without it an asset's total storage cannot be summed.
        """
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={"outputSizeBytes": "{{nodes.n_s3copy.output.technical.file_size_bytes}}"},
        )
        inputs = FakeNodeInput(
            data={"asset_id": "asset-aaa", "technical": {"file_size_bytes": 368798894}}
        )

        handler.__wrapped__(ctx, inputs)

        assert assets.register_calls[0]["size_bytes"] == 368798894

    def test_derive_size_bytes_absent_when_not_configured(self):
        """No size configured means no size claimed — not a zero."""
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(assets=assets)

        handler.__wrapped__(ctx, FakeNodeInput(data={"asset_id": "asset-aaa"}))

        assert assets.register_calls[0]["size_bytes"] is None

    @pytest.mark.parametrize(
        "raw,expected",
        [
            (368798894, 368798894),
            # JSON numbers round-trip through float.
            (368798894.0, 368798894),
            ("368798894", 368798894),
            (0, 0),
            # Unusable values must record NO size rather than a wrong one: a bogus
            # number would be summed into the asset's storage total and skew it.
            (None, None),
            ("", None),
            ("   ", None),
            ("not-a-number", None),
            # An unresolved reference literal.
            ("{{nodes.n_missing.output.size}}", None),
            (-1, None),
            (1.5, None),
            (True, None),
        ],
    )
    def test_derive_coerces_size_bytes(self, raw, expected):
        """A resolved size arrives as int, float or string depending on producer."""
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(assets=assets, extra_config={"outputSizeBytes": raw})

        handler.__wrapped__(ctx, FakeNodeInput(data={"asset_id": "asset-aaa"}))

        assert assets.register_calls[0]["size_bytes"] == expected

    def test_derive_unresolvable_component_ref_skips_registration(self):
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={"outputComponents": "{{nodes.n_s3copy.output.copied.components}}"},
        )
        # inputs.data lacks "copied" → ref resolves to None → skip
        inputs = make_inputs()

        out = handler.__wrapped__(ctx, inputs)

        assert len(assets.register_calls) == 0
        assert out.data["status"] == "skipped_no_components"
        assert out.data["representation_id"] is None

    def test_derive_empty_component_list_skips_registration(self):
        """A literal empty component list skips the same way."""
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(assets=assets, extra_config={"outputComponents": []})

        out = handler.__wrapped__(ctx, make_inputs())

        assert len(assets.register_calls) == 0
        assert out.data["status"] == "skipped_no_components"

    def test_derive_does_not_call_reclassify(self):
        """Derive mode must not call reclassify_representation."""
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(assets=assets)
        inputs = make_inputs()

        handler.__wrapped__(ctx, inputs)

        assert len(assets.reclassify_calls) == 0

    def test_derive_resolves_source_original(self):
        """Derive mode resolves the SOURCE purpose only, to obtain lineage.

        No fallback list: a derived-from pointer at a proxy would record the wrong
        ancestry, and nothing downstream could detect it.
        """
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(assets=assets)
        inputs = make_inputs()

        handler.__wrapped__(ctx, inputs)

        resolve_call = assets.resolve_calls[0]
        assert resolve_call["accepts"] == ["source/original"]

    def test_derive_propagates_register_error(self):
        """Errors from register_representation propagate to caller."""
        assets = FakeAssetAccessor(register_error=RuntimeError("Asset Service unavailable"))
        ctx = make_derive_ctx(assets=assets)
        inputs = make_inputs()

        with pytest.raises(RuntimeError, match="Asset Service unavailable"):
            handler.__wrapped__(ctx, inputs)


# ---------------------------------------------------------------------------
# Tests: invalid / edge cases
# ---------------------------------------------------------------------------


class TestInvalidConfig:
    """Tests for invalid configuration handling."""

    def test_invalid_mode_raises_invalid_mode_error(self):
        """An unrecognised mode raises InvalidModeError."""
        ctx = FakeNodeContext(
            assets=FakeAssetAccessor(),
            config={"mode": "bananas", "assetId": "asset-aaa"},
            logger=MagicMock(),
        )
        inputs = make_inputs()

        with pytest.raises(InvalidModeError, match="bananas"):
            handler.__wrapped__(ctx, inputs)

    def test_missing_mode_raises_invalid_mode_error(self):
        """Missing mode key raises InvalidModeError."""
        ctx = FakeNodeContext(
            assets=FakeAssetAccessor(),
            config={"assetId": "asset-aaa"},
            logger=MagicMock(),
        )
        inputs = make_inputs()

        with pytest.raises(InvalidModeError):
            handler.__wrapped__(ctx, inputs)

    def test_missing_asset_id_raises_value_error(self):
        """Missing assetId in config raises ValueError."""
        ctx = FakeNodeContext(
            assets=FakeAssetAccessor(),
            config={"mode": "promote", "addPurposes": ["source/original"]},
            logger=MagicMock(),
        )
        inputs = make_inputs()

        with pytest.raises(ValueError, match="assetId"):
            handler.__wrapped__(ctx, inputs)

    def test_promote_missing_add_purposes_raises_value_error(self):
        """Missing addPurposes in promote config raises ValueError."""
        ctx = FakeNodeContext(
            assets=FakeAssetAccessor(),
            config={"mode": "promote", "assetId": "asset-aaa"},
            logger=MagicMock(),
        )
        inputs = make_inputs()

        with pytest.raises(ValueError, match="addPurposes"):
            handler.__wrapped__(ctx, inputs)

    def test_derive_missing_output_purposes_raises_value_error(self):
        """Missing outputPurposes in derive config raises ValueError."""
        ctx = FakeNodeContext(
            assets=FakeAssetAccessor(),
            config={
                "mode": "derive",
                "assetId": "asset-aaa",
                "outputStructure": "single_file",
                "outputTechnical": {},
                "outputComponents": [],
            },
            logger=MagicMock(),
        )
        inputs = make_inputs()

        with pytest.raises(ValueError, match="outputPurposes"):
            handler.__wrapped__(ctx, inputs)


# ---------------------------------------------------------------------------
# Tests: pending-source guard (Fix #2)
# ---------------------------------------------------------------------------


class TestAnUnresolvableSourceIsAHardFailure:
    """Both modes refuse rather than reporting a deferred-looking success.

    These replace a "pending_source" output shape. A promote with no source
    representation has nothing to reclassify and a derive has no ancestry to point
    at — reporting ``pending`` told the caller to wait for something that was never
    going to arrive, and the run recorded as successful.
    """

    def _unresolvable(self):
        from node_middleware.assets import SubjectUnresolvedError

        return SubjectUnresolvedError(
            "no representation on 'asset-aaa' for accepts=['source/original']",
            asset_id="asset-aaa",
            accepts=["source/original"],
        )

    def test_promote_raises_and_names_the_asset(self):
        assets = FakeAssetAccessor(resolve_error=self._unresolvable())
        with pytest.raises(ValueError, match="asset-aaa"):
            handler.__wrapped__(make_promote_ctx(assets=assets), make_inputs())

    def test_promote_does_not_reclassify_when_the_source_is_unresolvable(self):
        assets = FakeAssetAccessor(resolve_error=self._unresolvable())
        with pytest.raises(ValueError):
            handler.__wrapped__(make_promote_ctx(assets=assets), make_inputs())
        assert assets.reclassify_calls == []

    def test_derive_raises_and_names_the_asset(self):
        assets = FakeAssetAccessor(resolve_error=self._unresolvable())
        with pytest.raises(ValueError, match="asset-aaa"):
            handler.__wrapped__(make_derive_ctx(assets=assets), make_inputs())

    def test_derive_does_not_register_when_the_source_is_unresolvable(self):
        assets = FakeAssetAccessor(resolve_error=self._unresolvable())
        with pytest.raises(ValueError):
            handler.__wrapped__(make_derive_ctx(assets=assets), make_inputs())
        assert assets.register_calls == []


# ---------------------------------------------------------------------------
# The declared output IS the emitted output
# ---------------------------------------------------------------------------
#
# Gate G15 resolves shipped references against output_schema; nothing else holds that
# declaration to what the handler returns. Each mode returns its own subset through the
# one handle, so each is checked with exactly the other modes' fields excused.

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(os.path.join(os.path.dirname(__file__), "..", "node-manifest.json"))

#: Fields only a derive writes.
_DERIVE_ONLY = [
    "outcome",
    "derived_from_representation_id",
    "derived_from_representation_version_id",
    "source_representation_id",
    "superseded_from",
    "embedded_standard",
    "embedded_version",
]


class TestTheDeclaredOutputIsTheEmittedOutput:
    def test_promote(self):
        out = handler.__wrapped__(make_promote_ctx(), make_inputs())
        assert_output_matches_manifest(
            out.data, _MANIFEST, absent_ok=[*_DERIVE_ONLY, "status"], label="promote"
        )

    def test_derive(self):
        out = handler.__wrapped__(make_derive_ctx(), make_inputs())
        assert_output_matches_manifest(
            out.data, _MANIFEST, absent_ok=["status", "technical_changed"], label="derive"
        )

    def test_derive_skipped_for_no_components(self):
        ctx = make_derive_ctx(extra_config={"outputComponents": []})
        out = handler.__wrapped__(ctx, make_inputs())
        assert out.data["status"] == "skipped_no_components"
        assert_output_matches_manifest(
            out.data,
            _MANIFEST,
            absent_ok=[*_DERIVE_ONLY, "purposes", "version_id", "technical_changed"],
            label="derive skipped",
        )


class TestEmbeddedMetadataPublication:
    @pytest.mark.parametrize(
        ("response", "outcome"),
        [
            ({"version_id": "ver-1", "created": True}, "created"),
            ({"version_id": "ver-3", "created": False}, "reaffirmed"),
            ({"version_id": "ver-4", "created": False, "superseded_from": "ver-3"}, "superseded"),
        ],
    )
    def test_publish_after_every_successful_registration_outcome(self, response, outcome):
        events = MagicMock()
        assets = FakeAssetAccessor(
            register_response={
                "asset_id": "asset-aaa",
                "representation_id": "rep-text",
                "purposes": ["text/transcript"],
                **response,
            }
        )
        summary = {"schema": "medialake.transcription.summary/v1", "sentence_count": 7}
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={
                "embedStandard": "transcription",
                "embeddedMetadata": summary,
            },
        )
        ctx.events = events

        result = handler.__wrapped__(ctx, make_inputs())

        assert result.data["outcome"] == outcome
        assert result.data["embedded_standard"] == "transcription"
        assert result.data["embedded_version"] == response["version_id"]
        events.publish.assert_called_once_with(
            "EmbeddedMetadataExtracted",
            {
                "tenant_id": "t-abc123",
                "asset_id": "asset-aaa",
                "representation_id": "rep-text",
                "version_id": response["version_id"],
                "standards": {"transcription": summary},
                "execution_id": "exec-ghi789",
                "node_id": "representation-register",
            },
        )

    def test_source_path_is_independent_of_representation_technical_metadata(self):
        events = MagicMock()
        assets = FakeAssetAccessor(
            register_response={
                "asset_id": "asset-aaa",
                "representation_id": "rep-caption",
                "purposes": ["text/caption"],
                "version_id": "ver-2",
                "created": False,
            }
        )
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={
                "outputTechnical": {"format": "vtt", "cue_count": 5},
                "embedStandard": "transcription",
                "embeddedMetadataSourcePath": "caption.embedded_metadata",
            },
        )
        ctx.events = events
        summary = {"document_kind": "caption", "cue_count": 5}

        handler.__wrapped__(
            ctx,
            FakeNodeInput(data={"caption": {"embedded_metadata": summary}}),
        )

        detail = events.publish.call_args.args[1]
        assert detail["standards"]["transcription"] == summary
        assert detail["standards"]["transcription"] != ctx.config["outputTechnical"]

    def test_configured_standard_refuses_missing_payload_or_event_publisher(self):
        assets = FakeAssetAccessor(
            register_response={
                "asset_id": "asset-aaa",
                "representation_id": "rep-text",
                "purposes": ["text/transcript"],
                "version_id": "ver-1",
            }
        )
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={"embedStandard": "transcription"},
        )
        with pytest.raises(ValueError, match="embeddedMetadata"):
            handler.__wrapped__(ctx, make_inputs())

        ctx.config["embeddedMetadata"] = {"document_kind": "transcript"}
        with pytest.raises(ValueError, match="events publisher"):
            handler.__wrapped__(ctx, make_inputs())


class TestManagedDurabilityAndEmbeddedPreflight:
    def test_strict_pending_tag_contract_is_opt_in(self):
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={"requirePendingTagClear": True},
        )

        handler.__wrapped__(ctx, make_inputs())

        assert assets.register_calls[0]["require_pending_tag_clear"] is True

    def test_default_keeps_legacy_best_effort_tag_clearing(self):
        assets = FakeAssetAccessor()

        handler.__wrapped__(make_derive_ctx(assets=assets), make_inputs())

        assert assets.register_calls[0]["require_pending_tag_clear"] is False

    def test_version_qualified_lineage_is_forwarded(self):
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={
                "derivedFromRepresentationId": "{{nodes.resolve.output.representation_id}}",
                "derivedFromRepresentationVersionId": "{{nodes.resolve.output.version_id}}",
            },
        )
        inputs = FakeNodeInput(
            data={
                "asset_id": "asset-aaa",
                "representation_id": "rep-source",
                "version_id": "ver-7",
            }
        )

        result = handler.__wrapped__(ctx, inputs)

        assert assets.register_calls[0]["derived_from"] == {
            "representationId": "rep-source",
            "versionId": "ver-7",
        }
        assert result.data["derived_from_representation_version_id"] == "ver-7"

    @pytest.mark.parametrize(
        ("extra_config", "match"),
        [
            ({"embedStandard": "transcription"}, "non-empty embeddedMetadata"),
            (
                {
                    "embedStandard": "transcription",
                    "embeddedMetadata": {"schema": "transcription-summary/v1"},
                },
                "events publisher",
            ),
        ],
    )
    def test_embedded_prerequisites_fail_before_registration(self, extra_config, match):
        assets = FakeAssetAccessor()
        ctx = make_derive_ctx(assets=assets, extra_config=extra_config)

        with pytest.raises(ValueError, match=match):
            handler.__wrapped__(ctx, make_inputs())

        assert assets.register_calls == []

    def test_prevalidated_embedded_event_targets_registered_version(self):
        assets = FakeAssetAccessor(
            register_response={
                "asset_id": "asset-aaa",
                "representation_id": "rep-transcript",
                "purposes": ["text/transcript"],
                "version_id": "ver-4",
                "created": False,
                "superseded_from": "ver-3",
            }
        )
        events = MagicMock()
        ctx = make_derive_ctx(
            assets=assets,
            extra_config={
                "embedStandard": "transcription",
                "embeddedMetadata": {"schema": "transcription-summary/v1"},
            },
        )
        ctx.events = events

        result = handler.__wrapped__(ctx, make_inputs())

        events.publish.assert_called_once_with(
            "EmbeddedMetadataExtracted",
            {
                "tenant_id": "t-abc123",
                "asset_id": "asset-aaa",
                "representation_id": "rep-transcript",
                "version_id": "ver-4",
                "standards": {"transcription": {"schema": "transcription-summary/v1"}},
                "execution_id": "exec-ghi789",
                "node_id": "representation-register",
            },
        )
        assert result.data["embedded_version"] == "ver-4"

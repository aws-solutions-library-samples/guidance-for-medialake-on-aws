"""The PROVIDER channel kind: mode derivation, executability, router modalities, parity."""

from __future__ import annotations

import re
from pathlib import Path

from domain.modality_mapping import channel_modalities
from domain.profile import (
    ChannelKind,
    SearchChannel,
    SearchMode,
    derive_search_mode,
    vector_channels_are_executable,
)


def _lexical() -> SearchChannel:
    return SearchChannel(channel_id="asset", projection="asset", kind=ChannelKind.LEXICAL)


def _provider(**overrides) -> SearchChannel:
    base = {
        "channel_id": "kb",
        "projection": "asset",
        "kind": ChannelKind.PROVIDER,
        "provider_id": "sp-1",
    }
    base.update(overrides)
    return SearchChannel(**base)


def _vector() -> SearchChannel:
    return SearchChannel(
        channel_id="video-visual",
        projection="asset",
        kind=ChannelKind.VECTOR,
        route_alias="video-visual-segment",
        model_id="twelvelabs.marengo-embed-3-0-v1:0",
        dimensions=512,
    )


class TestKindPredicates:
    def test_a_provider_channel_is_semantic_but_not_vector(self):
        c = _provider()
        assert c.is_provider and c.is_semantic
        assert not c.is_vector and not c.is_lexical

    def test_a_vector_channel_is_semantic_too(self):
        assert _vector().is_semantic and not _vector().is_provider


class TestModeDerivation:
    def test_provider_plus_lexical_is_hybrid(self):
        assert derive_search_mode((_lexical(), _provider())) is SearchMode.HYBRID

    def test_provider_alone_is_embedding(self):
        assert derive_search_mode((_provider(),)) is SearchMode.EMBEDDING

    def test_provider_and_vector_together_are_still_one_semantic_half(self):
        assert derive_search_mode((_lexical(), _vector(), _provider())) is SearchMode.HYBRID


class TestExecutability:
    def test_a_provider_channel_needs_its_provider_id(self):
        assert vector_channels_are_executable((_provider(),))
        assert not vector_channels_are_executable((_provider(provider_id=None),))

    def test_all_semantic_channels_must_be_executable(self):
        """A profile that can reach its KB but not its vector route would silently
        return a subset of the moments it promised."""
        broken_vector = SearchChannel(
            channel_id="v", projection="asset", kind=ChannelKind.VECTOR, route_alias="r"
        )
        assert not vector_channels_are_executable((_provider(), broken_vector))
        assert vector_channels_are_executable((_provider(), _vector()))


class TestRouterModalities:
    def test_an_unnarrowed_provider_channel_answers_every_content_modality(self):
        assert channel_modalities(_provider()) == ("visual", "audio", "transcription")

    def test_metadata_is_never_claimed(self):
        """Marengo embeds what is IN the media, never the title or tags."""
        assert "metadata" not in channel_modalities(_provider())

    def test_narrowing_to_images_is_visual_only(self):
        assert channel_modalities(_provider(modalities=("image",))) == ("visual",)

    def test_narrowing_to_audio_drops_visual(self):
        assert channel_modalities(_provider(modalities=("audio",))) == ("audio", "transcription")


class TestTheTwoCopiesAgree:
    """Config authors profiles with its own copy of this module; Search executes them."""

    def test_channel_kind_values_match_configs_copy(self):
        here = Path(__file__).resolve().parents[3] / "src"
        search_src = (here / "search" / "domain" / "profile.py").read_text()
        config_src = (here / "config" / "domain" / "search_profile.py").read_text()

        def kinds(src: str) -> set[str]:
            block = src[src.index("class ChannelKind(StrEnum):") :]
            block = block[: block.index("@dataclass")]
            return set(re.findall(r'^\s+[A-Z_]+ = "([a-z]+)"', block, flags=re.M))

        assert kinds(search_src) == kinds(config_src) == {"lexical", "vector", "provider"}

    def test_provider_id_is_a_channel_field_in_both_copies(self):
        here = Path(__file__).resolve().parents[3] / "src"
        for rel in ("search/domain/profile.py", "config/domain/search_profile.py"):
            assert "provider_id: str | None = None" in (here / rel).read_text(), rel


class TestExecutableViewKeepsTheProviderAddress:
    def test_provider_id_survives_the_trimmed_rebuild(self):
        """`executable_view` rebuilds every channel by hand; a field omitted there is
        silently nulled. For a provider channel that means the plan reports
        `semantic.applied: false` while the KB lane runs and returns rows — seen live."""
        from domain.field_binding import BindingSet
        from domain.profile import (
            ProfileStatus,
            SearchProfile,
            executable_view,
            semantic_is_executable,
        )

        profile = SearchProfile(
            profile_id="p",
            tenant_id="t-1",
            name="P",
            status=ProfileStatus.PUBLISHED,
            channels=(_lexical(), _provider()),
        )
        runnable, _ = executable_view(profile, BindingSet({}))
        kb = runnable.channel("kb")
        assert kb is not None and kb.provider_id == "sp-1"
        assert semantic_is_executable(runnable)

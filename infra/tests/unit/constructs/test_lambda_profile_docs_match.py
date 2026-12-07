"""The documented profile numbers must match the profiles themselves.

`LambdaProfiles`' class docstring said the `API` profile was **256 MB** while the
dataclass three lines below it said **512** — and the live deployment agrees with the
dataclass (every plain API Lambda in a real environment is 512 MB / 35s). The same wrong
number was repeated in `LambdaFactory`'s docstring and in `AGENTS.md`, where an agent
reads it as authoritative and sizes work against a budget that does not exist.

Prose drifts from code silently because nothing compares them. This does.
"""

from __future__ import annotations

import re

import pytest

from constructs.compute.lambda_factory import LambdaFactory
from constructs.compute.lambda_profiles import LambdaProfiles

#: Profiles whose memory the class docstring states explicitly.
_DOCUMENTED = ("API", "API_PARALLEL", "BACKGROUND", "HEAVY", "LONG_IO")


def _documented_memory(profile_name: str) -> int:
    """The MB figure the class docstring claims for a profile."""
    doc = LambdaProfiles.__doc__ or ""
    match = re.search(rf"^\s*{re.escape(profile_name)}:.*?\((\d+) MB", doc, re.MULTILINE)
    assert match, f"{profile_name} is not documented with an explicit MB figure"
    return int(match.group(1))


class TestDocstringMatchesTheProfile:
    @pytest.mark.parametrize("name", _DOCUMENTED)
    def test_documented_memory_equals_the_profile(self, name):
        profile = getattr(LambdaProfiles, name)
        assert _documented_memory(name) == profile.memory_size_mb, (
            f"{name}: docstring says {_documented_memory(name)} MB, profile is "
            f"{profile.memory_size_mb} MB. The docstring is the one an agent reads."
        )

    def test_the_api_profile_is_512_not_256(self):
        """Pinned as a literal because this exact number was wrong in four places at
        once — both docstrings here, `AGENTS.md`, and the search service design doc."""
        assert LambdaProfiles.API.memory_size_mb == 512
        assert LambdaProfiles.API.timeout.to_seconds() == 35

    def test_the_factory_docstring_does_not_repeat_the_old_figure(self):
        """`LambdaFactory.api_function`'s docstring described the default it applies."""
        doc = LambdaFactory.api_function.__doc__ or ""
        assert "256 MB" not in doc

    def test_api_parallel_is_a_full_vcpu(self):
        """1769 MB is the documented threshold for one full vCPU, which is why the search
        fan-out uses it — a smaller share makes parallel channel dispatch serial."""
        assert LambdaProfiles.API_PARALLEL.memory_size_mb == 1769

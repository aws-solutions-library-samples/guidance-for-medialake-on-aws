"""Tests for deriving a registration id from a state machine name.

This function decides *which* state machine the platform will grant itself
``StartExecution`` on, so the assertions below are mostly about what it refuses.
Silently picking one of two machines that happen to slug alike would send this
tenant's media to a workflow the author did not choose — the exact outcome the
registry exists to prevent — and it would look like a working feature.

"""

from __future__ import annotations

import re

import pytest

from integrations.domain.sfn_slug import (
    AmbiguousStateMachineNameError,
    resolve_unique,
    slugify_state_machine_name,
)

#: The grammar the registration route enforces on a caller-supplied ``target_id``.
#: Duplicated here on purpose: if the route tightens it and the slugger does not
#: follow, every derived id becomes unregisterable, and this test says so.
TARGET_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class TestSlugify:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("speech-diarization", "speech-diarization"),
            ("acmedemo-speech-diarization", "acmedemo-speech-diarization"),
            ("Speech Diarization", "speech-diarization"),
            ("Speech_Diarization", "speech-diarization"),
            ("  Speech   Diarization  ", "speech-diarization"),
            ("face__recognition", "face-recognition"),
            ("--leading-and-trailing--", "leading-and-trailing"),
            ("Mixed99Case", "mixed99case"),
        ],
    )
    def test_derives_the_expected_slug(self, name, expected):
        assert slugify_state_machine_name(name) == expected

    @pytest.mark.parametrize(
        "name",
        [
            "speech-diarization",
            "Speech Diarization",
            "Speech_Diarization",
            "--weird--name--",
            "A",
            "9",
        ],
    )
    def test_every_slug_satisfies_the_route_s_target_id_grammar(self, name):
        """A derived id the registration route would reject is useless.

        The whole point of deriving the id is that an authored default is
        satisfiable through the supported route, so the two grammars must agree.
        """
        slug = slugify_state_machine_name(name)
        assert TARGET_ID_RE.match(slug), slug

    @pytest.mark.parametrize("name", ["", "   ", "---", "___", "!!!"])
    def test_a_name_with_no_slug_characters_yields_empty_not_a_bare_hyphen(self, name):
        """Empty means "not derivable"; a bare ``-`` would be an id that looks real."""
        assert slugify_state_machine_name(name) == ""

    def test_is_idempotent(self):
        """Slugging an already-slugged name must not change it.

        Ids round-trip through config, template bodies and URLs; a slugger that
        drifted on a second pass would re-point a node on some later save.
        """
        once = slugify_state_machine_name("Speech Diarization")
        assert slugify_state_machine_name(once) == once


class TestResolveUnique:
    def test_returns_the_matching_name(self):
        names = ["acmedemo-speech-diarization", "acmedemo-face-recognition"]
        assert resolve_unique("acmedemo-face-recognition", names) == "acmedemo-face-recognition"

    def test_matches_a_name_that_needed_slugging(self):
        assert resolve_unique("speech-diarization", ["Speech Diarization"]) == "Speech Diarization"

    def test_no_match_returns_empty_rather_than_raising(self):
        """An absent machine is normal: the id may name an explicit registration."""
        assert resolve_unique("speech-diarization", ["something-else"]) == ""

    def test_empty_account_returns_empty(self):
        assert resolve_unique("speech-diarization", []) == ""

    def test_ambiguity_raises_instead_of_choosing(self):
        """The regression lock for this module.

        ``Speech_Diarization`` and ``Speech-Diarization`` are two different state
        machines. Returning either would grant invoke rights on a machine the author
        did not pick, and nothing downstream could tell.
        """
        names = ["Speech_Diarization", "Speech-Diarization"]
        with pytest.raises(AmbiguousStateMachineNameError) as excinfo:
            resolve_unique("speech-diarization", names)
        assert excinfo.value.names == sorted(names)
        # Both names must appear, or the operator cannot act on the message.
        for name in names:
            assert name in str(excinfo.value)

    def test_three_way_ambiguity_names_all_of_them(self):
        names = ["a-b", "a_b", "A B"]
        with pytest.raises(AmbiguousStateMachineNameError) as excinfo:
            resolve_unique("a-b", names)
        assert excinfo.value.names == sorted(names)

    def test_an_exact_duplicate_free_account_is_never_ambiguous(self):
        """State machine names are unique per account+region.

        So ambiguity can only come from separator differences, never from two
        machines with the identical name — worth pinning, because a slugger that
        lowercased into a collision (``Foo`` vs ``foo``) would be a real hazard and
        AWS does allow both to exist.
        """
        names = ["Foo", "foo"]
        with pytest.raises(AmbiguousStateMachineNameError):
            resolve_unique("foo", names)

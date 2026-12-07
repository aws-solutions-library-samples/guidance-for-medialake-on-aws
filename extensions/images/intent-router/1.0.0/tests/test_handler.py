"""The handler's one contract: it never raises, and it always says why it degraded.

This function sits inside a user-facing search request. The caller maps the four modality
weights onto its profile's channels and treats an empty weight map as "nothing to apply",
fusing with the profile's static weights instead — so a degraded route costs ranking quality
and nothing else. The alternative to a degraded ranking is not a
better ranking — it is a 500 on a search that had every document it needed.

So the tests below are mostly a catalogue of things going wrong, each asserted to produce a
200-shaped answer with an empty ``weights`` and a reason from the closed vocabulary. The
reason matters as much as the empty map: a broad catch that reported everything the same way
would make "the router chose not to answer" and "the router is broken" indistinguishable,
and those need opposite responses.

"""

from __future__ import annotations

import handler as handler_module
import pytest
from handler import (
    REASON_FAULT,
    REASON_GENERATION_FAILED,
    REASON_NOT_LOADED,
    REASON_REFUSED,
    REASON_UNPARSEABLE,
    handler,
)

EVENT = {"query": "wide shot of a stormy coastline at dusk"}

#: A well-formed answer in the shape the measured model actually emits — spaces after the
#: colons, a `reasoning` string, and weights that do NOT sum to 1.0 despite the prompt asking
#: (observed 0.70 to 1.00 across real generations).
ANSWER = (
    '{ "visual": 0.7, "audio": 0.0, "transcription": 0.0, "metadata": 0.2, '
    '"reasoning": "The query focuses on visual elements like a stormy coastline." }'
)


class _StubSession:
    """A loaded session that answers whatever it was constructed with.

    Takes one argument, not two: the grammar is compiled once at load and held on the session,
    so the handler no longer passes one per request. That is a consequence of the vocabulary
    being fixed, and this signature is what pins it.
    """

    model_id = "qwen25-05b-search-intent"

    def __init__(self, answer: str = ANSWER, *, raises=None):
        self._answer = answer
        self._raises = raises
        self.calls: list[str] = []

    def answer(self, user_turn: str) -> str:
        self.calls.append(user_turn)
        if self._raises:
            raise self._raises
        return self._answer


@pytest.fixture
def loaded(monkeypatch):
    """Install a stub session, returning a setter so a test can choose the answer."""

    def _install(session):
        monkeypatch.setattr(handler_module, "_SESSION", session)
        monkeypatch.setattr(handler_module, "_LOAD_ERROR", None)
        return session

    return _install


class TestASuccessfulRoute:
    def test_it_returns_a_weight_for_every_modality(self, loaded) -> None:
        loaded(_StubSession())
        result = handler(EVENT)
        assert result["degraded"] is False
        assert result["weights"] == {
            "visual": 0.7,
            "audio": 0.0,
            "transcription": 0.0,
            "metadata": 0.2,
        }

    def test_it_carries_the_models_reasoning_without_acting_on_it(self, loaded) -> None:
        """Transparency for the search plan. Nothing downstream branches on it — a phrase the
        model happened to produce must not change a ranking."""
        loaded(_StubSession())
        assert "stormy coastline" in handler(EVENT)["reasoning"]

    def test_it_reports_the_prompt_version_that_was_used(self, loaded) -> None:
        """The user turn embeds it, and it is part of the trained format — so which version
        answered is part of attributing a weight set."""
        loaded(_StubSession())
        assert handler(EVENT)["promptVersion"] == "v1"
        assert handler({**EVENT, "promptVersion": "v2"})["promptVersion"] == "v2"

    def test_it_reports_which_model_answered(self, loaded) -> None:
        """A weight set is only arguable against the model that produced it, and the model is
        re-pinnable."""
        loaded(_StubSession())
        assert handler(EVENT)["modelId"] == "qwen25-05b-search-intent"

    def test_it_reports_its_own_latency(self, loaded) -> None:
        """The router is on the query path, so its cost has to be attributable to it rather
        than inferred from the search's total."""
        loaded(_StubSession())
        assert handler(EVENT)["latencyMs"] >= 0

    def test_the_reason_is_null_on_success(self, loaded) -> None:
        """Present and null, not absent. A consumer keying on the field should not have to
        distinguish "no reason" from "no such field"."""
        loaded(_StubSession())
        result = handler(EVENT)
        assert result["reason"] is None
        assert "reason" in result

    def test_the_query_reaches_the_model_in_the_trained_turn_shape(self, loaded) -> None:
        """A fine-tune performs on the format it was trained on, so the turn shape is a
        contract with the adapter rather than a presentation choice."""
        session = loaded(_StubSession())
        handler(EVENT)
        assert session.calls == [
            "[prompt_version=v1] Query: wide shot of a stormy coastline at dusk"
        ]

    def test_no_channel_information_reaches_the_model(self, loaded) -> None:
        """The router is deliberately profile-blind. The iteration that passed a profile's
        channels into the prompt measured at chance, and the mapping now lives in
        ``search.domain.modality_mapping``."""
        session = loaded(_StubSession())
        handler({**EVENT, "channels": [{"channelId": "assets"}]})
        assert "assets" not in session.calls[0]
        assert "channel" not in session.calls[0].lower()


class TestNoModelLoaded:
    def test_it_degrades_rather_than_raising(self, monkeypatch) -> None:
        """The cold-start failure path. Raising here would make Lambda report an invocation
        error to the search route, which is the one outcome that is not allowed."""
        monkeypatch.setattr(handler_module, "_SESSION", None)
        monkeypatch.setattr(handler_module, "_LOAD_ERROR", "ModelUnavailable: digest mismatch")
        result = handler(EVENT)
        assert result["degraded"] is True
        assert result["reason"] == REASON_NOT_LOADED
        assert result["weights"] == {}

    def test_it_carries_the_load_error_so_an_operator_has_something_to_act_on(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(handler_module, "_SESSION", None)
        monkeypatch.setattr(handler_module, "_LOAD_ERROR", "ModelUnavailable: digest mismatch")
        assert "digest mismatch" in handler(EVENT)["detail"]

    def test_it_still_answers_when_even_the_load_error_is_missing(self, monkeypatch) -> None:
        monkeypatch.setattr(handler_module, "_SESSION", None)
        monkeypatch.setattr(handler_module, "_LOAD_ERROR", None)
        assert handler(EVENT)["reason"] == REASON_NOT_LOADED


class TestARefusedRequest:
    @pytest.mark.parametrize(
        "event",
        [
            {"query": ""},
            {"query": "   "},
            {},
            {"query": None},
            {"query": 42},
            {"query": "x", "promptVersion": 2},
            "not even an object",
            None,
        ],
    )
    def test_every_refusal_returns_no_weights_and_says_refused(self, loaded, event) -> None:
        loaded(_StubSession())
        result = handler(event)
        assert result["degraded"] is True
        assert result["reason"] == REASON_REFUSED
        assert result["weights"] == {}

    def test_a_refusal_never_reaches_the_model(self, loaded) -> None:
        """The model is the expensive part — about a second. An empty query must not pay for
        a generation whose answer cannot mean anything."""
        session = loaded(_StubSession())
        handler({"query": ""})
        assert session.calls == []

    def test_a_refusal_still_reports_the_model_it_would_have_used(self, loaded) -> None:
        loaded(_StubSession())
        assert handler({"query": ""})["modelId"] == "qwen25-05b-search-intent"

    def test_the_detail_explains_the_refusal(self, loaded) -> None:
        loaded(_StubSession())
        assert "query" in handler({"query": ""})["detail"]


class TestGenerationFailing:
    @pytest.mark.parametrize(
        "error",
        [
            RuntimeError("llama_decode returned -1"),
            MemoryError("out of memory"),
            ValueError("context window exceeded"),
            SystemExit(1),
        ],
    )
    def test_any_failure_degrades(self, loaded, error) -> None:
        """Including the alarming ones. A model that will not run is a ranking problem here
        and a 500 if it propagates, and only one of those is recoverable by the caller.

        ``SystemExit`` is in the list on purpose: it does not derive from ``Exception``, so
        the ``except Exception`` in the generation branch lets it escape and the outermost
        guard's wider ``except BaseException`` is what catches it. ``KeyboardInterrupt`` would
        prove the same width and is deliberately NOT used — pytest treats it as an
        interactive abort, so a regression would truncate the run instead of failing one test.
        """
        loaded(_StubSession(raises=error))
        result = handler(EVENT)
        assert result["degraded"] is True
        assert result["weights"] == {}
        assert result["reason"] in {REASON_GENERATION_FAILED, REASON_FAULT}

    def test_an_ordinary_failure_is_reported_as_a_generation_failure(self, loaded) -> None:
        loaded(_StubSession(raises=RuntimeError("llama_decode returned -1")))
        result = handler(EVENT)
        assert result["reason"] == REASON_GENERATION_FAILED
        assert "llama_decode" in result["detail"]

    def test_the_detail_names_the_exception_type(self, loaded) -> None:
        """ "RuntimeError" and "MemoryError" lead to different actions, and a message alone
        often does not distinguish them."""
        loaded(_StubSession(raises=MemoryError("out of memory")))
        assert handler(EVENT)["detail"].startswith("MemoryError")


class TestAnUnusableAnswer:
    @pytest.mark.parametrize(
        "answer",
        [
            "visual is what matters here",
            '{"visual": 0.7}',
            '{"visual": 0.7, "audio": 0.0, "transcription": 0.3}',
            '{"visual": "high", "audio": 0, "transcription": 0, "metadata": 0}',
            '{"visual": -0.5, "audio": 0, "transcription": 0, "metadata": 0.5}',
            '{"visual": 0, "audio": 0, "transcription": 0, "metadata": 0}',
            "",
        ],
    )
    def test_it_degrades_rather_than_guessing(self, loaded, answer) -> None:
        """No partial credit. A half-usable answer would attach weights to some channels and
        not others, which is a third ordering that neither the router nor the profile
        asked for."""
        loaded(_StubSession(answer=answer))
        result = handler(EVENT)
        assert result["degraded"] is True
        assert result["reason"] == REASON_UNPARSEABLE
        assert result["weights"] == {}


class TestTheResponseShapeIsTheSameOnEveryPath:
    """A consumer must not need to know which branch produced the response.

    The search-side gateway reads ``weights`` and treats an empty map as "nothing to apply".
    A path that omitted the key, or returned ``None``, would take a different code path there
    for a reason unrelated to what happened.
    """

    def _responses(self, loaded) -> list[dict]:
        out = []
        loaded(_StubSession())
        out.append(handler(EVENT))
        out.append(handler({"query": ""}))
        loaded(_StubSession(raises=RuntimeError("boom")))
        out.append(handler(EVENT))
        loaded(_StubSession(answer="not json"))
        out.append(handler(EVENT))
        return out

    def test_every_path_returns_a_dict_with_the_same_keys(self, loaded) -> None:
        required = {"weights", "reasoning", "degraded", "reason", "detail", "modelId"}
        for response in self._responses(loaded):
            assert required <= set(response), response

    def test_weights_is_always_a_dict_never_none(self, loaded) -> None:
        for response in self._responses(loaded):
            assert isinstance(response["weights"], dict)

    def test_degraded_is_always_a_bool(self, loaded) -> None:
        for response in self._responses(loaded):
            assert isinstance(response["degraded"], bool)

    def test_a_degraded_response_always_has_a_reason_and_a_clean_one_never_does(
        self, loaded
    ) -> None:
        for response in self._responses(loaded):
            assert (response["reason"] is not None) == response["degraded"]


class TestTheOutermostGuard:
    def test_a_fault_in_the_guarded_path_itself_still_returns(self, monkeypatch) -> None:
        """:func:`_route` catches everything it can name. This is for what it cannot — a
        fault in those guard clauses, or in the logging."""
        monkeypatch.setattr(
            handler_module, "_route", lambda *_a, **_k: (_ for _ in ()).throw(SystemError("boom"))
        )
        result = handler(EVENT)
        assert result["degraded"] is True
        assert result["reason"] == REASON_FAULT
        assert result["weights"] == {}

    def test_a_base_exception_is_caught_too(self, monkeypatch) -> None:
        """``BaseException``, not ``Exception``, is the width the contract needs — see
        :func:`handler`. ``SystemExit`` rather than ``KeyboardInterrupt`` so a regression
        fails this one test instead of aborting the whole session."""
        monkeypatch.setattr(
            handler_module,
            "_route",
            lambda *_a, **_k: (_ for _ in ()).throw(SystemExit(1)),
        )
        assert handler(EVENT)["reason"] == REASON_FAULT


class TestColdStartDoesNotFailTheImport:
    def test_importing_with_no_env_leaves_no_session_rather_than_raising(self) -> None:
        """The whole degrade-never-fail design rests on this.

        Raising at module scope makes Lambda retry initialisation on every invocation and
        surface an invocation error to the caller — which is the one outcome that is not
        allowed. Asserted here as well as in the Dockerfile because the Dockerfile check only
        runs in CodeBuild.
        """
        handler_module._initialise()
        assert handler_module._SESSION is None
        assert handler_module._LOAD_ERROR is not None

    def test_the_load_error_names_the_missing_bundle(self) -> None:
        """So an operator sees "the function has no verifiable bundle" rather than "the
        model is missing", which are different faults in different places."""
        handler_module._initialise()
        assert "MEDIALAKE_BUNDLE_URI" in handler_module._LOAD_ERROR


class TestResolvingTheArtifact:
    """The GGUF's location and digest come only from the verified bundle."""

    def test_the_handler_asks_the_loader_for_the_bundle_pin(self, monkeypatch) -> None:
        def _resolve(*_a, **_kw):
            return handler_module.model_loader.ArtifactRef("s3://b/k", "a" * 64)

        monkeypatch.setattr(handler_module.model_loader, "resolve_artifact", _resolve)
        assert handler_module._resolve_artifact().s3_uri == "s3://b/k"

    def test_the_reason_vocabulary_is_closed_and_distinct(self) -> None:
        """Reasons are what a metric filter and an alarm key on, so a duplicate would merge
        two conditions that need different responses."""
        reasons = [
            REASON_NOT_LOADED,
            REASON_REFUSED,
            REASON_GENERATION_FAILED,
            REASON_UNPARSEABLE,
            REASON_FAULT,
        ]
        assert len(set(reasons)) == len(reasons)
        assert all(reason and reason[0].islower() for reason in reasons)

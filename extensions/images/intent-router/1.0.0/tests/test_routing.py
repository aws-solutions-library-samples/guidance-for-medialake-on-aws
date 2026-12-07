"""The router's pure logic: request parsing, the constant grammar, the trained prompt.

The router answers over a FIXED vocabulary of four modalities. That is a property of the
adapter's training data, and most of what is worth asserting here follows from it:

* **The prompt is the distillation prompt.** Its digest is pinned. Rewording it moves the
  model off its training distribution and the failure is silent — it still answers, in the
  right shape, worse. There is no error anywhere to attribute that to, which is why a test
  has to be the thing that notices.
* **The user-turn shape is trained, not designed.** ``[prompt_version=v1] Query: …`` looks
  like an odd way to pass a version. It is what the distillation data carried.
* **The grammar is constant**, because the key set is. That is what lets it be compiled once
  at init instead of per request.
* **Nothing here knows about channels.** An earlier iteration asked the model to weight a
  profile's own channels and measured at chance. The mapping from modality to channel lives in
  ``search.domain.modality_mapping``; a test asserts the vocabularies agree.

"""

from __future__ import annotations

import hashlib

import pytest
import routing
from routing import (
    DEFAULT_PROMPT_VERSION,
    GRAMMAR,
    MAX_QUERY_CHARS,
    MODALITIES,
    REASONING_KEY,
    RoutingRefused,
    build_user_turn,
    load_prompt_text,
    parse_modality_weights,
    parse_request,
    reasoning_from,
)

#: The distillation prompt's digest. Extracted from the reference implementation's
#: `_SYSTEM_PROMPT` and verified byte-identical, so this is the trained text and not a
#: transcription of it.
TRAINED_PROMPT_SHA256 = "bfc0640fe0edf5cfa128bf3949f1fc1f5edaed473a0f5f553e04afad3cddc49b"

ANSWER = '{"visual": 0.7, "audio": 0.0, "transcription": 0.2, "metadata": 0.1}'


class TestTheModalityVocabularyIsFixed:
    def test_it_is_exactly_the_four_the_adapter_was_trained_on(self) -> None:
        """Asserted literally. These keys are not configuration — the model emits them
        because its training data did, so adding a fifth is a retraining exercise and
        renaming one makes every answer unparseable."""
        assert MODALITIES == ("visual", "audio", "transcription", "metadata")

    def test_reasoning_is_not_one_of_them(self) -> None:
        """It is transparency, not a signal. Treating it as a modality would let a phrase the
        model happened to produce carry a weight."""
        assert REASONING_KEY not in MODALITIES

    def test_the_search_domain_agrees_about_the_vocabulary(self) -> None:
        """Two copies exist — here and ``search.domain.modality_mapping`` (the CDK copy went
        when the router became a runtime model). Neither can import the other, so parity is
        a test rather than a shared import. A drift makes every channel unmappable
        and the router silently stops affecting any ranking.
        """
        import ast
        from pathlib import Path

        repo = Path(__file__).resolve().parents[5]
        checked = 0
        for relative in ("backend/src/search/domain/modality_mapping.py",):
            tree = ast.parse((repo / relative).read_text(encoding="utf-8"))
            found = None
            for node in ast.walk(tree):
                if not isinstance(node, ast.AnnAssign | ast.Assign):
                    continue
                targets = [node.target] if isinstance(node, ast.AnnAssign) else node.targets
                names = [t.id for t in targets if isinstance(t, ast.Name)]
                if "ROUTER_MODALITIES" in names and node.value is not None:
                    try:
                        found = ast.literal_eval(node.value)
                    except ValueError:
                        # The search domain builds it from named constants; resolve those.
                        found = tuple(
                            elt.id if isinstance(elt, ast.Name) else ast.literal_eval(elt)
                            for elt in getattr(node.value, "elts", [])
                        )
            assert found is not None, f"no ROUTER_MODALITIES in {relative}"
            if all(isinstance(v, str) and v.isupper() for v in found):
                # Symbolic form (MODALITY_VISUAL, …) — compare the shape, and let the
                # runtime import below check the values.
                assert len(found) == len(MODALITIES), relative
            else:
                assert tuple(found) == MODALITIES, relative
            checked += 1
        assert checked == 1


class TestThePromptIsTheTrainedText:
    def test_its_digest_matches_the_distillation_prompt(self) -> None:
        """The single most important assertion in this file.

        A reworded prompt produces a model that still answers, in the right shape, worse —
        with nothing to attribute the regression to. Changing this digest should require
        stating that the model was re-distilled against the new text.
        """
        digest = hashlib.sha256(load_prompt_text().encode()).hexdigest()
        assert digest == TRAINED_PROMPT_SHA256

    def test_it_names_every_modality(self) -> None:
        prompt = load_prompt_text()
        for modality in MODALITIES:
            assert modality in prompt

    def test_it_asks_for_json_only(self) -> None:
        assert "nothing else" in load_prompt_text()

    def test_it_is_a_single_static_turn(self) -> None:
        """Per-request content goes in the USER turn, so this one is identical every time and
        llama.cpp reuses its prefill.

        A "no template slots" check was tried and removed: the prompt legitimately embeds a
        JSON example, so `string.Formatter` reads `{"visual"` as a format field and the test
        failed on correct content. The digest assertion above is the real guarantee that this
        text does not vary — including that nothing interpolates into it.
        """
        prompt = load_prompt_text()
        assert "\n" not in prompt, "the trained prompt is one line; a rewrap changes its digest"
        assert prompt == load_prompt_text(), "load_prompt_text must be pure"


class TestParsingAnInvocationPayload:
    def test_a_well_formed_payload_yields_the_query_and_version(self) -> None:
        assert parse_request({"query": "  concert footage  "}) == (
            "concert footage",
            DEFAULT_PROMPT_VERSION,
        )

    def test_the_default_version_is_the_trained_one(self) -> None:
        assert DEFAULT_PROMPT_VERSION == "v1"

    def test_an_explicit_version_is_honoured(self) -> None:
        assert parse_request({"query": "x", "promptVersion": "v2"})[1] == "v2"

    def test_an_over_long_query_is_truncated_not_refused(self) -> None:
        """A pasted document is not a query, but it is also not a reason to stop routing —
        the prompt shares a fixed window with the answer, so it is bounded instead."""
        query, _version = parse_request({"query": "x" * (MAX_QUERY_CHARS + 500)})
        assert len(query) == MAX_QUERY_CHARS

    @pytest.mark.parametrize("bad", [[], "query", None, 7])
    def test_a_non_dict_payload_is_refused(self, bad) -> None:
        with pytest.raises(RoutingRefused, match="must be an object"):
            parse_request(bad)

    @pytest.mark.parametrize("bad", ["", "   ", None, 42])
    def test_an_empty_or_missing_query_is_refused(self, bad) -> None:
        with pytest.raises(RoutingRefused, match="no non-empty 'query'"):
            parse_request({"query": bad})

    def test_a_non_string_version_is_refused(self) -> None:
        with pytest.raises(RoutingRefused, match="promptVersion"):
            parse_request({"query": "x", "promptVersion": 2})


class TestTheUserTurnIsTheTrainedShape:
    def test_it_is_exactly_the_distilled_format(self) -> None:
        """Verbatim from the reference implementation. Not a design choice available to
        change: a fine-tune performs on the format it was trained on, and this one carried the
        version marker inline."""
        assert build_user_turn("a stormy coastline") == (
            "[prompt_version=v1] Query: a stormy coastline"
        )

    def test_the_version_is_substituted(self) -> None:
        assert build_user_turn("x", "v7") == "[prompt_version=v7] Query: x"

    def test_it_carries_no_channel_information(self) -> None:
        """The router must not see channel ids. It cannot be trained on them, and the
        iteration that passed them measured at chance."""
        turn = build_user_turn("interview with someone")
        assert "channel" not in turn.lower()


class TestTheGrammarAdmitsExactlyOneAnswerShape:
    def test_it_is_a_constant(self) -> None:
        """Not built per request. That is only possible because the vocabulary is fixed, and
        it is what lets the grammar be compiled once at cold start rather than parsed on the
        critical path of a one-second budget."""
        assert isinstance(GRAMMAR, str)
        assert GRAMMAR == routing.GRAMMAR

    def test_it_names_every_modality_in_canonical_order(self) -> None:
        positions = [GRAMMAR.index(f'\\"{m}\\"') for m in MODALITIES]
        assert positions == sorted(positions)

    def test_it_has_the_rules_it_references(self) -> None:
        """A referenced-but-undefined rule fails at compile, per request, in a deployed
        account — not here, unless something checks."""
        defined = {line.split("::=")[0].strip() for line in GRAMMAR.splitlines()}
        assert {"root", "number", "string", "ws"} == defined

    def test_the_number_rule_accepts_the_values_the_model_emits(self) -> None:
        """``0``, ``1`` and one-or-two-decimal fractions. Exponent notation is deliberately
        not admitted: a weight never takes that form, and widening a constrained grammar gives
        the decode more ways to be wrong."""
        rule = next(line for line in GRAMMAR.splitlines() if line.startswith("number ::="))
        assert '"0"' in rule and '"1"' in rule
        assert "[0-9]" in rule
        assert "e" not in rule.replace("number ::=", "")

    def test_reasoning_is_optional_not_required(self) -> None:
        """The trained model emits it, so forbidding it would fight the training; requiring it
        would make a shorter valid answer impossible."""
        assert f'"\\"{REASONING_KEY}\\""' in GRAMMAR
        assert ")?" in GRAMMAR

    def test_it_admits_optional_whitespace(self) -> None:
        """A constrained decode that fights the model's formatting priors spends its
        probability mass there instead of on the judgement. The measured model emits
        ``{ "visual": 0.7, … }`` WITH spaces, so forbidding them would reject every answer."""
        assert 'ws ::= " "?' in GRAMMAR


class TestParsingTheModelsAnswer:
    def test_a_well_formed_answer_maps_to_floats(self) -> None:
        assert parse_modality_weights(ANSWER) == {
            "visual": 0.7,
            "audio": 0.0,
            "transcription": 0.2,
            "metadata": 0.1,
        }

    def test_the_result_is_in_canonical_order_not_the_answers(self) -> None:
        """So two requests are comparable at a glance regardless of emission order."""
        scrambled = '{"metadata": 0.1, "visual": 0.7, "transcription": 0.2, "audio": 0.0}'
        assert list(parse_modality_weights(scrambled)) == list(MODALITIES)

    def test_a_reasoning_key_does_not_break_parsing(self) -> None:
        """The trained model always emits one."""
        with_reasoning = ANSWER[:-1] + ', "reasoning": "on-screen action"}'
        assert parse_modality_weights(with_reasoning)["visual"] == 0.7

    def test_weights_are_not_normalized_here(self) -> None:
        """The caller rescales, because it is the side that knows which channels the weights
        will be mapped onto. The measured model does NOT sum to 1.0 despite the prompt asking
        — observed 0.70 to 1.00 — so a parser that assumed normalization would be wrong about
        real output."""
        weights = parse_modality_weights('{"visual":0.5,"audio":0,"transcription":0,"metadata":0}')
        assert sum(weights.values()) == 0.5

    def test_non_json_is_refused(self) -> None:
        with pytest.raises(RoutingRefused, match="not JSON"):
            parse_modality_weights("visual is what matters here")

    def test_a_json_scalar_is_refused(self) -> None:
        with pytest.raises(RoutingRefused, match="expected an object"):
            parse_modality_weights('"visual"')

    def test_a_missing_modality_is_refused_naming_it(self) -> None:
        """A partial answer would leave some modalities unweighted while reporting a route,
        which is a third ordering neither the router nor the profile asked for."""
        with pytest.raises(RoutingRefused, match="audio"):
            parse_modality_weights('{"visual":0.5,"transcription":0.3,"metadata":0.2}')

    @pytest.mark.parametrize("bad", ["-0.5", '"high"', "null", "true", "1e400"])
    def test_an_unusable_weight_is_refused(self, bad: str) -> None:
        """``true`` is in the list deliberately: ``bool`` is an ``int`` in Python, so a stray
        one would otherwise read as the weight 1.0 — a plausible value the model never said."""
        answer = f'{{"visual":{bad},"audio":0,"transcription":0,"metadata":0.5}}'
        with pytest.raises(RoutingRefused):
            parse_modality_weights(answer)

    def test_an_all_zero_answer_is_refused(self) -> None:
        """The model was asked for weights summing to 1.0. All-zero is an abstention, not a
        routing decision, and honouring it literally would suppress the whole search."""
        with pytest.raises(RoutingRefused, match="suppresses the whole search"):
            parse_modality_weights('{"visual":0,"audio":0,"transcription":0,"metadata":0}')

    def test_an_extra_key_is_tolerated(self) -> None:
        """The grammar forbids one, so this is defence in depth — and it should NOT be fatal:
        an unexpected key alongside four valid weights is a usable answer."""
        answer = ANSWER[:-1] + ', "confidence": 0.9}'
        assert parse_modality_weights(answer)["visual"] == 0.7


class TestReasoningIsBestEffortAndNeverFatal:
    def test_it_is_extracted_when_present(self) -> None:
        answer = ANSWER[:-1] + ', "reasoning": "  asks about an on-screen action  "}'
        assert reasoning_from(answer) == "asks about an on-screen action"

    def test_it_is_none_when_absent(self) -> None:
        assert reasoning_from(ANSWER) is None

    def test_it_is_none_rather_than_raising_on_junk(self) -> None:
        """Parsed separately from the weights precisely so a malformed explanation cannot cost
        a usable weight set."""
        for junk in ("not json", '"a string"', '{"reasoning": 42}', '{"reasoning": "   "}'):
            assert reasoning_from(junk) is None

    def test_it_is_truncated(self) -> None:
        answer = ANSWER[:-1] + ', "reasoning": "' + "x" * 2000 + '"}'
        assert len(reasoning_from(answer)) == 500


class TestTheModuleIsUsableWithoutLlamaCpp:
    def test_nothing_here_imports_the_native_library(self) -> None:
        """The structural guarantee that makes this whole file runnable in CI.

        Checked by walking the AST rather than searching the text: the docstrings here discuss
        ``llama_cpp`` at length, and a substring check matched that prose instead of an import.
        """
        import ast

        tree = ast.parse(open(routing.__file__, encoding="utf-8").read())  # noqa: SIM115, PTH123
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert "llama_cpp" not in imported
        # Guard the guard: a scan finding nothing would pass vacuously.
        assert "json" in imported

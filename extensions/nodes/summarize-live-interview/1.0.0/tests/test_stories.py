"""summarize-live-interview 1.1.0-1.1.1: story summaries and cross-source proposals.

The Models Service, the Entity Service and pipeline state are fakes; the clock is fake.
What is pinned:

* a story is summarized after the batch's interviews, with the newest 40 parts in full,
  an empty part summary taken from this batch's interview description, and no prompt
  caching asked for (the prompt's segments are cacheable false);
* the answer checks (sentences, length, placeholders, unknown people);
* the cache key ``{storyMintKey}:{part count}:{final}``;
* the write-back to the source's stories document, and a write-back that loses every
  conflict retry is skipped, not fatal (finding 13);
* proposals: the candidate filters, ``p-`` ids, the newer -> older direction, at most
  three, and a failed search proposing nothing.
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
from typing import Any

import handler as h
import pytest
import summary as s
from _link_contract import illegal_keys
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from medialake_node_core.state import NO_CHANGE, StateConflictExhausted
from node_middleware import NodeContext, NodeInput, NodePermanentError

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")

TENANT = "t-1"
MODEL = {"kind": "providerModel", "providerId": "bedrock", "providerModelId": "sonnet"}
PROMPT = {"promptId": "prm-summary", "range": "^1"}
STORY_PROMPT = {"promptId": "prm-story", "range": "^1"}
SOURCE = "src-1"
STORY_MINT = f"live-story:{SOURCE}:hour-1:2"
INTERVIEW_MINT = "live-interview:hour-1:4"
OTHER = "entity-other-story"

INTERVIEW_DESCRIPTION = (
    "Jane Analyst of Example Capital told the anchor that Nvidia's board had little choice but "
    "to bring Jensen Huang back. She argued that investors had made his return the condition "
    "of their support, and that the week of turmoil had cost the company its momentum."
)
INTERVIEW_ANSWER = json.dumps(
    {
        "description": INTERVIEW_DESCRIPTION,
        "participants": [
            {
                "speaker_id": "H_2",
                "name": "Jane Analyst",
                "summary": "Jane Analyst of Example Capital said investors had pressed for "
                "Jensen Huang's return.",
            }
        ],
    }
)
STORY_SUMMARY = (
    "Nvidia's board reinstated Jensen Huang as chief executive after a week of turmoil. "
    "Jane Analyst of Example Capital said investors had pressed for his return, and later "
    "parts followed the market's reaction."
)
STORY_ANSWER = json.dumps({"summary": STORY_SUMMARY})


def _story_block(**overrides: Any) -> dict[str, Any]:
    block = {
        "name": "Nvidia reinstates Jensen Huang",
        "summaryStatus": "pending",
        "analysisStatus": "live",
        "startAt": "2026-11-23T18:02:42.000Z",
        "endAt": "2026-11-23T18:40:00.000Z",
        "sourceAssetId": SOURCE,
        "keyEntityIds": ["entity-huang", "entity-nvidia", "entity-analyst"],
        "partCount": 2,
        "lastAnalysedAt": "2026-11-23T18:45:00Z",
    }
    block.update(overrides)
    return block


def _parts(count: int = 2) -> list[dict[str, Any]]:
    parts = []
    for n in range(count):
        parts.append(
            {
                "kind": "interview" if n % 2 == 0 else "monologue",
                "startAt": f"2026-11-23T18:{n % 60:02d}:00.000Z",
                "name": f"Part {n}",
                "guests": ["Jane Analyst"] if n % 2 == 0 else [],
                "summary": "",
                "excerpt": "" if n % 2 == 0 else "The anchor on Jensen Huang's return.",
                "partMintKey": INTERVIEW_MINT if n == count - 2 else f"live-monologue:hour-1:{n}",
            }
        )
    return parts


def _story_action(**overrides: Any) -> dict[str, Any]:
    action = {
        "id": "s9",
        "kind": "summarize_story",
        "attempts": 0,
        "last_error": None,
        "storyKey": "S1",
        "supersedeKey": "summary:S1",
        "entityRef": {"mintKey": STORY_MINT},
        "storyMintKey": STORY_MINT,
        "sourceAssetId": SOURCE,
        "final": False,
        "title": "Nvidia reinstates Jensen Huang",
        "metadataNamespace": "entity.story",
        "metadata": _story_block(),
        "keyEntities": {
            "people": ["Jensen Huang", "Jane Analyst"],
            "organizations": ["Nvidia", "Example Capital"],
            "locations": [],
            "topics": ["Business"],
        },
        "parts": _parts(),
        "storyEntity": True,
    }
    action.update(overrides)
    return action


def _interview_actions() -> list[dict[str, Any]]:
    request = {
        "subject": "Nvidia",
        "boundaryReason": "Turn to Nvidia",
        "startMs": 600_000,
        "endMs": 900_000,
        "participants": [{"speakerId": "H_2", "name": "Jane Analyst", "personId": "p-jane"}],
        "speakers": {"H_2": {"name": "Jane Analyst"}},
    }
    return [
        {
            "id": "a3",
            "kind": "summarize_interview",
            "seq": 4,
            "entityRef": {"mintKey": INTERVIEW_MINT},
            "metadata": {"analysisStatus": "final", "summaryStatus": "pending"},
            "request": request,
        }
    ]


TRANSCRIPT = json.dumps(
    [
        {
            "start_time": "00:10:00.000",
            "end_time": "00:12:00.000",
            "speaker_id": "H_2",
            "text": "Investors wanted him back.",
        }
    ]
)


def _body(answer: str, n: int) -> dict[str, Any]:
    return {
        "output": {"messages": [{"role": "assistant", "content": answer}]},
        "usage": {"inputTokens": 400, "outputTokens": 120},
        "cost": {"totalCost": 0.004},
        "generation": {"invocationId": f"inv-{n}", "prompt": {"id": "p", "version": 1}},
    }


class FakeModels:
    def __init__(self, answers: list[str]) -> None:
        self.answers = list(answers)
        self.invocations: list[dict[str, Any]] = []

    def invoke(self, **kwargs: Any) -> dict[str, Any]:
        self.invocations.append(kwargs)
        return {"jobId": f"job-{len(self.invocations)}", "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        n = int(job_id.split("-")[1])
        return {"jobId": job_id, "status": "completed", "result": _body(self.answers[n - 1], n)}


class _Doc:
    def __init__(self, value: dict[str, Any]) -> None:
        self.value = value


class FakeScope:
    def __init__(self, state: FakeState, group: str | None) -> None:
        self.state = state
        self.group = group or "_run"

    def _bucket(self) -> dict[str, Any]:
        return self.state.groups.setdefault(self.group, {})

    def get(self, name: str):
        value = self._bucket().get(name)
        return _Doc(value) if value is not None else None

    def update(self, name: str, fn):
        if name in self.state.conflicts:
            raise StateConflictExhausted(name)
        result = fn(self._bucket().get(name))
        if result is not NO_CHANGE:
            self._bucket()[name] = result
        return result


class FakeState:
    def __init__(self) -> None:
        self.groups: dict[str, dict[str, Any]] = {}
        self.conflicts: set[str] = set()

    def pipeline(self, group: str | None = None) -> FakeScope:
        return FakeScope(self, group)


class Resp:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeHttp:
    """The semantic search and entity reads of the proposals."""

    def __init__(self, hits: list[dict[str, Any]] | None = None, status: int = 200) -> None:
        self.hits = hits or []
        self.status = status
        self.entities: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, params: dict[str, Any] | None = None) -> Resp:
        self.calls.append((url, dict(params or {})))
        if url.endswith("/entities/search/semantic"):
            return Resp({"data": {"items": self.hits}}, self.status)
        entity_id = url.rsplit("/", 1)[-1]
        if entity_id in self.entities:
            return Resp({"data": self.entities[entity_id]})
        return Resp({"error": {"code": "NOT_FOUND"}}, 404)


def _stories_doc() -> dict[str, Any]:
    return {
        "schema": "live-source-stories/1",
        "source_asset_id": SOURCE,
        "kept": "unknown keys survive",
        "stories": {
            "S1": {
                "key": "S1",
                "mint_key": STORY_MINT,
                "summary": "",
                "summary_status": "pending",
                "summary_reason": None,
                "summary_part_count": 0,
                "parts": [
                    {"entity_mint_key": INTERVIEW_MINT, "summary": ""},
                    {"entity_mint_key": "live-monologue:hour-1:1", "summary": ""},
                ],
            }
        },
    }


@pytest.fixture
def clock(monkeypatch):
    state = {"now": 100.0}

    def _sleep(seconds: float) -> None:
        state["now"] += seconds

    monkeypatch.setattr(h, "_sleep", _sleep)
    monkeypatch.setattr(h, "_monotonic", lambda: state["now"])
    monkeypatch.setattr(h, "_now", lambda: "2026-11-23T19:00:00Z")
    os.environ["ENTITY_SERVICE_URL"] = "https://api.test"
    yield state
    os.environ.pop("ENTITY_SERVICE_URL", None)


def _ctx(models, actions, *, state=None, http=None, **overrides: Any) -> NodeContext:
    config = {
        "enabled": True,
        "storySummaries": True,
        "actions": actions,
        "transcript": TRANSCRIPT,
        "prompt": dict(PROMPT),
        "storyPrompt": dict(STORY_PROMPT),
        "model": dict(MODEL),
        "maxRetries": 1,
        **overrides,
    }
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id=TENANT,
        node_id="summarize-live-interview",
        instance_id="n_summarize",
        version="1.1.1",
        config=config,
        models=models,
        http=http if http is not None else FakeHttp(),
        state=state if state is not None else FakeState(),
        logger=logging.getLogger("summarize-live-interview-test"),
    )


def _run(ctx: NodeContext):
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert_output_matches_manifest(out.data, MANIFEST)
    return out


def _story(out) -> dict[str, Any]:
    return next(a for a in out.data["pending_actions"] if a["kind"] == "summarize_story")


class TestStorySummary:
    def test_the_story_is_summarized_after_the_interviews_with_their_descriptions(self, clock):
        models = FakeModels([INTERVIEW_ANSWER, STORY_ANSWER])
        out = _run(_ctx(models, [*_interview_actions(), _story_action()]))

        assert len(models.invocations) == 2
        story_call = models.invocations[1]
        assert story_call["prompt"]["promptRef"] == STORY_PROMPT
        parts = json.loads(story_call["prompt"]["variables"]["parts"])
        # The interview's part had no summary: it takes this batch's description.
        assert parts[0]["summary"] == INTERVIEW_DESCRIPTION
        assert all("partMintKey" not in p for p in parts)
        assert story_call["prompt"]["variables"]["title"] == "Nvidia reinstates Jensen Huang"
        result = _story(out)["result"]
        assert result["status"] == "summarized" and result["summary"] == STORY_SUMMARY
        assert out.data["summaries"]["stories_summarized"] == 1

    def test_older_parts_are_sent_as_kind_start_and_name(self, clock):
        models = FakeModels([STORY_ANSWER])
        out = _run(_ctx(models, [_story_action(parts=_parts(45))]))
        parts = json.loads(models.invocations[0]["prompt"]["variables"]["parts"])
        assert len(parts) == 45
        assert set(parts[0]) == {"kind", "startAt", "name"}
        assert {"guests", "summary", "excerpt"} <= set(parts[5])
        assert _story(out)["result"]["status"] == "summarized"

    def test_a_cached_summary_makes_no_call(self, clock):
        state = FakeState()
        _run(_ctx(FakeModels([STORY_ANSWER]), [_story_action()], state=state))
        models = FakeModels([])
        out = _run(_ctx(models, [_story_action()], state=state))
        assert models.invocations == []
        assert _story(out)["result"]["cached"] is True
        # Kept in the story SOURCE's group, not the run's: every hour run of the source
        # (and the stories-only run) reuses it.
        cache = state.groups[SOURCE]["summaries"]["entries"]
        assert f"{STORY_MINT}:2:live" in cache
        assert f"{STORY_MINT}:2:live" not in (
            state.groups.get("_run", {}).get("summaries") or {}
        ).get("entries", {})

    def test_another_hours_run_reuses_the_sources_story_summary(self, clock):
        state = FakeState()
        _run(_ctx(FakeModels([STORY_ANSWER]), [_story_action()], state=state))
        state.groups.pop("_run", None)  # a different run group (another hour of the source)
        models = FakeModels([])
        out = _run(_ctx(models, [_story_action()], state=state))
        assert models.invocations == []
        assert _story(out)["result"]["cached"] is True

    def test_a_new_part_or_going_final_is_a_new_summary(self, clock):
        state = FakeState()
        _run(_ctx(FakeModels([STORY_ANSWER]), [_story_action()], state=state))
        models = FakeModels([STORY_ANSWER])
        _run(_ctx(models, [_story_action(final=True)], state=state))
        assert len(models.invocations) == 1

    def test_the_sources_cache_keeps_only_the_storys_newest_summary(self, clock, monkeypatch):
        """1.1.1: writing the final summary drops the story's live entry; the entry is
        stamped and its stamp is not copied onto a cached result."""
        monkeypatch.setattr(h, "_wall", lambda: 2_000.0)
        state = FakeState()
        _run(_ctx(FakeModels([STORY_ANSWER]), [_story_action()], state=state))
        _run(_ctx(FakeModels([STORY_ANSWER]), [_story_action(final=True)], state=state))
        cache = state.groups[SOURCE]["summaries"]["entries"]
        assert set(cache) == {f"{STORY_MINT}:2:final"}
        assert cache[f"{STORY_MINT}:2:final"]["cachedAt"] == 2_000
        out = _run(_ctx(FakeModels([]), [_story_action(final=True)], state=state))
        assert "cachedAt" not in _story(out)["result"]

    def test_disabled_skips_without_a_call(self, clock):
        models = FakeModels([])
        out = _run(_ctx(models, [_story_action()], storySummaries=False))
        assert models.invocations == []
        assert _story(out)["result"]["status"] == "skipped"
        assert _story(out)["result"]["reason"] == "disabled"

    def test_a_rejected_answer_is_retried_then_skipped(self, clock):
        bad = json.dumps({"summary": "N/A"})
        models = FakeModels([bad, bad])
        out = _run(_ctx(models, [_story_action()]))
        assert len(models.invocations) == 2
        assert models.invocations[1]["input"]["reasoning"] == {"effort": "high"}
        assert _story(out)["result"]["reason"] == "summary_rejected"

    def test_a_missing_story_prompt_fails_the_step(self, clock):
        with pytest.raises(NodePermanentError):
            _run(_ctx(FakeModels([]), [_story_action()], storyPrompt=None))


class TestWriteBack:
    def test_the_story_and_its_parts_get_the_summaries(self, clock):
        state = FakeState()
        state.groups[SOURCE] = {"stories": _stories_doc()}
        _run(
            _ctx(FakeModels([INTERVIEW_ANSWER, STORY_ANSWER]),
                 [*_interview_actions(), _story_action()], state=state)
        )  # fmt: skip
        doc = state.groups[SOURCE]["stories"]
        story = doc["stories"]["S1"]
        assert story["summary"] == STORY_SUMMARY
        assert story["summary_status"] == "summarized"
        assert story["summary_part_count"] == 2
        assert story["parts"][0]["summary"] == INTERVIEW_DESCRIPTION
        assert story["parts"][1]["summary"] == ""
        assert doc["kept"] == "unknown keys survive"
        assert doc["schema"] == "live-source-stories/1"

    def test_a_write_back_that_loses_every_retry_is_skipped(self, clock, caplog):
        state = FakeState()
        state.groups[SOURCE] = {"stories": _stories_doc()}
        state.conflicts.add("stories")
        with caplog.at_level(logging.WARNING):
            out = _run(_ctx(FakeModels([STORY_ANSWER]), [_story_action()], state=state))
        assert _story(out)["result"]["status"] == "summarized"
        assert "LiveStorySummaryWriteBackSkipped" in caplog.text

    def test_an_absent_document_is_left_alone(self, clock):
        assert s.write_back(None, {}, {}, NO_CHANGE) is NO_CHANGE
        assert s.write_back({"schema": "other/1"}, {}, {}, NO_CHANGE) is NO_CHANGE

    def test_a_part_summary_is_cut_to_400_characters(self):
        long = "Word " * 200
        out = s.write_back(_stories_doc(), {}, {INTERVIEW_MINT: long}, NO_CHANGE)
        part = out["stories"]["S1"]["parts"][0]
        assert len(part["summary"]) <= 400 and part["summary"].endswith("…")

    def test_a_skipped_summary_keeps_the_previous_one(self):
        doc = _stories_doc()
        doc["stories"]["S1"]["summary"] = "An earlier summary."
        out = s.write_back(
            doc, {STORY_MINT: {"status": "skipped", "reason": "model_error"}}, {}, NO_CHANGE
        )
        assert out["stories"]["S1"]["summary"] == "An earlier summary."
        assert out["stories"]["S1"]["summary_status"] == "skipped"
        assert out["stories"]["S1"]["summary_reason"] == "model_error"


class TestChecks:
    def test_a_good_summary_passes(self):
        action = _story_action()
        assert s.story_rejection_reasons({"summary": STORY_SUMMARY}, action, action["parts"]) == []

    def test_a_summary_only_too_long_is_trimmed_to_five_sentences(self):
        # 1.3.0: the story judge refuses a sixth sentence; the first five are kept.
        action = _story_action()
        extra = " Nvidia's shares rose." * 4
        answer = {"summary": STORY_SUMMARY + extra}
        reasons = s.story_rejection_reasons(answer, action, action["parts"])
        assert reasons == ["too_many_sentences"]
        trimmed = s.trimmed_story_answer(answer, reasons, action, action["parts"])
        assert trimmed is not None and s.sentence_count(trimmed["summary"]) == 5

    @pytest.mark.parametrize(
        ("summary", "reason"),
        [
            ("Nvidia reinstated Jensen Huang.", "summary_too_short"),
            ("One sentence only about Nvidia and its chief executive Jensen Huang returning now", "too_few_sentences"),
            ("TODO. " * 20, "placeholder"),
            ("Nvidia reinstated Jensen Huang. Satya Nadella of a rival praised the decision on the day.", "unknown_person"),
        ],
    )  # fmt: skip
    def test_bad_summaries_are_refused(self, summary, reason):
        action = _story_action()
        assert reason in s.story_rejection_reasons({"summary": summary}, action, action["parts"])

    def test_a_title_or_place_name_is_not_an_unknown_person(self):
        action = _story_action()
        text = (
            "President Jensen Huang returned to Nvidia. Wall Street rallied and the Federal "
            "Reserve said nothing."
        )
        assert s.unknown_names(text, action, action["parts"]) == []

    def test_not_json_is_refused(self):
        assert s.story_rejection_reasons(None, _story_action(), []) == ["not_a_json_object"]


def _hit(entity_id: str, score: float) -> dict[str, Any]:
    return {"entityId": entity_id, "name": "A story", "entityType": "story", "score": score}


def _candidate(**block: Any) -> dict[str, Any]:
    base = {
        "startAt": "2026-11-23T17:00:00.000Z",
        "endAt": "2026-11-23T17:30:00.000Z",
        "sourceAssetId": "src-2",
        "keyEntityIds": ["entity-huang", "entity-nvidia"],
        "analysisStatus": "live",
    }
    base.update(block)
    return {"entityId": "x", "entityTypeId": "story", "metadata": {"entity.story": base}}


class TestProposals:
    def _run_with(self, http: FakeHttp):
        return _run(_ctx(FakeModels([STORY_ANSWER]), [_story_action()], http=http))

    def test_a_matching_story_of_another_source_is_proposed_newer_to_older(self, clock):
        http = FakeHttp([_hit(OTHER, 0.95)])
        http.entities[OTHER] = _candidate()
        out = self._run_with(http)
        (proposal,) = [a for a in out.data["pending_actions"] if a["id"].startswith("p-")]
        assert proposal["kind"] == "set_links" and proposal["skipIfEitherDirection"] is True
        assert proposal["id"] == f"p-{s._sha8(STORY_MINT)}-{s._sha8(OTHER)}"
        (link,) = proposal["links"]
        assert link["relationshipType"] == "possibly-same-story"
        # This story started later, so it is the newer end.
        assert link["from"] == {"mintKey": STORY_MINT} and link["to"] == {"entityId": OTHER}
        assert link["metadata"]["reason"] == "cross_source"
        assert link["metadata"]["sharedEntityIds"] == ["entity-huang", "entity-nvidia"]
        # The Entity Service refuses a key the relationship type does not declare.
        assert illegal_keys("possibly-same-story", link["metadata"]) == []
        assert proposal["dependsOn"] == ["s9"]
        search = http.calls[0]
        assert search[1]["entityType"] == "story" and search[1]["k"] == "10"
        assert out.data["summaries"]["story_proposals"] == 1

    @pytest.mark.parametrize(
        "candidate",
        [
            _candidate(keyEntityIds=["entity-huang"]),
            _candidate(startAt="2026-11-21T10:00:00.000Z", endAt="2026-11-21T11:00:00.000Z"),
            _candidate(sourceAssetId=SOURCE),
            {**_candidate(), "lifecycleState": "merged"},
        ],
        ids=["one-shared", "too-far", "same-source-live", "merged"],
    )
    def test_a_candidate_failing_a_check_is_not_proposed(self, clock, candidate):
        http = FakeHttp([_hit(OTHER, 0.95)])
        http.entities[OTHER] = candidate
        out = self._run_with(http)
        assert [a for a in out.data["pending_actions"] if a["id"].startswith("p-")] == []

    def test_a_final_story_of_the_same_source_is_resumed_after_idle(self, clock):
        http = FakeHttp([_hit(OTHER, 0.95)])
        http.entities[OTHER] = _candidate(sourceAssetId=SOURCE, analysisStatus="final")
        out = self._run_with(http)
        (proposal,) = [a for a in out.data["pending_actions"] if a["id"].startswith("p-")]
        assert proposal["links"][0]["metadata"]["reason"] == "resumed_after_idle"

    def test_a_low_score_itself_and_other_types_are_passed_over(self, clock):
        own = s.entity_id_for_mint_key(TENANT, STORY_MINT)
        http = FakeHttp(
            [_hit(OTHER, 0.85), _hit(own, 0.99),
             {"entityId": "entity-i", "entityType": "interview", "score": 0.99}]
        )  # fmt: skip
        http.entities[OTHER] = _candidate()
        out = self._run_with(http)
        assert [a for a in out.data["pending_actions"] if a["id"].startswith("p-")] == []
        assert [c for c in http.calls if not c[0].endswith("/semantic")] == []

    def test_at_most_three_highest_first(self, clock):
        ids = [f"entity-s{n}" for n in range(5)]
        http = FakeHttp([_hit(i, 0.91 + n / 100) for n, i in enumerate(ids)])
        for i in ids:
            http.entities[i] = _candidate()
        out = self._run_with(http)
        proposals = [a for a in out.data["pending_actions"] if a["id"].startswith("p-")]
        assert [p["links"][0]["to"]["entityId"] for p in proposals] == ids[::-1][:3]

    def test_a_failed_search_proposes_nothing(self, clock, caplog):
        http = FakeHttp([], status=500)
        with caplog.at_level(logging.WARNING):
            out = self._run_with(http)
        assert [a for a in out.data["pending_actions"] if a["id"].startswith("p-")] == []
        assert "LiveStoryMatchUnavailable" in caplog.text
        assert _story(out)["result"]["status"] == "summarized"

"""Tests for ``speaker-identify``.

This node names people from what they said, which is a materially weaker claim than a face
match — so almost every test here is a refusal, and the ones that are not are about reuse:

* **Nothing below the floor resolves, in any mode.** An under-confident extraction does not
  even reach a reviewer as a proposal.
* **A name is matched before it is minted.** Without reuse the same anchor becomes a new
  identity in every programme they present.
* **The match is exact, case-insensitively.** A fuzzy one would bind "Sarah Chen" to
  "Sarah Chen-Williams", which is the error a name-only join is most prone to.
* **``machine_named`` is the ceiling**, under a policy ref distinct from the face path's, so
  an auditor can isolate every identity named from a transcript.
* **Evidence is retained whatever the route** — defective, quiet or cross-speaker, it is
  still what a reviewer reads.
* **The deployment gate applies**, because naming a person without a human is naming a
  person without a human whichever modality produced the claim.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import POLICY_REF, VERIFICATION_MACHINE_NAMED, handler
from node_middleware.voices import MIN_TURNS_FOR_RECURRENCE, NAME_SOURCE_TRANSCRIPT

BUCKET = "mlake-dev-pipeline-data"


class FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        if Key not in self.objects:
            raise RuntimeError(f"NoSuchKey: {Key}")
        return {"Body": _Bytes(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict:  # noqa: N803
        self.objects[Key] = Body
        return {}


class _Bytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


@dataclass
class FakeResponse:
    status_code: int = 200
    body: dict = field(default_factory=dict)

    def json(self) -> dict:
        return self.body


class FakeHttp:
    """Answers the governed routes and the identity search, recording calls in order."""

    def __init__(
        self, *, existing: list[dict] | None = None, mint_entity_id: str = "e-new"
    ) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.gets: list[tuple[str, dict]] = []
        self.existing = existing or []
        self.mint_entity_id = mint_entity_id

    def get(self, url: str, params: dict | None = None, **_kw: Any) -> FakeResponse:
        self.gets.append((url, params or {}))
        return FakeResponse(200, {"data": {"items": self.existing}})

    def post(self, url: str, json: dict | None = None, **_kw: Any) -> FakeResponse:  # noqa: A002
        self.calls.append((url, json or {}))
        if url.endswith("/entities"):
            return FakeResponse(201, {"data": {"entityId": self.mint_entity_id}})
        if url.endswith("/promote") or url.endswith("/verify"):
            return FakeResponse(200, {"data": {"entityId": "e"}})
        raise AssertionError(f"unexpected call {url}")

    def paths(self) -> list[str]:
        return [url.rsplit("/v1", 1)[-1] for url, _ in self.calls]

    def body_for(self, suffix: str) -> dict:
        for url, body in self.calls:
            if url.endswith(suffix):
                return body
        raise AssertionError(f"no call ending {suffix}")


@dataclass
class FakeS3Helpers:
    client: Any = None


@dataclass
class FakeNodeContext:
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    tenant_id: str = "t-1"
    node_id: str = "speaker-identify"
    instance_id: str = "n_speaker_identify"
    version: str = "1.0.0"
    node_run_id: str = "nr-1"
    config: dict = field(default_factory=dict)
    s3: Any = None
    http: Any = None
    logger: Any = None
    data_bucket: str = BUCKET


@dataclass
class FakeNodeInput:
    data: dict = field(default_factory=dict)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_SERVICE_URL", "https://api.test")
    monkeypatch.setenv("FACES_UNATTENDED_IDENTITIES", "true")


def _turn(
    speaker: str = "speaker_0", start: float = 0.0, duration: float = 4.0
) -> dict:
    return {
        "timeRange": {
            "start_time": {"value": start, "rate": 1.0},
            "duration": {"value": duration, "rate": 1.0},
        },
        "payload": {"speaker": speaker},
    }


def _turns(
    speaker: str = "speaker_0", count: int = MIN_TURNS_FOR_RECURRENCE
) -> list[dict]:
    return [_turn(speaker, float(index * 10), 4.0) for index in range(count)]


def _evidence(**overrides) -> dict:
    block = {
        "inferred_name": "Sarah Chen",
        "pattern": "self_introduction",
        "excerpt": "Hi, I'm Sarah Chen.",
        "excerpt_time_ms": 1200,
        "speaker_label": "speaker_0",
        "confidence": 0.95,
        "extractor": {
            "kind": "prompt",
            "ref": "prompts/speaker-name",
            "version": "1.0.0",
        },
    }
    block.update(overrides)
    return block


def _run(
    turns: list[dict], evidence: list[dict] | None = None, *, http=None, **config: Any
):
    client = FakeS3Client()
    merged: dict[str, Any] = {
        "assetId": "asset-1",
        "speakerTurns": turns,
        "reviewMode": "confidence",
    }
    if evidence is not None:
        merged["transcriptEvidence"] = evidence
    merged.update(config)
    ctx = FakeNodeContext(
        config=merged,
        s3=FakeS3Helpers(client=client),
        http=http or FakeHttp(),
        logger=MagicMock(),
    )
    return handler.__wrapped__(ctx, FakeNodeInput()), client


def _artifact_rows(client: FakeS3Client, stage: str) -> list[dict]:
    for key, body in client.objects.items():
        if f"/{stage}/" in key and key.endswith(".jsonl.gz"):
            raw = gzip.decompress(body).decode()
            return [json.loads(line) for line in raw.splitlines() if line.strip()]
    return []


class TestResolution:
    def test_a_confident_self_introduction_names_the_speaker(self):
        http = FakeHttp()
        result, client = _run(_turns(), [_evidence()], http=http)

        assert result.data["accepted_count"] == 1
        overlay = _artifact_rows(client, "identity-overlay")[0]
        assert overlay["person_id"] == "e-new"
        assert overlay["name_source"] == NAME_SOURCE_TRANSCRIPT
        assert overlay["verification_state"] == VERIFICATION_MACHINE_NAMED
        # Keyed under the overlay contract's cluster_id so ONE join node serves both lanes.
        assert overlay["cluster_id"] == "speaker_0"
        assert overlay["speaker_label"] == "speaker_0"

    def test_an_existing_identity_of_that_name_is_reused_not_duplicated(self):
        http = FakeHttp(existing=[{"entityId": "e-sarah", "name": "Sarah Chen"}])
        result, client = _run(_turns(), [_evidence()], http=http)

        # Without reuse the same anchor becomes a new identity in every programme they
        # present, which is the duplication a canonical id exists to stop.
        assert "/entities" not in http.paths()
        assert result.data["minted_count"] == 0
        assert _artifact_rows(client, "identity-overlay")[0]["person_id"] == "e-sarah"

    def test_the_name_match_is_case_insensitive(self):
        http = FakeHttp(existing=[{"entityId": "e-sarah", "name": "sarah chen"}])
        result, _ = _run(_turns(), [_evidence()], http=http)
        assert result.data["minted_count"] == 0

    def test_a_similar_but_different_name_is_not_reused(self):
        # A fuzzy match would bind "Sarah Chen" to "Sarah Chen-Williams", which is a
        # different person with a similar name.
        http = FakeHttp(
            existing=[{"entityId": "e-other", "name": "Sarah Chen-Williams"}]
        )
        result, _ = _run(_turns(), [_evidence()], http=http)
        assert result.data["minted_count"] == 1

    def test_a_mint_promotes_and_verifies_under_the_voice_policy_ref(self):
        http = FakeHttp()
        _run(_turns(), [_evidence()], http=http)

        assert http.body_for("/promote")["authorization"]["policyRef"] == POLICY_REF
        assert (
            http.body_for("/verify")["verificationState"] == VERIFICATION_MACHINE_NAMED
        )
        # A distinct policy ref so an auditor can isolate every identity named from a
        # transcript — a materially weaker claim than a face match.
        assert POLICY_REF == "voices/transcript-inference@v1"

    def test_the_mint_key_is_stable_across_retries(self):
        http = FakeHttp()
        _run(_turns(), [_evidence()], http=http)
        first = http.body_for("/entities")["mintKey"]

        second_http = FakeHttp()
        _run(_turns(), [_evidence()], http=second_http)
        # The speaker label is stable within a run, so a retry converges on the same person.
        assert second_http.body_for("/entities")["mintKey"] == first

    def test_the_transcript_name_is_the_one_sent_to_the_route(self):
        """`identity-apply` shipped this body with the name under a snake_case key, which
        every one of its own tests passed and the route rejected with
        `name: Field required`. Same route, same shape, so the same assertion."""
        http = FakeHttp()
        _run(_turns(), [_evidence()], http=http)

        body = http.body_for("/entities")
        assert body["name"] == "Sarah Chen"
        assert "entity_name" not in body

    def test_the_utterance_is_recorded_on_the_identity(self):
        http = FakeHttp()
        _run(_turns(), [_evidence()], http=http)
        metadata = http.body_for("/entities")["metadata"]
        # A name whose evidence lives only in an expiring run artifact cannot be re-judged.
        assert metadata["transcriptExcerpt"] == "Hi, I'm Sarah Chen."
        assert metadata["transcriptPattern"] == "self_introduction"
        assert metadata["speakerLabel"] == "speaker_0"

    def test_an_existing_identity_is_not_re_promoted(self):
        http = FakeHttp(existing=[{"entityId": "e-sarah", "name": "Sarah Chen"}])
        _run(_turns(), [_evidence()], http=http)
        # Promotion sets the kind on a new draft; re-asserting it on an existing person
        # would let a transcript silently reclassify somebody.
        assert "/entities/e-sarah/promote" not in http.paths()
        assert "/entities/e-sarah/verify" in http.paths()

    def test_a_search_outage_mints_rather_than_failing_the_run(self):
        class Blind(FakeHttp):
            def get(self, url, params=None, **kw):
                raise RuntimeError("search unavailable")

        # A deliberate trade: the duplicate is recoverable through the merge route, whereas
        # a run that died mid-naming is not, and refusing to mint loses the binding.
        result, _ = _run(_turns(), [_evidence()], http=Blind())
        assert result.data["minted_count"] == 1


class TestRefusals:
    def test_nothing_below_the_floor_resolves(self):
        result, client = _run(_turns(), [_evidence(confidence=0.89)])
        assert result.data["accepted_count"] == 0
        assert result.data["evidence_count"] == 1
        # And it is still recorded, because it is what a reviewer or an audit reads.
        assert (
            _artifact_rows(client, "candidate")[0]["transcript_evidence"]["confidence"]
            == 0.89
        )

    def test_a_missing_excerpt_names_nobody_and_says_why(self):
        result, client = _run(_turns(), [_evidence(excerpt="")])
        assert result.data["accepted_count"] == 0
        problems = _artifact_rows(client, "candidate")[0]["evidence_problems"]
        assert any("unfalsifiable" in problem for problem in problems)

    def test_a_cross_label_excerpt_names_nobody(self):
        result, _ = _run(_turns("speaker_0"), [_evidence(speaker_label="speaker_1")])
        # Otherwise "Sarah said the anchor's name" names Sarah.
        assert result.data["accepted_count"] == 0

    def test_cross_speaker_attribution_becomes_a_review_not_a_resolution(self):
        result, _ = _run(_turns(), [_evidence(pattern="attribution")])
        assert result.data["review_count"] == 1
        assert result.data["accepted_count"] == 0

    def test_a_speaker_with_too_few_turns_is_not_named(self):
        result, _ = _run(_turns(count=MIN_TURNS_FOR_RECURRENCE - 1), [_evidence()])
        # A passer-by who says one line does not become a person in the graph.
        assert result.data["accepted_count"] == 0

    def test_required_mode_resolves_nothing_at_all(self):
        result, client = _run(_turns(), [_evidence()], reviewMode="required")
        assert result.data["review_count"] == 1
        assert result.data["accepted_count"] == 0
        assert _artifact_rows(client, "identity-overlay") == []

    def test_the_deployment_gate_applies_to_voices_too(self, monkeypatch):
        monkeypatch.setenv("FACES_UNATTENDED_IDENTITIES", "false")
        # Naming a person without a human is naming a person without a human whichever
        # modality produced the claim — and a transcript name is the weaker of the two, so
        # exempting it would be exactly backwards.
        with pytest.raises(RuntimeError, match="unattended identities"):
            _run(_turns(), [_evidence()])

    def test_a_speaker_with_no_evidence_at_all_is_a_candidate_and_nothing_more(self):
        result, client = _run(_turns(), [])
        assert result.data["speaker_count"] == 1
        assert result.data["evidence_count"] == 1
        assert result.data["accepted_count"] == 0
        assert _artifact_rows(client, "candidate")[0]["transcript_evidence"] is None

    def test_evidence_for_a_label_the_diarizer_never_produced_is_dropped(self):
        result, client = _run(
            _turns("speaker_0"), [_evidence(speaker_label="speaker_9")]
        )
        # Evidence about a speaker that does not exist is a contradiction, not a weak claim.
        assert result.data["speaker_count"] == 1
        assert _artifact_rows(client, "candidate")[0]["transcript_evidence"] is None

    def test_a_lowered_floor_still_gates_at_what_the_config_says(self):
        """The manifest refuses below 0.9, but the node honours whatever it is given so the
        two enforcement points cannot silently disagree."""
        result, _ = _run(
            _turns(), [_evidence(confidence=0.92)], transcriptNameMinConfidence=0.95
        )
        assert result.data["accepted_count"] == 0


class TestCandidates:
    def test_speakers_are_ordered_by_speaking_time(self):
        turns = _turns("speaker_0", 3) + [_turn("speaker_1", 100.0, 60.0)]
        _, client = _run(turns, [])
        rows = _artifact_rows(client, "candidate")
        # The anchor before the two-line contributor, stable across runs.
        assert [row["speaker_label"] for row in rows] == ["speaker_1", "speaker_0"]

    def test_each_candidate_carries_its_speaking_shape(self):
        _, client = _run(_turns("speaker_0", 3), [])
        row = _artifact_rows(client, "candidate")[0]
        assert row["turn_count"] == 3
        assert row["total_duration_ms"] == 12_000
        assert row["recurring"] is True
        assert row["asset_id"] == "asset-1"

    def test_an_over_long_excerpt_is_trimmed_rather_than_rejected(self):
        long_excerpt = "x" * 900
        _, client = _run(_turns(), [_evidence(excerpt=long_excerpt)])
        stored = _artifact_rows(client, "candidate")[0]["transcript_evidence"][
            "excerpt"
        ]
        # Trimmed so it is stored, rather than failing the write over an utterance length.
        assert len(stored) == 500

    def test_camel_case_evidence_is_accepted(self):
        """Either wire form works, because the extractor is a prompt whose output shape is a
        configuration detail rather than a contract this node owns."""
        result, _ = _run(
            _turns(),
            [
                {
                    "inferredName": "Sarah Chen",
                    "pattern": "self_introduction",
                    "excerpt": "Hi, I'm Sarah Chen.",
                    "speakerLabel": "speaker_0",
                    "confidence": 0.95,
                    "extractor": {"ref": "prompts/speaker-name"},
                }
            ],
        )
        assert result.data["accepted_count"] == 1

    def test_the_lane_namespace_is_reported(self):
        result, _ = _run(_turns(), [])
        assert result.data["segments_namespace"] == "audio.speaker-turns"

    def test_an_asset_with_no_speech_is_not_an_error(self):
        result, client = _run([], [])
        assert result.data["speaker_count"] == 0
        assert _artifact_rows(client, "identity-overlay") == []


class TestInputResolution:
    def test_no_turns_wiring_at_all_is_refused(self):
        client = FakeS3Client()
        ctx = FakeNodeContext(
            config={"assetId": "asset-1"},
            s3=FakeS3Helpers(client=client),
            http=FakeHttp(),
            logger=MagicMock(),
        )
        with pytest.raises(ValueError, match="no speaker turns"):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_a_missing_asset_id_is_refused(self):
        client = FakeS3Client()
        ctx = FakeNodeContext(
            config={"speakerTurns": _turns()},
            s3=FakeS3Helpers(client=client),
            http=FakeHttp(),
            logger=MagicMock(),
        )
        with pytest.raises(ValueError, match="missing asset_id"):
            handler.__wrapped__(ctx, FakeNodeInput())


class TestADiarizedTranscriptIsAcceptedDirectly:
    """`transcribe-audio` calls its cues `segments`; this node groups turns.

    Accepting that key is what makes a NATIVE voice pipeline possible — transcription runs
    straight into this node. The alternative was a node whose only job was renaming a key,
    which is not a node.
    """

    def _run_with_data(self, data: dict, **config):
        client = FakeS3Client()
        merged = {"assetId": "asset-1", "reviewMode": "confidence"}
        merged.update(config)
        ctx = FakeNodeContext(
            config=merged,
            s3=FakeS3Helpers(client=client),
            http=FakeHttp(),
            logger=MagicMock(),
        )
        return handler.__wrapped__(ctx, FakeNodeInput(data=data)), client

    def test_segments_are_read_as_turns(self):
        result, _client = self._run_with_data({"segments": _turns("speaker_0")})
        assert result.data["speaker_count"] >= 1

    def test_an_empty_segment_list_is_not_an_error(self):
        """A silent asset legitimately has no speakers."""
        result, _client = self._run_with_data({"segments": []})
        assert result.data["speaker_count"] == 0

    def test_an_explicit_turns_key_still_wins(self):
        """`turns` is the node's own spelling and must keep precedence."""
        result, client = self._run_with_data(
            {"turns": _turns("speaker_9"), "segments": _turns("speaker_0")}
        )
        labels = {row["speaker_label"] for row in _artifact_rows(client, "candidate")}
        assert labels == {"speaker_9"}

    def test_undiarized_cues_yield_no_speakers_rather_than_failing(self):
        """The wizper case: a good transcript with no speaker on any cue.

        Zero speakers is the correct outcome, and it is exactly why `transcribe-audio`
        reports `diarized` — from here the two causes are indistinguishable.
        """
        cues = [
            {
                "timeRange": {
                    "start_time": {"value": 0.0, "rate": 1.0},
                    "duration": {"value": 4.0, "rate": 1.0},
                },
                "payload": {"label": "Hello."},
            }
        ]
        result, _client = self._run_with_data({"segments": cues})
        assert result.data["speaker_count"] == 0

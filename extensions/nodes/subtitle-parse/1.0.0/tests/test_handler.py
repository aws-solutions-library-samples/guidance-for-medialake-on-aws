"""Unit tests for the subtitle-parse node.

Format parsers are exercised on inline fixtures (no S3, no native libs beyond the
pure-Python pysubs2). The handler path uses the same fakes as the sibling proxy
nodes: a fake S3 that serves bytes and records staged writes.
"""

from __future__ import annotations

import gzip
import io
import json
import logging
from types import SimpleNamespace

import handler as h
import pytest
import subtitle_formats as sf
from node_middleware import NodeContext, NodeInput

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

VTT = b"""WEBVTT
Language: en

1
00:00:01.000 --> 00:00:04.000
<v Alice>Good morning \xe2\x80\x94 today's the day.

2
00:00:03.900 --> 00:00:06.000
<v Bob>Overlapping by a hundred ms.

3
00:00:06.000 --> 00:00:06.300
Too short.

4
00:00:07.000 --> 00:00:07.000
Zero duration.
"""

SRT = b"""1
00:00:01,000 --> 00:00:03,000
ALICE: Hello.

2
00:00:03,000 --> 00:00:05,500
- Bob here
- Second line

3
00:00:05,500 --> 00:00:09,000
No speaker on this one.
"""

ITT = b"""<?xml version="1.0" encoding="UTF-8"?>
<tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttm="http://www.w3.org/ns/ttml#metadata"
    xmlns:ttp="http://www.w3.org/ns/ttml#parameter" xml:lang="en-US"
    ttp:frameRate="30" ttp:frameRateMultiplier="1000 1001" ttp:timeBase="smpte">
  <head>
    <metadata>
      <ttm:agent xml:id="alice" type="person"><ttm:name type="full">Alice Rivera</ttm:name></ttm:agent>
      <ttm:agent xml:id="bob" type="person"><ttm:name type="full">Bob Chen</ttm:name></ttm:agent>
    </metadata>
  </head>
  <body>
    <div>
      <p begin="00:00:01:00" end="00:00:04:00" ttm:agent="alice">Good morning<br/>today&apos;s the day.</p>
      <p begin="00:00:05:15" end="00:00:08:00"><span ttm:agent="bob">The city looks different from up here.</span></p>
      <p begin="00:00:09:00" end="00:00:11:00">Unattributed line.</p>
    </div>
  </body>
</tt>
"""

SBV = b"""0:00:01.000,0:00:03.000
HOST: Welcome back.

0:00:03.000,0:00:05.000
And now the weather.
"""

LRC = b"""[ti:Test Song]
[00:01.00]First line
[00:04.50]Second line
[00:08.00]Last line
"""

ASS = b"""[Script Info]
ScriptType: v4.00+

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:03.00,Default,Alice,0,0,0,,Hello {\\i1}there{\\i0}
Dialogue: 0,0:00:03.00,0:00:05.00,Default,Bob,0,0,0,,Hi back
"""

SCC = b"""Scenarist_SCC V1.0

00:00:00;29\t9420 9420 94ae 94ae 9452 9452 c8e5 ecec ef2c 20f7 eff2 ec64 2e80 942f 942f

00:00:04;00\t942c 942c
"""


class _FakeS3Client:
    def __init__(self, body: bytes) -> None:
        self.body = body
        #: Keyed by ``(bucket, key)`` — the staged lane artifact lands here, so a test can
        #: read back what update-asset-metadata would fetch through itemsSourceUri.
        self.puts: dict[tuple[str, str], bytes] = {}

    def put_object(self, **kwargs):
        self.puts[(kwargs["Bucket"], kwargs["Key"])] = kwargs["Body"]
        return {}

    def head_object(self, Bucket: str, Key: str):  # noqa: N803
        return {"ContentLength": len(self.body)}

    def get_object(self, Bucket: str, Key: str):  # noqa: N803
        return {"Body": io.BytesIO(self.body)}


class _FakeS3:
    def __init__(self, body: bytes) -> None:
        self.client = _FakeS3Client(body)
        self.staged: dict[str, bytes] = {}

    def publish_managed_bytes(
        self, *, instance_id: str, name: str, body: bytes, content_type: str, destination_uri: str
    ) -> str:
        self.staged[destination_uri] = body
        self.published = {"name": name, "content_type": content_type, "instance_id": instance_id}
        return destination_uri


class _FakeSubject:
    def __init__(self, asset_id: str, uri: str) -> None:
        self.asset_id = asset_id
        self._uri = uri

    def primary(self):
        return SimpleNamespace(component_id="c", role="primary", uri=self._uri)


def _ctx(body: bytes, uri: str = "s3://src/episode.vtt", config: dict | None = None) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="subtitle-parse",
        instance_id="n_sub0001",
        version="2.1.0",
        node_run_id="nr-1",
        config=config or {},
        s3=_FakeS3(body),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )
    ctx.subject = _FakeSubject("a-1", uri)
    ctx.assets = None
    return ctx


def _staged_rows(ctx: NodeContext) -> list[dict]:
    """The lane rows as update-asset-metadata would read them back through
    ``itemsSourceUri`` — one JSONL part per artifact, written to the fake S3."""
    rows: list[dict] = []
    for (_bucket, key), body in ctx.s3.client.puts.items():
        if key.endswith(".jsonl.gz"):
            text = gzip.decompress(body).decode()
            rows += [json.loads(line) for line in text.splitlines() if line.strip()]
    return rows


def _run(ctx: NodeContext):
    return h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"asset_id": "a-1"}})).data


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


class TestDetectFormat:
    def test_declared_known_format_wins_when_bytes_agree(self):
        assert sf.detect_format(SRT, "srt") == "srt"

    def test_webvtt_magic_corrects_a_generic_extension(self):
        assert sf.detect_format(VTT, "txt") == "vtt"

    def test_ttml_bytes_keep_the_declared_itt_token(self):
        # The format axis must say what was DELIVERED (itt), not the family (ttml).
        assert sf.detect_format(ITT, "itt") == "itt"

    def test_ttml_bytes_with_xml_extension_become_ttml(self):
        assert sf.detect_format(ITT, "xml") == "ttml"

    def test_unrecognisable_bytes_raise(self):
        with pytest.raises(sf.UnsupportedSubtitleFormatError):
            sf.detect_format(b"\x00\x01\x02 not a subtitle", "bin")


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------


class TestParsers:
    def test_vtt_preserves_voice_spans_as_speakers(self):
        parsed = sf.parse_subtitle(VTT, "vtt")
        assert [c.speaker for c in parsed.cues] == ["Alice", "Bob", None, None]
        assert parsed.cues[0].text.startswith("Good morning")
        assert (parsed.cues[0].start_ms, parsed.cues[0].end_ms) == (1000, 4000)

    def test_srt_speaker_prefix_convention(self):
        parsed = sf.parse_subtitle(SRT, "srt")
        assert parsed.cues[0].speaker == "ALICE"
        assert parsed.cues[0].text == "Hello."
        assert parsed.cues[2].speaker is None

    def test_itt_resolves_agents_to_names_and_smpte_times(self):
        parsed = sf.parse_subtitle(ITT, "itt")
        assert parsed.language == "en-US"
        assert [c.speaker for c in parsed.cues] == ["Alice Rivera", "Bob Chen", None]
        # 29.97 fps (30 * 1000/1001): 00:00:01:00 -> 1000 ms exactly at frame 0.
        assert parsed.cues[0].start_ms == 1000
        # frame 15 at 29.97 fps = 500.5 ms -> 5500 ms (round-half-even)
        assert parsed.cues[1].start_ms == 5500
        assert parsed.cues[0].text == "Good morning\ntoday's the day."

    def test_sbv(self):
        parsed = sf.parse_subtitle(SBV, "sbv")
        assert parsed.cues[0].speaker == "HOST"
        assert parsed.cues[0].text == "Welcome back."
        assert (parsed.cues[1].start_ms, parsed.cues[1].end_ms) == (3000, 5000)

    def test_lrc_ends_each_line_at_the_next(self):
        parsed = sf.parse_subtitle(LRC, "lrc")
        assert [(c.start_ms, c.end_ms) for c in parsed.cues] == [
            (1000, 4500),
            (4500, 8000),
            (8000, 12000),
        ]

    def test_ass_name_column_is_the_speaker_and_tags_are_stripped(self):
        parsed = sf.parse_subtitle(ASS, "ass")
        assert [c.speaker for c in parsed.cues] == ["Alice", "Bob"]
        assert parsed.cues[0].text == "Hello there"

    def test_scc_popon_caption(self):
        parsed = sf.parse_subtitle(SCC, "scc")
        assert len(parsed.cues) == 1
        assert parsed.cues[0].text == "Hello, world."
        assert parsed.cues[0].start_ms < parsed.cues[0].end_ms

    def test_scc_encoder_pattern_rcl_edm_eoc_and_two_rows(self):
        """The pattern real encoders emit (seen in a delivered file):
        ``9420`` RCL, two PAC-addressed rows of text, then ``942c 942f`` (EDM+EOC) back to back
        at display time, and the NEXT caption loaded on the same line. RCL and EDM must
        not touch the off-screen buffer or the caption vanishes an instant before it is
        shown (0 cues from a 70 KB file). The two PAC rows become two lines."""
        scc = (
            b"Scenarist_SCC V1.0\n\n"
            b"00:00:05:10\t9420 9420 91d0 91d0 c8e9 2e80 9170 9170 c2f9 e5ae 942c 942c 942f 942f "
            b"9420 9420 91d0 91d0 cfeb 6179 ae80\n\n"
            b"00:00:08:00\t942c 942c 942f 942f\n\n"
            b"00:00:10:00\t942c 942c\n"
        )
        parsed = sf.parse_subtitle(scc, "scc")
        assert [c.text for c in parsed.cues] == ["Hi.\nBye.", "Okay."]
        # 00:00:05:10 is 5333 ms; the first EOC sits 12 words into the line and one word
        # is transmitted per frame, so the caption appears 12 frames (400 ms) later. Timed
        # off the line alone, both captions on this line would start at 5333 and the first
        # would be a zero-length cue — which is what a real deliverable produced.
        assert (parsed.cues[0].start_ms, parsed.cues[0].end_ms) == (5733, 8000)
        # Second line: EOC is the 2nd word (1 frame in), so 8000 + 33 ms.
        assert (parsed.cues[1].start_ms, parsed.cues[1].end_ms) == (8067, 10000)

    @pytest.mark.parametrize(
        ("line", "expected"),
        [
            # The two conventions deliverables actually use.
            ("ANCHOR: Good evening.", ("ANCHOR", "Good evening.")),
            ("Narrator: Let's go.", ("Narrator", "Let's go.")),
            ("Dr. Ellis: The record confirms it.", ("Dr. Ellis", "The record confirms it.")),
            ("- REPORTER: Yes.", ("REPORTER", "Yes.")),
            ("[announcer] Welcome back.", ("announcer", "Welcome back.")),
            # No colon is NOT a label: this swallowed the first word of any cue opening
            # with a capital, and minted speakers 'M.' and 'I' on real ITT deliverables.
            ("M. Blackwood se cache", (None, "M. Blackwood se cache")),
            ("I want you to hear this", (None, "I want you to hear this")),
            # A mid-sentence colon is not a label either.
            ("Here's the thing: I left.", (None, "Here's the thing: I left.")),
            # Sound, not speaker — these reached a real file's legend beside the cast.
            ("[Laughs] Come on.", (None, "[Laughs] Come on.")),
            ("[groaning]", (None, "[groaning]")),
            # A candidate spanning a sentence boundary (line 2 of a two-speaker cue).
            ("Goddammit.-WOMAN: Help", (None, "Goddammit.-WOMAN: Help")),
            # Clock times, which sports commentary is full of. A label's colon is always
            # followed by whitespace; these gave speakers '11' and 'Under 9' on a real
            # sports-league deliverable, and stole the leading digits of the caption.
            ("11:21 remaining here", (None, "11:21 remaining here")),
            ("Under 9:00 to play", (None, "Under 9:00 to play")),
            # Generic CC speaker labels ARE labels, unlike the above.
            ("MAN: Whoo!", ("MAN", "Whoo!")),
            # A colon followed by a lowercase clause is prose, not a label.
            ("Tonight: the harbour wall holds.", (None, "Tonight: the harbour wall holds.")),
            ("Narrator: let me tell you", (None, "Narrator: let me tell you")),
            # A bracket alone on its line is a sound descriptor, not a speaker; a bracketed
            # speaker is followed by their words on the SAME line.
            ("[spits]\nWhat do you want?", (None, "[spits]\nWhat do you want?")),
            ("[Mavis exhales]\nFine.", (None, "[Mavis exhales]\nFine.")),
            ("[Verse 1]\nMorning breaks", (None, "[Verse 1]\nMorning breaks")),
            ("[Coach] Rowan is legendary.", ("Coach", "Rowan is legendary.")),
            # A named person's SOUND is still a sound: any non-speech word disqualifies.
            ("[Mavis exhales] Okay.", (None, "[Mavis exhales] Okay.")),
            ("[player laughing] Black towel…", (None, "[player laughing] Black towel…")),
            ("[spits] You know,", (None, "[spits] You know,")),
        ],
    )
    def test_speaker_prefix_conventions(self, line, expected):
        assert sf._strip_speaker_prefix(line) == expected

    def test_label_alone_on_line_one_with_words_on_line_two(self):
        """Broadcast CC's most common layout for a labelled cue, and every one of them was
        unattributed when only the first line was read (29 in one delivered episode)."""
        assert sf._strip_speaker_prefix("MAVIS:\nNo.") == ("MAVIS", "No.")

    def test_manner_parenthetical_is_kept_but_is_not_part_of_the_name(self):
        assert sf._strip_speaker_prefix("MAVIS (quietly):\nOh... God...") == (
            "MAVIS",
            "(quietly) Oh... God...",
        )

    def test_a_second_speaker_on_line_two_becomes_a_second_part(self):
        """The cue is a display unit; the lane is speech. Theo's line and Mavis's line
        share one cue on screen and must be two rows with two speakers."""
        speaker, body = sf._strip_speaker_prefix("Well...\n-MAVIS: Jesus.")
        assert speaker is None
        assert sf.speaker_parts(body, speaker) == [(None, "Well..."), ("MAVIS", "Jesus.")]

    def test_an_unlabelled_dash_exchange_stays_one_part(self):
        assert sf.speaker_parts("-Yes.\n-No.", None) == [(None, "-Yes.\n-No.")]

    def test_segments_split_a_two_speaker_cue_into_two_rows(self):
        cue = sf.Cue(1000, 3000, "Well...\n-MAVIS: Jesus.", None)
        rows = h.cues_to_segments([cue], language=None)
        assert [(r["payload"].get("speaker"), r["payload"]["label"]) for r in rows] == [
            (None, "Well..."),
            ("MAVIS", "Jesus."),
        ]
        # Mavis starts 1 ms after Theo so the rows sort in speaking order.
        assert [r["timeRange"]["start_time"]["value"] for r in rows] == [1000, 1001]
        assert [r["timeRange"]["duration"]["value"] for r in rows] == [2000, 1999]

    def test_malformed_itt_raises_unsupported(self):
        with pytest.raises(sf.UnsupportedSubtitleFormatError):
            sf.parse_subtitle(b"<tt><body><p begin='x'", "itt")


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


class TestValidateCues:
    def test_reports_overlap_short_and_zero_duration(self):
        cues = sf.parse_subtitle(VTT, "vtt").cues
        report = h.validate_cues(cues)
        codes = {(f["code"], f["cue"]) for f in report["findings"]}
        assert ("overlap", 1) in codes
        assert ("too_short", 2) in codes
        assert ("non_positive_duration", 3) in codes
        assert report["status"] == "errors"
        assert report["error_count"] == 1
        assert report["warning_count"] >= 2

    def test_clean_file_is_ok(self):
        report = h.validate_cues(sf.parse_subtitle(SBV, "sbv").cues)
        assert report == {
            "status": "ok",
            "error_count": 0,
            "warning_count": 0,
            "findings": [],
            "truncated": False,
        }

    def test_reading_speed_and_duplicates(self):
        cues = [
            sf.Cue(0, 1000, "x" * 60),  # 60 cps
            sf.Cue(1000, 3000, "same"),
            sf.Cue(3000, 5000, "same"),
        ]
        codes = [f["code"] for f in h.validate_cues(cues)["findings"]]
        assert "reading_speed" in codes and "duplicate_text" in codes

    def test_findings_are_bounded(self):
        cues = [sf.Cue(i, i, "") for i in range(700)]
        report = h.validate_cues(cues)
        assert len(report["findings"]) == 500 and report["truncated"] is True


# ---------------------------------------------------------------------------
# Segment projection + WebVTT rendering
# ---------------------------------------------------------------------------


class TestProjection:
    def test_segments_skip_unplayable_cues_but_keep_speakers_and_language(self):
        cues = sf.parse_subtitle(VTT, "vtt").cues
        items = h.cues_to_segments(cues, language="en")
        # The zero-duration cue (index 3) is not a valid segment row.
        assert len(items) == 3
        assert items[0]["payload"] == {"label": cues[0].text, "speaker": "Alice", "language": "en"}
        assert items[0]["timeRange"] == {
            "start_time": {"value": 1000, "rate": 1000},
            "duration": {"value": 3000, "rate": 1000},
        }

    def test_render_webvtt_orders_cues_and_emits_voice_spans(self):
        cues = [sf.Cue(5000, 6000, "later"), sf.Cue(1000, 2000, "first", "Alice")]
        out = sf.render_webvtt(cues, language="en")
        assert out.startswith(
            "WEBVTT\nLanguage: en\n\n1\n00:00:01.000 --> 00:00:02.000\n<v Alice>first"
        )
        assert "00:00:05.000 --> 00:00:06.000\nlater" in out

    def test_render_webvtt_neutralises_arrow_in_text(self):
        out = sf.render_webvtt([sf.Cue(0, 1000, "a --> b")])
        assert "a --> b" not in out.split("\n", 3)[3]


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


class TestHandler:
    def test_end_to_end_itt(self):
        ctx = _ctx(ITT, uri="s3://src/episode_en.itt")
        out = _run(ctx)
        assert out["format"] == "itt"
        assert out["language"] == "en-US"
        assert out["summary"]["cue_count"] == 3
        assert out["summary"]["speakers"] == ["Alice Rivera", "Bob Chen"]
        assert out["summary"]["validation_status"] == "ok"
        assert out["segments"]["total_items"] == 3
        assert out["segments"]["uri"].endswith("/manifest.json")
        assert len(_staged_rows(ctx)) == 3
        # Normalized WebVTT published as a managed text/vtt component (identity-addressed
        # Derived key) through the sanctioned stage-then-copy path.
        cap = out["webvtt"]
        assert cap["uri"].startswith(
            "s3://derived-bucket/tenant/t-1/assets/a-1/representations/rep-"
        )
        assert cap["components"][0]["kind"] == "text" and cap["components"][0]["format"] == "vtt"
        assert cap["technical"]["cue_count"] == 3 and cap["technical"]["language"] == "en-US"
        assert ctx.s3.published["content_type"].startswith("text/vtt")
        staged = ctx.s3.staged[cap["uri"]].decode()
        assert staged.startswith("WEBVTT") and "<v Alice Rivera>" in staged

    def test_the_caption_id_is_stable_and_the_key_content_addressed(self):
        from medialake_node_core import rep_identity

        first = _run(_ctx(ITT, uri="s3://src/episode_en.itt"))["webvtt"]
        again = _run(_ctx(ITT, uri="s3://src/episode_en.itt"))["webvtt"]
        expected = rep_identity.role_representation_id("t-1", "a-1", "text:caption")
        assert first["representation_id"] == again["representation_id"] == expected
        assert first["key"] == again["key"]  # same bytes, same object: idempotent
        digest = first["components"][0]["contentHash"]
        assert first["key"] == (
            f"tenant/t-1/assets/a-1/representations/{expected}/sha256-{digest[:16]}/captions.vtt"
        )
        assert first["technical"]["sha256"] == digest
        assert first["components"][0]["checksumAlgorithm"] == "SHA256"

    def test_different_captions_are_a_new_version_not_an_overwrite(self):
        a = _run(_ctx(ITT, uri="s3://src/episode_en.itt"))["webvtt"]
        b = _run(_ctx(VTT))["webvtt"]
        assert a["representation_id"] == b["representation_id"]
        assert a["key"] != b["key"]

    def test_validation_findings_do_not_fail_the_node(self):
        ctx = _ctx(VTT)
        out = _run(ctx)
        assert out["validation"]["status"] == "errors"
        assert out["summary"]["error_count"] == 1
        # unplayable cue dropped from the write, reported instead
        assert out["segments"]["total_items"] == 3
        assert len(_staged_rows(ctx)) == 3

    def test_summary_metadata_is_schema_shaped(self):
        """The subtitle.summary value uses the catalog block's camelCase field names and
        re-keys findings (at_ms -> atMs) so the viewer's strip reads one shape."""
        out = _run(_ctx(VTT))
        meta = out["summary_metadata"]
        assert set(meta) == {
            "sourceFormat",
            "validationStatus",
            "errorCount",
            "warningCount",
            "cueCount",
            "durationMs",
            "speakerCount",
            "speakers",
            "findings",
            "language",
        }
        assert meta["validationStatus"] == "errors"
        assert meta["speakers"] == ["Alice", "Bob"] and meta["speakerCount"] == 2
        assert meta["language"] == "en"  # from the fixture's WEBVTT 'Language: en' header
        finding = meta["findings"][0]
        assert set(finding) == {"severity", "code", "cue", "atMs", "message"}

    def test_language_override_wins(self):
        ctx = _ctx(ITT, uri="s3://src/x.itt", config={"language": "fr-CA"})
        out = _run(ctx)
        assert out["language"] == "fr-CA"
        assert _staged_rows(ctx)[0]["payload"]["language"] == "fr-CA"

    def test_oversized_source_is_refused_before_the_read(self):
        ctx = _ctx(VTT, config={"max_source_bytes": 1024})
        ctx.s3.client.body = b"x" * 2048
        with pytest.raises(h.SourceTooLargeError):
            _run(ctx)

    def test_unrecognisable_bytes_fail_clearly(self):
        with pytest.raises(ValueError, match="Cannot recognise"):
            _run(_ctx(b"\x00\x01binary", uri="s3://src/mystery.bin"))


# ---------------------------------------------------------------------------------------
# EBU STL (Tech 3264). The connector (3.3.0) now routes these here instead of to `other`.
# ---------------------------------------------------------------------------------------


def _ebu_file(*, tcp: str = "10000000", language: str = "09") -> bytes:
    """A spec-shaped EBU STL: GSI (25 fps, programme start 10:00:00:00) + four TTI blocks.

    Subtitle 1 spans two TTI blocks (EBN 0x00 then 0xFF); a comment block (CF=1) sits
    between subtitles 1 and 2; subtitle 2 uses ISO 6937 accents (0xC2 acute, 0xC1 grave).
    """
    gsi = bytearray(b" " * 1024)
    gsi[0:3] = b"850"
    gsi[3:11] = b"STL25.01"
    gsi[14:16] = language.encode()
    gsi[256:264] = tcp.encode()

    def tti(sn: int, ebn: int, tc_in, tc_out, text: bytes, comment: int = 0) -> bytes:
        block = bytearray(128)
        block[1:3] = sn.to_bytes(2, "little")
        block[3] = ebn
        block[5:9] = bytes(tc_in)
        block[9:13] = bytes(tc_out)
        block[15] = comment
        field = text + bytes([0x8F]) * (112 - len(text))
        block[16:128] = field
        return bytes(block)

    return (
        bytes(gsi)
        + tti(1, 0x00, (10, 0, 1, 0), (10, 0, 3, 12), b"Good evening.")
        + tti(1, 0xFF, (10, 0, 1, 0), (10, 0, 3, 12), b"\x8a\x8aANCHOR: Welcome.")
        + tti(2, 0xFF, (10, 0, 4, 0), (10, 0, 5, 0), b"Operator note", comment=1)
        + tti(3, 0xFF, (10, 0, 6, 0), (10, 0, 8, 0), b"Caf\xc2e cr\xc1eme.")
    )


class TestEbuStl:
    def test_detected_from_the_gsi_block_not_the_extension(self):
        assert sf.detect_format(_ebu_file(), "bin") == "stl"

    def test_cues_are_programme_relative_and_joined_across_blocks(self):
        parsed = sf.parse_subtitle(_ebu_file(), "stl")
        # 10:00:01:00 minus programme start 10:00:00:00 = 1 s; 3 s + 12 frames at 25 fps.
        assert [(c.start_ms, c.end_ms) for c in parsed.cues] == [(1000, 3480), (6000, 8000)]
        assert parsed.cues[0].text == "Good evening.\nANCHOR: Welcome."
        assert parsed.language == "en"

    def test_comment_blocks_are_skipped_and_iso6937_accents_decoded(self):
        texts = [c.text for c in sf.parse_subtitle(_ebu_file(), "stl").cues]
        assert "Operator note" not in " ".join(texts)
        assert texts[1] == "Café crème."

    def test_an_unset_programme_start_leaves_times_absolute(self):
        parsed = sf.parse_subtitle(_ebu_file(tcp="        "), "stl")
        assert parsed.cues[0].start_ms == 36001000

    def test_a_mesh_stl_that_reaches_here_is_refused_clearly(self):
        """The connector routes meshes to the model pipeline; if one arrives anyway the
        error names the problem instead of producing garbage cues."""
        mesh = b"solid part\n facet normal 0 0 1\n" + b"x" * 2000
        with pytest.raises(sf.UnsupportedSubtitleFormatError, match="EBU STL"):
            sf.parse_subtitle(mesh, sf.detect_format(mesh, "stl"))

    def test_end_to_end_through_the_handler(self):
        ctx = _ctx(_ebu_file(), uri="s3://src/episode.stl")
        out = _run(ctx)
        assert out["format"] == "stl"
        assert out["summary_metadata"]["sourceFormat"] == "stl"
        # Two cues, three rows: the first cue's line-2 label (ANCHOR) is split into its own
        # speaker row, exactly as for any other format.
        assert out["segments"]["total_items"] == 3
        rows = _staged_rows(ctx)
        assert any(r["payload"].get("speaker") == "ANCHOR" for r in rows)


class TestProxySource:
    def test_a_text_format_is_proxied_verbatim(self):
        out = _run(_ctx(VTT))
        assert out["proxy_source_uri"] == out["source_uri"]
        assert out["proxy_format"] == out["format"]

    def test_a_binary_format_is_proxied_from_the_normalized_webvtt(self):
        """text-proxy's binary guard refuses EBU STL (found on a test deployment), so the viewing proxy
        is built from the WebVTT this node publishes."""
        out = _run(_ctx(_ebu_file(), uri="s3://src/episode.stl"))
        assert out["proxy_format"] == "vtt"
        assert out["proxy_source_uri"] == out["webvtt"]["uri"]
        assert out["proxy_source_uri"] != out["source_uri"]


# ---------------------------------------------------------------------------------------
# Real EBU STL files (a Ruby STL writer's test outputs, 30 fps, code page 437).
# ---------------------------------------------------------------------------------------

_EBU_FIXTURES = __import__("pathlib").Path(__file__).parent / "fixtures"


def _ebu_fixture(name: str):
    raw = (_EBU_FIXTURES / name).read_bytes()
    return sf.parse_subtitle(raw, sf.detect_format(raw, "stl"))


class TestRealEbuFiles:
    def test_an_extension_block_continues_the_same_line(self):
        """Subtitle 0 spans five TTI blocks and breaks mid-word at each 112-byte boundary.
        Joining blocks with a newline produced "…1234567812345\\n6781234…"."""
        first = _ebu_fixture("ebu-basic.stl").cues[0].text
        assert all(line.startswith("1234") or line.startswith("xxxx") for line in first.split("\n"))
        assert all(len(line) == 32 or line.startswith("xxxx") for line in first.split("\n")[:-1])

    def test_spacing_attributes_decode_as_spaces(self):
        """Teletext colour codes occupy a cell; dropped, they ran words together."""
        texts = [c.text for c in _ebu_fixture("ebu-basic.stl").cues]
        assert "none colored bold italic underline" in texts
        assert "blue background" in texts[-1] and "aaasdblue" not in texts[-1]

    def test_iso6937_spacing_characters_are_kept(self):
        texts = [c.text for c in _ebu_fixture("ebu-writing.stl").cues]
        assert "Use unicode: ™, ⅞" in texts

    def test_all_nine_subtitles_and_their_times(self):
        cues = _ebu_fixture("ebu-writing.stl").cues
        assert len(cues) == 9
        assert (cues[0].start_ms, cues[0].end_ms, cues[0].text) == (
            0,
            10000,
            "Times are given in seconds",
        )
        assert (cues[-1].start_ms, cues[-1].end_ms) == (50000, 55000)

    def test_a_malformed_country_of_origin_does_not_block_parsing(self):
        """The file differs from ebu-basic only in the GSI Country of Origin (NTY vs NTZ);
        no field the parser needs is affected, so the cues are identical."""
        a = [(c.start_ms, c.end_ms, c.text) for c in _ebu_fixture("ebu-basic.stl").cues]
        b = [(c.start_ms, c.end_ms, c.text) for c in _ebu_fixture("ebu-invalid-country.stl").cues]
        assert a == b and len(a) == 4

    def test_an_exact_duplicate_subtitle_is_one_lane_row(self):
        """ebu-basic carries SN 256 and 512 with identical text and times. Both rows got the
        same content-addressed id and the segment batch write refused the pair (test deployment)."""
        parsed = _ebu_fixture("ebu-basic.stl")
        assert len(parsed.cues) == 4
        rows = h.cues_to_segments(parsed.cues, language=None)
        assert len(rows) == 3
        codes = {f["code"] for f in h.validate_cues(parsed.cues)["findings"]}
        assert "duplicate_text" in codes  # still reported


# ---------------------------------------------------------------------------------------
# Output contract — the declared output_schema is what the handler returns
# ---------------------------------------------------------------------------------------
#
# G15 resolves every shipped {{nodes.<alias>.output.<path>}} reference against this
# version's output_schema, and the canvas picker offers exactly those paths. These run
# the real handler over each input family and hold the declaration to what it returns,
# both ways.

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(
    __import__("pathlib").Path(__file__).resolve().parents[1] / "node-manifest.json"
)


class TestOutputContract:
    def test_a_text_format(self):
        assert_output_matches_manifest(_run(_ctx(VTT)), _MANIFEST, label="vtt")

    def test_a_timed_text_format(self):
        out = _run(_ctx(ITT, uri="s3://src/episode_en.itt"))
        assert_output_matches_manifest(out, _MANIFEST, label="itt")

    def test_a_binary_format(self):
        out = _run(_ctx(_ebu_file(), uri="s3://src/episode.stl"))
        assert_output_matches_manifest(out, _MANIFEST, label="ebu stl")

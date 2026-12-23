"""Rendering to IR: messages, media parts, cache boundaries, splicing, segmentation."""

from __future__ import annotations

import pytest
from domain.errors import SlotValidationError
from domain.models import Definition, MediaCount, Output, PromptContent, TextPart, Variable
from domain.renderer import render


def parts(ir, i=0):
    return ir.messages[i].parts


def text_of(ir):
    return [[p.text for p in m.parts if isinstance(p, TextPart)] for m in ir.messages]


class TestMessages:
    def test_body_without_role_is_one_user_message(self):
        out = render(
            PromptContent(body="Hi {{n}}", variables=[Variable(name="n")]), values={"n": "x"}
        )
        assert [m.role for m in out.ir.messages] == ["user"]
        assert "".join(p.text for p in parts(out.ir)) == "Hi x"

    def test_roles_split_messages(self):
        out = render(
            PromptContent(body='{{role "system"}}S{{role "user"}}U{{role "assistant"}}A'), values={}
        )
        assert [m.role for m in out.ir.messages] == ["system", "user", "assistant"]

    def test_empty_messages_are_dropped(self):
        out = render(PromptContent(body='{{role "system"}}{{role "user"}}U'), values={})
        assert [m.role for m in out.ir.messages] == ["user"]

    def test_empty_body_with_media_only(self):
        content = PromptContent(
            body="",
            produces="video",
            variables=[
                Variable(name="face", type="video", purpose="source"),
                Variable(name="a", type="audio", purpose="driving_audio"),
            ],
        )
        out = render(content, values={"face": {"assetId": "v"}, "a": {"assetId": "s"}})
        kinds = [(p.type, p.purpose) for p in parts(out.ir)]
        assert kinds == [("video", "source"), ("audio", "driving_audio")]

    def test_token_estimate_counts_text_only(self):
        out = render(PromptContent(body="abcdabcd"), values={})
        assert out.estimated_tokens == 2


class TestMedia:
    def test_placed_media_becomes_a_part_with_ref_and_default_accepts(self):
        content = PromptContent(
            body="See {{media p}} now",
            variables=[Variable(name="p", type="image", purpose="subject", strength=0.5)],
        )
        out = render(content, values={"p": {"assetId": "a1"}})
        ps = parts(out.ir)
        assert [type(p).__name__ for p in ps] == ["TextPart", "MediaPart", "TextPart"]
        media = ps[1]
        assert (media.name, media.purpose, media.strength) == ("p", "subject", 0.5)
        assert (
            media.ref.kind == "asset"
            and media.ref.asset_id == "a1"
            and media.ref.accepts == "proxy"
        )

    def test_caller_accepts_overrides_the_default(self):
        content = PromptContent(body="{{media p}}", variables=[Variable(name="p", type="image")])
        out = render(content, values={"p": {"assetId": "a", "accepts": "original"}})
        assert parts(out.ir)[0].ref.accepts == "original"

    def test_url_value(self):
        content = PromptContent(body="{{media p}}", variables=[Variable(name="p", type="image")])
        assert (
            parts(render(content, values={"p": "https://x/y.png"}).ir)[0].ref.url
            == "https://x/y.png"
        )

    def test_media_list_expands_to_parts(self):
        content = PromptContent(
            body="{{media frames}}",
            variables=[Variable(name="frames", type="image", count=MediaCount(min=1, max=3))],
        )
        out = render(content, values={"frames": [{"assetId": "a"}, {"assetId": "b"}]})
        assert [p.ref.asset_id for p in parts(out.ir)] == ["a", "b"]

    def test_nested_media_under_each(self):
        content = PromptContent(
            body="{{#each shots}}Shot {{this.id}}: {{#each this.frames}}{{media this}}{{/each}}\n{{/each}}",
            variables=[
                Variable(name="shots", type="list"),
                Variable(name="shots.frames", type="image", count=MediaCount(min=1, max=40)),
            ],
        )
        out = render(
            content,
            values={
                "shots": [
                    {"id": 1, "frames": [{"assetId": "f1"}, {"assetId": "f2"}]},
                    {"id": 2, "frames": [{"assetId": "f3"}]},
                ]
            },
        )
        ps = parts(out.ir)
        assert [getattr(p, "text", None) or p.ref.asset_id for p in ps] == [
            "Shot 1: ",
            "f1",
            "f2",
            "\nShot 2: ",
            "f3",
            "\n",
        ]
        assert all(p.name == "shots.frames" for p in ps if p.type == "image")

    def test_unplaced_media_attaches_to_the_last_user_message_in_declaration_order(self):
        content = PromptContent(
            body='{{role "system"}}S{{role "user"}}Describe.{{role "assistant"}}ok{{role "user"}}Go',
            variables=[
                Variable(name="b", type="image"),
                Variable(name="a", type="image", purpose="reference"),
            ],
        )
        out = render(content, values={"a": {"assetId": "A"}, "b": {"assetId": "B"}})
        last = out.ir.messages[-1]
        assert last.role == "user" and [p.ref.asset_id for p in last.parts[1:]] == ["B", "A"]
        assert out.placed_media == []

    def test_unplaced_media_without_user_message_creates_one(self):
        content = PromptContent(
            body='{{role "system"}}S', variables=[Variable(name="p", type="image")]
        )
        out = render(content, values={"p": {"assetId": "x"}})
        assert [m.role for m in out.ir.messages] == ["system", "user"]

    def test_library_values(self):
        content = PromptContent(
            body="{{voice v}} {{media c}}",
            variables=[Variable(name="v", type="voice"), Variable(name="c", type="image")],
        )
        out = render(content, values={"v": {"collectionId": "col"}, "c": {"assetId": "a"}})
        voice = parts(out.ir)[0]
        assert (
            voice.type == "voice"
            and voice.library.collection_id == "col"
            and voice.library.kind == "voice"
        )
        out2 = render(content, values={"v": "elevenlabs-voice-id", "c": {"assetId": "a"}})
        assert parts(out2.ir)[0].resource_id == "elevenlabs-voice-id"

    def test_missing_required_value_raises(self):
        with pytest.raises(SlotValidationError):
            render(
                PromptContent(body="{{media p}}", variables=[Variable(name="p", type="image")]),
                values={},
            )


class TestMessagesVariable:
    def test_splices_turns_at_its_position(self):
        content = PromptContent(
            body='{{role "system"}}S{{history}}{{role "user"}}Now {{q}}',
            variables=[Variable(name="history", type="messages"), Variable(name="q")],
        )
        turns = [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "yo", "parts": [{"type": "image", "assetId": "img"}]},
        ]
        out = render(content, values={"history": turns, "q": "x"})
        assert [m.role for m in out.ir.messages] == ["system", "user", "assistant", "user"]
        assert out.ir.messages[2].parts[1].ref.asset_id == "img"

    def test_window_keeps_the_last_n(self):
        content = PromptContent(
            body="{{h}}", variables=[Variable(name="h", type="messages", window=1)]
        )
        out = render(
            content,
            values={"h": [{"role": "user", "content": "1"}, {"role": "user", "content": "2"}]},
        )
        assert text_of(out.ir) == [["2"]]


class TestCaching:
    def test_automatic_boundary_ends_the_fixed_prefix(self):
        content = PromptContent(
            body='{{role "system"}}Rules. {{outputSchema}}{{role "user"}}Tail {{x}}',
            produces="json",
            output=Output(json_schema={"type": "object"}),
            variables=[Variable(name="x")],
        )
        out = render(content, values={"x": "v"}, resolved_output_schema={"type": "object"})
        sys_part = parts(out.ir, 0)[0]
        assert "JSON Schema" in sys_part.text and sys_part.cache_boundary is False
        # One boundary, at the end of everything fixed: the system block AND "Tail ".
        user = parts(out.ir, 1)
        assert [p.text for p in user] == ["Tail ", "v"] and user[0].cache_boundary is True
        assert user[1].cache_boundary is False

    def test_boundary_closes_the_prefix_part_mid_message(self):
        out = render(
            PromptContent(body="Hi {{x}} end", variables=[Variable(name="x")]), values={"x": "Bob"}
        )
        assert [(p.text, p.cache_boundary) for p in parts(out.ir)] == [
            ("Hi ", True),
            ("Bob end", False),
        ]

    def test_no_variables_caches_the_whole_prompt(self):
        out = render(PromptContent(body="Fixed"), values={})
        assert parts(out.ir)[0].cache_boundary is True

    def test_explicit_markers_replace_the_automatic_one(self):
        out = render(
            PromptContent(body="A {{x}} B {{cache}} C", variables=[Variable(name="x")]),
            values={"x": "v"},
        )
        flags = [(p.text, p.cache_boundary) for p in parts(out.ir)]
        assert flags == [("A ", False), ("v B ", True), (" C", False)]

    def test_cache_off_disables_both(self):
        out = render(PromptContent(body="A {{cache}} B", cache="off"), values={})
        assert not any(p.cache_boundary for p in parts(out.ir))

    def test_more_than_four_markers_warns_and_uses_the_first_four(self):
        out = render(
            PromptContent(body="a{{cache}}b{{cache}}c{{cache}}d{{cache}}e{{cache}}f"), values={}
        )
        assert sum(p.cache_boundary for p in parts(out.ir)) == 4
        assert out.warnings and "only the first 4" in out.warnings[0].message


class TestSegmentation:
    def defs(self):
        return [
            Definition(
                id="story",
                coverage="partition",
                fields=[{"name": "headline", "type": "string", "description": "h"}],
            )
        ]

    def test_transcript_places_rules_at_output_schema_token(self):
        content = PromptContent(
            prompt_type="segmentation",
            time_source="transcript_cues",
            instructions='{{role "system"}}Editor. {{outputSchema}}{{role "user"}}{{transcript}}',
            variables=[Variable(name="transcript")],
            definitions=self.defs(),
        )
        out = render(
            content, values={"transcript": "cues"}, resolved_output_schema={"type": "object"}
        )
        system = parts(out.ir, 0)[0]
        assert (
            "Timelines" in system.text
            and "## story" in system.text
            and "JSON Schema" in system.text
        )
        assert system.cache_boundary is True
        assert text_of(out.ir)[1] == ["cues"]

    def test_transcript_appends_rules_when_not_placed(self):
        content = PromptContent(
            prompt_type="segmentation",
            time_source="transcript_cues",
            instructions="{{transcript}}",
            variables=[Variable(name="transcript")],
            definitions=self.defs(),
        )
        out = render(content, values={"transcript": "cues"})
        joined = "".join(p.text for p in parts(out.ir))
        assert joined.startswith("cues") and "Timelines" in joined

    def test_video_model_renders_no_text(self):
        content = PromptContent(prompt_type="segmentation", definitions=self.defs())
        assert render(content, values={}).ir.messages == []

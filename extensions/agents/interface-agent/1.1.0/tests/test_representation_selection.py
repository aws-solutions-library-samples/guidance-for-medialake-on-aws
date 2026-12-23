"""Choosing WHICH representation an image edit acts on.

The background-removal flow always resolved ``source_original`` and sent those
bytes to the model. On assets whose ``source_original`` is a placeholder stub the
run therefore always ended in "the source file is too small", even when a
full-size representation sat right beside it — and the user had no way to say
"use that one instead".

These tests pin the behaviour that fixes it:

* a representation named in the message (or focused on the page) is the one that
  gets edited;
* a name that matches nothing STOPS the run and lists what the asset has —
  editing a different representation than the one asked for is a wrong answer,
  not a fallback;
* the too-small message names the representation it read and offers the others;
* with nothing named, the historical ``source_original`` default is unchanged.
"""

from __future__ import annotations

from unittest.mock import patch

import server
from server import (
    _handle_background_removal,
    _parse_representation_selector,
    _select_representation,
)


def _drain(gen):
    return list(gen)


def _texts(events):
    return " ".join(e.get("text", "") for e in events if e.get("type") == "delta")


def _labels(events):
    return [e.get("label", "") for e in events if e.get("type") == "tool_step"]


def _actions(events):
    return [e for e in events if e.get("type") == "response_action"]


def _candidate(rep_id, purposes, fmt="jpeg", uri=None, width=None, height=None):
    return {
        "representation_id": rep_id,
        "purposes": list(purposes),
        "format": fmt,
        "width": width,
        "height": height,
        "uri": uri or f"s3://bucket/{rep_id}.{fmt}",
        "label": f"{'/'.join(purposes)}, {fmt.upper()} (`{rep_id}`)",
    }


STUB_SOURCE = _candidate("rep-source", ["source_original"], "jpeg")
FULL_ORIGINAL = _candidate("rep-original", ["original"], "png", width=4000, height=3000)
PROXY = _candidate("rep-proxy", ["viewing_proxy"], "jpeg", width=1280, height=720)


class TestSelectorParsing:
    def test_named_representation_id(self):
        assert (
            _parse_representation_selector("remove the background using representation rep-original")
            == "rep-original"
        )

    def test_named_purpose_before_the_word_representation(self):
        assert (
            _parse_representation_selector("remove background from the proxy representation")
            == "proxy"
        )

    def test_alias_maps_onto_the_purpose_vocabulary(self):
        assert (
            _parse_representation_selector("remove the background using the high res version")
            == "original"
        )

    def test_key_value_form(self):
        assert (
            _parse_representation_selector("remove bg representation=rep-42") == "rep-42"
        )

    def test_a_plain_request_names_nothing(self):
        assert _parse_representation_selector("remove the background") is None

    def test_the_words_people_use_for_the_asset_are_not_selectors(self):
        """'use the image' must not be read as a representation called 'image'."""
        assert _parse_representation_selector("remove the background using the image") is None


class TestSelection:
    def test_matches_on_representation_id(self):
        chosen = _select_representation([STUB_SOURCE, FULL_ORIGINAL], "rep-original")
        assert chosen["representation_id"] == "rep-original"

    def test_matches_on_purpose(self):
        chosen = _select_representation([STUB_SOURCE, PROXY], "viewing_proxy")
        assert chosen["representation_id"] == "rep-proxy"

    def test_matches_on_format(self):
        chosen = _select_representation([STUB_SOURCE, FULL_ORIGINAL], "png")
        assert chosen["representation_id"] == "rep-original"

    def test_no_selector_keeps_the_source_original_default(self):
        chosen = _select_representation([PROXY, STUB_SOURCE], None)
        assert chosen["representation_id"] == "rep-source"

    def test_an_unmatched_selector_returns_nothing_rather_than_a_substitute(self):
        assert _select_representation([STUB_SOURCE, PROXY], "rep-does-not-exist") is None


class TestTheSelectedRepresentationIsTheOneSent:
    def test_named_representation_bytes_are_what_reach_the_model(self):
        with (
            patch.object(
                server,
                "_list_asset_representations",
                return_value=[STUB_SOURCE, FULL_ORIGINAL],
            ),
            patch.object(server, "_fetch_asset_image", return_value=b"x" * 5000) as fetch,
            patch.object(server, "_call_background_removal", return_value=b"y" * 4000),
            patch.object(server, "_upload_and_sign_result", return_value="https://signed"),
        ):
            events = _drain(
                _handle_background_removal("asset-1", {}, "t-1", "rep-original")
            )

        # The chosen representation's URI is what the fetch was pointed at.
        assert fetch.call_args.kwargs["uri"] == FULL_ORIGINAL["uri"]
        assert "background removed successfully" in _texts(events).lower()

    def test_the_edited_representation_is_recorded_on_the_save_action(self):
        """A derived asset whose parent representation is unknown cannot be traced."""
        with (
            patch.object(
                server,
                "_list_asset_representations",
                return_value=[STUB_SOURCE, FULL_ORIGINAL],
            ),
            patch.object(server, "_fetch_asset_image", return_value=b"x" * 5000),
            patch.object(server, "_call_background_removal", return_value=b"y" * 4000),
            patch.object(server, "_upload_and_sign_result", return_value="https://signed"),
        ):
            events = _drain(
                _handle_background_removal("asset-1", {}, "t-1", "rep-original")
            )

        saved = [a for a in _actions(events) if a["payload"].get("resultUrl")]
        assert saved and saved[0]["payload"]["sourceRepresentationId"] == "rep-original"

    def test_the_representation_is_named_to_the_user(self):
        with (
            patch.object(
                server, "_list_asset_representations", return_value=[FULL_ORIGINAL]
            ),
            patch.object(server, "_fetch_asset_image", return_value=b"x" * 5000),
            patch.object(server, "_call_background_removal", return_value=b"y" * 4000),
            patch.object(server, "_upload_and_sign_result", return_value="https://signed"),
        ):
            events = _drain(
                _handle_background_removal("asset-1", {}, "t-1", "rep-original")
            )

        assert "rep-original" in _texts(events)


class TestAnUnmatchedRequestStopsAndExplains:
    def test_it_does_not_silently_edit_a_different_representation(self):
        with (
            patch.object(
                server,
                "_list_asset_representations",
                return_value=[STUB_SOURCE, PROXY],
            ),
            patch.object(server, "_fetch_asset_image") as fetch,
            patch.object(server, "_call_background_removal") as model,
        ):
            events = _drain(
                _handle_background_removal("asset-1", {}, "t-1", "rep-missing")
            )

        fetch.assert_not_called()
        model.assert_not_called()
        assert any("no representation matching" in label.lower() for label in _labels(events))

    def test_it_lists_what_the_asset_actually_has(self):
        with (
            patch.object(
                server,
                "_list_asset_representations",
                return_value=[STUB_SOURCE, PROXY],
            ),
            patch.object(server, "_fetch_asset_image"),
        ):
            events = _drain(
                _handle_background_removal("asset-1", {}, "t-1", "rep-missing")
            )

        text = _texts(events)
        assert "rep-source" in text and "rep-proxy" in text


class TestTooSmallNamesTheRepresentationAndOffersOthers:
    def test_it_says_which_representation_was_read(self):
        with (
            patch.object(
                server,
                "_list_asset_representations",
                return_value=[STUB_SOURCE, FULL_ORIGINAL],
            ),
            patch.object(server, "_fetch_asset_image", return_value=b"x" * 10),
        ):
            events = _drain(_handle_background_removal("asset-1", {}, "t-1"))

        text = _texts(events)
        assert "too small" in text.lower()
        # Names the rep it read, and offers the one it did not.
        assert "rep-source" in text
        assert "rep-original" in text

    def test_the_alternatives_are_machine_readable_on_the_action(self):
        with (
            patch.object(
                server,
                "_list_asset_representations",
                return_value=[STUB_SOURCE, FULL_ORIGINAL],
            ),
            patch.object(server, "_fetch_asset_image", return_value=b"x" * 10),
        ):
            events = _drain(_handle_background_removal("asset-1", {}, "t-1"))

        payload = _actions(events)[0]["payload"]
        assert payload["representationId"] == "rep-source"
        assert payload["availableRepresentations"] == ["rep-source", "rep-original"]

    def test_a_lone_tiny_representation_offers_no_phantom_alternatives(self):
        with (
            patch.object(
                server, "_list_asset_representations", return_value=[STUB_SOURCE]
            ),
            patch.object(server, "_fetch_asset_image", return_value=b"x" * 10),
        ):
            events = _drain(_handle_background_removal("asset-1", {}, "t-1"))

        assert "other representations" not in _texts(events).lower()


class TestEnumerationIsBestEffort:
    def test_an_unenumerable_asset_still_runs_the_default_path(self):
        """Enumeration is an enhancement; it must not become a new failure mode."""
        with (
            patch.object(server, "_list_asset_representations", return_value=[]),
            patch.object(server, "_fetch_asset_image", return_value=b"x" * 5000) as fetch,
            patch.object(server, "_call_background_removal", return_value=b"y" * 4000),
            patch.object(server, "_upload_and_sign_result", return_value="https://signed"),
        ):
            events = _drain(_handle_background_removal("asset-1", {}, "t-1"))

        # No representation was resolvable, so the fetch resolves it the old way.
        assert fetch.call_args.kwargs["uri"] is None
        assert "background removed successfully" in _texts(events).lower()

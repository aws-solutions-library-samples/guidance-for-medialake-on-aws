"""The shipped catalog's display settings name the block's own fields, and the seeder writes them.

``field_display`` is display only; a name the block lacks would sit in the list doing nothing,
and the schema service prunes it at the first publish. The catalog is where that is cheapest to
catch, so loading refuses it.
"""

from __future__ import annotations

import dataclasses

import pytest
from domain.catalog import SYSTEM_BLOCKS, CatalogBlock, field_by_id
from domain.presentation import (
    JOB_RULES,
    FieldDisplayEntry,
    FieldJob,
    FieldShow,
    Presentation,
)

_MACHINE_IDS = {
    "personId",
    "globalSpeakerId",
    "speakerAssignmentId",
    "globalFaceId",
    "hourFaceId",
    "faceAssignmentId",
    "sourceSentenceIds",
}


#: What an identity lane hides because its row already shows the name: the chip draws the speaker
#: or the face, so the details do not repeat these. Set in the block, by the author, not in code.
_IDENTITY_HIDDEN = {
    "audio.speaker-turns": {"speaker", "speakerName", "nameSource", "speakerAssignmentId"},
    "appearances.people": {"label", "nameSource"},
}


def _names(block: CatalogBlock) -> list[str]:
    return [field_by_id(ref.field_id).name for ref in block.field_refs]


def _shows(block: CatalogBlock) -> dict[str, FieldShow]:
    return {e.name: e.show for e in block.presentation.field_display}


def _block(namespace: str) -> CatalogBlock:
    return next(b for b in SYSTEM_BLOCKS if b.namespace == namespace)


def _entry(name: str, show: str = "card", job: str | None = None) -> FieldDisplayEntry:
    return FieldDisplayEntry(name=name, show=FieldShow(show), job=FieldJob(job) if job else None)


def _jobs(block: CatalogBlock) -> dict[str, str]:
    """Job value -> the field that holds it."""
    return {e.job.value: e.name for e in block.presentation.field_display if e.job}


def test_every_shipped_block_orders_every_one_of_its_own_fields_once() -> None:
    for block in SYSTEM_BLOCKS:
        assert block.presentation is not None, block.namespace
        listed = [e.name for e in block.presentation.field_display]
        assert sorted(listed) == sorted(_names(block)), block.namespace


def test_every_shipped_segment_block_holds_its_row_jobs() -> None:
    segment_blocks = [b for b in SYSTEM_BLOCKS if b.plane == "segment"]
    assert segment_blocks
    for block in segment_blocks:
        names = set(_names(block))
        jobs = _jobs(block)
        if "label" in names:
            assert jobs.get("title") == "label", block.namespace
        if "confidence" in names:
            assert jobs.get("confidence") == "confidence", block.namespace


def test_no_asset_plane_block_holds_a_segment_only_job() -> None:
    segment_only = {j.value for j, r in JOB_RULES.items() if not r.scopes}
    for block in SYSTEM_BLOCKS:
        if block.plane != "segment":
            assert not segment_only & set(_jobs(block)), block.namespace


def test_machine_ids_ship_hidden_and_nothing_else_does() -> None:
    for block in SYSTEM_BLOCKS:
        for name, show in _shows(block).items():
            if name in _MACHINE_IDS or name in _IDENTITY_HIDDEN.get(block.namespace, set()):
                assert show is FieldShow.HIDDEN, f"{block.namespace}.{name}"
            else:
                assert show is not FieldShow.HIDDEN, f"{block.namespace}.{name}"


def test_every_machine_id_a_block_has_is_listed() -> None:
    for block in SYSTEM_BLOCKS:
        for name in set(_names(block)) & _MACHINE_IDS:
            assert _shows(block)[name] is FieldShow.HIDDEN, f"{block.namespace}.{name}"


@pytest.mark.parametrize(
    ("namespace", "more"),
    [
        ("audio.speaker-turns", {"sourceSentenceCount", "translated"}),
        ("editorial.interviews-committed", {"producer", "pipelineVersion"}),
        ("technical.video", {"bitrate", "hdrFormat"}),
        ("technical.audio", {"bitrate", "loudnessLufs"}),
        ("technical.image", {"dpi", "cameraMake"}),
        ("technical.general", {"mimeType"}),
        ("entity.person", {"externalIds", "mergedInto"}),
        ("entity.location", {"externalIds", "placeId", "placeProvider", "countryCode"}),
    ],
)
def test_the_plumbing_the_first_build_folded_sits_under_more(
    namespace: str, more: set[str]
) -> None:
    shows = _shows(_block(namespace))
    assert {name for name in more if shows[name] is FieldShow.MORE} == more


def test_a_technical_block_still_shows_what_a_person_reads() -> None:
    video = _block("technical.video")
    shown = {n for n, s in _shows(video).items() if s is FieldShow.CARD}
    assert {"duration", "codec", "width", "height", "frameRate"} <= shown


def test_the_catalog_refuses_a_name_the_block_lacks() -> None:
    block = _block("technical.audio")
    bad = Presentation(field_display=[_entry("notAField")])
    with pytest.raises(ValueError, match="notAField"):
        dataclasses.replace(block, presentation=bad)


def test_the_catalog_refuses_a_name_twice() -> None:
    block = _block("technical.audio")
    bad = Presentation(field_display=[_entry("bitrate"), _entry("bitrate", "more")])
    with pytest.raises(ValueError, match="repeats"):
        dataclasses.replace(block, presentation=bad)


def test_the_catalog_refuses_an_unknown_show() -> None:
    with pytest.raises(ValueError):
        Presentation.model_validate({"field_display": [{"name": "bitrate", "show": "folded"}]})


def test_the_catalog_refuses_a_job_on_a_field_the_block_lacks() -> None:
    block = _block("audio.speaker-turns")
    for job in ("title", "confidence"):
        with pytest.raises(ValueError, match="notAField"):
            dataclasses.replace(
                block,
                presentation=Presentation(field_display=[_entry("notAField", job=job)]),
            )


def test_the_catalog_refuses_a_job_on_a_type_it_does_not_accept() -> None:
    block = _block("audio.speaker-turns")
    # `sourceSentenceCount` is a number; a row title takes text.
    with pytest.raises(ValueError, match="SCHEMA-083|accepts"):
        dataclasses.replace(
            block,
            presentation=Presentation(field_display=[_entry("sourceSentenceCount", job="title")]),
        )


def test_the_catalog_refuses_a_job_held_twice() -> None:
    block = _block("audio.speaker-turns")
    bad = Presentation(field_display=[_entry("label", job="title"), _entry("speaker", job="title")])
    with pytest.raises(ValueError, match="both"):
        dataclasses.replace(block, presentation=bad)


def test_a_non_entity_block_may_carry_display_settings_but_no_type_defaults() -> None:
    block = _block("technical.audio")
    dataclasses.replace(
        block,
        presentation=Presentation(
            field_display=[_entry("codec"), _entry("duration")], unnamed_keys="hidden"
        ),
    )
    with pytest.raises(ValueError, match="only entity blocks"):
        dataclasses.replace(block, presentation=Presentation(list_columns=["codec"]))


def test_only_a_segment_block_may_hold_a_confidence_job() -> None:
    block = _block("technical.audio")
    with pytest.raises(ValueError, match="confidence"):
        dataclasses.replace(
            block, presentation=Presentation(field_display=[_entry("codec", job="confidence")])
        )


def test_the_seeder_writes_the_settings_with_a_new_block() -> None:
    from workers.seed_catalog.handler import _block_record

    block = _block("audio.speaker-turns")
    record = _block_record(block, "2026-01-01T00:00:00+00:00")
    assert record.presentation.field_display == list(block.presentation.field_display)
    assert record.presentation.derived_pointers()["title_field"] == "label"
    assert {e.name for e in record.presentation.field_display if e.job} == {"label", "confidence"}
    assert record.presentation.field_display[-1].show is FieldShow.HIDDEN


def test_every_entity_type_names_its_display_and_folds_its_external_ids() -> None:
    """The entity type projection reads the list, so each system entity type sets it."""
    entity_blocks = [b for b in SYSTEM_BLOCKS if b.scope == "entity"]
    assert entity_blocks
    for block in entity_blocks:
        assert {"field_display", "unnamed_keys"} <= block.presentation.model_fields_set
        assert _shows(block)["externalIds"] is FieldShow.MORE, block.namespace

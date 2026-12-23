"""The projection worker copies the display list and unnamed-keys setting onto the type row."""

from .test_project_schema_types_handler import (
    _TENANT_ID,
    _envelope,
    _make_sqs_event,
    mock_repository,
)

__all__ = ["mock_repository"]


def _detail(**presentation):
    return {
        "block_id": "blk-episode",
        "tenant_id": _TENANT_ID,
        "namespace": "entity.episode",
        "scope": "entity",
        "display_name": "Episode",
        "status": "active",
        "presentation": {"icon": "film", "title_field": "name", **presentation},
        "updated_at": "2026-09-08T01:00:00+00:00",
    }


def _project(detail_type, detail, mock_repository, lambda_context):
    from workers.project_schema_types.handler import handler

    handler(_make_sqs_event([_envelope(detail_type, detail)]), lambda_context)
    return mock_repository.upsert_entity_type.call_args.kwargs


def test_the_list_rides_a_presentation_update_and_bad_entries_are_dropped(
    mock_repository, lambda_context
):
    detail = _detail(
        field_display=[
            {"name": "episodeNumber", "show": "hidden"},
            {"name": 3, "show": "card"},
            {"name": ""},
            "stray",
            {"name": "name", "show": "bogus"},
            {"name": "episodeNumber", "show": "more"},
            {"name": "synopsis"},
        ],
        unnamed_keys="hidden",
    )
    kwargs = _project("BlockPresentationUpdated", detail, mock_repository, lambda_context)
    assert kwargs["field_display"] == [
        {"name": "episodeNumber", "show": "hidden"},
        {"name": "name", "show": "card"},
        {"name": "synopsis", "show": "card"},
    ]
    assert kwargs["unnamed_keys"] == "hidden"


def test_the_list_rides_a_publish(mock_repository, lambda_context):
    detail = _detail(
        field_display=[{"name": "episodeNumber", "show": "more"}, {"name": "name", "show": "card"}]
    )
    kwargs = _project("BlockVersionPublished", detail, mock_repository, lambda_context)
    assert kwargs["field_display"] == [
        {"name": "episodeNumber", "show": "more"},
        {"name": "name", "show": "card"},
    ]
    assert kwargs["unnamed_keys"] == "more"


def test_a_type_with_no_list_projects_an_empty_list_and_more(mock_repository, lambda_context):
    kwargs = _project("BlockPresentationUpdated", _detail(), mock_repository, lambda_context)
    assert kwargs["field_display"] == []
    assert kwargs["unnamed_keys"] == "more"


def test_the_job_on_an_entry_is_not_copied_and_the_derived_pointer_keys_still_project(
    mock_repository, lambda_context
):
    """A job lives on the schema side's display entry; the type row keeps the derived keys.

    The schema service derives ``title_field`` and its three siblings from the jobs in one
    place and sends both, so the row is built from the keys and the display list drops ``job``.
    """
    detail = _detail(
        title_field="name",
        subtitle_field="role",
        field_display=[
            {"name": "name", "show": "card", "job": "title"},
            {"name": "role", "show": "card", "job": "subtitle"},
        ],
    )
    kwargs = _project("BlockVersionPublished", detail, mock_repository, lambda_context)
    assert kwargs["title_field"] == "name"
    assert kwargs["subtitle_field"] == "role"
    assert kwargs["field_display"] == [
        {"name": "name", "show": "card"},
        {"name": "role", "show": "card"},
    ]


def test_a_published_field_summary_keeps_each_fields_unit(mock_repository, lambda_context):
    detail = _detail()
    detail["fields"] = [
        {"name": "weight", "type": "integer", "unit": "bytes", "display_name": "Weight"},
        {"name": "label", "type": "string", "unit": None, "display_name": "Label"},
    ]
    kwargs = _project("BlockVersionPublished", detail, mock_repository, lambda_context)
    by_name = {row["name"]: row for row in kwargs["fields"]}
    assert by_name["weight"]["unit"] == "bytes"
    assert "unit" not in by_name["label"]


def test_a_published_field_summary_keeps_the_names_of_enum_values(mock_repository, lambda_context):
    detail = _detail()
    detail["fields"] = [
        {
            "name": "state",
            "type": "enum",
            "display_name": "State",
            "value_names": {"draft": {"en": "Draft", "fr": "Brouillon"}, "bad": "x"},
        },
        {"name": "label", "type": "string", "display_name": "Label", "value_names": {}},
    ]
    kwargs = _project("BlockVersionPublished", detail, mock_repository, lambda_context)
    by_name = {row["name"]: row for row in kwargs["fields"]}
    assert by_name["state"]["value_names"] == {"draft": {"en": "Draft", "fr": "Brouillon"}}
    assert "value_names" not in by_name["label"]

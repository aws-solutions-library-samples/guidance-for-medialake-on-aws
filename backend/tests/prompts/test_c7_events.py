"""PromptVersionPublished gains name and content_digest.

The agents domain keeps a projection of published prompt versions for its
pickers and copies a version's content into agent and skill versions at
publish, checking the copy against content_digest. The digest is the
SHA-256 of the version's canonical content, and the version read returns the
same value, so the copy can be checked against what was published.
"""

from __future__ import annotations

import json

import pytest

from tests.prompts.test_services import (
    TEST_USER_ID,
    RecordingPublisher,
    _create,
    _publish,
    _service,
    _text_content,
)


@pytest.fixture
def publisher(monkeypatch):
    import domain.services as services_module

    recorder = RecordingPublisher()
    monkeypatch.setattr(services_module, "publish_event", recorder)
    return recorder


def test_prompt_version_published_additive_fields_C7(ddb_resource, publisher):
    service = _service(ddb_resource)
    prompt_id = _create(service, name="Clip summary")
    version = _publish(service, prompt_id)

    (event,) = publisher.of_type("PromptVersionPublished")
    assert event.name == "Clip summary"
    assert event.content_digest.startswith("sha256:") and len(event.content_digest) == 71
    # The existing fields are unchanged (additive, schema_version 2).
    assert (event.prompt_id, event.version, event.published_by) == (prompt_id, 1, TEST_USER_ID)

    from domain.services import content_digest

    assert content_digest(version) == event.content_digest


def test_digest_is_of_the_content_only(ddb_resource, publisher):
    from domain.services import content_digest

    service = _service(ddb_resource)
    a = _publish(service, _create(service, name="A"))
    b = _publish(service, _create(service, name="B"))
    # Same content, different prompt, name, ids and times: the same digest.
    assert content_digest(a) == content_digest(b)
    c = _publish(service, _create(service, name="C", content=_text_content("Bye {{name}}")))
    assert content_digest(c) != content_digest(a)


def test_version_read_carries_the_digest(ddb_resource, publisher):
    from api.models import VersionResponse
    from domain.services import content_digest

    service = _service(ddb_resource)
    version = _publish(service, _create(service))
    body = json.loads(VersionResponse.from_domain(version).model_dump_json(by_alias=True))
    assert body["contentDigest"] == content_digest(version)


def test_published_events_match_the_c7_schemas(ddb_resource, publisher):
    """What publish_event puts on the bus validates against contracts/events."""
    from dataclasses import asdict
    from pathlib import Path

    import jsonschema

    events_dir = Path(__file__).resolve().parents[3] / "contracts" / "events"
    service = _service(ddb_resource)
    prompt_id = _create(service)
    _publish(service, prompt_id)
    service.deprecate_version(prompt_id, 1, "old", TEST_USER_ID)
    names = {
        "PromptVersionPublished": "prompt-version-published",
        "PromptVersionDeprecated": "prompt-version-deprecated",
    }
    for event in publisher.events:
        if event.detail_type not in names:
            continue
        detail = asdict(event)
        detail.pop("source"), detail.pop("detail_type")
        detail.update(event_id="evt-1", timestamp="2026-10-30T00:00:00Z")
        schema = json.loads((events_dir / f"{names[event.detail_type]}.schema.json").read_text())
        jsonschema.Draft202012Validator(schema).validate(
            {"detail-type": event.detail_type, "source": event.source, "detail": detail}
        )

"""Templates gateway — the seam that must fail soft.

The gateway's contract is almost entirely about failure. Every read here is a
*secondary* fact on a management-surface render, so the rule is: an unreachable
Templates service is reported as a named unknown and never as ``current ✓``, and
never as "nothing would change". A raise anywhere in here 500s a page that could
have rendered.

The affirmative half asserted alongside it: the wire's ``source_unavailable``
split on ``sourceState``, which is the one thing that makes the deprecated
indicator renderable at all.

"""

from __future__ import annotations

import json

import pytest
import requests
from domain.view_update_availability import (
    SOURCE_UPDATE_AVAILABILITY_CURRENT,
    SOURCE_UPDATE_AVAILABILITY_DEPRECATED,
    SOURCE_UPDATE_AVAILABILITY_NONE,
    SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE,
    SOURCE_UPDATE_AVAILABILITY_UPDATE_AVAILABLE,
)
from infra.templates_gateway import (
    CURRENCY_PAGE_CAP,
    TemplatesGateway,
    update_availability_from_wire,
)

BASE = "https://api.example.com"
TENANT = "t-1"


class _Response:
    def __init__(self, status_code=200, payload=None, *, raises=False) -> None:
        self.status_code = status_code
        self._payload = payload
        self._raises = raises

    def json(self):
        if self._raises:
            raise ValueError("not json")
        return self._payload


class _Http:
    """Records calls; replays queued responses (or raises a queued exception)."""

    def __init__(self, *responses) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def request(self, method, url, *, headers, body, timeout):
        self.calls.append(
            {"method": method, "url": url, "headers": headers, "body": body, "timeout": timeout}
        )
        response = self._responses.pop(0) if self._responses else _Response(200, {"data": {}})
        if isinstance(response, Exception):
            raise response
        return response


def _currency_payload(*rows):
    return {"data": {"items": list(rows)}}


def _row(runtime_id="person", status="current", **extra):
    row = {"destination": "entity-views", "runtimeResourceId": runtime_id, "status": status}
    row.update(extra)
    return row


def _gateway(*responses):
    http = _Http(*responses)
    return TemplatesGateway(http=http, base_url=BASE), http


# ---------------------------------------------------------------------------
# The wire mapping
# ---------------------------------------------------------------------------


class TestCurrencyFromWire:
    def test_current_maps_through(self) -> None:
        mapped = update_availability_from_wire(_row(status="current", importedVersion="1.0.0"))
        assert mapped.currency == SOURCE_UPDATE_AVAILABILITY_CURRENT
        assert mapped.imported_version == "1.0.0"

    def test_update_available_carries_both_versions(self) -> None:
        mapped = update_availability_from_wire(
            _row(
                status="update_available",
                importedVersion="1.0.0",
                newestVisibleVersion="1.2.0",
                entry={"plane": "resource", "entryId": "person-entity-view"},
            )
        )
        assert mapped.currency == SOURCE_UPDATE_AVAILABILITY_UPDATE_AVAILABLE
        assert (mapped.plane, mapped.entry_id) == ("resource", "person-entity-view")
        assert (mapped.imported_version, mapped.newest_version) == ("1.0.0", "1.2.0")

    def test_no_lineage_becomes_the_confident_none_not_unknown(self) -> None:
        """ "Locally authored" is an answer; "we could not ask" is not the same one."""
        assert (
            update_availability_from_wire(_row(status="no_lineage")).currency
            == SOURCE_UPDATE_AVAILABILITY_NONE
        )

    def test_source_unavailable_splits_on_the_deprecated_discriminator(self) -> None:
        deprecated = update_availability_from_wire(
            _row(status="source_unavailable", sourceState="deprecated")
        )
        withdrawn = update_availability_from_wire(
            _row(status="source_unavailable", sourceState="unavailable")
        )
        assert deprecated.currency == SOURCE_UPDATE_AVAILABILITY_DEPRECATED
        assert withdrawn.currency == SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE

    def test_source_unavailable_without_a_discriminator_is_undifferentiated(self) -> None:
        """An older Templates deploy that predates ``sourceState`` must degrade to
        the safe half, not claim a deprecation it was never told about."""
        mapped = update_availability_from_wire(_row(status="source_unavailable"))
        assert mapped.currency == SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE

    def test_an_unavailable_source_keeps_provenance_and_drops_versions(self) -> None:
        """The tenant's own provenance is theirs; version facts are what the
        browse verb refused. Neither is invented here."""
        mapped = update_availability_from_wire(
            _row(
                status="source_unavailable",
                sourceState="deprecated",
                entry={"plane": "resource", "entryId": "e"},
                newestVisibleVersion="9.9.9",
            )
        )
        assert (mapped.plane, mapped.entry_id) == ("resource", "e")
        assert mapped.imported_version is None
        assert mapped.newest_version is None

    def test_an_unrecognised_status_is_none_rather_than_a_guess(self) -> None:
        assert update_availability_from_wire(_row(status="something_new")) is None

    def test_a_non_dict_row_is_none(self) -> None:
        assert update_availability_from_wire("nope") is None
        assert update_availability_from_wire(None) is None

    def test_snake_case_keys_are_also_accepted(self) -> None:
        """Defensive: the envelope camelCases, but a direct/unwrapped caller (a
        worker, a test double) is not obliged to."""
        mapped = update_availability_from_wire(
            {
                "runtime_resource_id": "person",
                "status": "update_available",
                "entry": {"plane": "resource", "entry_id": "e"},
                "imported_version": "1.0.0",
                "newest_visible_version": "2.0.0",
            }
        )
        assert mapped.entry_id == "e"
        assert mapped.newest_version == "2.0.0"


# ---------------------------------------------------------------------------
# currency()
# ---------------------------------------------------------------------------


class TestCurrency:
    def test_one_call_annotates_a_page_keyed_by_entity_type(self) -> None:
        gateway, http = _gateway(
            _Response(200, _currency_payload(_row("person"), _row("location", "update_available")))
        )
        answers = gateway.currency(["person", "location"], tenant_id=TENANT)
        assert set(answers) == {"person", "location"}
        assert answers["location"].currency == SOURCE_UPDATE_AVAILABILITY_UPDATE_AVAILABLE
        assert len(http.calls) == 1

    def test_the_request_sends_runtime_coordinates_not_entry_ids(self) -> None:
        """The caller passes what it is rendering and Templates resolves
        lineage. A caller that sent entry ids would be denormalising lineage."""
        gateway, http = _gateway(_Response(200, _currency_payload(_row("person"))))
        gateway.currency(["person"], tenant_id=TENANT)
        body = json.loads(http.calls[0]["body"])
        assert body == {"refs": [{"destination": "entity-views", "runtimeResourceId": "person"}]}

    def test_the_signed_identity_is_the_service_and_the_tenant_is_explicit(self) -> None:
        gateway, http = _gateway(_Response(200, _currency_payload()))
        gateway.currency(["person"], tenant_id=TENANT)
        headers = http.calls[0]["headers"]
        assert headers["X-Source-Service"] == "entity-service"
        assert headers["X-Tenant-ID"] == TENANT
        assert http.calls[0]["url"] == f"{BASE}/templates/update-availability"

    def test_a_page_larger_than_the_cap_is_chunked_not_refused(self) -> None:
        """The route 400s above 100 refs; a deployment with 120 types must not lose
        currency for all of them."""
        ids = [f"type-{index}" for index in range(CURRENCY_PAGE_CAP + 5)]
        gateway, http = _gateway(
            _Response(200, _currency_payload(*[_row(name) for name in ids[:CURRENCY_PAGE_CAP]])),
            _Response(200, _currency_payload(*[_row(name) for name in ids[CURRENCY_PAGE_CAP:]])),
        )
        answers = gateway.currency(ids, tenant_id=TENANT)
        assert len(http.calls) == 2
        assert len(json.loads(http.calls[0]["body"])["refs"]) == CURRENCY_PAGE_CAP
        assert len(answers) == len(ids)

    def test_an_unmappable_row_is_omitted_rather_than_defaulted(self) -> None:
        """Absence means "no answer", so the caller supplies its own unknown. A
        fabricated row here would make "we did not get an answer" and "the answer
        was none" indistinguishable at the only place that can tell them apart."""
        gateway, _ = _gateway(
            _Response(200, _currency_payload(_row("person", "who_knows"), _row("location")))
        )
        answers = gateway.currency(["person", "location"], tenant_id=TENANT)
        assert set(answers) == {"location"}

    def test_an_empty_page_makes_no_call(self) -> None:
        gateway, http = _gateway()
        assert gateway.currency([], tenant_id=TENANT) == {}
        assert http.calls == []


class TestCurrencyFailsSoft:
    @pytest.mark.parametrize(
        "response",
        [
            requests.RequestException("timeout"),
            _Response(403, None),
            _Response(500, None),
            _Response(200, None),
            _Response(200, {"data": None}),
            _Response(200, {}, raises=True),
        ],
        ids=["transport", "forbidden", "server-error", "null-body", "null-data", "unparseable"],
    )
    def test_every_failure_shape_yields_no_rows(self, response) -> None:
        gateway, _ = _gateway(response)
        assert gateway.currency(["person"], tenant_id=TENANT) == {}

    def test_an_unset_endpoint_makes_no_call_and_yields_no_rows(self, monkeypatch) -> None:
        monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)
        http = _Http()
        gateway = TemplatesGateway(http=http)
        assert gateway.currency(["person"], tenant_id=TENANT) == {}
        assert http.calls == []

    def test_a_failed_chunk_does_not_discard_a_successful_one(self) -> None:
        """Partial currency beats none: the second page's rows are still real."""
        ids = [f"type-{index}" for index in range(CURRENCY_PAGE_CAP + 1)]
        gateway, _ = _gateway(
            requests.RequestException("boom"),
            _Response(200, _currency_payload(_row(ids[-1]))),
        )
        answers = gateway.currency(ids, tenant_id=TENANT)
        assert set(answers) == {ids[-1]}


# ---------------------------------------------------------------------------
# release_body()
# ---------------------------------------------------------------------------


class TestReleaseBody:
    BODY = {"schemaVersion": "1.0.0", "sections": [{"id": "hero"}]}

    def test_returns_the_authored_document(self) -> None:
        gateway, http = _gateway(_Response(200, {"data": {"body": self.BODY}}))
        body = gateway.release_body(
            plane="resource", entry_id="person-entity-view", version="1.1.0", tenant_id=TENANT
        )
        assert body == self.BODY
        assert http.calls[0]["url"] == (
            f"{BASE}/templates/resources/person-entity-view/releases/1.1.0/body"
        )
        assert http.calls[0]["method"] == "GET"

    def test_an_unsupported_plane_makes_no_call(self) -> None:
        """A package release resolves to many resources, so its body route would
        need a selector this caller cannot supply. Named, not attempted."""
        gateway, http = _gateway()
        for plane in ("package", "internal_template", ""):
            assert (
                gateway.release_body(plane=plane, entry_id="e", version="1.0.0", tenant_id=TENANT)
                is None
            )
        assert http.calls == []

    def test_missing_coordinates_make_no_call(self) -> None:
        gateway, http = _gateway()
        assert (
            gateway.release_body(plane="resource", entry_id="", version="1.0.0", tenant_id=TENANT)
            is None
        )
        assert (
            gateway.release_body(plane="resource", entry_id="e", version="", tenant_id=TENANT)
            is None
        )
        assert http.calls == []

    @pytest.mark.parametrize(
        "response",
        [
            requests.RequestException("timeout"),
            _Response(404, None),
            _Response(500, None),
            _Response(200, {"data": None}),
            _Response(200, {"data": {}}),
            _Response(200, {}, raises=True),
        ],
        ids=["transport", "not-found", "server-error", "null-data", "no-body-key", "unparseable"],
    )
    def test_every_failure_shape_is_none_not_an_empty_document(self, response) -> None:
        """``None`` renders "diff unavailable"; ``{}`` would render as "the upstream
        release is empty" and invite adopting nothing over real work."""
        gateway, _ = _gateway(response)
        assert (
            gateway.release_body(plane="resource", entry_id="e", version="1.0.0", tenant_id=TENANT)
            is None
        )

    def test_a_text_body_passes_through_unchanged(self) -> None:
        """The Templates decoder returns a string for a non-JSON body; the gateway
        does not second-guess it. The differ handles a non-dict by yielding nothing."""
        gateway, _ = _gateway(_Response(200, {"data": {"body": "# Heading"}}))
        assert (
            gateway.release_body(plane="resource", entry_id="e", version="1.0.0", tenant_id=TENANT)
            == "# Heading"
        )


class TestTheStageIsNeverDuplicated:
    """Every path must be relative to a base that ALREADY carries the ``/v1`` stage.

    The bug this pins cost a whole feature and hid in plain sight. Three paths were
    written ``/v1/templates/...`` while ``PLATFORM_API_BASE_URL`` is
    ``https://{api}.execute-api.{region}.amazonaws.com/v1/`` — so the request went to
    ``/v1/v1/templates/...``, which API Gateway rejects with **403 before the authorizer
    runs**. There is therefore no authorizer decision to find, and the gateway's
    non-raising contract turned it into a plain ``None``, which surfaced two layers up as
    the wizard's ``ENTITYVIEW-034`` "the archetype could not be read" — for EVERY entity
    type, while the archetype was published and readable the whole time.

    **The suite could not have caught it**: ``BASE`` here is stage-less
    (``https://api.example.com``), so a duplicated stage was unobservable. These rows use
    a base shaped like the real one, which is the only way the assertion means anything.
    """

    #: Shaped like the deployed value, trailing slash and stage included.
    STAGED_BASE = "https://abc123.execute-api.us-east-1.amazonaws.com/v1/"

    def _staged(self, response):
        http = _Http(response)
        return TemplatesGateway(http=http, base_url=self.STAGED_BASE), http

    def test_latest_release_version_does_not_double_the_stage(self) -> None:
        gateway, http = self._staged(_Response(200, {"data": {"latestReleaseVersion": "1.0.0"}}))
        version = gateway.latest_release_version(
            plane="resource", entry_id="entity-view-archetype-custom", tenant_id=TENANT
        )
        assert version == "1.0.0"
        url = http.calls[0]["url"]
        assert "/v1/v1/" not in url, f"stage duplicated: {url}"
        assert url == (
            "https://abc123.execute-api.us-east-1.amazonaws.com/v1"
            "/templates/resources/entity-view-archetype-custom"
        )

    def test_release_body_does_not_double_the_stage(self) -> None:
        gateway, http = self._staged(_Response(200, {"data": {"body": {"schemaVersion": "1"}}}))
        gateway.release_body(
            plane="resource",
            entry_id="entity-view-archetype-custom",
            version="1.0.0",
            tenant_id=TENANT,
        )
        url = http.calls[0]["url"]
        assert "/v1/v1/" not in url, f"stage duplicated: {url}"
        assert url.endswith(
            "/v1/templates/resources/entity-view-archetype-custom/releases/1.0.0/body"
        )

    def test_no_path_in_this_module_hardcodes_the_stage(self) -> None:
        """A source-level guard, because the two rows above only cover two callers.

        A future path written ``/v1/...`` would be a 403 nobody can see in a log, so the
        prefix is banned in the module rather than trusted to review.
        """
        import inspect

        import infra.templates_gateway as module

        source = inspect.getsource(module)
        offenders = [
            line.strip()
            for line in source.splitlines()
            if '"/v1/' in line or "'/v1/" in line or 'f"/v1/' in line
        ]
        assert not offenders, (
            "a path hardcodes the /v1 stage the base already carries; build it from "
            f"ServicePaths instead: {offenders}"
        )

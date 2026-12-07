"""resolve-entity-location handler — what it reads, writes, and refuses to write.

The policy itself is tested in `test_resolution.py`; this covers the wiring: which
routes are called, that a rejection writes NOTHING, that an already-located entity is
left alone (the trigger is at-least-once), and that a broken environment fails loudly
while an unresolvable name does not.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass, field
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import handler  # noqa: E402

ENTITY_ID = "entity-abc123"
POINT = {"lat": -33.86008, "lon": 151.21338}


@dataclass
class FakeResponse:
    status_code: int = 200
    body: dict | None = None
    text: str = ""

    def json(self) -> Any:
        return self.body or {}


def _entity(name="Sydney Opera House", metadata=None) -> dict:
    return {
        "data": {
            "entityId": ENTITY_ID,
            "entityTypeId": "location",
            "name": name,
            "metadata": metadata if metadata is not None else {},
        }
    }


def _geocode(*items) -> dict:
    return {"data": {"items": list(items)}}


def _candidate(score, place_type="PointOfInterest", address="Sydney Opera House"):
    return {
        "address": address,
        "coordinates": POINT,
        "placeType": place_type,
        "countryCode": "AU",
        "matchScore": score,
    }


@dataclass
class FakeHttp:
    entity: dict = field(default_factory=_entity)
    geocode: dict = field(default_factory=lambda: _geocode(_candidate(1.0)))
    entity_status: int = 200
    geocode_status: int = 200
    write_status: int = 200
    write_body: dict | None = None
    gets: list = field(default_factory=list)
    puts: list = field(default_factory=list)

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.gets.append({"url": url, **kwargs})
        if "/geo/geocode" in url:
            return FakeResponse(self.geocode_status, self.geocode)
        return FakeResponse(self.entity_status, self.entity)

    def put(self, url: str, json: dict | None = None, **kwargs: Any) -> FakeResponse:  # noqa: A002
        self.puts.append({"url": url, "json": json})
        return FakeResponse(
            self.write_status,
            self.write_body if self.write_body is not None else {"data": {"location": json or {}}},
            text="refused" if self.write_status >= 400 else "",
        )


@dataclass
class FakeCtx:
    config: dict = field(default_factory=dict)
    http: FakeHttp = field(default_factory=FakeHttp)
    logger: Any = field(default_factory=lambda: logging.getLogger("test"))
    tenant_id: str = "t-1"
    pipeline_id: str = "pipe-1"
    execution_id: str = "exec-1"
    correlation_id: str = "corr-1"
    node_run_id: str = "nr-1"


@dataclass
class FakeInput:
    data: dict = field(default_factory=lambda: {"entity_id": ENTITY_ID})


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITY_SERVICE_URL", "https://api.example.test")


def _run(ctx, inputs=None):
    # `handler` is wrapped by @node_handler; __wrapped__ is the undecorated function so
    # the test drives the logic with its own fakes rather than the middleware.
    fn = getattr(handler, "__wrapped__", handler)
    return fn(ctx, inputs or FakeInput())


class TestResolvedPath:
    def test_writes_the_confident_match_with_place_provenance(self):
        ctx = FakeCtx()
        out = _run(ctx)
        assert out.data["resolved"] is True
        assert out.data["confidence"] == 1.0
        assert len(ctx.http.puts) == 1
        put = ctx.http.puts[0]
        assert put["url"].endswith(f"/v1/entities/{ENTITY_ID}/location")
        assert put["json"]["source"] == "place"
        assert put["json"]["coordinates"] == POINT
        # The match score is never written onto the entity.
        assert "matchScore" not in put["json"]

    def test_looks_up_the_entity_name_by_default(self):
        ctx = FakeCtx()
        _run(ctx)
        geo = next(g for g in ctx.http.gets if "/geo/geocode" in g["url"])
        assert geo["params"]["q"] == "Sydney Opera House"

    def test_prefers_an_existing_address_over_the_name(self):
        """An address is more specific than a name, so it is the better query."""
        ctx = FakeCtx(
            http=FakeHttp(entity=_entity(metadata={"ns": {"address": "2A Macquarie St, Sydney"}}))
        )
        _run(ctx)
        geo = next(g for g in ctx.http.gets if "/geo/geocode" in g["url"])
        assert geo["params"]["q"] == "2A Macquarie St, Sydney"


class TestRefusals:
    def test_a_low_confidence_match_writes_nothing_and_reports_candidates(self):
        ctx = FakeCtx(
            http=FakeHttp(
                geocode=_geocode(
                    _candidate(0.4, "Locality", "Placerville, CA"),
                    _candidate(0.4, "Locality", "Placerville, ID"),
                )
            )
        )
        out = _run(ctx)
        assert out.data["resolved"] is False
        assert out.data["reason"] == "low_confidence"
        assert ctx.http.puts == []
        assert [c["address"] for c in out.data["candidates"]] == [
            "Placerville, CA",
            "Placerville, ID",
        ]

    def test_an_ambiguous_pair_writes_nothing_when_a_margin_is_configured(self):
        """The margin gate is opt-in (the default policy is score-only), so the config
        turns it on here — the point of the test is that a refusal writes nothing."""
        ctx = FakeCtx(
            config={"minMargin": 0.05},
            http=FakeHttp(geocode=_geocode(_candidate(0.99), _candidate(0.98))),
        )
        out = _run(ctx)
        assert out.data["reason"] == "ambiguous"
        assert ctx.http.puts == []

    def test_no_candidates_writes_nothing_and_does_not_fail_the_run(self):
        ctx = FakeCtx(http=FakeHttp(geocode=_geocode()))
        out = _run(ctx)
        assert out.data["reason"] == "no_candidates"
        assert ctx.http.puts == []

    def test_an_entity_with_no_name_and_no_address_is_a_no_query(self):
        ctx = FakeCtx(http=FakeHttp(entity=_entity(name="")))
        out = _run(ctx)
        assert out.data["reason"] == "no_query"
        assert ctx.http.puts == []


class TestIdempotence:
    def test_an_already_located_entity_is_left_alone(self):
        """The trigger is at-least-once, and a human's correction must survive a replay."""
        ctx = FakeCtx(http=FakeHttp(entity=_entity(metadata={"ns": {"coordinates": POINT}})))
        out = _run(ctx)
        assert out.data["reason"] == "already_resolved"
        assert ctx.http.puts == []
        # It should not even have looked the place up.
        assert not any("/geo/geocode" in g["url"] for g in ctx.http.gets)

    def test_skip_can_be_turned_off_to_re_resolve(self):
        ctx = FakeCtx(
            config={"skipIfResolved": False},
            http=FakeHttp(entity=_entity(metadata={"ns": {"coordinates": POINT}})),
        )
        out = _run(ctx)
        assert out.data["resolved"] is True


class TestFailures:
    def test_a_missing_entity_fails_the_run(self):
        ctx = FakeCtx(http=FakeHttp(entity_status=404))
        with pytest.raises(RuntimeError, match="not found"):
            _run(ctx)

    @pytest.mark.parametrize("status", [404, 503])
    def test_lookup_unavailable_fails_loudly_rather_than_silently_skipping(self, status):
        """GEO-001/GEO-002 mean the environment is wrong (no grant, not deployed). A
        pipeline must not go green having resolved nothing for that reason."""
        ctx = FakeCtx(http=FakeHttp(geocode_status=status))
        with pytest.raises(RuntimeError, match="lookup unavailable"):
            _run(ctx)

    def test_a_refused_write_fails_the_run(self):
        """The node was confident and the platform said no — a green run with nothing
        written would hide a missing grant or an unsupported type."""
        ctx = FakeCtx(http=FakeHttp(write_status=403))
        with pytest.raises(RuntimeError, match="403"):
            _run(ctx)

    def test_a_refused_write_names_every_offending_field(self):
        """Each 422 entry's field starts with the namespace id, so a fixed-length cut
        of the body showed the namespace and none of the field names."""
        namespace = "blk-00000000-0000-4000-8000-000000000001"
        issues = [
            {"field": f"{namespace}.{name}", "rule": "declared", "message": f"'{name}' is off"}
            for name in ("address", "country", "countryCode", "locality", "mapView", "region")
        ]
        body = {
            "error": {
                "code": "ENTITY_VALIDATION_FAILED",
                "message": "Location fields not declared by this entity type",
                "validationErrors": issues,
            }
        }
        ctx = FakeCtx(http=FakeHttp(write_status=422, write_body=body))
        with pytest.raises(RuntimeError) as raised:
            _run(ctx)
        text = str(raised.value)
        assert "422: ENTITY_VALIDATION_FAILED: Location fields not declared" in text
        assert "6 validation error(s)" in text
        for issue in issues:
            assert f"{issue['field']} [declared]" in text

    def test_an_undeterminable_entity_id_is_a_config_error(self):
        ctx = FakeCtx()
        with pytest.raises(ValueError, match="entity id"):
            _run(ctx, FakeInput(data={}))

    def test_a_non_numeric_threshold_is_a_config_error(self):
        ctx = FakeCtx(config={"minConfidence": "very"})
        with pytest.raises(ValueError, match="minConfidence"):
            _run(ctx)


class TestGrainFilter:
    def test_a_country_answer_is_refused_when_only_addresses_are_allowed(self):
        ctx = FakeCtx(
            config={"allowedPlaceTypes": ["PointAddress", "PointOfInterest"]},
            http=FakeHttp(geocode=_geocode(_candidate(1.0, "Country", "United States"))),
        )
        out = _run(ctx)
        assert out.data["reason"] == "grain_refused"
        assert ctx.http.puts == []

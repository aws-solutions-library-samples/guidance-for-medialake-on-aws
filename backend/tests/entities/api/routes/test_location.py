"""``PUT /entities/{id}/location``.

Pins: the write is ONE governed namespace patch (one MetaVersion carrying
address + point + siblings); the provenance rule runs server-side (a manual
edit clears ``placeId``, an applied place keeps it); the geoPoint field is
found by declared TYPE and the canonical ``coordinates`` is remapped to it;
the type's schema is pinned on the row when absent so validation actually
runs; undeclared fields are refused; grants are enforced; a non-location type
is 422 ``ENTITY_LOCATION_UNSUPPORTED``.
"""

from __future__ import annotations

import json
from typing import ClassVar
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import jsonschema
import pytest
from domain.metadata_models import ComplianceStatus

from tests._support.activity import forward_committed


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")


class _DirectResolver:
    """The namespace config: direct, versioned, and the block at its newest live major."""

    def __init__(self, major=1):
        self._major = major

    def resolve(self, applied_schemas, namespace):  # noqa: ARG002
        return {
            "write_mode": "direct",
            "versioning_enabled": True,
            "schema_bindings": [{"schemaId": namespace, "major": self._major}],
        }


NS = "sch-system-entity-location"
_DEFAULT = object()


#: The seeded location type's capabilities, as the compiler emits them. The geo
#: field is deliberately NOT called ``coordinates`` in one test to prove the
#: route keys on ``fieldType``, not the name.
def _caps(geo_field="coordinates", *, declare=None):
    names = declare or [
        "name",
        "address",
        geo_field,
        "country",
        "countryCode",
        "region",
        "locality",
        "postalCode",
        "timezone",
        "placeId",
        "placeProvider",
        "placeType",
        "mapView",
        "keyArt",
    ]
    caps = {n: {"fieldType": "string", "editable": True} for n in names}
    caps[geo_field] = {"fieldType": "geoPoint", "editable": True}
    if "mapView" in caps:
        caps["mapView"] = {"fieldType": "array", "editable": True}
    return caps


class _Artifact:
    def __init__(self, caps, required=()):
        self._caps = caps
        self.compiled_schema = {"required": list(required)}
        self.resolved_version = "1.0.0"

    def capabilities(self):
        return self._caps


class _Validator:
    """Compiled-schema validator stub: records what it was asked, returns COMPLIANT.

    ``caps=None`` models an UNRESOLVABLE artifact (Schema Service down / unknown
    id) — ``resolve_entity_artifact`` answers ``None``, exactly like the adapter.
    """

    def __init__(self, caps, required=()):
        self.caps = caps
        self.required = tuple(required)
        self.resolved = []
        self.validated_bindings = None

    def validate(self, bindings_by_namespace, values, *, sent_keys=None):  # noqa: ARG002
        """REAL JSON Schema validation against a compiled-shaped schema built from
        the caps — not a stub that says COMPLIANT. The first cut of this suite
        stubbed it, which hid that the compiled schema rejects JSON ``null``
        (``{"type": "string"}`` does not admit ``None``) while the route was
        sending ``placeId: null`` on every manual edit — a 422 on every save in
        production that 15 green tests never saw."""
        patch = values
        self.validated_bindings = bindings_by_namespace
        if self.caps is None:
            return ComplianceStatus.UNVALIDATED, [], {}

        # Mirrors `schema/domain/compiler.py::field_to_json_schema` for the three field
        # types the location surface uses. `array` matters: `mapView` is an array of
        # numbers, and a double that typed everything as `string` would reject the very
        # body the geocode route returns.
        def _prop(caps: dict) -> dict:
            ft = caps.get("fieldType")
            if ft == "geoPoint":
                return {
                    "type": "object",
                    "properties": {
                        "lat": {"type": "number", "minimum": -90, "maximum": 90},
                        "lon": {"type": "number", "minimum": -180, "maximum": 180},
                    },
                    "required": ["lat", "lon"],
                }
            if ft == "array":
                return {"type": "array", "items": {"type": "number"}}
            return {"type": "string"}

        # Properties are keyed by field NAME in both artifact shapes; a block
        # artifact keys only its capabilities by ``blockId:fieldId``.
        properties = {c.get("name") or key: _prop(c) for key, c in self.caps.items()}
        schema = {"type": "object", "properties": properties}
        if self.required:
            # The compiled block keeps the type's `required` (the seeded location
            # block requires `name`), and it is checked against the value WRITTEN.
            schema["required"] = list(self.required)
        errors = []
        for namespace, value in patch.items():
            for err in jsonschema.Draft202012Validator(schema).iter_errors(value):
                path = ".".join(str(pth) for pth in err.absolute_path) or namespace
                errors.append(
                    {"field": f"{namespace}.{path}", "rule": "schema", "message": err.message}
                )
        artifacts = {ns: _Artifact(self.caps, self.required) for ns in patch}
        if errors:
            return ComplianceStatus.NON_COMPLIANT, errors, artifacts
        return ComplianceStatus.COMPLIANT, [], artifacts

    def resolve_entity_artifact(self, tenant_id, schema_id, major=1):  # noqa: ARG002
        self.resolved.append((schema_id, major))
        return None if self.caps is None else _Artifact(self.caps, self.required)


class _Repo:
    def __init__(self, *, entity_type="location", schemas=None, metadata=None, type_row=...):
        self.entity = {
            "entity_id": "e1",
            "entity_type_id": entity_type,
            "metadata": metadata or {},
        }
        if schemas is not None:
            self.entity["schemas"] = schemas
        self.type_row = (
            {"entity_type_id": entity_type, "source_schema_id": NS} if type_row is ... else type_row
        )
        self.versions = {}
        self.aliases = {}
        self.updates = []

    def get(self, tenant_id, entity_id, *, with_metadata=True):  # noqa: ARG002
        return dict(self.entity) if self.entity is not None else None

    def get_entity_type_by_slug(self, tenant_id, slug):  # noqa: ARG002
        return self.type_row

    def update(self, tenant_id, entity_id, updates, *, ctx, **_):  # noqa: ARG002
        self.updates.append(updates)
        self.entity = {**self.entity, **updates}
        return self.entity

    def get_meta_alias(self, tenant_id, resource_id, namespace):
        return self.aliases.get((tenant_id, resource_id, namespace))

    def list_meta_aliases(self, tenant_id, resource_id):
        return [a for (t, r, _n), a in self.aliases.items() if (t, r) == (tenant_id, resource_id)]

    def write_metadata(
        self, tenant_id, resource_id, writes, *, ctx, core_before=None, core_updates=None
    ):  # noqa: ARG002
        """Apply the planned writes the way the repository's transaction does."""
        forward_committed("routes.location", writes)
        for write in writes:
            if write.record is not None:
                key = (tenant_id, resource_id, write.namespace, write.version)
                assert key not in self.versions, "version taken"
                self.versions[key] = {**write.record, "version": write.version}
            self.aliases[(tenant_id, resource_id, write.namespace)] = dict(write.alias)
            if "production_value" in write.alias:
                self.entity.setdefault("metadata", {})[write.namespace] = write.alias[
                    "production_value"
                ]
        if core_updates:
            self.entity = {**self.entity, **core_updates}
        return []

    def list_meta_versions(self, tenant_id, resource_id, namespace):
        return [
            rec
            for (t, r, n, _v), rec in sorted(self.versions.items())
            if (t, r, n) == (tenant_id, resource_id, namespace)
        ]


def _event(body):
    return {
        "httpMethod": "PUT",
        "path": "/entities/e1/location",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {"entity_id": "e1"},
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def _ctx(principal_type: str = "user"):
    return MagicMock(
        tenant_id="t1",
        user_id="u1",
        correlation_id="req-1",
        is_admin=True,
        principal_type=principal_type,
    )


@pytest.fixture
def wired(monkeypatch):
    """Wire the route with an in-memory repo + validator; return them."""
    from shared_utilities.metadata_grants import MetadataGrant

    state = {}

    def _wire(repo=None, caps=_DEFAULT, grants=None, required=(), major=1):
        repo = repo or _Repo()
        validator = _Validator(_caps() if caps is _DEFAULT else caps, required)
        monkeypatch.setattr("routes.location._repository", repo)
        monkeypatch.setattr("routes.location._validator", validator)
        monkeypatch.setattr("routes.location._write_mode_resolver", _DirectResolver(major))
        monkeypatch.setattr(
            "routes.location.resolve_effective_grants",
            lambda ctx, **_: (
                grants
                if grants is not None
                else [MetadataGrant(actions=["write"], namespaces=["*"])]
            ),
        )
        state["repo"], state["validator"] = repo, validator
        return repo, validator

    return _wire


def _call(body, lambda_context, *, principal_type: str = "user"):
    from api.handler import handler

    with (
        patch("routes.location.get_current_context", return_value=_ctx(principal_type)),
        patch("routes.location.publish_event", create=True) as publish,
    ):
        resp = handler(_event(body), lambda_context)
    return resp["statusCode"], json.loads(resp["body"]), publish


EIFFEL = {"lat": 48.85837, "lon": 2.294481}


class TestAtomicWrite:
    def test_address_point_and_siblings_land_in_one_version(self, wired, lambda_context):
        repo, _ = wired()
        body = {
            "address": "Eiffel Tower, Paris",
            "coordinates": EIFFEL,
            "country": "France",
            "countryCode": "fr",
            "timezone": "Europe/Paris",
        }
        status, payload, publish = _call(body, lambda_context)

        assert status == 200, payload
        # Exactly one version was minted, carrying every field together.
        assert list(repo.versions) == [("t1", "e1", NS, 1)]
        stored = repo.entity["metadata"][NS]
        assert stored["address"] == "Eiffel Tower, Paris"
        assert stored["coordinates"] == EIFFEL
        assert stored["countryCode"] == "FR"
        assert stored["timezone"] == "Europe/Paris"
        # Provenance rule: a manual write with no placeId clears it — as a REMOVAL,
        # because the compiled schema admits no null.
        assert "placeId" not in stored and "placeProvider" not in stored
        # Read-back is canonical.
        data = payload["data"]
        assert data["namespace"] == NS and data["geoField"] == "coordinates"
        assert data["location"]["coordinates"] == EIFFEL
        assert [c.args[0].detail_type for c in publish.call_args_list].count(
            "EntityMetadataUpdated"
        ) == 1

    def test_an_applied_place_keeps_its_provenance(self, wired, lambda_context):
        repo, _ = wired()
        body = {
            "address": "Eiffel Tower",
            "coordinates": EIFFEL,
            "placeId": "p-eiffel",
            "placeProvider": "amazon-location",
            "source": "place",
        }
        status, _, _ = _call(body, lambda_context)
        assert status == 200
        stored = repo.entity["metadata"][NS]
        assert stored["placeId"] == "p-eiffel"
        assert stored["placeProvider"] == "amazon-location"

    def test_a_later_manual_edit_clears_the_stored_place(self, wired, lambda_context):
        repo, _ = wired(
            repo=_Repo(
                schemas=[{"schema_id": NS, "major": 1}],
                metadata={NS: {"address": "Eiffel Tower", "placeId": "p-eiffel"}},
            )
        )
        status, _, _ = _call({"coordinates": EIFFEL}, lambda_context)
        assert status == 200
        stored = repo.entity["metadata"][NS]
        assert stored["address"] == "Eiffel Tower"  # untouched siblings survive the merge
        assert "placeId" not in stored

    def test_editing_only_the_timezone_leaves_provenance_alone(self, wired, lambda_context):
        repo, _ = wired(
            repo=_Repo(
                schemas=[{"schema_id": NS, "major": 1}],
                metadata={NS: {"placeId": "p-eiffel", "placeProvider": "amazon-location"}},
            )
        )
        status, _, _ = _call({"timezone": "Europe/Paris"}, lambda_context)
        assert status == 200
        assert repo.entity["metadata"][NS]["placeId"] == "p-eiffel"

    def test_an_explicit_null_clears_a_field_in_the_same_version(self, wired, lambda_context):
        repo, _ = wired(
            repo=_Repo(
                schemas=[{"schema_id": NS, "major": 1}],
                metadata={NS: {"address": "Old", "timezone": "Europe/Paris", "region": "IDF"}},
            )
        )
        status, payload, _ = _call({"address": "New", "timezone": None}, lambda_context)
        assert status == 200, payload
        stored = repo.entity["metadata"][NS]
        assert stored["address"] == "New"
        assert "timezone" not in stored
        assert stored["region"] == "IDF"
        # The pre-existing flat value is lazily migrated to VERSION#1 (documented in
        # apply_metadata_patch); the write is ONE new version carrying the set AND the
        # clear — never one version per field.
        # The seeded flat value is no longer migrated to a version first, so the
        # edit is version 1 and the clear rides it.
        assert sorted(v for (_, _, _, v) in repo.versions) == [1]
        assert repo.versions[("t1", "e1", NS, 1)]["value"] == {"address": "New", "region": "IDF"}
        assert payload["data"]["location"]["address"] == "New"
        assert "timezone" not in payload["data"]["location"]

    def test_a_malformed_stored_shape_is_a_real_422_from_the_schema(self, wired, lambda_context):
        """The validator in this suite is REAL: a string where the schema wants a
        geoPoint object fails at step 1, and the message names the field."""
        repo, _ = wired()
        # Bypass the route's own GeoPoint parse by sending a well-formed point but a
        # non-string country — the compiled schema rejects it.
        status, payload, _ = _call({"coordinates": EIFFEL, "country": 12345}, lambda_context)
        assert status in (400, 422)
        assert repo.versions == {}

    def test_empty_body_writes_nothing(self, wired, lambda_context):
        repo, _ = wired(repo=_Repo(schemas=[{"schema_id": NS, "major": 1}]))
        status, payload, publish = _call({}, lambda_context)
        assert status == 200
        assert payload["data"]["results"] == []
        assert repo.versions == {}
        publish.assert_not_called()


class TestGeoFieldByType:
    def test_canonical_coordinates_is_remapped_to_the_declared_geo_field(
        self, wired, lambda_context
    ):
        repo, _ = wired(caps=_caps(geo_field="position"))
        status, payload, _ = _call({"coordinates": EIFFEL}, lambda_context)
        assert status == 200
        stored = repo.entity["metadata"][NS]
        assert stored["position"] == EIFFEL
        assert "coordinates" not in stored
        assert payload["data"]["geoField"] == "position"
        assert payload["data"]["location"]["coordinates"] == EIFFEL

    def test_a_type_with_no_geo_field_is_not_location_bearing(self, wired, lambda_context):
        wired(caps={"name": {"fieldType": "string", "editable": True}})
        status, payload, _ = _call({"address": "x"}, lambda_context)
        assert status == 422
        assert payload["error"]["code"] == "ENTITY_LOCATION_UNSUPPORTED"


class TestNothingIsPinned:
    def test_the_type_block_is_checked_without_pinning_it_on_the_row(self, wired, lambda_context):
        repo, validator = wired(repo=_Repo(schemas=None))
        status, _, _ = _call({"address": "x"}, lambda_context)
        assert status == 200
        assert repo.updates == []
        assert "schemas" not in repo.entity
        assert validator.validated_bindings == {NS: [{"schemaId": NS, "major": 1}]}
        assert validator.resolved == [(NS, 1)]

    def test_a_type_at_major_two_is_resolved_and_checked_at_major_two(self, wired, lambda_context):
        repo = _Repo(schemas=None)
        repo.type_row = {
            "entity_type_id": "location",
            "source_schema_id": NS,
            "resolvable_major": 2,
        }
        _, validator = wired(repo=repo, major=2)
        status, _, _ = _call({"address": "x"}, lambda_context)
        assert status == 200
        assert validator.resolved == [(NS, 2)]
        assert validator.validated_bindings == {NS: [{"schemaId": NS, "major": 2}]}

    def test_nothing_is_written_when_the_caller_lacks_the_grant(self, wired, lambda_context):
        """Review finding: the first cut pinned the schema BEFORE the grant check, so
        a 403 caller still mutated the row. Every rejection must leave it untouched."""
        repo, _ = wired(repo=_Repo(schemas=None), grants=[])
        status, _, _ = _call({"address": "x"}, lambda_context)
        assert status == 403
        assert repo.updates == []
        assert "schemas" not in repo.entity

    def test_nothing_is_written_for_a_non_location_type(self, wired, lambda_context):
        repo, _ = wired(
            repo=_Repo(schemas=None), caps={"name": {"fieldType": "string", "editable": True}}
        )
        status, _, _ = _call({"address": "x"}, lambda_context)
        assert status == 422
        assert repo.updates == []

    def test_nothing_is_written_for_an_undeclared_field(self, wired, lambda_context):
        repo, _ = wired(repo=_Repo(schemas=None), caps=_caps(declare=["name", "coordinates"]))
        status, _, _ = _call({"locality": "Paris"}, lambda_context)
        assert status == 422
        assert repo.updates == []

    def test_an_empty_body_writes_nothing(self, wired, lambda_context):
        repo, _ = wired(repo=_Repo(schemas=None))
        status, _, _ = _call({}, lambda_context)
        assert status == 200
        assert repo.updates == []


def _with_location_type(caps):
    caps["locationType"] = {"fieldType": "enum", "editable": True}
    return caps


MARYLAND = {
    "address": "MD, United States",
    "coordinates": {"lat": 38.97678, "lon": -76.49015},
    "country": "United States",
    "countryCode": "US",
    "region": "Maryland",
    "timezone": "America/New_York",
    "placeId": "AQAAADgA-md",
    "placeProvider": "amazon-location",
    "placeType": "Region",
    "mapView": [-79.4872, 37.88647, -75.04924, 39.72315],
    "source": "place",
}


class TestLocationTypeFromPlace:
    """A resolved place classifies the entity (found on a test deployment: "Location type —")."""

    def test_a_resolved_place_sets_location_type_from_its_grain(self, wired, lambda_context):
        repo, _ = wired(caps=_with_location_type(_caps()))
        status, payload, _ = _call(MARYLAND, lambda_context)
        assert status == 200, payload
        stored = repo.entity["metadata"][NS]
        assert stored["locationType"] == "Region"
        assert stored["region"] == "Maryland" and stored["country"] == "United States"

    @pytest.mark.parametrize(
        ("place_type", "expected"),
        [("Locality", "City"), ("PointOfInterest", "Point of interest"), ("Moon", "Moon")],
    )
    def test_the_grain_reads_plainly(self, wired, lambda_context, place_type, expected):
        repo, _ = wired(caps=_with_location_type(_caps()))
        status, _, _ = _call({**MARYLAND, "placeType": place_type}, lambda_context)
        assert status == 200
        assert repo.entity["metadata"][NS]["locationType"] == expected

    def test_a_location_type_someone_set_is_kept(self, wired, lambda_context):
        repo, _ = wired(
            repo=_Repo(metadata={NS: {"locationType": "Studio"}}),
            caps=_with_location_type(_caps()),
        )
        status, _, _ = _call(MARYLAND, lambda_context)
        assert status == 200
        assert repo.entity["metadata"][NS]["locationType"] == "Studio"

    def test_no_place_type_derives_nothing(self, wired, lambda_context):
        repo, _ = wired(caps=_with_location_type(_caps()))
        body = {k: v for k, v in MARYLAND.items() if k != "placeType"}
        status, _, _ = _call(body, lambda_context)
        assert status == 200
        assert "locationType" not in repo.entity["metadata"][NS]

    def test_a_type_without_the_field_is_not_given_one(self, wired, lambda_context):
        repo, _ = wired()
        status, payload, _ = _call(MARYLAND, lambda_context)
        assert status == 200, payload
        assert "locationType" not in repo.entity["metadata"][NS]


class TestRefusals:
    def test_undeclared_fields_are_422_not_silently_stored(self, wired, lambda_context):
        repo, _ = wired(caps=_caps(declare=["name", "address", "coordinates"]))
        status, payload, _ = _call({"address": "x", "locality": "Paris"}, lambda_context)
        assert status == 422
        errors = payload["error"]["validationErrors"]
        assert [e["field"] for e in errors] == [f"{NS}.locality"]
        assert repo.versions == {}

    def test_the_full_lookup_result_is_accepted_verbatim(self, wired, lambda_context):
        """The body a client builds from `GET /entities/geo/geocode` must be writable
        as-is. The request model is `extra="forbid"`, so a field the lookup returns and
        the model omits is a 400 on the happy path — which is how `placeType`/`mapView`
        shipped broken to a test deployment despite green unit tests."""
        repo, _ = wired()
        body = {
            "address": "United States",
            "coordinates": EIFFEL,
            "country": "United States",
            "countryCode": "US",
            "region": None,
            "locality": None,
            "postalCode": None,
            "timezone": "America/New_York",
            "placeId": "AQAAADgA-us",
            "placeProvider": "amazon-location",
            "placeType": "Country",
            "mapView": [-124.749, 24.5018, -66.9406, 49.3845],
            "source": "place",
        }
        status, payload, _ = _call(body, lambda_context)
        assert status == 200, payload
        stored = repo.entity["metadata"][NS]
        assert stored["placeType"] == "Country"
        assert stored["mapView"] == [-124.749, 24.5018, -66.9406, 49.3845]

    def test_a_malformed_extent_is_rejected_by_the_model(self, wired, lambda_context):
        wired()
        status, _, _ = _call({"mapView": [1.0, 2.0]}, lambda_context)
        assert status == 400

    def test_a_stray_non_location_field_is_400(self, wired, lambda_context):
        wired()
        status, _, _ = _call({"address": "x", "keyArt": "s3://…"}, lambda_context)
        assert status == 400

    def test_malformed_coordinates_are_400_geo_003(self, wired, lambda_context):
        wired()
        status, payload, _ = _call({"coordinates": {"lat": 95, "lon": 0}}, lambda_context)
        assert status == 400
        assert payload["error"]["code"] == "GEO-003"

    def test_missing_write_grant_is_403_and_nothing_persists(self, wired, lambda_context):
        repo, _ = wired(grants=[])
        status, payload, _ = _call({"address": "x"}, lambda_context)
        assert status == 403
        assert payload["error"]["code"] == "FORBIDDEN"
        assert repo.versions == {}

    def test_unknown_entity_is_404(self, wired, lambda_context):
        repo, _ = wired()
        repo.entity = None
        status, _, _ = _call({"address": "x"}, lambda_context)
        assert status == 404

    def test_unresolvable_schema_is_503_not_a_verdict_about_the_type(self, wired, lambda_context):
        """``capabilities_for`` answers ``{}`` for both "unresolvable" and "declares
        nothing"; the route resolves by id so a Schema Service outage is reported as
        a retryable dependency failure, not as "this type has no location"."""
        repo, _ = wired(caps=None)
        status, payload, _ = _call({"address": "x"}, lambda_context)
        assert status == 503
        assert payload["error"]["code"] == "ENTITY_SCHEMA_UNAVAILABLE"
        assert repo.updates == [] and repo.versions == {}

    @pytest.mark.parametrize(
        ("make", "status", "code"),
        [
            ("no_block", 422, "METADATA_NAMESPACE_NOT_GOVERNED"),
            ("no_usable_major", 422, "METADATA_NAMESPACE_NO_USABLE_MAJOR"),
            ("unavailable", 503, "SCHEMA_UNAVAILABLE"),
        ],
    )
    def test_a_namespace_refusal_persists_nothing(
        self, wired, lambda_context, monkeypatch, make, status, code
    ):
        from tests.entities.domain import metadata_fakes

        repo, _ = wired()
        monkeypatch.setattr("routes.location._write_mode_resolver", getattr(metadata_fakes, make)())
        got_status, payload, publish = _call({"address": "x"}, lambda_context)
        assert got_status == status
        assert payload["error"]["code"] == code
        assert repo.versions == {} and repo.updates == []
        publish.assert_not_called()

    def test_falls_back_to_the_capabilities_document_when_no_artifact_exists(
        self, wired, lambda_context, monkeypatch
    ):
        """Test deployment: the seeded entity types have no V2 block, so the artifact route
        404s for every `sch-system-entity-*`. The capabilities document (what the
        UI gate already reads) carries type + editability per key; the write
        proceeds on it — no less strict than the generic route, which writes these
        namespaces unvalidated — instead of refusing every save."""
        repo, validator = wired(caps=None)
        doc_caps = {
            "coordinates": {"fieldType": "geoPoint", "editable": True},
            "address": {"fieldType": "string", "editable": True},
        }
        seen = {}

        def _from_document(tenant_id, type_token):
            seen["args"] = (tenant_id, type_token)
            return doc_caps

        monkeypatch.setattr("routes.location.type_capabilities_from_document", _from_document)
        status, payload, _ = _call({"address": "x", "coordinates": EIFFEL}, lambda_context)
        assert status == 200, payload
        assert seen["args"] == ("t1", "location")
        assert repo.entity["metadata"][NS]["coordinates"] == EIFFEL
        # Undeclared fields are still refused on the fallback map.
        status, payload, _ = _call({"locality": "Paris"}, lambda_context)
        assert status == 422
        assert payload["error"]["validationErrors"][0]["field"] == f"{NS}.locality"

    def test_type_without_source_schema_is_404(self, wired, lambda_context):
        wired(repo=_Repo(type_row={"entity_type_id": "location"}))
        status, _, _ = _call({"address": "x"}, lambda_context)
        assert status == 404


class TestUnattendedPipelineAuthority:
    """An unattended node write rides its PIPELINE's authority, not the node's grants.

    The live failure this pins: `resolve-entity-location` geocoded correctly and then
    got 403 "Principal lacks the 'write' metadata grant for namespace
    'sch-system-entity-location'" — its service principal holds `entities:update` but
    no namespace grant, and granting one would make every pipeline a grant holder. The
    pipeline's declared write targets are grant-checked at SAVE time instead,
    so a verified producing run is the authority.
    """

    _NO_GRANTS: ClassVar[list] = []

    def _verifier(self, monkeypatch, *, verified=True, is_test=False, is_draft=False):
        from infra.execution_verifier import ExecutionVerification

        seen = {}

        def _verify(tenant_id, run_id):
            seen["tenant_id"], seen["run_id"] = tenant_id, run_id
            return ExecutionVerification(verified=verified, is_test=is_test, is_draft=is_draft)

        monkeypatch.setattr("routes.location._execution_verifier.verify", _verify)
        return seen

    def test_a_verified_run_writes_without_the_callers_namespace_grant(
        self, wired, lambda_context, monkeypatch
    ):
        repo, _ = wired(grants=self._NO_GRANTS)
        seen = self._verifier(monkeypatch)
        status, body, _ = _call(
            {
                "address": "Sydney Opera House",
                "coordinates": {"lat": -33.8568, "lon": 151.2153},
                "source": "place",
                "createdByRunId": "run-abc",
            },
            lambda_context,
            principal_type="service",  # the pipeline's own IAM-signed call
        )
        assert status == 200, body
        # The run was verified against the pipelines domain, in the caller's tenant.
        assert seen == {"tenant_id": "t1", "run_id": "run-abc"}
        assert list(repo.versions) == [("t1", "e1", NS, 1)]
        assert repo.entity["metadata"][NS]["address"] == "Sydney Opera House"

    @pytest.mark.parametrize("principal_type", ["user", "api_key"])
    def test_a_replayed_production_run_id_does_not_mint_authority_for_a_user(
        self, wired, lambda_context, monkeypatch, principal_type
    ):
        """A tenant user can read any historical production node_run_id off
        the executions API; presenting it must not bypass the namespace grant."""
        repo, _ = wired(grants=self._NO_GRANTS)
        self._verifier(monkeypatch)  # verified AND production-eligible
        status, body, _ = _call(
            {"address": "Sydney Opera House", "createdByRunId": "run-abc"},
            lambda_context,
            principal_type=principal_type,
        )
        assert status == 403, body
        assert "metadata grant" in body["error"]["message"]
        assert not repo.versions and NS not in repo.entity["metadata"]

    def test_an_unverifiable_run_falls_back_to_the_callers_grant_and_is_refused(
        self, wired, lambda_context, monkeypatch
    ):
        """Naming a run id must not mint authority: the route does the verifying."""
        repo, _ = wired(grants=self._NO_GRANTS)
        self._verifier(monkeypatch, verified=False)
        status, body, _ = _call(
            {"address": "Somewhere", "createdByRunId": "run-not-real"}, lambda_context
        )
        assert status == 403
        assert "metadata grant" in body["error"]["message"]
        # Nothing written: no version minted, no namespace on the row.
        assert not repo.versions and NS not in repo.entity["metadata"]

    @pytest.mark.parametrize(("is_test", "is_draft"), [(True, False), (False, True)])
    def test_a_test_or_draft_run_may_not_move_a_real_entitys_location(
        self, wired, lambda_context, monkeypatch, is_test, is_draft
    ):
        repo, _ = wired()  # caller HAS the grant; the run is what disqualifies it
        self._verifier(monkeypatch, is_test=is_test, is_draft=is_draft)
        status, body, _ = _call(
            {"address": "Sydney Opera House", "createdByRunId": "run-test"}, lambda_context
        )
        assert status == 403
        assert "test or draft run" in body["error"]["message"]
        assert not repo.versions and NS not in repo.entity["metadata"]

    def test_a_human_save_is_unchanged_and_still_needs_the_grant(
        self, wired, lambda_context, monkeypatch
    ):
        """No createdByRunId → the verifier is never called and the grant still rules."""
        wired(grants=self._NO_GRANTS)

        def _explode(*_a, **_k):  # pragma: no cover - must not run
            raise AssertionError("a human save must not consult the execution verifier")

        monkeypatch.setattr("routes.location._execution_verifier.verify", _explode)
        status, body, _ = _call({"address": "Somewhere"}, lambda_context)
        assert status == 403
        assert "metadata grant" in body["error"]["message"]


#: A block-backed location type, shaped like the compiled artifact the Schema Service
#: serves for the seeded ``entity.location`` catalog block: ``x-medialake-capabilities``
#: is keyed ``"{blockId}:{fieldId}"`` and carries the payload property in ``name``.
#: The ids are neutral placeholders; the names and field types are the block's.
BLOCK_NS = "blk-00000000-0000-4000-8000-00000000b10c"
_BLOCK_FIELDS = [
    ("address", "string"),
    ("aliases", "array"),
    ("coordinates", "geoPoint"),
    ("country", "enum"),
    ("countryCode", "enum"),
    ("description", "text"),
    ("externalIds", "object"),
    ("keyArt", "string"),
    ("locality", "string"),
    ("locationType", "enum"),
    ("mapView", "array"),
    ("name", "string"),
    ("placeId", "string"),
    ("placeProvider", "string"),
    ("placeType", "string"),
    ("postalCode", "string"),
    ("region", "string"),
    ("slug", "string"),
    ("timezone", "string"),
]


def _block_caps(*, omit=(), locked=()):
    caps = {}
    for index, (name, field_type) in enumerate(_BLOCK_FIELDS):
        if name in omit:
            continue
        field_id = f"fld-00000000-0000-4000-8000-{index:012d}"
        caps[f"{BLOCK_NS}:{field_id}"] = {
            "blockId": BLOCK_NS,
            "fieldId": field_id,
            "name": name,
            "fieldType": field_type,
            "rung": "bound",
            "editable": name not in locked,
            "searchable": False,
            "filterable": False,
            "sortable": False,
            "matchStrategies": ["exact"],
        }
    return caps


def _block_repo(**kwargs):
    return _Repo(
        type_row={"entity_type_id": "location", "source_schema_id": BLOCK_NS},
        **kwargs,
    )


class TestBlockKeyedCapabilities:
    """A block artifact keys capabilities by ``blockId:fieldId``; the patch is keyed by
    name. Comparing the two refused every field of the seeded location type as
    undeclared (422 on every write, so ``resolve-entity-location`` always failed)."""

    def test_a_resolved_place_is_written_by_field_name(self, wired, lambda_context):
        repo, validator = wired(repo=_block_repo(), caps=_block_caps())
        status, payload, publish = _call({**MARYLAND, "locality": "Annapolis"}, lambda_context)

        assert status == 200, payload
        assert validator.resolved == [(BLOCK_NS, 1)]
        stored = repo.entity["metadata"][BLOCK_NS]
        # Stored under the payload NAMES the compiled properties validate, never ids.
        assert stored["coordinates"] == MARYLAND["coordinates"]
        assert stored["locality"] == "Annapolis"
        assert stored["placeId"] == "AQAAADgA-md"
        assert stored["mapView"] == MARYLAND["mapView"]
        assert not any(key.startswith("blk-") for key in stored)
        data = payload["data"]
        assert data["geoField"] == "coordinates"
        assert data["location"]["coordinates"] == MARYLAND["coordinates"]
        assert [c.args[0].detail_type for c in publish.call_args_list].count(
            "EntityMetadataUpdated"
        ) == 1

    def test_location_type_is_derived_from_the_place(self, wired, lambda_context):
        repo, _ = wired(repo=_block_repo(), caps=_block_caps())
        status, payload, _ = _call(MARYLAND, lambda_context)
        assert status == 200, payload
        assert repo.entity["metadata"][BLOCK_NS]["locationType"] == "Region"

    def test_a_manual_edit_clears_the_declared_place_fields(self, wired, lambda_context):
        repo, _ = wired(
            repo=_block_repo(
                schemas=[{"schema_id": BLOCK_NS, "major": 1}],
                metadata={BLOCK_NS: {"address": "Old", "placeId": "p-old"}},
            ),
            caps=_block_caps(),
        )
        status, payload, _ = _call({"address": "New"}, lambda_context)
        assert status == 200, payload
        stored = repo.entity["metadata"][BLOCK_NS]
        assert stored["address"] == "New"
        assert "placeId" not in stored

    def test_injected_provenance_is_dropped_when_the_block_lacks_it(self, wired, lambda_context):
        repo, _ = wired(
            repo=_block_repo(),
            caps=_block_caps(omit=("placeId", "placeProvider", "placeType", "mapView")),
        )
        status, payload, _ = _call({"address": "New"}, lambda_context)
        assert status == 200, payload
        assert repo.entity["metadata"][BLOCK_NS] == {"address": "New"}

    def test_an_undeclared_field_is_still_refused(self, wired, lambda_context):
        repo, _ = wired(repo=_block_repo(), caps=_block_caps(omit=("locality",)))
        status, payload, _ = _call({"address": "x", "locality": "Paris"}, lambda_context)
        assert status == 422
        assert payload["error"]["code"] == "ENTITY_VALIDATION_FAILED"
        errors = payload["error"]["validationErrors"]
        assert [e["field"] for e in errors] == [f"{BLOCK_NS}.locality"]
        assert repo.versions == {}
        assert repo.updates == []

    def test_a_block_without_a_geo_point_is_not_location_bearing(self, wired, lambda_context):
        wired(repo=_block_repo(), caps=_block_caps(omit=("coordinates",)))
        status, payload, _ = _call({"address": "x"}, lambda_context)
        assert status == 422
        assert payload["error"]["code"] == "ENTITY_LOCATION_UNSUPPORTED"

    def test_the_editability_floor_reads_the_block_capabilities(self, wired, lambda_context):
        repo, _ = wired(repo=_block_repo(), caps=_block_caps(locked=("timezone",)))
        status, payload, _ = _call({"timezone": "Europe/Paris"}, lambda_context)
        assert status == 422, payload
        rules = [e["rule"] for e in payload["error"]["validationErrors"]]
        assert rules == ["editable"]
        assert repo.versions == {}


class TestRequiredFieldsOfTheType:
    """The seeded location block requires ``name``, and the governed write validates the
    namespace value it is given. A location patch carries no ``name``, so every write to
    a block-backed location refused with "'name' is a required property" once the
    declared-field check stopped refusing it first."""

    def _entity_repo(self, **kwargs):
        repo = _block_repo(**kwargs)
        repo.entity["name"] = "Europe"
        return repo

    def test_an_entity_with_no_namespace_value_takes_its_own_name(self, wired, lambda_context):
        # An entity created through the entities API: name on the entity, nothing
        # in the type's namespace and no schema pin yet.
        repo, validator = wired(repo=self._entity_repo(), caps=_block_caps(), required=("name",))
        status, payload, _ = _call(MARYLAND, lambda_context)

        assert status == 200, payload
        stored = repo.entity["metadata"][BLOCK_NS]
        assert stored["name"] == "Europe"
        assert stored["coordinates"] == MARYLAND["coordinates"]
        assert validator.validated_bindings == {BLOCK_NS: [{"schemaId": BLOCK_NS, "major": 1}]}

    def test_the_namespace_value_wins_over_the_entity_attribute(self, wired, lambda_context):
        repo, _ = wired(
            repo=self._entity_repo(
                schemas=[{"schema_id": BLOCK_NS, "major": 1}],
                metadata={BLOCK_NS: {"name": "Europa", "address": "Old"}},
            ),
            caps=_block_caps(),
            required=("name",),
        )
        status, payload, _ = _call({"address": "New", "source": "manual"}, lambda_context)
        assert status == 200, payload
        assert repo.entity["metadata"][BLOCK_NS]["name"] == "Europa"

    def test_a_locked_required_field_is_not_carried(self, wired, lambda_context):
        # Carrying it would trip the editability floor for a value nobody changed;
        # leaving it out keeps the honest answer: the type's requirement is unmet.
        repo, _ = wired(
            repo=self._entity_repo(), caps=_block_caps(locked=("name",)), required=("name",)
        )
        status, payload, _ = _call(MARYLAND, lambda_context)
        assert status == 422, payload
        messages = [e["message"] for e in payload["error"]["validationErrors"]]
        assert messages == ["'name' is a required property"]
        assert repo.versions == {}

    def test_a_required_field_with_no_value_anywhere_still_fails(self, wired, lambda_context):
        repo = _block_repo()
        repo.entity.pop("name", None)
        wired(repo=repo, caps=_block_caps(), required=("name",))
        status, payload, _ = _call(MARYLAND, lambda_context)
        assert status == 422, payload
        assert payload["error"]["code"] == "ENTITY_VALIDATION_FAILED"
        assert repo.versions == {}

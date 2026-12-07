"""``POST /media/sign-url`` — the two request forms and the tenant boundary.

The security property is one sentence: a caller can never mint a URL for another tenant's
bytes, or for a host that is not ours. Everything below is that sentence tested from a
different angle, because this route is the only thing standing between a session and any
object in the managed plane.

The ``key`` form exists for PersonaIdentity: a face crop and a review
evidence crop are published by a pipeline node to ``tenants/{tenant}/faces/…`` and are
never registered as a representation, so there is no Location to resolve and no URL to
hand back — but a reviewer being asked to name the person in a crop has to be able to see
it. The key form is also strictly safer than the URL form, since the caller supplies
neither the host nor the path prefix, and the tests below pin that.

"""

import json
from unittest.mock import MagicMock, patch

import pytest

DOMAIN = "media.test.invalid"
TENANT = "tenant-1"


@pytest.fixture(autouse=True)
def _signing_env(monkeypatch):
    monkeypatch.setenv("MEDIA_CLOUDFRONT_DOMAIN", DOMAIN)
    monkeypatch.setenv("MEDIA_SIGNING_KEY_PAIR_ID", "TESTKEYPAIRID")
    monkeypatch.setenv(
        "MEDIA_SIGNING_KEY_SECRET_ARN",
        "arn:aws:secretsmanager:us-east-1:123456789012:secret:test",
    )


@pytest.fixture(autouse=True)
def _no_real_signing():
    """Stub the signing material and the crypto — this suite is about the policy, not RSA."""
    from signing import SigningMaterial

    material = SigningMaterial(
        media_domain=DOMAIN, key_pair_id="TESTKEYPAIRID", private_key=MagicMock()
    )
    with (
        patch("routes.sign_url.get_signing_material", return_value=material),
        patch("routes.sign_url.signed_url", side_effect=lambda **kw: f"{kw['url']}?Signature=stub"),
    ):
        yield


def _event(body: dict, *, tenant: str = TENANT) -> dict:
    return {
        "httpMethod": "POST",
        "path": "/media/sign-url",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": tenant, "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def _call(body: dict, *, tenant: str = TENANT):
    import routes.sign_url  # noqa: F401 — registers the route
    from handler import handler

    response = handler(_event(body, tenant=tenant), MagicMock())
    payload = json.loads(response["body"]) if response.get("body") else {}
    return response["statusCode"], payload


class TestTheUrlForm:
    def test_a_managed_tenant_scoped_url_is_signed(self):
        status, payload = _call(
            {"url": f"https://{DOMAIN}/media/proxy/assets/tenant/{TENANT}/a/proxy.mp4"}
        )
        assert status == 200
        assert payload["data"]["url"].endswith("?Signature=stub")

    def test_another_tenants_path_is_refused(self):
        status, payload = _call(
            {"url": f"https://{DOMAIN}/media/proxy/assets/tenant/tenant-2/a/proxy.mp4"}
        )
        assert status == 403
        assert payload["error"]["code"] == "FORBIDDEN"

    def test_another_host_is_refused(self):
        status, _ = _call({"url": f"https://evil.example/media/proxy/tenant/{TENANT}/a.mp4"})
        assert status == 403

    def test_http_is_refused(self):
        status, _ = _call({"url": f"http://{DOMAIN}/media/proxy/tenant/{TENANT}/a.mp4"})
        assert status == 403

    def test_a_path_outside_media_is_refused(self):
        status, _ = _call({"url": f"https://{DOMAIN}/private/tenant/{TENANT}/a.mp4"})
        assert status == 403

    def test_a_tenant_marker_smuggled_in_the_query_string_does_not_count(self):
        """The check is on the PATH. Matching the whole URL would let
        ``?x=/tenant/<caller>/`` carry another tenant's object past it while CloudFront
        still served the path component."""
        status, _ = _call(
            {
                "url": (
                    f"https://{DOMAIN}/media/proxy/assets/tenant/tenant-2/a.mp4?x=/tenant/{TENANT}/"
                )
            }
        )
        assert status == 403

    def test_a_traversal_in_the_url_form_is_refused_too(self):
        """Same hole, same guard: the URL form is the older path and had it as well."""
        status, _ = _call(
            {"url": f"https://{DOMAIN}/media/proxy/tenant/{TENANT}/../tenant-2/a.mp4"}
        )
        assert status == 403


class TestTheKeyForm:
    def test_a_tenant_scoped_face_crop_key_is_signed(self):
        """The PersonaIdentity case: a crop published under ``tenants/{tenant}/faces/…``
        with no Location row to resolve."""
        status, payload = _call({"key": f"tenants/{TENANT}/faces/e-1/crop-0.jpg", "kind": "thumb"})
        assert status == 200
        assert payload["data"]["url"].startswith(
            f"https://{DOMAIN}/media/thumb/tenants/{TENANT}/faces/e-1/crop-0.jpg"
        )

    def test_the_host_and_prefix_are_built_here_not_supplied(self):
        """This is why the key form is safer than the URL form: a caller who tries to put
        a host in the key gets it treated as a path segment under our own prefix, so the
        tenant check still governs and the URL still points at us."""
        status, _ = _call({"key": "https://evil.example/whatever.jpg"})
        assert status == 403

    def test_another_tenants_key_is_refused(self):
        status, _ = _call({"key": "tenants/tenant-2/faces/e-1/crop-0.jpg"})
        assert status == 403

    def test_a_traversal_out_of_the_tenant_prefix_is_refused(self):
        """The caller's own tenant prefix IS in this path, so a substring check passes it
        — and anything that normalises the path resolves it to tenant-2's object. A ``..``
        segment is refused outright rather than reasoned about."""
        status, _ = _call({"key": f"tenants/{TENANT}/../tenant-2/faces/e-1/crop-0.jpg"})
        assert status == 403

    def test_an_unknown_kind_is_refused(self):
        """The kind selects a CloudFront behavior. An unknown one mints a URL the
        distribution has no behavior for, which fails as a 403 from CloudFront much later
        and much less legibly."""
        status, _ = _call({"key": f"tenants/{TENANT}/faces/e-1/crop-0.jpg", "kind": "raw"})
        assert status == 403

    def test_the_default_kind_is_the_thumbnail_behavior(self):
        """A crop is a thumbnail. Defaulting to the proxy behavior would route small
        images through the cache policy tuned for video."""
        status, payload = _call({"key": f"tenants/{TENANT}/faces/e-1/crop-0.jpg"})
        assert status == 200
        assert "/media/thumb/" in payload["data"]["url"]

    def test_a_leading_slash_on_the_key_does_not_double_up(self):
        status, payload = _call({"key": f"/tenants/{TENANT}/faces/e-1/crop-0.jpg"})
        assert status == 200
        assert "/media/thumb//" not in payload["data"]["url"]

    def test_the_managed_representation_convention_still_works_from_a_key(self):
        """Both per-tenant conventions are the same statement, so both are accepted."""
        status, _ = _call({"key": f"assets/tenant/{TENANT}/a/proxy.mp4", "kind": "proxy"})
        assert status == 200


class TestExactlyOneForm:
    def test_neither_url_nor_key_is_refused(self):
        status, payload = _call({})
        assert status == 403
        assert "exactly one" in payload["error"]["message"].lower()

    def test_both_url_and_key_is_refused(self):
        """Ambiguous about what is being signed, and a caller that sent both would not
        know which one governed the tenant check."""
        status, _ = _call(
            {
                "url": f"https://{DOMAIN}/media/proxy/tenant/{TENANT}/a.mp4",
                "key": f"tenants/{TENANT}/faces/e-1/crop-0.jpg",
            }
        )
        assert status == 403

    def test_whitespace_only_counts_as_absent(self):
        status, _ = _call({"url": "   ", "key": "   "})
        assert status == 403


class TestTheMediaPathConstantsMatchTheResolverThatProducesThem:
    def test_the_prefix_and_kinds_agree_with_the_asset_service(self):
        """The constants are mirrored because this Lambda does not carry the Asset
        Service's layer. A disagreement mints URLs CloudFront has no behavior for — which
        surfaces as an opaque 403 from the CDN, not as an error here."""
        import importlib.util
        from pathlib import Path

        repo_root = Path(__file__).resolve().parents[4]
        source = repo_root / "backend" / "src" / "assets" / "domain" / "media_delivery.py"
        spec = importlib.util.spec_from_file_location("_media_delivery", source)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        from routes.sign_url import KIND_PROXY, KIND_THUMB, MEDIA_PATH_PREFIX

        assert MEDIA_PATH_PREFIX == module.MEDIA_PATH_PREFIX
        assert KIND_PROXY == module.KIND_PROXY
        assert KIND_THUMB == module.KIND_THUMB

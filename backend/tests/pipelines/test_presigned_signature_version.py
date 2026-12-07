"""Presigned artifact URLs must be SigV4 — SSE-KMS rejects anything older.

Why this file exists (a live defect, not a hypothetical):

    The pipeline data bucket is SSE-KMS encrypted. A bare
    ``boto3.client("s3")`` in ``us-east-1`` resolves the *global*
    ``s3.amazonaws.com`` endpoint and presigns with **SigV2**. S3 then
    refuses the GET:

        400 InvalidArgument — "Requests specifying Server Side Encryption
        with AWS KMS managed keys require AWS Signature Version 4."

    Both the step-artifact and node-preview routes shipped that bare client,
    so in a deployed environment *every* media artifact URL 400'd. Nothing in
    the API response revealed it: the payload still carried a ``url``, the
    endpoint still returned 200, and the step still read "succeeded". The
    only symptom was a browser rendering a blank ``<video>``.

    That is exactly the class of defect a response-shape assertion cannot
    catch, so these tests assert on the *signing configuration* and on the
    *shape of the generated URL* instead.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest
from infra.s3_clients import build_presigning_s3_client, resolve_region

FAKE_CREDS = {
    "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
    "AWS_SECRET_ACCESS_KEY": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "AWS_REGION": "us-east-1",
}


# ---------------------------------------------------------------------------
# The factory itself
# ---------------------------------------------------------------------------


def _presign(client) -> str:
    return client.generate_presigned_url(
        ClientMethod="get_object",
        Params={"Bucket": "ml2-dev-pipeline-data", "Key": "a/b/proxy.mp4"},
        ExpiresIn=300,
    )


def assert_sigv4_url(url: str, context: str) -> None:
    """Assert on the generated URL, the only honest signal.

    ``client.meta.config.signature_version`` reads ``"s3v4"`` even on a bare
    client that emits SigV2, so asserting on it proves nothing. The query
    string is what S3 and KMS actually see.
    """
    assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in url, f"{context}: not SigV4"
    assert "X-Amz-Credential=" in url, f"{context}: missing SigV4 credential"
    assert "X-Amz-Signature=" in url, f"{context}: missing SigV4 signature"
    # The exact shape that produced the live 400 against SSE-KMS.
    assert "AWSAccessKeyId=" not in url, f"{context}: SigV2 URL — KMS will 400"
    assert "&Signature=" not in url, f"{context}: SigV2 signature param"
    assert "?Signature=" not in url, f"{context}: SigV2 signature param"


class TestPresigningClientFactory:
    def test_region_is_pinned_from_environment(self):
        env = {**FAKE_CREDS, "AWS_REGION": "eu-west-2"}
        with patch.dict(os.environ, env, clear=False):
            client = build_presigning_s3_client()
        assert client.meta.region_name == "eu-west-2"

    def test_falls_back_to_default_region_when_unset(self):
        with patch.dict(os.environ, {}, clear=True):
            assert resolve_region() == "us-east-1"

    def test_generated_url_carries_sigv4_markers_not_sigv2(self):
        """The end-to-end tell: AWS4 markers present, SigV2 params absent."""
        with patch.dict(os.environ, FAKE_CREDS, clear=False):
            url = _presign(build_presigning_s3_client())
        assert_sigv4_url(url, "factory client")

    def test_a_bare_client_would_fail_this_check(self):
        """Prove the assertion discriminates — otherwise it guards nothing.

        A bare ``boto3.client("s3")`` is exactly what shipped and what 400'd
        in the deployed environment. If this ever stops producing a SigV2
        URL, ``assert_sigv4_url`` has lost its teeth and the guard above
        would pass with the defect reintroduced.
        """
        import boto3

        with patch.dict(os.environ, FAKE_CREDS, clear=False):
            url = _presign(boto3.client("s3"))
        assert "AWSAccessKeyId=" in url, (
            "a bare client no longer presigns SigV2 — re-derive what "
            "assert_sigv4_url should pin before trusting it"
        )
        with pytest.raises(AssertionError):
            assert_sigv4_url(url, "bare client")


# ---------------------------------------------------------------------------
# Both browser-facing routes must route through the factory
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "module_name",
    ["pipelines.api.routes.step_artifacts", "pipelines.api.routes.node_preview"],
)
class TestRoutesUseSigV4Client:
    def test_route_presigns_sigv4(self, module_name):
        """Drive the route's own client and inspect the URL it produces."""
        import importlib

        module = importlib.import_module(module_name)
        module._s3_client = None  # force a rebuild under our fake creds
        try:
            with patch.dict(os.environ, FAKE_CREDS, clear=False):
                url = _presign(module._get_s3_client())
            assert_sigv4_url(url, module_name)
        finally:
            module._s3_client = None

    def test_route_obtains_client_from_shared_factory(self, module_name):
        """Guard the regression at the source, not just the instance."""
        import importlib

        module = importlib.import_module(module_name)
        with open(module.__file__, encoding="utf-8") as handle:
            source = handle.read()
        assert "build_presigning_s3_client" in source, (
            f"{module_name} must obtain its S3 client from "
            "infra.s3_clients.build_presigning_s3_client so the signature "
            "version cannot regress per route"
        )
        assert 'boto3.client("s3")' not in source, (
            f"{module_name} constructs a bare S3 client; that presigns with "
            "SigV2 in us-east-1 and 400s against SSE-KMS objects"
        )

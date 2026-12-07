"""The SPA router CloudFront Function must send client-side routes to index.html.

Regression for the deep-link 403: the first cut used ``uri.indexOf('.') > -1`` to
decide "this is a static file, pass it through". But asset detail routes embed the
asset's filename — e.g. ``/assets/Big_Buck_Bunny_4K_60fps.mp4`` — so that check
mistook every such route for a file, skipped the index.html rewrite, and the
request 403'd against the OAC S3 origin (which returns 403, not 404, for a missing
key). The nightly visual suite caught it: 99 of 177 captured surfaces were the
CloudFront "403 ERROR / The request could not be satisfied" page.

The fix keys off a TRAILING web-asset extension instead. These tests execute the
rendered function body in a tiny JS-less emulator so they assert real behaviour,
not just the presence of a string.

"""

from __future__ import annotations

import re

from aws_cdk import App, Environment, Stack
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Template

from constructs.edge.frontend_site import (
    CloudFrontDistribution,
    CloudFrontDistributionProps,
)


def _function_code() -> str:
    app = App()
    stack = Stack(app, "TestFrontend", env=Environment(account="123456789012", region="us-east-1"))
    bucket = s3.Bucket(stack, "OriginBucket")
    CloudFrontDistribution(
        stack,
        "Frontend",
        props=CloudFrontDistributionProps(origin_bucket=bucket),
    )
    template = Template.from_stack(stack)
    funcs = template.find_resources("AWS::CloudFront::Function")
    # One SPA router function is expected.
    codes = [
        f["Properties"]["FunctionCode"]
        for f in funcs.values()
        if "index.html" in f["Properties"]["FunctionCode"]
    ]
    assert len(codes) == 1, f"expected exactly one SPA router function, found {len(codes)}"
    return codes[0]


def _emulate(code: str, uri: str) -> str:
    """Run the rendered CloudFront Function body against a URI and return the
    resulting request.uri.

    The function is plain enough to emulate directly: it either returns the
    request unchanged or sets request.uri = '/index.html'. We translate the two
    deciding constructs — the `=== '/'` check and the STATIC regex `.test(uri)` —
    into Python rather than spin up a JS engine, and fail loudly if the function
    body ever grows beyond that shape so the emulator can be revisited.
    """
    # Extract the STATIC extension regex from the body so the test checks the SAME
    # pattern that ships, not a copy that can drift.
    m = re.search(r"var STATIC = /(.+?)/i;", code)
    assert m, "could not find the STATIC extension regex in the function body"
    static = re.compile(m.group(1), re.IGNORECASE)

    # Guard: the only pass-through conditions must be root, the /downloads/ prefix
    # (files the build publishes for people to save) and the STATIC regex.
    assert "uri === '/'" in code
    assert "uri.indexOf('/downloads/') === 0" in code
    assert "STATIC.test(uri)" in code
    # The broken heuristic must be gone.
    assert "indexOf('.')" not in code, "the broken indexOf('.') heuristic is back"

    if (
        uri == "/"
        or static.search(uri)
        or uri.startswith("/.well-known/")
        or uri.startswith("/downloads/")
    ):
        return uri
    return "/index.html"


# Real static assets the build emits: served straight from the origin, untouched.
STATIC_ASSETS = [
    "/downloads/media-lake-claude-plugin.zip",  # published by the UI build, not a route
    "/assets/index-abc123.js",
    "/assets/index-abc123.css",
    "/assets/index-abc123.js.map",
    "/favicon.ico",
    "/manifest.webmanifest",
    "/fonts/inter.woff2",
    "/logo.svg",
    "/img/poster.png",
]

# Client-side routes — must all reach the SPA shell at /index.html, including the
# dotted ones that the old heuristic broke.
SPA_ROUTES = [
    "/assets/Big_Buck_Bunny_4K_60fps.mp4",  # the exact route the nightly caught
    "/assets/some.id",
    "/collections/my.collection",
    "/metadata/entities.v2",
    "/assets/abc",  # dotless route — worked before, must keep working
    "/collections/all",
    "/connectors",
    "/settings/users",
    "/some/deep/client/route",
    "/downloads",  # the bare word is a route; only /downloads/<file> is a download
]


def test_static_assets_pass_through_untouched() -> None:
    code = _function_code()
    for uri in STATIC_ASSETS:
        assert _emulate(code, uri) == uri, f"{uri} should be served as a static asset"


def test_root_passes_through() -> None:
    code = _function_code()
    assert _emulate(code, "/") == "/"


def test_spa_routes_rewrite_to_index_html() -> None:
    code = _function_code()
    for uri in SPA_ROUTES:
        assert _emulate(code, uri) == "/index.html", (
            f"{uri} is a client-side route and must be rewritten to /index.html, "
            "not passed through to the origin (which 403s on a missing key)"
        )


def test_dotted_asset_route_is_not_treated_as_a_file() -> None:
    """The specific regression: a dotted asset route must NOT pass through."""
    code = _function_code()
    assert _emulate(code, "/assets/Big_Buck_Bunny_4K_60fps.mp4") == "/index.html"


def _run_with_node(code: str, uri: str) -> str:
    """Execute the shipped function body itself, in node, for one URI."""
    import json
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH")
    script = code + f"\nprocess.stdout.write(handler({{request: {{uri: {json.dumps(uri)}}}}}).uri);"
    return subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout


def test_the_external_mcp_metadata_document_is_served_as_a_file() -> None:
    """The external MCP client support publishes RFC 8414 metadata at /.well-known/oauth-authorization-server
    in the UI bucket for external MCP clients. Main's e3e55e0c0 (a trailing-extension
    test) rewrote that extension-less path to /index.html, so clients got HTML
    (found on the dev check of the merge, 2026-11-09). /.well-known/ is served as is."""
    code = _function_code()
    for uri in ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"):
        assert _run_with_node(code, uri) == uri, uri
    assert _run_with_node(code, "/assets/some.id") == "/index.html"
    assert _run_with_node(code, "/assets/index-abc123.js") == "/assets/index-abc123.js"

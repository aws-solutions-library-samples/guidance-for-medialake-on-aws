"""Every node call to the platform's own REST API must include the ``/v1`` stage.

The deployment serves one API Gateway REST API from a stage named ``v1``, and the deploy
worker injects bare ORIGINS into node Lambdas
(``ASSET_SERVICE_URL = https://{id}.execute-api.{region}.amazonaws.com``). A node that
forgets the stage does not get a 404 it can recognise — API Gateway reads the first path
segment as a stage name, finds no such stage, and answers **403**.

That is a misleading failure, and it misled. ``identity-review`` posted to
``{origin}/reviews`` and reported "could not create the review (HTTP 403)". The plausible
readings were an IAM denial or a missing capability; neither was true. The authorizer never
ran, the Reviews Lambda was never invoked, and ``reviews:create`` was in the pipeline-node
service ceiling the whole time. All 32 candidate reviews failed and took the execution with
them.

A per-node test cannot prevent the next one, because the node that gets it wrong is by
definition the one nobody wrote the test for. This scans the sources.

"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

NODES_DIR = Path(__file__).resolve().parents[1]

#: An f-string URL built from a ``*_url`` / ``*_URL`` expression, as every platform call is:
#: ``ctx.http.post(f"{entities_url}/v1/entities", …)``.
CALL = re.compile(
    r"""ctx\.http\.(?:get|post|put|patch|delete)\(\s*f?"(?P<url>\{[^"]*?\}[^"]*?)"|"""
    r"""ctx\.http\.(?:get|post|put|patch|delete)\(\s*\n\s*f?"(?P<url2>\{[^"]*?\}[^"]*?)\"""",
    re.VERBOSE,
)

#: Placeholders that denote a platform API origin. A node calling an EXTERNAL service is
#: not covered by this rule, and those are named differently (``endpoint``, ``webhook``).
PLATFORM_PLACEHOLDER = re.compile(
    r"\{[^}]*(?:service_url|_url\(\)|entities_url|reviews_url|assets_url|models_url|indexes_url)[^}]*\}",
    re.IGNORECASE,
)

#: A URL built on the middleware's stage-inclusive base URL rather than a bare origin.
STAGE_URL_PLACEHOLDER = re.compile(r"\{\s*get_base_url\(\)\s*\}")


def _platform_calls() -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    for source in sorted(NODES_DIR.glob("*/*/src/*.py")):
        text = source.read_text(encoding="utf-8")
        for match in CALL.finditer(text):
            url = match.group("url") or match.group("url2") or ""
            if PLATFORM_PLACEHOLDER.search(url):
                found.append((source, url))
    return found


def test_the_scan_finds_platform_calls():
    """Guards the parametrised test below from passing because it matched nothing."""
    calls = _platform_calls()
    assert len(calls) >= 5, [str(p.relative_to(NODES_DIR)) for p, _ in calls]


def test_identity_review_is_covered():
    """The node the rule came from still reaches the Reviews API with the stage.

    identity-review no longer builds the URL itself: it posts through
    ``medialake_node_core.reviews``, whose own test pins the ``/v1`` stage. A raw call
    reappearing in the node is caught by the scan below instead.
    """
    source = (NODES_DIR / "identity-review" / "1.0.0" / "src" / "handler.py").read_text(
        encoding="utf-8"
    )
    assert "from medialake_node_core.reviews import create_review" in source


@pytest.mark.parametrize(
    ("source", "url"),
    [pytest.param(p, u, id=f"{p.parts[-4]}:{u[:44]}") for p, u in _platform_calls()],
)
def test_the_url_includes_the_v1_stage(source: Path, url: str):
    remainder = url[url.index("}") + 1 :]
    if STAGE_URL_PLACEHOLDER.match(url):
        # ``medialake_node_core.service_urls.get_base_url()`` returns PLATFORM_API_BASE_URL,
        # which the deploy worker injects as the stage URL (it already ends in ``/v1``).
        # Appending another ``/v1`` asks for ``/v1/v1/...``, which answers 404.
        assert not remainder.startswith("/v1/"), (
            f"{source.relative_to(NODES_DIR)} calls {url!r}: get_base_url() already "
            "includes the '/v1' stage, so this path doubles it."
        )
        return
    assert remainder.startswith("/v1/"), (
        f"{source.relative_to(NODES_DIR)} calls the platform API at {url!r}, which omits "
        "the '/v1' stage. API Gateway reads the first segment as a stage name and answers "
        "403 for an unknown one, so this fails as a permissions problem rather than a "
        "routing one."
    )

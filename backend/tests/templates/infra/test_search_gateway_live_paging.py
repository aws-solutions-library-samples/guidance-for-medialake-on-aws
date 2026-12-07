"""search_after paging over MISSING sort values, against a real OpenSearch.

Every existing gateway test asserts the compiled request body against fakes,
and neither the fakes nor Moto enforce sort semantics — so how a real engine
resumes from a cursor whose ``search_after`` entry is ``null`` (a page boundary
landing inside the missing-value bucket) was unverified. Two axes can
legitimately have missing values on real docs:

* ``version_sort`` — absent on unversioned entries
  (``browse_docs.version_sort_key`` returns ``None``)
* ``released_at`` — absent on roots that predate ``latest_released_at``

VERIFICATION OUTCOME (recorded per the ticket's acceptance criteria)
--------------------------------------------------------------------
Run against OpenSearch 3.3.0 (the platform's ``ENGINE_VERSION`` —
``OPENSEARCH_3_3`` in ``infra/constants/_services/opensearch.py``), single
node, index created from ``TEMPLATES_MAPPING``: paging the exact bodies
``compile_catalog_query`` produces across the missing-bucket boundary is
**correct** — no skipped and no duplicated documents — for ``sort=version``
and ``sort=recent``, in both directions, at page sizes that place a boundary
inside the missing bucket. This is what Lucene documents for
``missing: _last``: docs without the field sort at a *sentinel* position
(``Long.MAX_VALUE``/``MIN_VALUE`` internally) and the ``_id`` tiebreak keeps
the order total, so a ``[null, <doc id>]`` cursor resumes exactly where it
left off. No sentinel-stamping change to the projection is needed.

HOW TO RUN
----------
These tests are **skipped** unless a disposable OpenSearch answers on
``TEMPLATES_VERIFY_OPENSEARCH_URL`` (default ``http://localhost:9210``) —
consistent with how the repo treats real-AWS tests. To run them:

    docker run -d --name os-templates-verify -p 9210:9200 \
      -e discovery.type=single-node -e DISABLE_SECURITY_PLUGIN=true \
      opensearchproject/opensearch:3.3.0
    uv run --extra dev python -m pytest \
      tests/templates/infra/test_search_gateway_live_paging.py -v
    docker rm -f os-templates-verify
"""

from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.catalog_query import CatalogQuery
from templates.infra.browse_docs import build_browse_doc
from templates.infra.search_gateway import INDEX_BODY, TemplatesSearchGateway

_OS_URL = os.environ.get("TEMPLATES_VERIFY_OPENSEARCH_URL", "http://localhost:9210")


def _opensearch_reachable() -> bool:
    try:
        with urllib.request.urlopen(f"{_OS_URL}/_cluster/health", timeout=2):
            return True
    except (urllib.error.URLError, OSError):
        return False


pytestmark = pytest.mark.skipif(
    not _opensearch_reachable(),
    reason=f"no disposable OpenSearch at {_OS_URL} (see module docstring to start one)",
)


def _client():
    """A minimal REST client exposing exactly the surface the gateway uses.

    The backend test venv deliberately does not install ``opensearch-py`` (the
    templates conftest stubs only its exception types), so this speaks the REST
    API directly — ``search``/``index`` plus the ``indices`` create/refresh/
    delete used by the fixture. The gateway only ever calls ``search`` with an
    ``index`` and a ``body``, and reads the raw response dict, which is exactly
    what the REST API returns.
    """
    import json as _json

    def _request(method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(
            f"{_OS_URL}{path}",
            data=_json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"},
            method=method,
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return _json.loads(resp.read().decode() or "{}")

    class _Indices:
        def create(self, index: str, body: dict) -> dict:
            return _request("PUT", f"/{index}", body)

        def refresh(self, index: str) -> dict:
            return _request("POST", f"/{index}/_refresh")

        def delete(self, index: str) -> dict:
            return _request("DELETE", f"/{index}")

    class _RestClient:
        indices = _Indices()

        def search(self, index: str, body: dict) -> dict:
            return _request("POST", f"/{index}/_search", body)

        def index(self, index: str, id: str, body: dict) -> dict:  # noqa: A002
            return _request("PUT", f"/{index}/_doc/{id}", body)

    return _RestClient()


def _package_root(i: int, *, versioned: bool, published: bool) -> dict:
    """A canonical Package root item, as the projector would read it."""
    item: dict = {
        "entity_type": "Package",
        "package_id": f"pkg-{i:03d}",
        "name": f"Package {i:03d}",
        "description": "verification corpus",
        "category": "verify",
        "tags": ["verify"],
        "resource_counts": {"pipeline": 1},
    }
    if versioned:
        # Distinct versions so the sort field itself has to order them.
        item["latest_release_version"] = f"1.{i}.0"
    if published:
        item["latest_released_at"] = f"2026-08-{(i % 27) + 1:02d}T0{i % 10}:00:00Z"
    return item


@pytest.fixture
def live_index():
    """A fresh index per test (unique name — xdist workers cannot collide)."""
    client = _client()
    index = f"ml-templates-verify-{uuid.uuid4().hex[:12]}"
    client.indices.create(index=index, body=INDEX_BODY)
    yield client, index
    client.indices.delete(index=index)


def _corpus() -> list[dict]:
    """17 docs: 8 fully-populated, 5 unversioned, 4 never-published.

    Larger than every page size under test, with both missing buckets populated
    so a page boundary lands *inside* a missing bucket for both axes.
    """
    docs = []
    for i in range(8):
        docs.append(_package_root(i, versioned=True, published=True))
    for i in range(8, 13):
        docs.append(_package_root(i, versioned=False, published=True))
    for i in range(13, 17):
        docs.append(_package_root(i, versioned=True, published=False))
    return docs


def _page_all(gw: TemplatesSearchGateway, *, sort: str, order: str | None, page_size: int):
    """Walk the listing cursor-to-cursor exactly as an API caller would."""
    pages: list[list[str]] = []
    cursor: str | None = None
    for _ in range(20):  # hard stop — a looping cursor must fail, not hang
        query = CatalogQuery.model_validate(
            {
                "sort": sort,
                **({"order": order} if order else {}),
                "page_size": page_size,
                **({"cursor": cursor} if cursor else {}),
            }
        )
        items, cursor, _, _ = gw.search_catalog(
            doc_types=("package",), query=query, requesting_tenant_id="t-verify"
        )
        pages.append([item["package_id"] for item in items])
        if cursor is None:
            return pages
    pytest.fail("cursor never terminated")


@pytest.mark.parametrize(
    ("sort", "order", "page_size"),
    [
        # page boundaries at 3/6/9/12/15 — inside the missing-version bucket
        # (13 versioned docs, so the 15 boundary splits the 4 unversioned) and
        # inside the missing-published bucket alike.
        ("version", "asc", 3),
        ("version", "desc", 3),
        ("recent", "asc", 3),
        ("recent", "desc", 3),
        # boundary exactly AT the populated/missing seam (8 versioned+published
        # docs → seam at 13 for version-desc/recent-asc page 13; 5 keeps
        # boundaries at 5/10/15 which crosses both seams for both axes).
        ("version", "asc", 5),
        ("recent", None, 5),  # natural direction (desc) through the seam
    ],
)
def test_paging_over_missing_sort_values_neither_skips_nor_repeats(
    live_index, sort: str, order: str | None, page_size: int
) -> None:
    client, index = live_index
    corpus = _corpus()
    for item in corpus:
        doc = build_browse_doc(item)
        assert doc is not None
        client.index(index=index, id=doc["package_id"], body=doc)
    client.indices.refresh(index=index)

    gw = TemplatesSearchGateway(index_name=index, client=client)
    pages = _page_all(gw, sort=sort, order=order, page_size=page_size)

    walked = [pid for page in pages for pid in page]
    assert len(walked) == len(set(walked)), f"duplicated rows across pages: {walked}"
    assert set(walked) == {item["package_id"] for item in corpus}, (
        f"rows skipped across pages under sort={sort} order={order}"
    )


def test_missing_bucket_sorts_last_in_both_directions(live_index) -> None:
    """`missing: _last` holds on the real engine, not just in the compiled body."""
    client, index = live_index
    for item in _corpus():
        doc = build_browse_doc(item)
        assert doc is not None
        client.index(index=index, id=doc["package_id"], body=doc)
    client.indices.refresh(index=index)

    gw = TemplatesSearchGateway(index_name=index, client=client)
    unversioned = {f"pkg-{i:03d}" for i in range(8, 13)}
    for order in ("asc", "desc"):
        pages = _page_all(gw, sort="version", order=order, page_size=100)
        walked = [pid for page in pages for pid in page]
        assert set(walked[-len(unversioned) :]) == unversioned, (
            f"unversioned docs did not sort last under order={order}"
        )

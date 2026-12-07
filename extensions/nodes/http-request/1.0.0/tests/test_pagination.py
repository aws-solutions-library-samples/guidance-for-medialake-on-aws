"""http-request 1.1.0 pagination: detection, every style, bounds, host pinning, S3 output."""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from handler import handler as handler_fn
from medialake_node_core.external_http import ExternalHttp
from node_middleware import NodeContext, NodeInput
from pagination import detect, next_request, parse_link_header


class _Resp:
    def __init__(self, status: int, body: bytes, headers: list[tuple[str, str]]) -> None:
        self.status, self._body, self._headers = status, body, headers

    def getheaders(self):
        return self._headers

    def read(self, n: int = -1) -> bytes:
        chunk, self._body = (self._body, b"") if n < 0 else (self._body[:n], self._body[n:])
        return chunk


class Api:
    """Serves pages from a function of (host, path+query)."""

    def __init__(self, route) -> None:
        self.route = route
        self.seen: list[str] = []

    def factory(self, host: str, address: str, port: int, timeout: float) -> Any:
        api = self

        class _Conn:
            def request(self, method, path, body=None, headers=None):
                api.seen.append(f"https://{host}{path}")
                self._answer = api.route(host, path)

            def getresponse(self):
                status, body, headers = self._answer
                return _Resp(
                    status,
                    json.dumps(body).encode(),
                    [("Content-Type", "application/json"), *headers.items()],
                )

            def close(self):
                pass

        return _Conn()


class FakeS3:
    def __init__(self) -> None:
        self.written: dict[str, Any] = {}

    def node_artifact_uri(self, instance_id: str, name: str) -> str:
        return f"s3://bucket/executions/t/p/e/nodes/{instance_id}/artifacts/{name}"

    def put_json(self, uri: str, data: Any) -> None:
        self.written[uri] = data


def _run(route, **config):
    api, s3 = Api(route), FakeS3()
    ctx = NodeContext(
        pipeline_id="p",
        correlation_id="c",
        tenant_id="t",
        node_id="http-request",
        version="1.1.0",
        execution_id="e",
        instance_id="n_call",
        config={"url": "https://api.example.com/v1/items", **config},
        logger=logging.getLogger("http-request-pages"),
        external_http=ExternalHttp(
            resolver=lambda h, p: ["93.184.216.34"],
            connection_factory=api.factory,
            sleep=lambda s: None,
            max_retries=0,
        ),
    )
    ctx.s3 = s3
    out = handler_fn.__wrapped__(ctx, NodeInput(data={}))
    return out, api, s3


def _query(path: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(path).query).items()}


def test_link_header_auto_detected() -> None:
    def route(host, path):
        page = int(_query(path).get("page", "1"))
        link = (
            {"Link": f'<https://api.example.com/v1/items?page={page + 1}>; rel="next"'}
            if page < 3
            else {}
        )
        return 200, [{"id": f"{page}-a"}, {"id": f"{page}-b"}], link

    out, api, s3 = _run(route, paginate="auto")
    assert out.data["pages"] == 3 and out.data["count"] == 6 and out.data["stopped"] == "last_page"
    assert (
        out.data["pagination"]["mode"] == "link_header"
        and out.data["pagination"]["detected"] is True
    )
    assert out.data["items"][0] == {"id": "1-a"}
    uri = out.data["items_uri"]
    assert uri.endswith("/nodes/n_call/artifacts/items.json") and s3.written[uri]["count"] == 6


def test_next_url_in_the_body() -> None:
    def route(host, path):
        n = int(_query(path).get("after", "0"))
        nxt = f"/v1/items?after={n + 2}" if n < 4 else None
        return 200, {"data": [n, n + 1], "links": {"next": nxt}}, {}

    out, _, _ = _run(route, paginate="auto")
    assert out.data["pagination"]["mode"] == "next_url"
    assert out.data["items"] == [0, 1, 2, 3, 4, 5]


def test_cursor_token() -> None:
    def route(host, path):
        cur = _query(path).get("cursor")
        pages = {None: ("c2", [1, 2]), "c2": ("c3", [3]), "c3": ("", [4])}
        nxt, items = pages[cur]
        return 200, {"results": items, "next_cursor": nxt}, {}

    out, api, _ = _run(route, paginate="auto")
    assert out.data["pagination"]["mode"] == "cursor" and out.data["items"] == [1, 2, 3, 4]
    assert "cursor=c3" in api.seen[-1]


def test_stripe_has_more() -> None:
    def route(host, path):
        after = _query(path).get("starting_after")
        rows = {None: [{"id": "a"}, {"id": "b"}], "b": [{"id": "c"}]}[after]
        return 200, {"data": rows, "has_more": after is None}, {}

    out, _, _ = _run(route, paginate="auto")
    assert [r["id"] for r in out.data["items"]] == ["a", "b", "c"]


def test_page_numbers_from_the_query() -> None:
    def route(host, path):
        page = int(_query(path)["page"])
        return 200, {"items": [page] * (2 if page < 3 else 1)}, {}

    out, _, _ = _run(
        route, url="https://api.example.com/v1/items?page=1&per_page=2", paginate="auto"
    )
    assert out.data["pagination"]["mode"] == "page" and out.data["items"] == [1, 1, 2, 2, 3]


def test_explicit_offset() -> None:
    def route(host, path):
        off = int(_query(path).get("offset", "0"))
        return 200, list(range(off, min(off + 10, 25))), {}

    out, _, _ = _run(route, paginate="page", pageParam="offset", pageCounter="offset", pageSize=10)
    assert out.data["items"] == list(range(25)) and out.data["pages"] == 3


def test_bounds_say_why_they_stopped() -> None:
    def route(host, path):
        page = int(_query(path).get("page", "1"))
        return (
            200,
            [page, page],
            {"Link": f'<https://api.example.com/v1/items?page={page + 1}>; rel="next"'},
        )

    out, _, _ = _run(route, paginate="link_header", maxPages=4)
    assert out.data["pages"] == 4 and out.data["stopped"] == "max_pages"
    out, _, _ = _run(route, paginate="link_header", maxItems=5)
    assert out.data["count"] == 5 and out.data["stopped"] == "max_items"


def test_a_next_page_on_another_host_is_refused() -> None:
    def route(host, path):
        return 200, {"data": [1], "next": "https://evil.example.net/steal"}, {}

    with pytest.raises(ValueError, match="paging stays on one host"):
        _run(route, paginate="auto")


def test_a_failed_page_fails_the_step() -> None:
    def route(host, path):
        if "page=2" in path:
            return 503, {}, {}
        return 200, [1], {"Link": '<https://api.example.com/v1/items?page=2>; rel="next"'}

    with pytest.raises(ConnectionError, match="page 2"):
        _run(route, paginate="link_header")


def test_large_results_stay_in_s3_only() -> None:
    blob = "x" * 2000

    def route(host, path):
        page = int(_query(path).get("page", "1"))
        link = (
            {"Link": f'<https://api.example.com/v1/items?page={page + 1}>; rel="next"'}
            if page < 80
            else {}
        )
        return 200, [{"b": blob}], link

    out, _, s3 = _run(route, paginate="link_header", maxPages=100)
    assert out.data["items"] is None and out.data["items_inline"] is False
    assert s3.written[out.data["items_uri"]]["count"] == 80


def test_off_and_post_do_not_page() -> None:
    def route(host, path):
        return 200, {"data": [1], "next": "/v1/items?p=2"}, {}

    out, api, _ = _run(route)
    assert "pages" not in out.data and len(api.seen) == 1
    out, api, _ = _run(route, method="POST", body={"q": 1}, paginate="auto")
    assert "pages" not in out.data and len(api.seen) == 1


def test_auto_with_no_signal_reads_one_page() -> None:
    out, api, _ = _run(lambda h, p: (200, {"items": [1, 2]}, {}), paginate="auto")
    assert (
        out.data["pagination"]["mode"] == "none"
        and out.data["items"] == [1, 2]
        and len(api.seen) == 1
    )


@pytest.mark.parametrize(
    ("config", "match"),
    [
        ({"paginate": "cursor", "pageNextPath": "next"}, "pageParam"),
        ({"paginate": "next_url"}, "pageNextPath"),
        ({"paginate": "page"}, "pageParam"),
        ({"paginate": "auto", "maxPages": 0}, "maxPages"),
    ],
)
def test_bad_paging_configuration(config, match) -> None:
    with pytest.raises(ValueError, match=match):
        _run(lambda h, p: (200, [1], {}), **config)


def test_detect_and_link_parsing_units() -> None:
    assert parse_link_header(
        '<https://a/x?page=2>; rel="next", <https://a/x?page=9>; rel="last"'
    ) == {"next": "https://a/x?page=2", "last": "https://a/x?page=9"}
    assert (
        detect("https://a/x", {}, {"value": [], "@odata.nextLink": "https://a/x?$skip=10"}).mode
        == "next_url"
    )
    style = detect("https://a/x?offset=0&limit=50", {}, {"rows": [1]})
    assert (style.mode, style.counter, style.size) == ("page", "offset", 50)
    nxt = next_request(
        style,
        current_url="https://a/x?offset=0&limit=50",
        page_index=0,
        headers={},
        body={},
        items=[1] * 50,
    )
    assert _query(nxt) == {"offset": "50", "limit": "50"}

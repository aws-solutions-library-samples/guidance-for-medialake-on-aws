"""Authenticated, fully paginated HTTP implementation of the TAMS client."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit
from uuid import UUID

from requests.utils import parse_header_links

from shared_utilities.http_client import (
    RETRY_DISABLED,
    HttpClient,
    HttpClientConfig,
    HttpResponse,
)
from shared_utilities.http_exceptions import HttpNotFoundError, HttpUnauthorizedError
from shared_utilities.tams.auth import (
    AccessTokenProvider,
    CognitoTokenProvider,
)
from shared_utilities.tams.models import (
    TamsDeleteRequest,
    TamsFlow,
    TamsFlowDefinition,
    TamsSegment,
    TamsSegmentPostFailure,
    TamsSegmentRef,
    TamsSegmentRefPage,
    TamsServiceInfo,
    TamsSource,
    TamsSourcePage,
    TamsTagValue,
    TamsTimeRange,
    TamsTimestamp,
    TamsWebhook,
    TamsWebhookConfig,
    TamsWebhookError,
    TamsWebhookEvent,
    TamsWebhookStatus,
    webhook_update_config,
)


class TamsResponseError(ValueError):
    """The TAMS API returned a response that cannot satisfy the client contract."""


#: The store's per-page maximum. A hint, never a contract: :meth:`TamsHttpClient._get_all`
#: still follows the Link chain to exhaustion, so a store that caps lower stays correct.
#: Without it the store answers its 30-item default page, and a 900-segment live read
#: becomes 30 sequential round trips.
MAX_PAGE_SIZE = 300

#: A tag name goes into the URL path, so only the characters TAMS tag names use in
#: practice are accepted (``medialake.asset_id``, ``flow_status``).
_TAG_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _tag_name(value: str) -> str:
    if not isinstance(value, str) or not _TAG_NAME.fullmatch(value):
        raise ValueError(f"invalid TAMS tag name: {value!r}")
    return quote(value, safe="")


def _validated_https_url(value: str, field_name: str) -> str:
    parsed = urlsplit(value)
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"{field_name} has an invalid port") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            f"{field_name} must be an https URL without credentials, query, or fragment"
        )
    return value.rstrip("/")


def _resource_id(value: str) -> str:
    try:
        return str(UUID(value))
    except (AttributeError, ValueError) as exc:
        raise ValueError(f"invalid TAMS resource id: {value!r}") from exc


@dataclass(frozen=True, slots=True)
class TamsHttpClientConfig:
    """Connection and Cognito settings for :class:`TamsHttpClient`."""

    endpoint: str
    token_url: str
    client_id: str
    client_secret: str = field(repr=False)
    scope: str
    timeout_seconds: int = 10
    token_refresh_skew_seconds: float = 60

    def __post_init__(self) -> None:
        object.__setattr__(self, "endpoint", _validated_https_url(self.endpoint, "endpoint"))
        object.__setattr__(self, "token_url", _validated_https_url(self.token_url, "token_url"))
        if not self.client_id:
            raise ValueError("client_id cannot be empty")
        if not self.client_secret:
            raise ValueError("client_secret cannot be empty")
        if not self.scope.strip():
            raise ValueError("scope cannot be empty")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.token_refresh_skew_seconds < 0:
            raise ValueError("token_refresh_skew_seconds cannot be negative")


class TamsHttpClient:
    """Concrete TAMS client using Cognito bearer authentication."""

    def __init__(
        self,
        config: TamsHttpClientConfig,
        *,
        http_client: HttpClient | None = None,
        token_provider: AccessTokenProvider | None = None,
        token_http_client: HttpClient | None = None,
    ) -> None:
        self._config = config
        self._http = http_client or HttpClient(
            HttpClientConfig(
                service_name="tams-api",
                base_url=config.endpoint,
                timeout_seconds=config.timeout_seconds,
                propagate_context=False,
            )
        )
        self._tokens = token_provider or CognitoTokenProvider(
            token_url=config.token_url,
            client_id=config.client_id,
            client_secret=config.client_secret,
            scope=config.scope,
            refresh_skew_seconds=config.token_refresh_skew_seconds,
            timeout_seconds=config.timeout_seconds,
            http_client=token_http_client,
        )

    def get_service(self) -> TamsServiceInfo:
        """``GET /service``: the store's API version, the cheapest proof it is a TAMS API."""
        response = self._request("GET", "/service")
        try:
            payload = self._json_object(response, "service")
        except TamsResponseError:
            raise
        except ValueError as exc:
            raise TamsResponseError("TAMS service response is not JSON") from exc
        api_version = payload.get("api_version")
        if not isinstance(api_version, str) or not api_version:
            raise TamsResponseError("TAMS service response has no api_version")
        service_type = payload.get("type")
        return TamsServiceInfo(
            api_version=api_version,
            type=service_type if isinstance(service_type, str) else None,
        )

    def list_sources(self) -> tuple[TamsSource, ...]:
        return tuple(self._source(item) for item in self._get_all("/sources"))

    def list_sources_page(
        self,
        *,
        limit: int = MAX_PAGE_SIZE,
        page: str | None = None,
        label: str | None = None,
    ) -> TamsSourcePage:
        """Read ONE page of ``GET /sources`` and the key of the next one.

        ``page`` is the store's opaque paging key: the ``X-Paging-NextKey`` header of
        the previous page, or the ``page`` parameter of its ``Link: rel="next"`` URL.
        ``label`` is the store's exact-match label filter.
        """
        if not 1 <= limit <= MAX_PAGE_SIZE:
            raise ValueError(f"limit must be between 1 and {MAX_PAGE_SIZE}")
        params = {"limit": str(limit)}
        if label:
            params["label"] = label
        if page:
            params["page"] = page
        response = self._request("GET", "/sources", params=params)
        items = tuple(self._source(item) for item in self._json_list(response))
        return TamsSourcePage(items=items, next_page=self._next_page_key(response.headers))

    def get_source(self, source_id: str) -> TamsSource | None:
        source_id = _resource_id(source_id)
        try:
            response = self._request("GET", f"/sources/{source_id}")
        except HttpNotFoundError:
            return None
        return self._source(self._json_object(response, "Source"))

    def list_flows(
        self,
        *,
        source_id: str | None = None,
        collected_by_ids: tuple[str, ...] | None = None,
    ) -> tuple[TamsFlow, ...]:
        """Flows of one Source, or Flows collected by any of ``collected_by_ids``."""
        if (source_id is None) == (collected_by_ids is None):
            raise ValueError("list_flows requires exactly one of source_id or collected_by_ids")
        if source_id is not None:
            params = {"source_id": _resource_id(source_id)}
        else:
            assert collected_by_ids is not None
            params = {
                "collected_by_ids": ",".join(_resource_id(flow_id) for flow_id in collected_by_ids)
            }
        flows = tuple(self._flow(item) for item in self._get_all("/flows", params=params))
        if collected_by_ids is None:
            return flows
        # A store that ignores the filter answers with every Flow; filtering here keeps
        # the method's contract true either way.
        wanted = {_resource_id(flow_id) for flow_id in collected_by_ids}
        return tuple(flow for flow in flows if wanted.intersection(flow.collected_by))

    def get_flow_collection(self, flow_id: str) -> tuple[str, ...]:
        """Return the direct Flow IDs collected by one parent Flow."""
        flow_id = _resource_id(flow_id)
        response = self._request("GET", f"/flows/{flow_id}/flow_collection")
        member_ids: list[str] = []
        for member in self._json_list(response):
            try:
                member_ids.append(_resource_id(member["id"]))
            except (KeyError, TypeError, ValueError) as exc:
                raise TamsResponseError(
                    "TAMS Flow collection response contains an invalid member"
                ) from exc
        if len(member_ids) != len(set(member_ids)):
            raise TamsResponseError("TAMS Flow collection contains duplicate members")
        return tuple(member_ids)

    def get_flow(
        self, flow_id: str, *, include_timerange: bool = False
    ) -> TamsFlowDefinition | None:
        flow_id = _resource_id(flow_id)
        params = {"include_timerange": "true"} if include_timerange else None
        try:
            response = self._request("GET", f"/flows/{flow_id}", params=params)
        except HttpNotFoundError:
            return None
        return self._flow_definition(self._json_object(response, "Flow"))

    def list_flow_definitions(self, *, source_id: str) -> tuple[TamsFlowDefinition, ...]:
        """Every Flow of one Source, parsed in full (the list items are whole documents)."""
        params = {"source_id": _resource_id(source_id)}
        return tuple(self._flow_definition(item) for item in self._get_all("/flows", params=params))

    def get_segments(
        self,
        flow_id: str,
        *,
        timerange: TamsTimeRange,
        reverse_order: bool = False,
    ) -> tuple[TamsSegment, ...]:
        flow_id = _resource_id(flow_id)
        params = {
            "timerange": str(timerange),
            "reverse_order": str(reverse_order).lower(),
            "presigned": "true",
            "include_object_timerange": "true",
            "limit": str(MAX_PAGE_SIZE),
        }
        return tuple(
            self._segment(flow_id, item)
            for item in self._get_all(f"/flows/{flow_id}/segments", params=params)
        )

    def get_page(
        self, path: str, *, params: dict[str, str] | None = None
    ) -> tuple[Any, str | None]:
        """One store response as JSON, and the next page's store-relative target (or
        ``None``). For a caller that passes store resources through to a TAMS client of
        its own (the playback surface) rather than reading them as models. The target is
        validated to stay on the configured API origin and base path."""
        response = self._request("GET", path, params=params)
        next_url = self._next_url(response.headers, self._absolute_url(path, params))
        return response.json(), (self._relative_target(next_url) if next_url else None)

    def get_latest_segment(self, flow_id: str) -> TamsSegment | None:
        """The newest Segment, from one reverse-ordered page of one."""
        return self._edge_segment(flow_id, reverse_order=True)

    def get_first_segment(self, flow_id: str) -> TamsSegment | None:
        """The oldest Segment the store still holds, from one page of one."""
        return self._edge_segment(flow_id, reverse_order=False)

    def _edge_segment(self, flow_id: str, *, reverse_order: bool) -> TamsSegment | None:
        flow_id = _resource_id(flow_id)
        response = self._request(
            "GET",
            f"/flows/{flow_id}/segments",
            params={
                "timerange": str(TamsTimeRange.eternity()),
                "reverse_order": str(reverse_order).lower(),
                "limit": "1",
                "presigned": "true",
                "include_object_timerange": "true",
            },
        )
        items = self._json_list(response)
        return self._segment(flow_id, items[0]) if items else None

    def get_flow_document(self, flow_id: str) -> Mapping[str, Any] | None:
        """``GET /flows/{id}`` as raw JSON: the copy path needs codec and essence fields
        :class:`TamsFlowDefinition` does not model."""
        flow_id = _resource_id(flow_id)
        try:
            response = self._request("GET", f"/flows/{flow_id}")
        except HttpNotFoundError:
            return None
        return dict(self._json_object(response, "Flow"))

    def get_segment_refs(
        self,
        flow_id: str,
        timerange: TamsTimeRange,
        *,
        page: str | None = None,
        limit: int = MAX_PAGE_SIZE,
    ) -> TamsSegmentRefPage:
        """One page of Segments with no URLs.

        ``accept_get_urls=`` (empty) makes the store answer every segment with
        ``get_urls: []`` and presign nothing, so nothing on this path can leak or
        log a media URL.
        """
        flow_id = _resource_id(flow_id)
        if not 1 <= limit <= MAX_PAGE_SIZE:
            raise ValueError(f"limit must be between 1 and {MAX_PAGE_SIZE}")
        params = {"timerange": str(timerange), "limit": str(limit), "accept_get_urls": ""}
        if page:
            params["page"] = page
        path = f"/flows/{flow_id}/segments"
        response = self._request("GET", path, params=params)
        items = tuple(self._segment_ref(item) for item in self._json_list(response))
        return TamsSegmentRefPage(
            items=items, next_page=self._next_page_key(response.headers, path)
        )

    def put_flow(self, document: Mapping[str, Any]) -> bool:
        """``PUT /flows/{id}``: 201 created (the store also creates a new Source from
        the Flow's fields), 204 replaced."""
        flow_id = _resource_id(str(document.get("id", "")))
        _resource_id(str(document.get("source_id", "")))
        response = self._request("PUT", f"/flows/{flow_id}", json_body=dict(document))
        return response.status_code == 201

    def put_flow_tag(self, flow_id: str, name: str, value: str) -> None:
        flow_id = _resource_id(flow_id)
        self._request("PUT", f"/flows/{flow_id}/tags/{_tag_name(name)}", json_body=value)

    def put_source_tag(self, source_id: str, name: str, value: str) -> None:
        source_id = _resource_id(source_id)
        self._request("PUT", f"/sources/{source_id}/tags/{_tag_name(name)}", json_body=value)

    def post_segments(
        self, flow_id: str, segments: Sequence[TamsSegmentRef]
    ) -> tuple[TamsSegmentPostFailure, ...]:
        """One bulk ``POST``; 201 when every segment was added, 200 with the failures.

        Never retried (``_request`` disables retries for POST): a timed-out batch may
        have been partly applied, and only the caller can re-read the Flow and resume.
        """
        flow_id = _resource_id(flow_id)
        if not segments:
            return ()
        body = [segment.to_json() for segment in segments]
        response = self._request("POST", f"/flows/{flow_id}/segments", json_body=body)
        if response.status_code != 200 or not response.body:
            return ()
        payload = response.json()
        failed = payload.get("failed_segments") if isinstance(payload, dict) else None
        if not isinstance(failed, list):
            raise TamsResponseError("TAMS segment POST 200 must list failed_segments")
        return tuple(self._post_failure(item) for item in failed)

    def delete_flow(self, flow_id: str) -> str | None:
        """``DELETE /flows/{id}``: 204 (or 404) means gone; 202 returns the request id."""
        flow_id = _resource_id(flow_id)
        try:
            response = self._request("DELETE", f"/flows/{flow_id}")
        except HttpNotFoundError:
            return None
        if response.status_code != 202:
            return None
        request = self._json_object(response, "flow delete request")
        try:
            return _resource_id(str(request["id"]))
        except (KeyError, ValueError) as exc:
            raise TamsResponseError("TAMS flow delete request has no valid id") from exc

    def get_delete_request(self, request_id: str) -> TamsDeleteRequest | None:
        request_id = _resource_id(request_id)
        try:
            response = self._request("GET", f"/flow-delete-requests/{request_id}")
        except HttpNotFoundError:
            return None
        item = self._json_object(response, "flow delete request")
        error = item.get("error")
        try:
            return TamsDeleteRequest(
                id=item["id"],
                flow_id=item["flow_id"],
                status=item["status"],
                error_summary=(
                    str(error.get("summary"))[:500] if isinstance(error, dict) else None
                ),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise TamsResponseError("TAMS flow delete request contains invalid fields") from exc

    def list_webhooks(self) -> tuple[TamsWebhook, ...]:
        return tuple(self._webhook(item) for item in self._get_all("/service/webhooks"))

    def create_webhook(
        self,
        config: TamsWebhookConfig,
        *,
        api_key_value: str | None = None,
    ) -> TamsWebhook:
        body = self._webhook_body(config, api_key_value=api_key_value)
        response = self._request("POST", "/service/webhooks", json_body=body)
        return self._webhook(self._json_object(response, "created webhook"))

    def get_webhook(self, webhook_id: str) -> TamsWebhook | None:
        """``GET /service/webhooks/{id}``; the store never returns the key (``Webhookget``)."""
        webhook_id = _resource_id(webhook_id)
        try:
            response = self._request("GET", f"/service/webhooks/{webhook_id}")
        except HttpNotFoundError:
            return None
        return self._webhook(self._json_object(response, "webhook"))

    def update_webhook(
        self,
        webhook_id: str,
        config: TamsWebhookConfig,
        *,
        api_key_value: str,
        tags: Mapping[str, TamsTagValue],
    ) -> TamsWebhook:
        """``PUT /service/webhooks/{id}``, which replaces the whole webhook,
        so the key and the tags are always sent."""
        webhook_id = _resource_id(webhook_id)
        config = webhook_update_config(config, api_key_value=api_key_value, tags=tags)
        body = self._webhook_body(config, api_key_value=api_key_value)
        body["id"] = webhook_id
        response = self._request(
            "PUT",
            f"/service/webhooks/{webhook_id}",
            json_body=body,
        )
        return self._webhook(self._json_object(response, "updated webhook"))

    def delete_webhook(self, webhook_id: str) -> None:
        webhook_id = _resource_id(webhook_id)
        self._request("DELETE", f"/service/webhooks/{webhook_id}")

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: Any | None = None,
    ) -> HttpResponse:
        token = self._tokens.access_token()
        retry_policy = RETRY_DISABLED if method.upper() == "POST" else None
        try:
            return self._http.request(
                method,
                path,
                params=params,
                json_body=json_body,
                headers={"Authorization": f"Bearer {token}"},
                retry_policy=retry_policy,
            )
        except HttpUnauthorizedError as exc:
            if exc.upstream_status_code != 401:
                raise
            self._tokens.invalidate(token)
            refreshed = self._tokens.access_token()
            return self._http.request(
                method,
                path,
                params=params,
                json_body=json_body,
                headers={"Authorization": f"Bearer {refreshed}"},
                retry_policy=retry_policy,
            )

    def _get_all(
        self,
        path: str,
        *,
        params: dict[str, str] | None = None,
    ) -> tuple[Mapping[str, Any], ...]:
        items: list[Mapping[str, Any]] = []
        current_url = self._absolute_url(path, params)
        seen_urls = {current_url}
        response = self._request("GET", path, params=params)

        while True:
            items.extend(self._json_list(response))
            next_url = self._next_url(response.headers, current_url)
            if next_url is None:
                return tuple(items)
            if next_url in seen_urls:
                raise TamsResponseError("TAMS pagination returned a repeated next link")
            seen_urls.add(next_url)
            current_url = next_url
            response = self._request("GET", self._relative_target(next_url))

    def _absolute_url(self, path: str, params: dict[str, str] | None) -> str:
        url = f"{self._config.endpoint}/{path.lstrip('/')}"
        return f"{url}?{urlencode(params)}" if params else url

    def _next_url(self, headers: Mapping[str, str], current_url: str) -> str | None:
        link_header = next(
            (value for key, value in headers.items() if key.casefold() == "link"),
            None,
        )
        if not link_header:
            return None

        next_links = [
            link["url"]
            for link in parse_header_links(link_header)
            if "next" in str(link.get("rel", "")).split()
        ]
        # A terminal page still carries a Link header, typically with only rel="prev"
        # or rel="first". No next link means pagination is finished, not malformed.
        if not next_links:
            return None
        if len(set(next_links)) != 1:
            raise TamsResponseError("TAMS pagination must provide exactly one next link")
        next_url = urljoin(current_url, next_links[0])
        self._relative_target(next_url)
        return next_url

    def _next_page_key(self, headers: Mapping[str, str], path: str = "/sources") -> str | None:
        """The next page's key: ``X-Paging-NextKey``, else the next link's ``page``."""
        for key, value in headers.items():
            if key.casefold() == "x-paging-nextkey" and value:
                return value
        next_url = self._next_url(headers, f"{self._config.endpoint}/{path.lstrip('/')}")
        if next_url is None:
            return None
        pages = parse_qs(urlsplit(next_url).query).get("page") or []
        if len(pages) != 1 or not pages[0]:
            raise TamsResponseError("TAMS next link carries no page key")
        return pages[0]

    def _relative_target(self, url: str) -> str:
        endpoint = urlsplit(self._config.endpoint)
        target = urlsplit(url)
        endpoint_port = endpoint.port or 443
        target_port = target.port or 443
        if (
            target.username is not None
            or target.password is not None
            or target.fragment
            or target.scheme.casefold() != endpoint.scheme.casefold()
            or (target.hostname or "").casefold() != (endpoint.hostname or "").casefold()
            or target_port != endpoint_port
        ):
            raise TamsResponseError("TAMS next link must remain on the configured API origin")

        base_path = endpoint.path.rstrip("/")
        if any(part in {".", ".."} for part in unquote(target.path).split("/")):
            raise TamsResponseError("TAMS next link contains an unsafe path")
        if base_path and target.path != base_path and not target.path.startswith(f"{base_path}/"):
            raise TamsResponseError("TAMS next link escaped the configured API base path")
        relative_path = target.path[len(base_path) :] if base_path else target.path
        relative_path = relative_path or "/"
        return f"{relative_path}?{target.query}" if target.query else relative_path

    @staticmethod
    def _json_list(response: HttpResponse) -> list[Mapping[str, Any]]:
        payload = response.json()
        if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
            raise TamsResponseError("TAMS list response must be an array of objects")
        return payload

    @staticmethod
    def _json_object(response: HttpResponse, resource: str) -> Mapping[str, Any]:
        payload = response.json()
        if not isinstance(payload, dict):
            raise TamsResponseError(f"TAMS {resource} response must be an object")
        return payload

    @staticmethod
    def _datetime(value: Any, field_name: str) -> datetime | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise TamsResponseError(f"TAMS {field_name} must be an ISO date-time")
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise TamsResponseError(f"TAMS {field_name} must be an ISO date-time") from exc

    @staticmethod
    def _tags(value: Any) -> Mapping[str, str | list[str]]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise TamsResponseError("TAMS tags must be an object")
        return value

    @classmethod
    def _source(cls, item: Mapping[str, Any]) -> TamsSource:
        try:
            return TamsSource(
                id=item["id"],
                format=item["format"],
                label=item.get("label"),
                description=item.get("description"),
                collected_by=tuple(item.get("collected_by") or ()),
                source_collection=tuple(item.get("source_collection") or ()),
                tags=cls._tags(item.get("tags")),
            )
        except TamsResponseError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise TamsResponseError("TAMS Source response contains invalid fields") from exc

    @classmethod
    def _flow(cls, item: Mapping[str, Any]) -> TamsFlow:
        try:
            return TamsFlow(
                id=item["id"],
                source_id=item["source_id"],
                format=item["format"],
                label=item.get("label"),
                codec=item.get("codec"),
                container=item.get("container"),
                essence_parameters=item.get("essence_parameters") or {},
                created=cls._datetime(item.get("created"), "created"),
                segments_updated=cls._datetime(item.get("segments_updated"), "segments_updated"),
                collected_by=tuple(item.get("collected_by") or ()),
                # A parent multi Flow names its children here; ``GET /flows`` returns
                # it, so a topology walk needs no extra request.
                flow_collection=tuple(item.get("flow_collection") or ()),
                tags=cls._tags(item.get("tags")),
            )
        except TamsResponseError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise TamsResponseError("TAMS Flow response contains invalid fields") from exc

    @classmethod
    def _flow_definition(cls, item: Mapping[str, Any]) -> TamsFlowDefinition:
        try:
            return TamsFlowDefinition(
                id=item["id"],
                source_id=item["source_id"],
                format=item["format"],
                label=item.get("label"),
                description=item.get("description"),
                generation=item.get("generation"),
                codec=item.get("codec"),
                container=item.get("container"),
                essence_parameters=item.get("essence_parameters") or {},
                tags=cls._tags(item.get("tags")),
                avg_bit_rate=item.get("avg_bit_rate"),
                max_bit_rate=item.get("max_bit_rate"),
                segment_duration=item.get("segment_duration"),
                flow_collection=tuple(item.get("flow_collection") or ()),
                collected_by=tuple(item.get("collected_by") or ()),
                segments_updated=cls._datetime(item.get("segments_updated"), "segments_updated"),
                read_only=item.get("read_only"),
                status=item.get("status"),
                metadata_version=item.get("metadata_version"),
                created=cls._datetime(item.get("created"), "created"),
                metadata_updated=cls._datetime(item.get("metadata_updated"), "metadata_updated"),
                timerange=(
                    TamsTimeRange.parse(item["timerange"])
                    if isinstance(item.get("timerange"), str)
                    else None
                ),
            )
        except TamsResponseError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise TamsResponseError("TAMS Flow response contains invalid fields") from exc

    @classmethod
    def _segment(cls, flow_id: str, item: Mapping[str, Any]) -> TamsSegment:
        init_object = item.get("init_object")
        init_urls = init_object.get("get_urls") if isinstance(init_object, dict) else None
        try:
            return TamsSegment(
                flow_id=flow_id,
                object_id=item["object_id"],
                timerange=TamsTimeRange.parse(item["timerange"]),
                media_url=cls._presigned_url(item.get("get_urls"), item["object_id"]),
                init_media_url=(
                    cls._presigned_url(init_urls, f"{item['object_id']} init")
                    if init_object is not None
                    else None
                ),
                ts_offset=TamsTimestamp.parse(item.get("ts_offset", "0:0")),
                object_timerange=(
                    TamsTimeRange.parse(item["object_timerange"])
                    if item.get("object_timerange") is not None
                    else None
                ),
                last_duration=(
                    TamsTimestamp.parse(item["last_duration"])
                    if item.get("last_duration")
                    else None
                ),
                key_frame_count=item.get("key_frame_count"),
            )
        except TamsResponseError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise TamsResponseError("TAMS segment response contains invalid fields") from exc

    @staticmethod
    def _segment_ref(item: Mapping[str, Any]) -> TamsSegmentRef:
        def stamp(name: str) -> TamsTimestamp | None:
            value = item.get(name)
            return TamsTimestamp.parse(value) if value else None

        try:
            return TamsSegmentRef(
                object_id=item["object_id"],
                timerange=TamsTimeRange.parse(item["timerange"]),
                ts_offset=stamp("ts_offset"),
                last_duration=stamp("last_duration"),
                key_frame_count=item.get("key_frame_count"),
                sample_offset=item.get("sample_offset"),
                sample_count=item.get("sample_count"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise TamsResponseError("TAMS segment response contains invalid fields") from exc

    @staticmethod
    def _post_failure(item: Any) -> TamsSegmentPostFailure:
        if not isinstance(item, dict):
            raise TamsResponseError("TAMS failed segment must be an object")
        error = item.get("error")
        summary = error.get("summary") if isinstance(error, dict) else error
        return TamsSegmentPostFailure(
            object_id=str(item.get("object_id") or ""),
            timerange=str(item.get("timerange") or ""),
            summary=str(summary or "")[:500],
        )

    @staticmethod
    def _presigned_url(value: Any, object_id: str) -> str:
        if not isinstance(value, list):
            raise TamsResponseError(f"TAMS object {object_id!r} has no get_urls array")
        for candidate in value:
            if (
                isinstance(candidate, dict)
                and candidate.get("presigned") is True
                and isinstance(candidate.get("url"), str)
                and candidate["url"]
            ):
                return candidate["url"]
        raise TamsResponseError(f"TAMS object {object_id!r} has no presigned get URL")

    @classmethod
    def _webhook(cls, item: Mapping[str, Any]) -> TamsWebhook:
        status = TamsWebhookStatus(item["status"])
        config = TamsWebhookConfig(
            url=item["url"],
            events=tuple(TamsWebhookEvent(value) for value in item["events"]),
            source_ids=cls._optional_tuple(item, "source_ids"),
            flow_ids=cls._optional_tuple(item, "flow_ids"),
            source_collected_by_ids=cls._optional_tuple(item, "source_collected_by_ids"),
            flow_collected_by_ids=cls._optional_tuple(item, "flow_collected_by_ids"),
            accept_get_urls=cls._optional_tuple(item, "accept_get_urls"),
            accept_storage_ids=cls._optional_tuple(item, "accept_storage_ids"),
            presigned=item.get("presigned"),
            verbose_storage=item.get("verbose_storage"),
            include_object_timerange=item.get("include_object_timerange"),
            api_key_name=item.get("api_key_name"),
            status=(
                TamsWebhookStatus.DISABLED
                if status is TamsWebhookStatus.DISABLED
                else TamsWebhookStatus.CREATED
            ),
            tags=cls._tags(item.get("tags")),
        )
        error_data = item.get("error")
        error = None
        if isinstance(error_data, dict):
            error_time = cls._datetime(error_data.get("time"), "webhook error time")
            if error_time is None:
                raise TamsResponseError("TAMS webhook error has no time")
            error = TamsWebhookError(
                type=error_data["type"],
                summary=error_data["summary"],
                time=error_time,
                traceback=tuple(error_data.get("traceback") or ()),
            )
        return TamsWebhook(id=item["id"], config=config, status=status, error=error)

    @staticmethod
    def _optional_tuple(item: Mapping[str, Any], key: str) -> tuple[str, ...] | None:
        value = item.get(key)
        return tuple(value) if value is not None else None

    @staticmethod
    def _webhook_body(
        config: TamsWebhookConfig,
        *,
        api_key_value: str | None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "url": config.url,
            "events": [event.value for event in config.events],
            "status": config.status.value,
            "tags": {
                key: list(value) if isinstance(value, tuple) else value
                for key, value in config.tags.items()
            },
        }
        optional = {
            "source_ids": config.source_ids,
            "flow_ids": config.flow_ids,
            "source_collected_by_ids": config.source_collected_by_ids,
            "flow_collected_by_ids": config.flow_collected_by_ids,
            "accept_get_urls": config.accept_get_urls,
            "accept_storage_ids": config.accept_storage_ids,
            "presigned": config.presigned,
            "verbose_storage": config.verbose_storage,
            "include_object_timerange": config.include_object_timerange,
            "api_key_name": config.api_key_name,
        }
        for key, value in optional.items():
            if value is not None:
                body[key] = list(value) if isinstance(value, tuple) else value
        if api_key_value is not None:
            body["api_key_value"] = api_key_value
        return body

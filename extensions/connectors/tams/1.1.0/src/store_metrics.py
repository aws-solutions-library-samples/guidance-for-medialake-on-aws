"""Count the store HTTP requests one invocation makes (``TamsStoreRequests{Mode}``).

Webhook mode trades store reads for latency, so the real ratio between the
modes is measured rather than estimated: every request a store client sends goes
through :class:`CountingHttp`, a wrapper around the shared client's transport, and the
handler emits the count once per invocation with the mode the invocation ran in. Token
requests go to the identity provider, not the store, and are not counted.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from shared_utilities.http_client import HttpClient, HttpClientConfig
from shared_utilities.tams import TamsHttpClient, TamsHttpClientConfig


class RequestCounter:
    """Store requests since the last :meth:`take` (one per invocation)."""

    def __init__(self) -> None:
        self.count = 0

    def take(self) -> int:
        count, self.count = self.count, 0
        return count


class CountingHttp:
    """The shared client's transport, counting every request it sends."""

    def __init__(self, inner: Any, counter: RequestCounter) -> None:
        self._inner = inner
        self._counter = counter

    def request(self, *args: Any, **kwargs: Any) -> Any:
        self._counter.count += 1
        return self._inner.request(*args, **kwargs)


def transport(config: TamsHttpClientConfig, **overrides: Any) -> HttpClient:
    """The HTTP transport :class:`TamsHttpClient` builds by default, with ``overrides``
    (a shorter timeout, no retries) for one call that must be bounded."""
    return HttpClient(
        HttpClientConfig(
            service_name="tams-api",
            base_url=config.endpoint,
            timeout_seconds=overrides.pop("timeout_seconds", config.timeout_seconds),
            propagate_context=False,
            **overrides,
        )
    )


def counted_factory(
    counter: RequestCounter, **overrides: Any
) -> Callable[[TamsHttpClientConfig], TamsHttpClient]:
    """A store-client factory whose clients count their requests on ``counter``."""

    def make(config: TamsHttpClientConfig) -> TamsHttpClient:
        return TamsHttpClient(
            config, http_client=CountingHttp(transport(config, **dict(overrides)), counter)
        )

    return make

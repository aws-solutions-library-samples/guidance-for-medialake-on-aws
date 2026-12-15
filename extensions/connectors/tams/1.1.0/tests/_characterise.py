"""One scripted run of the worker against stubbed AWS and store, printed as JSON.

``test_characterisation.py`` runs this file once per version directory (1.0.0 and 1.1.0)
in its own interpreter, because both versions import each other's modules by bare name.
It prints every action's answer, every call the worker made to its collaborators (the
store, the platform API, the event bus, Lambda, SQS) and the connector's rows, so two
versions can be compared byte for byte. Nothing here reads the version's internals
beyond what the version's own tests already use (``handler.answer``, ``Worker``).
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from typing import Any

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "tams-connector-characterise")

from handler import Worker, answer, translate_batch  # noqa: E402
from moto import mock_aws  # noqa: E402
from shared_utilities.tams import rendition_fixtures as rf  # noqa: E402

from tests import _hooks  # noqa: E402
from tests._hooks import Context, make_hooked, sqs_event  # noqa: E402
from tests._live import Publisher, muxed, ns, registered  # noqa: E402
from tests._live import watch as watch_live  # noqa: E402
from tests._store import (  # noqa: E402
    CONFIG,
    DEPLOYMENT,
    PK,
    RecordingPlatform,
    connectors_table,
)
from tests.test_tick import FUNCTION, RecordingLambda  # noqa: E402

W = rf.W
#: Random parts of AWS answers (secret ARN suffixes, timestamps of moto objects).


#: Fields the worker fills from a random id or the real clock (a store webhook's id, the
#: key secret's version and creation time): present in both runs, never equal.
_RANDOM_FIELDS = {"webhookId", "webhook_id", "key_version", "key_created_at"}


def _mask_random(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: ("<random>" if k in _RANDOM_FIELDS and v else _mask_random(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_mask_random(v) for v in value]
    return value


def plain(value: Any) -> Any:
    """``value`` as JSON-able data with a stable order and the random fields masked."""
    return _mask_random(json.loads(json.dumps(value, default=repr, sort_keys=True)))


def rows(table: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    scan = table.scan()
    items.extend(scan["Items"])
    while "LastEvaluatedKey" in scan:
        scan = table.scan(ExclusiveStartKey=scan["LastEvaluatedKey"])
        items.extend(scan["Items"])
    return sorted((plain(i) for i in items), key=lambda i: (i["PK"], i["SK"]))


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Trace:
    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []

    def step(self, label: str, request: Any, result: Any, **seen: Any) -> None:
        self.steps.append(
            {
                "label": label,
                "request": plain(request),
                "result": plain(result),
                **{k: plain(v) for k, v in seen.items()},
            }
        )


def worker_for(table, platform, clock, store, **kwargs: Any) -> Worker:
    return Worker(
        table=table,
        pk=PK,
        connector_config=kwargs.pop("config", CONFIG),
        platform=platform,
        client_factory=kwargs.pop("client_factory", lambda _config: store),
        client_cache={},
        now=clock,
        **{"deployment": DEPLOYMENT, **kwargs},
    )


def poll_mode(trace: Trace) -> None:
    with mock_aws():
        table = connectors_table()
        platform = RecordingPlatform()
        clock = Clock(rf.NOW)
        publisher = Publisher()
        lam = RecordingLambda()
        store, _source = muxed()
        worker = worker_for(
            table,
            platform,
            clock,
            store,
            publisher=publisher,
            lambda_client=lam,
            function_name=FUNCTION,
        )

        def run(label: str, event: Any, request_id: str = "req-1") -> None:
            before = (
                len(publisher.events),
                len(platform.registrations),
                len(store.calls),
                len(lam.calls),
            )
            result = answer(worker, event, request_id)
            trace.step(
                label,
                event,
                result,
                events=publisher.events[before[0] :],
                registrations=platform.registrations[before[1] :],
                store_calls=[repr(c) for c in store.calls[before[2] :]],
                lambda_calls=lam.calls[before[3] :],
                rows=rows(table),
            )

        watch_live(table, W)
        run("observe", {"action": "observe", "sourceRef": W})
        run("tick", {"action": "tick"})
        run("reconcile", {"action": "reconcile", "sourceRef": W, "origin": "tick"})
        store.put_segment(__import__("tests._live", fromlist=["segment"]).segment(rf.LIVE_ROOT, 10))
        clock.now = rf.NOW.replace(minute=5)
        run("reconcile after a new segment", {"action": "reconcile", "sourceRef": W})
        run("republish", {"action": "republish", "sourceRef": W, "from": "0:0"})
        run(
            "list_available_sources",
            {"action": "list_available_sources", "query": "news", "limit": 5},
        )
        run(
            "read_range live",
            {"action": "read_range", "sourceRef": W, "window": {"mode": "live", "maxSegments": 3}},
        )
        run("check_watchable", {"action": "check_watchable", "sourceRef": W})
        run("release", {"action": "release", "sourceRef": W})
        run("release again", {"action": "release", "sourceRef": W})
        run("a missing sourceRef", {"action": "observe"})
        run("an unknown action", {"action": "nope"})
        run("an unhashable action", {"action": ["tick"]})
        run("no action", {})
        run("not an object", ["tick"])
        run("rotate outside webhook mode", {"action": "webhook_rotate"})
        run("pause outside webhook mode", {"action": "webhook_pause"})

        # No settings: tick and the queued actions need none, everything else refuses.
        bare = worker_for(
            table,
            platform,
            clock,
            store,
            config=None,
            publisher=publisher,
            lambda_client=lam,
            function_name=FUNCTION,
        )
        for action in ("tick", "reconcile", "observe", "release", "webhook_rotate"):
            trace.step(
                f"no settings: {action}",
                {"action": action, "sourceRef": W},
                answer(bare, {"action": action, "sourceRef": W}, "req-2"),
            )

        # A store failure maps to the store's error shape.
        failing = worker_for(
            table,
            platform,
            clock,
            store,
            client_factory=lambda _c: (_ for _ in ()).throw(RuntimeError("boom")),
            publisher=publisher,
        )
        trace.step(
            "store failure",
            {"action": "list_available_sources"},
            answer(failing, {"action": "list_available_sources"}, "req-3"),
        )


def webhook_mode(trace: Trace) -> None:
    with mock_aws():
        table = connectors_table()
        platform = RecordingPlatform()
        clock = Clock(rf.NOW)
        publisher = Publisher()
        lam = RecordingLambda()
        store, _source = muxed()
        watch_live(table, W)
        registered(table, W, head=ns(10), scope=(W,))

        def make_worker(store_, *, config=CONFIG, **kwargs: Any) -> Worker:
            return worker_for(
                table,
                platform,
                clock,
                store_,
                config=config,
                publisher=publisher,
                lambda_client=lam,
                function_name=FUNCTION,
                **kwargs,
            )

        hooked = make_hooked(make_worker, table, store)

        def run(label: str, event: Any, request_id: str = "req-1") -> None:
            result = answer(hooked.worker, event, request_id)
            trace.step(
                label,
                event,
                _mask(result),
                webhooks=[repr(w.config) for w in store.list_webhooks()],
                events=publisher.events,
                sqs=hooked.messages(),
                row=plain(_hooks.load_webhook_row(table, PK).__dict__)
                if _hooks.load_webhook_row(table, PK)
                else None,
            )

        run("activate", {"action": "webhook_activate", "queueUrl": hooked.queue_url})
        table.update_item(
            Key={"PK": PK, "SK": "WEBHOOK#"},
            UpdateExpression="SET #s = :a",
            ExpressionAttributeNames={"#s": "state"},
            ExpressionAttributeValues={":a": "active"},
        )
        run("observe in webhook mode", {"action": "observe", "sourceRef": W})
        run("tick in webhook mode", {"action": "tick"})
        run("reconcile in webhook mode", {"action": "reconcile", "sourceRef": W})
        run("rotate", {"action": "webhook_rotate", "requestId": "r-1"})
        run("rotate without a request id", {"action": "webhook_rotate"}, request_id="given-id")
        run("pause", {"action": "webhook_pause"})
        run("resume", {"action": "webhook_resume"})
        run("release in webhook mode", {"action": "release", "sourceRef": W})
        created = store.list_webhooks()[0]
        run("deactivate", {"action": "webhook_deactivate", "webhookId": created.id})

        # A hooks-queue batch is translated at once: a bad body is a batch failure.
        batch = sqs_event({"v": 1, "kind": "pause"}, {"v": 1, "kind": "unknown-kind"})
        out = translate_batch(hooked.worker, batch, Context())
        trace.step("translate a hooks batch", batch, out, events=publisher.events, rows=rows(table))


def _mask(value: Any) -> Any:
    """Mask what moto makes up: the key secret's ARN suffix."""
    text = json.dumps(value, default=repr, sort_keys=True)
    text = re.sub(r"(secret:[^\"]*?)-[A-Za-z0-9]{6}\"", r'\1-XXXXXX"', text)
    return _mask_random(json.loads(text))


def main() -> None:
    trace = Trace()
    poll_mode(trace)
    webhook_mode(trace)
    json.dump(trace.steps, sys.stdout, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Drill harness for the Durable Event Handoff (runbook, R7 exit gate).

Drives the entity-views bridge on a deployed dev environment and reads back the
signals the runbook names. Every mutation this script can make is paired with a
restore, and it never touches a real user's inbox: recipients are synthetic
``drill-*`` ids in the synthetic ``drill-tenant``.

    D=scripts/drills/notification_delivery_drill.py
    $D publish --event-id X [--recipient R] [--no-id] [--poison]
    $D rows --recipient R            # NOTIF# + CLAIM# rows for the recipient
    $D queue <bridge>                # main/dlq depth + age
    $D inbox [--queue-contains S]    # failed-message store items
    $D alarms <bridge>               # state of the two DLQ alarms
    $D esm <function> on|off         # pause/resume the bridge's SQS mapping
    $D metrics <bridge>              # key bridge metrics last 15 min

The resource prefix and region come from ``MEDIALAKE_PREFIX`` (required, the
deployment's ``{prefix}-{env}``) and ``AWS_REGION`` (default ``us-east-1``), so the same script runs
against any environment the operator has credentials for. Steps 3, 5, 6 and 7
of the runbook mutate the account (queue policy, visibility timeout, an IAM
Deny, escalator concurrency); the runbook's run record says how, and this script
deliberately offers no subcommand for them — they are one-at-a-time, eyes-on
changes with a restore each.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta

import boto3

PREFIX = os.environ.get("MEDIALAKE_PREFIX", "")
if not PREFIX:
    sys.exit("Set MEDIALAKE_PREFIX to the deployment's {prefix}-{env}, e.g. acme-dev.")
BUS = f"{PREFIX}-events"
TABLE = f"{PREFIX}-notifications"
DLQ_TABLE = f"{PREFIX}-platform-dlq-events"
TENANT = "drill-tenant"
REGION = (
    os.environ.get("AWS_REGION")
    or os.environ.get("AWS_DEFAULT_REGION")
    or "us-east-1"
)

s = boto3.Session(region_name=REGION)
events = s.client("events")
sqs = s.client("sqs")
ddb = s.resource("dynamodb")
cw = s.client("cloudwatch")
lam = s.client("lambda")


def publish(event_id: str | None, recipient: str, poison: bool, time_iso: str | None):
    detail = {
        "tenant_id": TENANT,
        "entity_type_id": "person",
        "version": 3,
        "superseded_version": 2,
        "superseded_author": recipient,
        "performed_by": "drill-admin",
    }
    if poison:
        # A shape the bridge's own parsing cannot handle: it will raise, be retried
        # max_receive_count times, and dead-letter as a PROCESSING failure.
        detail["superseded_author"] = {"not": "a string"}
    entry = {
        "Source": "media-lake.entities",
        "DetailType": "EntityViewPublished",
        "Detail": json.dumps(detail),
        "EventBusName": BUS,
        "Time": datetime.fromisoformat(time_iso) if time_iso else datetime.now(UTC),
    }
    # EventBridge assigns ``id`` itself; to control it we cannot. Instead we make
    # the SOURCE identity stable through the detail's own event_id, which the
    # shared publisher envelope would carry — but the bridge keys on the
    # envelope ``id``. So "same source event twice" is simulated by republishing
    # the SAME envelope through the bridge's QUEUE directly (see `requeue`).
    r = events.put_events(Entries=[entry])
    assert r["FailedEntryCount"] == 0, r
    return r["Entries"][0]["EventId"]


def queue_url(name: str) -> str:
    return sqs.get_queue_url(QueueName=name)["QueueUrl"]


def bridge_queues(bridge: str):
    main = f"{PREFIX}-notification-{bridge}"
    return queue_url(main), queue_url(main + "-dlq")


def requeue(bridge: str, envelope: dict):
    """Put an EventBridge envelope straight on the bridge's main queue (what the
    rule target does), so we control the envelope id for the dedup drill."""
    main, _ = bridge_queues(bridge)
    sqs.send_message(QueueUrl=main, MessageBody=json.dumps(envelope))


def envelope(event_id: str, recipient: str, no_id: bool = False, time_iso: str | None = None):
    env = {
        "version": "0",
        "id": event_id,
        "detail-type": "EntityViewPublished",
        "source": "media-lake.entities",
        "account": "000000000000",
        "time": time_iso or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "region": REGION,
        "resources": [],
        "detail": {
            "tenant_id": TENANT,
            "entity_type_id": "person",
            "version": 3,
            "superseded_version": 2,
            "superseded_author": recipient,
            "performed_by": "drill-admin",
        },
    }
    if no_id:
        del env["id"]
    return env


def rows(recipient: str):
    t = ddb.Table(TABLE)
    from boto3.dynamodb.conditions import Key

    pk = f"TENANT#{TENANT}#USER#{recipient}"
    items = t.query(KeyConditionExpression=Key("PK").eq(pk))["Items"]
    out = {"NOTIF": [], "CLAIM": []}
    for i in items:
        kind = i["SK"].split("#")[0]
        out.setdefault(kind, []).append(
            {k: str(v)[:60] for k, v in i.items() if k in ("SK", "notification_id", "timestamp", "row_sk")}
        )
    return out


def queue_stats(bridge: str):
    main, dlq = bridge_queues(bridge)
    out = {}
    for label, url in (("main", main), ("dlq", dlq)):
        a = sqs.get_queue_attributes(
            QueueUrl=url,
            AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
        )["Attributes"]
        out[label] = {k.replace("ApproximateNumberOfMessages", "msgs"): int(v) for k, v in a.items()}
    return out


def inbox(queue_contains: str | None):
    t = ddb.Table(DLQ_TABLE)
    items = t.scan()["Items"]
    sel = []
    for i in items:
        if queue_contains and queue_contains not in str(i.get("queue_name", "")):
            continue
        sel.append(
            {
                k: str(i.get(k))[:80]
                for k in (
                    "queue_name",
                    "failure_path",
                    "error_code",
                    "rule_arn",
                    "status",
                    "retryability",
                    "last_seen_at",
                )
            }
        )
    return sel


def alarms(bridge: str):
    base = f"{PREFIX}-notification-{bridge}-dlq"
    names = [f"{base}-escalated"]
    r = cw.describe_alarms(AlarmNamePrefix=base)["MetricAlarms"]
    return {a["AlarmName"]: a["StateValue"] for a in r}


def esm(function: str, enable: bool):
    maps = lam.list_event_source_mappings(FunctionName=f"{PREFIX}-notification-{function}")[
        "EventSourceMappings"
    ]
    for m in maps:
        if ":sqs:" in m["EventSourceArn"] and "-dlq" not in m["EventSourceArn"]:
            lam.update_event_source_mapping(UUID=m["UUID"], Enabled=enable)
            return {"uuid": m["UUID"], "enabled": enable, "arn": m["EventSourceArn"]}
    raise SystemExit("no main-queue mapping found")


def metrics(bridge: str):
    end = datetime.now(UTC)
    start = end - timedelta(minutes=15)
    fn = f"{PREFIX}-notification-{bridge}"
    out = {}
    for name in ("Invocations", "Errors", "Throttles"):
        r = cw.get_metric_statistics(
            Namespace="AWS/Lambda",
            MetricName=name,
            Dimensions=[{"Name": "FunctionName", "Value": fn}],
            StartTime=start,
            EndTime=end,
            Period=900,
            Statistics=["Sum"],
        )
        out[f"lambda.{name}"] = sum(d["Sum"] for d in r["Datapoints"])
    for name in (
        "NotificationsPersisted",
        "NotificationsDeduplicated",
        "BridgeRecordsRefused",
        "BridgeRecordsRetried",
        "EntityViewEventsBridged",
    ):
        r = cw.get_metric_statistics(
            Namespace="m2/Notifications",
            MetricName=name,
            Dimensions=[{"Name": "service", "Value": fn}],
            StartTime=start,
            EndTime=end,
            Period=900,
            Statistics=["Sum"],
        )
        out[name] = sum(d["Sum"] for d in r["Datapoints"])
    return out


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("publish"); a.add_argument("--recipient", default="drill-u1"); a.add_argument("--poison", action="store_true"); a.add_argument("--time")
    a = sub.add_parser("requeue"); a.add_argument("bridge"); a.add_argument("--event-id", required=True); a.add_argument("--recipient", default="drill-u1"); a.add_argument("--no-id", action="store_true"); a.add_argument("--time")
    a = sub.add_parser("rows"); a.add_argument("--recipient", default="drill-u1")
    a = sub.add_parser("queue"); a.add_argument("bridge")
    a = sub.add_parser("inbox"); a.add_argument("--queue-contains")
    a = sub.add_parser("alarms"); a.add_argument("bridge")
    a = sub.add_parser("esm"); a.add_argument("function"); a.add_argument("state", choices=["on", "off"])
    a = sub.add_parser("metrics"); a.add_argument("bridge")
    args = p.parse_args()

    if args.cmd == "publish":
        print(json.dumps({"event_id": publish(None, args.recipient, args.poison, args.time)}))
    elif args.cmd == "requeue":
        requeue(args.bridge, envelope(args.event_id, args.recipient, args.no_id, args.time)); print("queued")
    elif args.cmd == "rows":
        print(json.dumps(rows(args.recipient), indent=1))
    elif args.cmd == "queue":
        print(json.dumps(queue_stats(args.bridge)))
    elif args.cmd == "inbox":
        print(json.dumps(inbox(args.queue_contains), indent=1))
    elif args.cmd == "alarms":
        print(json.dumps(alarms(args.bridge)))
    elif args.cmd == "esm":
        print(json.dumps(esm(args.function, args.state == "on")))
    elif args.cmd == "metrics":
        print(json.dumps(metrics(args.bridge), indent=1))


if __name__ == "__main__":
    main()

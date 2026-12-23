"""Test doubles: a Box with folders, files, versions and a change list, the connectors table
(moto), a recording platform and recording queue and Lambda clients."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import boto3
from box_api import EventPage
from box_errors import BoxGone, BoxNotFound

NOW = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
PK = "TENANT#t-1#CONNECTOR#c-1"
CONNECTOR_ID = "c-1"
BUCKET = "landing-bucket"
#: A copy's key is ``{fileId}/{name}``: no prefix. The name stays so ``f"{PREFIX}100/a.mov"``
#: reads as the key of file 100.
PREFIX = ""
CONFIG = json.dumps({"integrationId": "int-1"})


def config(**overrides: Any) -> str:
    return json.dumps({"integrationId": "int-1", **overrides})


def connectors_table() -> Any:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    return ddb.create_table(
        TableName="connectors",
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def watch(table: Any, ref: str, **config: Any) -> None:
    """A ``SOURCE#`` row, as the connectors API writes it."""
    table.put_item(
        Item={
            "PK": PK,
            "SK": f"SOURCE#{ref}",
            "source_ref": ref,
            "status": "watching",
            "config": {"importExisting": True, "recursive": True, **config},
        }
    )


class FakeResponse:
    def __init__(self, data: bytes) -> None:
        self.status_code = 206
        self._data = data

    def iter_content(self, chunk_size: int = 1):
        for i in range(0, len(self._data), 7):
            yield self._data[i : i + 7]

    def close(self) -> None:
        pass


class FakeBox:
    """A Box account: ``add_folder`` / ``add_file`` build it, ``events`` is its change list."""

    def __init__(self, page_size: int = 1000) -> None:
        self.items: dict[str, dict[str, Any]] = {
            "0": {
                "type": "folder",
                "id": "0",
                "name": "All Files",
                "parent": None,
                "status": "active",
            }
        }
        self.events: list[dict[str, Any]] = []
        self.page_size = page_size
        self.expired = False
        self.calls: list[tuple] = []
        #: Events carry the item as it was when it changed (a live Box does), with its
        #: own ``sequence_id`` that grows by one on every change.
        self.snapshots = False
        #: ``{id: webhook}`` as Box holds them; ``webhook_refusal`` makes a create fail.
        self.webhooks: dict[str, dict[str, Any]] = {}
        self.webhook_refusal: str | None = None
        self._webhook_seq = 0

    # ---------------------------------------------------------------- building

    def add_folder(self, folder_id: str, name: str, parent: str = "0") -> None:
        self.items[folder_id] = {
            "type": "folder",
            "id": folder_id,
            "name": name,
            "parent": parent,
            "status": "active",
        }

    def add_file(
        self,
        file_id: str,
        name: str,
        parent: str,
        content: bytes = b"hello box",
        *,
        version: str = "v1",
        event: str | None = None,
    ) -> None:
        self.items[file_id] = {
            "type": "file",
            "id": file_id,
            "name": name,
            "parent": parent,
            "status": "active",
            "content": content,
            "version": version,
            "sequence": 0,
            "owner": {"name": "Ada", "login": "ada@example.test"},
            "description": "a file",
        }
        if event:
            self.event(event, file_id)

    def event(self, kind: str, item_id: str) -> None:
        item = self.items[item_id]
        source: dict[str, Any] = {"type": item["type"], "id": item_id}
        if self.snapshots:
            source = self._meta(item)
        self.events.append(
            {"event_id": f"e{len(self.events)}", "event_type": kind, "source": source}
        )

    def _bump(self, item_id: str) -> None:
        item = self.items[item_id]
        item["sequence"] = item.get("sequence", 0) + 1

    def new_version(self, file_id: str, content: bytes, version: str) -> None:
        item = self.items[file_id]
        item["content"], item["version"] = content, version
        self._bump(file_id)
        self.event("ITEM_UPLOAD", file_id)

    def rename(self, item_id: str, name: str) -> None:
        self.items[item_id]["name"] = name
        self._bump(item_id)
        self.event("ITEM_RENAME", item_id)

    def move(self, item_id: str, parent: str) -> None:
        self.items[item_id]["parent"] = parent
        self._bump(item_id)
        self.event("ITEM_MOVE", item_id)

    def trash(self, item_id: str) -> None:
        self.items[item_id]["status"] = "trashed"
        self._bump(item_id)
        self.event("ITEM_TRASH", item_id)

    def restore(self, item_id: str) -> None:
        self.items[item_id]["status"] = "active"
        self._bump(item_id)
        self.event("ITEM_UNDELETE_VIA_TRASH", item_id)

    def delete(self, item_id: str) -> None:
        del self.items[item_id]
        self.events.append(
            {
                "event_id": f"e{len(self.events)}",
                "event_type": "DELETE",
                "source": {"type": "file", "id": item_id},
            }
        )

    # ------------------------------------------------------------------ views

    def _path(self, item: dict[str, Any]) -> dict[str, Any]:
        chain = []
        parent = item["parent"]
        while parent is not None:
            chain.append(self.items[parent])
            parent = self.items[parent]["parent"]
        entries = [{"type": "folder", "id": p["id"], "name": p["name"]} for p in reversed(chain)]
        return {"total_count": len(entries), "entries": entries}

    def _meta(self, item: dict[str, Any]) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "type": item["type"],
            "id": item["id"],
            "name": item["name"],
            "item_status": item["status"],
            "path_collection": self._path(item),
        }
        meta["sequence_id"] = str(item.get("sequence", 0))
        if item["type"] == "file":
            meta.update(
                size=len(item["content"]),
                sha1=__import__("hashlib").sha1(item["content"]).hexdigest(),
                etag="0",
                file_version={"id": item["version"]},
                modified_at="2026-12-01T10:00:00-00:00",
                created_at="2026-11-01T10:00:00-00:00",
                owned_by=item["owner"],
                description=item["description"],
            )
        return meta

    # --------------------------------------------------------------- the client

    def get_folder(self, folder_id: str, fields: str = "") -> dict[str, Any]:
        self.calls.append(("get_folder", folder_id))
        item = self.items.get(folder_id)
        if item is None or item["type"] != "folder":
            raise BoxNotFound("no folder", status=404)
        return self._meta(item)

    def get_file(self, file_id: str, fields: str = "") -> dict[str, Any]:
        self.calls.append(("get_file", file_id))
        item = self.items.get(file_id)
        if item is None or item["type"] != "file":
            raise BoxNotFound("no file", status=404)
        return self._meta(item)

    def list_folder_page(
        self, folder_id: str, marker: str | None = None, *, fields: str = "", limit: int = 1000
    ) -> tuple[list[dict[str, Any]], str | None]:
        self.calls.append(("list", folder_id, marker))
        if folder_id not in self.items:
            raise BoxNotFound("no folder", status=404)
        children = sorted(
            (
                i
                for i in self.items.values()
                if i["parent"] == folder_id and i["status"] == "active"
            ),
            key=lambda i: (i["type"] != "folder", i["name"]),
        )
        start = int(marker or 0)
        size = min(self.page_size, limit)
        page = children[start : start + size]
        entries = [self._meta(i) for i in page]
        for entry in entries:
            entry.pop("path_collection", None)
        more = start + size < len(children)
        return entries, (str(start + size) if more else None)

    def get_events(self, stream_position: str = "now", limit: int = 500) -> EventPage:
        self.calls.append(("events", stream_position))
        if self.expired and stream_position != "now":
            raise BoxGone("position expired", status=410)
        if stream_position == "now":
            return EventPage([], str(len(self.events)), 0)
        start = int(stream_position)
        page = self.events[start : start + limit]
        return EventPage(list(page), str(start + len(page)), len(page))

    # --------------------------------------------------------------- webhooks

    def create_webhook(
        self, target_id: str, address: str, triggers: list[str], target_type: str = "folder"
    ) -> dict[str, Any]:
        from box_errors import BoxBadRequest, BoxNoAccess

        self.calls.append(("create_webhook", target_id))
        if target_id == "0":
            raise BoxBadRequest("no webhook on the root", status=400)
        if self.webhook_refusal == "forbidden":
            raise BoxNoAccess("not allowed", status=403, code="forbidden")
        if target_id not in self.items:
            raise BoxNotFound("no folder", status=404)
        if any(
            w["target"]["id"] == target_id and w["address"] == address
            for w in self.webhooks.values()
        ):
            raise BoxBadRequest("conflict", status=409, code="conflict")
        self._webhook_seq += 1
        hook = {
            "id": f"w{self._webhook_seq}",
            "type": "webhook",
            "target": {"id": target_id, "type": target_type},
            "address": address,
            "triggers": list(triggers),
        }
        self.webhooks[hook["id"]] = hook
        return dict(hook)

    def get_webhook(self, webhook_id: str) -> dict[str, Any]:
        self.calls.append(("get_webhook", webhook_id))
        if webhook_id not in self.webhooks:
            raise BoxNotFound("no webhook", status=404)
        return dict(self.webhooks[webhook_id])

    def update_webhook(self, webhook_id: str, **changes: Any) -> dict[str, Any]:
        self.calls.append(("update_webhook", webhook_id))
        if webhook_id not in self.webhooks:
            raise BoxNotFound("no webhook", status=404)
        self.webhooks[webhook_id].update(changes)
        return dict(self.webhooks[webhook_id])

    def delete_webhook(self, webhook_id: str) -> None:
        self.calls.append(("delete_webhook", webhook_id))
        if webhook_id not in self.webhooks:
            raise BoxNotFound("no webhook", status=404)
        del self.webhooks[webhook_id]

    def iter_webhooks(self, limit: int = 200):
        self.calls.append(("iter_webhooks",))
        for hook in list(self.webhooks.values()):
            # Box's list names the id and the target only.
            yield {"id": hook["id"], "type": "webhook", "target": dict(hook["target"])}

    def download(self, file_id: str, *, version_id: str | None = None, byte_range=None):
        item = self.items.get(file_id)
        if item is None or item["status"] != "active":
            raise BoxNotFound("no file", status=404)
        if version_id and version_id != item["version"]:
            raise BoxNotFound("old version", status=404)
        start, last = byte_range if byte_range else (0, len(item["content"]) - 1)
        return FakeResponse(item["content"][start : last + 1])


class RecordingPlatform:
    connector_id = CONNECTOR_ID
    tenant_id = "t-1"

    def __init__(self) -> None:
        self.assets: dict[str, str] = {}  # key -> asset id
        self.lookups: list[tuple[str, str]] = []  # (root id, key) of every by-location call
        #: The root the assets were registered under: the connector's own (its landing bucket).
        self.registered_root = CONNECTOR_ID
        self.facts: list[tuple[str, dict[str, Any]]] = []
        self.facts_result = "ok"
        self.reports: list[dict[str, Any]] = []
        self.forgotten: list[str] = []

    def box_token(self, integration_id: str) -> str:
        return "token"

    def forget_token(self, integration_id: str) -> None:
        self.forgotten.append(integration_id)

    def find_asset(self, root_id: str, key: str) -> str | None:
        """The assets API: by-location answers only under the root the asset was registered
        under, which is this connector's own id (its landing bucket's root)."""
        self.lookups.append((root_id, key))
        return self.assets.get(key) if root_id == self.registered_root else None

    def put_source_facts(self, asset_id: str, body: Any) -> str:
        self.facts.append((asset_id, dict(body)))
        return self.facts_result

    def report_sync(self, sync_id: str, **body: Any) -> None:
        self.reports.append({"syncId": sync_id, **body})


class FakeSqs:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send_message(self, *, QueueUrl: str, MessageBody: str, DelaySeconds: int = 0) -> dict:
        self.sent.append({"url": QueueUrl, "body": json.loads(MessageBody), "delay": DelaySeconds})
        return {}

    @property
    def messages(self) -> list[dict[str, Any]]:
        return [m["body"] for m in self.sent]


class FakeLambda:
    def __init__(self) -> None:
        self.invoked: list[dict[str, Any]] = []

    def invoke(self, *, FunctionName: str, InvocationType: str, Payload: bytes) -> dict:
        self.invoked.append(json.loads(Payload))
        return {}

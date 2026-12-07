"""Person resolution rows: observations, membership, profile, name index, leases.

The route holds the block leases and calls
:meth:`PersonResolutionRepository.candidates` and :meth:`record` inside them; this module
owns the keys and the reads and writes, and nothing here decides (that is
``domain.person_resolution``).

**No transaction across the rows, on purpose.** Every write is idempotent (a put of a row
keyed by the observation, or an ``ADD`` on a counter) and they are written in an order that
leaves a crash recoverable: person, membership, profile, name rows, and the observation row
LAST. Rule 1 ("the observation exists") therefore only fires once everything else is there,
and a retry after a crash redoes every step and converges.

**Profile rows, not a CORE attribute.** Two resolutions under different name blocks may
touch one person at once (a person known by two names). Distinct rows and counters commute;
a read-modify-write of CORE would not.

"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from domain.person_resolution import encyclopedia_keys, name_forms, normalise_name

from shared_utilities import entity_keys as ek

#: Sort-key prefixes. Data table, person partition.
OBSOF: Final[str] = "OBSOF#"
RPROFILE: Final[str] = "RPROFILE#"
DUPCAND: Final[str] = "DUPCAND#"
#: Data table, asset partition.
OBS: Final[str] = "OBS#"
#: Control table, tenant partition.
PERSONNAME: Final[str] = "PERSONNAME#"
RESOLVELEASE: Final[str] = "RESOLVELEASE#"

_resource: Any = None


def _dynamodb() -> Any:
    global _resource  # noqa: PLW0603
    if _resource is None:
        _resource = boto3.resource("dynamodb")
    return _resource


def _data() -> Any:
    return _dynamodb().Table(ek.data_table_name())


def _control() -> Any:
    return _dynamodb().Table(ek.control_table_name())


def h(value: str) -> str:
    """A key segment for free text (a name, an affiliation, a page key): 24 hex of sha256.

    Names carry '#', spaces and any script, and a key segment may not carry '#'. The
    readable form is stored on the row.
    """
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def handle_segment(handle: str) -> str:
    """The caller's observation handle as a key segment (hashed when it carries a '#')."""
    return handle if handle and "#" not in handle and len(handle) <= 120 else h(handle)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _query_all(table: Any, **kwargs: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    while True:
        page = table.query(**kwargs)
        items.extend(page.get("Items") or [])
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _flat(metadata: dict[str, Any]) -> dict[str, Any]:
    """Metadata keys at the top level, then one namespace down (the search projection
    carries them flat, ``CORE`` assembly per namespace)."""
    out: dict[str, Any] = {}
    for value in metadata.values():
        if isinstance(value, dict):
            out.update({k: v for k, v in value.items() if k not in out})
    out.update({k: v for k, v in metadata.items() if not isinstance(v, dict)})
    return out


class ResolveBusyError(RuntimeError):
    """A name block's lease could not be taken in time; nothing was written."""


class PersonResolutionRepository:
    # ------------------------------------------------------------------
    # Leases (the face-mint pattern, one row per name block)
    # ------------------------------------------------------------------

    def acquire(
        self, tenant_id: str, entity_type_id: str, form: str, *, owner: str, seconds: float
    ) -> bool:
        now = time.time()
        try:
            _control().put_item(
                Item={
                    "PK": ek.tenant_pk(tenant_id),
                    "SK": f"{RESOLVELEASE}{entity_type_id}#{h(form)}",
                    "item_type": "resolve_lease",
                    "owner": owner,
                    "expires_at_epoch": Decimal(str(round(now + seconds, 3))),
                },
                ConditionExpression="attribute_not_exists(SK) OR expires_at_epoch < :now",
                ExpressionAttributeValues={":now": Decimal(str(round(now, 3)))},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def release(self, tenant_id: str, entity_type_id: str, form: str, *, owner: str) -> None:
        try:
            _control().delete_item(
                Key={
                    "PK": ek.tenant_pk(tenant_id),
                    "SK": f"{RESOLVELEASE}{entity_type_id}#{h(form)}",
                },
                ConditionExpression="#o = :o",
                ExpressionAttributeNames={"#o": "owner"},
                ExpressionAttributeValues={":o": owner},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def get_observation(
        self, tenant_id: str, asset_id: str, entity_type_id: str, handle: str
    ) -> dict[str, Any] | None:
        return (
            _data()
            .get_item(
                Key={
                    "PK": ek.asset_pk(tenant_id, asset_id),
                    "SK": f"{OBS}{entity_type_id}#{handle_segment(handle)}",
                },
                ConsistentRead=True,
            )
            .get("Item")
        )

    def indexed_people(self, tenant_id: str, entity_type_id: str, form: str) -> set[str]:
        """Every person resolved under one name form (a consistent read)."""
        rows = _query_all(
            _control(),
            KeyConditionExpression=Key("PK").eq(ek.tenant_pk(tenant_id))
            & Key("SK").begins_with(f"{PERSONNAME}{entity_type_id}#{h(form)}#"),
            ConsistentRead=True,
        )
        return {str(r["entity_id"]) for r in rows if r.get("entity_id")}

    def has_name_rows(self, tenant_id: str, entity_type_id: str, entity_id: str, form: str) -> bool:
        return (
            _control()
            .get_item(
                Key={
                    "PK": ek.tenant_pk(tenant_id),
                    "SK": f"{PERSONNAME}{entity_type_id}#{h(form)}#{entity_id}",
                },
                ConsistentRead=True,
            )
            .get("Item")
            is not None
        )

    def profile(self, tenant_id: str, entity_id: str) -> dict[str, Any]:
        """``{affiliations, identity_keys, asset_ids, observation_count}`` for one person."""
        rows = _query_all(
            _data(),
            KeyConditionExpression=Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(RPROFILE),
            ConsistentRead=True,
        )
        out: dict[str, Any] = {
            "affiliations": [],
            "identity_keys": set(),
            "asset_ids": set(),
            "observation_count": 0,
        }
        for row in rows:
            kind = str(row.get("kind") or "")
            if kind == "affiliation":
                out["affiliations"].append(str(row.get("value") or ""))
            elif kind == "identity":
                out["identity_keys"].add(str(row.get("value") or ""))
            elif kind == "asset":
                out["asset_ids"].add(str(row.get("value") or ""))
                out["observation_count"] += int(row.get("count") or 0)
        return out

    def excluded_with(self, tenant_id: str, entity_id: str) -> set[str]:
        rows = _query_all(
            _data(),
            KeyConditionExpression=Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(ek.MATCH_EXCLUSION),
            ConsistentRead=True,
        )
        return {str(r["SK"])[len(ek.MATCH_EXCLUSION) :] for r in rows}

    def observations_of(
        self, tenant_id: str, entity_id: str, *, limit: int, start: dict | None = None
    ) -> tuple[list[dict[str, Any]], dict | None]:
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(OBSOF),
            "Limit": limit,
        }
        if start:
            kwargs["ExclusiveStartKey"] = start
        page = _data().query(**kwargs)
        return page.get("Items") or [], page.get("LastEvaluatedKey")

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def index_names(
        self, tenant_id: str, entity_type_id: str, entity_id: str, names: list[str]
    ) -> None:
        forms = sorted({f for f in (normalise_name(n) for n in names) if f})
        # The person's own copy first (kind ``name``): a merge reads it to know which
        # index rows to move, instead of scanning the tenant's whole name index.
        with _data().batch_writer(overwrite_by_pkeys=["PK", "SK"]) as batch:
            for form in forms:
                batch.put_item(
                    Item={
                        "PK": ek.entity_pk(tenant_id, entity_id),
                        "SK": f"{RPROFILE}NAME#{h(form)}",
                        "item_type": "resolution_profile",
                        "kind": "name",
                        "value": form,
                    }
                )
        with _control().batch_writer(overwrite_by_pkeys=["PK", "SK"]) as batch:
            for form in forms:
                batch.put_item(
                    Item={
                        "PK": ek.tenant_pk(tenant_id),
                        "SK": f"{PERSONNAME}{entity_type_id}#{h(form)}#{entity_id}",
                        "item_type": "person_name",
                        "entity_id": entity_id,
                        "name_form": form,
                    }
                )

    def add_profile(
        self,
        tenant_id: str,
        entity_id: str,
        *,
        affiliation: str = "",
        identity_keys: set[str] | frozenset[str] = frozenset(),
        asset_id: str = "",
        observed_at: str = "",
        asset_count: int = 1,
    ) -> None:
        pk = ek.entity_pk(tenant_id, entity_id)
        seen = observed_at or _now()
        updates: list[tuple[str, str, str]] = []
        norm = normalise_name(affiliation)
        if norm:
            updates.append((f"{RPROFILE}AFF#{h(norm)}", "affiliation", affiliation.strip()))
        for key in sorted(identity_keys):
            updates.append((f"{RPROFILE}WEB#{h(key)}", "identity", key))
        if asset_id:
            updates.append((f"{RPROFILE}ASSET#{asset_id}", "asset", asset_id))
        for sk, kind, value in updates:
            _data().update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression=(
                    "SET kind = :k, #v = if_not_exists(#v, :v), first_seen = "
                    "if_not_exists(first_seen, :t), last_seen = :t, item_type = :it "
                    "ADD #c :one"
                ),
                ExpressionAttributeNames={"#v": "value", "#c": "count"},
                ExpressionAttributeValues={
                    ":k": kind,
                    ":v": value,
                    ":t": seen,
                    ":one": asset_count if kind == "asset" else (1 if kind == "affiliation" else 0),
                    ":it": "resolution_profile",
                },
            )

    def record(
        self,
        tenant_id: str,
        entity_type_id: str,
        *,
        entity_id: str,
        observation: dict[str, Any],
        decision: dict[str, Any],
    ) -> None:
        """Write one resolved observation and everything it adds to its person."""
        asset_id = str(observation["asset_id"])
        handle = str(observation["handle"])
        seg = handle_segment(handle)
        names = [observation["name"], *(observation.get("aliases") or [])]
        now = _now()
        _data().put_item(
            Item={
                "PK": ek.entity_pk(tenant_id, entity_id),
                "SK": f"{OBSOF}{asset_id}#{seg}",
                "item_type": "person_observation_member",
                "asset_id": asset_id,
                "handle": handle,
                "name": observation["name"],
                "affiliation": observation.get("affiliation") or "",
                "start_time": observation.get("start_time") or "",
                "end_time": observation.get("end_time") or "",
                "rule": decision.get("rule") or "",
                "recorded_at": now,
            }
        )
        self.add_profile(
            tenant_id,
            entity_id,
            affiliation=str(observation.get("affiliation") or ""),
            identity_keys=set(observation.get("identity_keys") or ()),
            asset_id=asset_id,
            observed_at=now,
        )
        self.index_names(tenant_id, entity_type_id, entity_id, names)
        _data().put_item(
            Item={
                "PK": ek.asset_pk(tenant_id, asset_id),
                "SK": f"{OBS}{entity_type_id}#{seg}",
                "item_type": "person_observation",
                "entity_type_id": entity_type_id,
                "asset_id": asset_id,
                "handle": handle,
                "entity_id": entity_id,
                "name": observation["name"],
                "aliases": list(observation.get("aliases") or []),
                "affiliation": observation.get("affiliation") or "",
                "role": observation.get("role") or "",
                "identity_keys": sorted(observation.get("identity_keys") or ()),
                "start_time": observation.get("start_time") or "",
                "end_time": observation.get("end_time") or "",
                "run_id": observation.get("run_id") or "",
                "outcome": decision.get("outcome") or "",
                "rule": decision.get("rule") or "",
                "candidates": list(decision.get("candidates") or []),
                "decided_at": now,
            }
        )

    def add_duplicate_candidates(
        self, tenant_id: str, entity_id: str, others: list[str], *, reason: str
    ) -> None:
        now = _now()
        with _data().batch_writer(overwrite_by_pkeys=["PK", "SK"]) as batch:
            for other in others:
                if other == entity_id:
                    continue
                for a, b in ((entity_id, other), (other, entity_id)):
                    batch.put_item(
                        Item={
                            "PK": ek.entity_pk(tenant_id, a),
                            "SK": f"{DUPCAND}{b}",
                            "item_type": "duplicate_candidate",
                            "other_entity_id": b,
                            "reason": reason,
                            "recorded_at": now,
                        }
                    )

    def clear_duplicate_pair(self, tenant_id: str, a: str, b: str) -> None:
        for x, y in ((a, b), (b, a)):
            _data().delete_item(Key={"PK": ek.entity_pk(tenant_id, x), "SK": f"{DUPCAND}{y}"})

    def backfill(
        self,
        tenant_id: str,
        entity_type_id: str,
        entity: dict[str, Any],
        *,
        linked_assets: Iterable[str] = (),
    ) -> None:
        """Index a person that predates resolution: its names and a profile from CORE.

        Called for a live person the search projection found and the name index does not
        hold. The profile gets the stored affiliation, the encyclopedia keys of its web
        sources, the asset of its voice id, and *linked_assets* (the assets that link to
        the person), so the decision table sees what the old rules saw. Without the linked
        assets a person only mentioned in a programme had no asset, and re-running that
        programme created a second person of the same name beside it.
        """
        entity_id = str(entity.get("entity_id") or entity.get("entityId") or "")
        if not entity_id:
            return
        names = [str(entity.get("name") or ""), *(entity.get("aliases") or [])]
        metadata = _flat(entity.get("metadata") or {})
        voice = str(
            (entity.get("external_ids") or entity.get("externalIds") or {}).get("medialake:voice")
            or ""
        )
        observed_at = str(entity.get("created_at") or entity.get("createdAt") or "")
        voice_asset = voice.split(":", 1)[0] if ":" in voice else ""
        self.add_profile(
            tenant_id,
            entity_id,
            affiliation=str(metadata.get("affiliation") or ""),
            identity_keys=encyclopedia_keys(metadata.get("webSources"), names),
            asset_id=voice_asset,
            observed_at=observed_at,
        )
        for asset_id in sorted(set(linked_assets) - {voice_asset, ""}):
            self.add_profile(tenant_id, entity_id, asset_id=asset_id, observed_at=observed_at)
        self.index_names(tenant_id, entity_type_id, entity_id, names)

    def affiliations(self, tenant_id: str, entity_id: str) -> list[dict[str, Any]]:
        """Every affiliation in the profile with first/last seen and count."""
        rows = _query_all(
            _data(),
            KeyConditionExpression=Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(f"{RPROFILE}AFF#"),
            ConsistentRead=True,
        )
        out = [
            {
                "name": str(r.get("value") or ""),
                "first_seen": str(r.get("first_seen") or ""),
                "last_seen": str(r.get("last_seen") or ""),
                "count": int(r.get("count") or 0),
            }
            for r in rows
        ]
        return sorted(out, key=lambda a: (a["last_seen"], a["first_seen"]), reverse=True)

    def membership(
        self, tenant_id: str, entity_id: str, asset_id: str, handle: str
    ) -> dict[str, Any] | None:
        return (
            _data()
            .get_item(
                Key={
                    "PK": ek.entity_pk(tenant_id, entity_id),
                    "SK": f"{OBSOF}{asset_id}#{handle_segment(handle)}",
                },
                ConsistentRead=True,
            )
            .get("Item")
        )

    def other_membership_in_asset(
        self, tenant_id: str, entity_id: str, asset_id: str, *, exclude: set[str]
    ) -> bool:
        """Whether *entity_id* has an observation in *asset_id* besides the *exclude* handles."""
        rows = _query_all(
            _data(),
            KeyConditionExpression=Key("PK").eq(ek.entity_pk(tenant_id, entity_id))
            & Key("SK").begins_with(f"{OBSOF}{asset_id}#"),
            ConsistentRead=True,
        )
        return any(str(r.get("handle") or "") not in exclude for r in rows)

    def move_observation(
        self,
        tenant_id: str,
        entity_type_id: str,
        *,
        asset_id: str,
        handle: str,
        source: str,
        target: str,
    ) -> bool:
        """Move one observation's membership to *target* and re-point it."""
        row = self.membership(tenant_id, source, asset_id, handle)
        if row is None:
            return False
        _data().put_item(
            Item={
                **row,
                "PK": ek.entity_pk(tenant_id, target),
                "rule": "moved",
                "moved_from": source,
            }
        )
        _data().delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
        _data().update_item(
            Key={
                "PK": ek.asset_pk(tenant_id, asset_id),
                "SK": f"{OBS}{entity_type_id}#{handle_segment(handle)}",
            },
            UpdateExpression="SET entity_id = :t, #r = :m, moved_from = :s",
            ExpressionAttributeNames={"#r": "rule"},
            ExpressionAttributeValues={":t": target, ":m": "moved", ":s": source},
        )
        return True

    def rebuild(self, tenant_id: str, entity_type_id: str, entity_id: str) -> int:
        """Rebuild a person's profile and name rows from its observations.

        The profile is a fold of the observations, so dropping it and folding again is
        exact. Returns the number of observations folded.
        """
        pk = ek.entity_pk(tenant_id, entity_id)
        for row in _query_all(
            _data(),
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with(RPROFILE),
            ConsistentRead=True,
        ):
            if row.get("kind") == "name":
                _control().delete_item(
                    Key={
                        "PK": ek.tenant_pk(tenant_id),
                        "SK": f"{PERSONNAME}{entity_type_id}#{h(str(row.get('value') or ''))}"
                        f"#{entity_id}",
                    }
                )
            _data().delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
        members = _query_all(
            _data(),
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with(OBSOF),
            ConsistentRead=True,
        )
        # Oldest first: the fold keeps the first first_seen and writes last_seen each time.
        members.sort(key=lambda m: str(m.get("recorded_at") or ""))
        for member in members:
            asset_id = str(member.get("asset_id") or "")
            handle = str(member.get("handle") or "")
            obs = self.get_observation(tenant_id, asset_id, entity_type_id, handle) or {}
            self.add_profile(
                tenant_id,
                entity_id,
                affiliation=str(member.get("affiliation") or ""),
                identity_keys=set(obs.get("identity_keys") or ()),
                asset_id=asset_id,
                observed_at=str(member.get("recorded_at") or ""),
            )
            self.index_names(
                tenant_id,
                entity_type_id,
                entity_id,
                [str(member.get("name") or ""), *(obs.get("aliases") or [])],
            )
        return len(members)

    # ------------------------------------------------------------------
    # Merge
    # ------------------------------------------------------------------

    def move_to_survivor(
        self, tenant_id: str, entity_type_id: str, *, loser: str, survivor: str
    ) -> int:
        """Move a merged person's membership, profile, names and pairs to the survivor."""
        moved = 0
        loser_pk = ek.entity_pk(tenant_id, loser)
        rows = _query_all(
            _data(),
            KeyConditionExpression=Key("PK").eq(loser_pk),
            ConsistentRead=True,
        )
        names: set[str] = set()
        for row in rows:
            sk = str(row["SK"])
            if sk.startswith(OBSOF):
                _data().put_item(Item={**row, "PK": ek.entity_pk(tenant_id, survivor)})
                _data().update_item(
                    Key={
                        "PK": ek.asset_pk(tenant_id, str(row["asset_id"])),
                        "SK": f"{OBS}{entity_type_id}#{handle_segment(str(row['handle']))}",
                    },
                    UpdateExpression="SET entity_id = :s, merged_from = :l",
                    ExpressionAttributeValues={":s": survivor, ":l": loser},
                )
                names.add(str(row.get("name") or ""))
            elif sk.startswith(RPROFILE):
                kind = str(row.get("kind") or "")
                value = str(row.get("value") or "")
                if kind == "name":
                    names.add(value)
                    _control().delete_item(
                        Key={
                            "PK": ek.tenant_pk(tenant_id),
                            "SK": f"{PERSONNAME}{entity_type_id}#{h(value)}#{loser}",
                        }
                    )
                    _data().delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
                    continue
                self.add_profile(
                    tenant_id,
                    survivor,
                    affiliation=value if kind == "affiliation" else "",
                    identity_keys={value} if kind == "identity" else set(),
                    asset_id=value if kind == "asset" else "",
                    observed_at=str(row.get("last_seen") or ""),
                    asset_count=int(row.get("count") or 1),
                )
            elif sk.startswith(DUPCAND):
                other = str(row.get("other_entity_id") or "")
                self.clear_duplicate_pair(tenant_id, loser, other)
                if other != survivor:
                    self.add_duplicate_candidates(
                        tenant_id, survivor, [other], reason=str(row.get("reason") or "")
                    )
                continue
            else:
                continue
            _data().delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
            moved += 1
        self.index_names(tenant_id, entity_type_id, survivor, sorted(n for n in names if n))
        return moved


__all__ = [
    "PersonResolutionRepository",
    "ResolveBusyError",
    "h",
    "handle_segment",
    "name_forms",
]

"""The display names of a tenant's people, for naming who made a link.

## Why the entity service resolves these itself

A relationship row says who made the link. For a pipeline or an agent the name travels on
the link's provenance stamp (``nameAtWrite``). For a person it does not: a stamp carries
the person's id only, so a name has to be looked up when the row is read.

The page used to do that lookup, through the users list. That list needs ``users:list``,
which administrators hold and an ordinary reader does not, so every viewer and editor saw
"A person" where an administrator saw a name (observed on a test deployment). Being able
to read an entity page says nothing about the authority to enumerate a tenant, and it
should not have to. This is the same shape as comment authors on assets, and it is solved
the same way: the owning service reads the directory on its own identity
(``shared_utilities.directory``; the ``entity-service`` ceiling carries ``users:list``)
and hands the reader only the names of the people the page is already telling them about.

## What this never does

- It never fails a read. ``list_tenant_users`` degrades to an empty list, so a row whose
  author cannot be named keeps an empty ``name`` and the page falls back as before.
- It never returns the directory. Callers ask for specific ids and get those names.
- It never crosses tenants: the lookup is keyed by, and signed for, the caller's tenant.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.directory import list_tenant_users

logger = Logger(child=True)

#: The X-Source-Service identity the authorizer maps to the entity-service ceiling.
SOURCE_SERVICE = "entity-service"

#: How long one warm container reuses a tenant's names. Short on purpose: a renamed or
#: newly invited person shows within a minute, and a page that opens several relationship
#: sections at once costs one directory read rather than one per section.
CACHE_TTL_SECONDS = 60.0

#: tenant id -> (monotonic time read, {user id: display name}).
_cache: dict[str, tuple[float, dict[str, str]]] = {}


def _display_name(user: dict[str, Any]) -> str:
    """Given and family name, else the email. Never the id: an id is not a name."""
    name = f"{user.get('givenName') or ''} {user.get('familyName') or ''}".strip()
    return name or str(user.get("email") or "")


def _tenant_names(tenant_id: str) -> dict[str, str]:
    now = time.monotonic()
    cached = _cache.get(tenant_id)
    if cached and now - cached[0] < CACHE_TTL_SECONDS:
        return cached[1]
    names = {
        str(user["userId"]): _display_name(user)
        for user in list_tenant_users(tenant_id, source_service=SOURCE_SERVICE)
    }
    # An empty answer is not cached: it is what an unreachable directory looks like, and
    # caching it would hide every name for a minute after one failed call.
    if names:
        _cache[tenant_id] = (now, names)
    return names


def names_of(tenant_id: str, user_ids: Iterable[str]) -> dict[str, str]:
    """``{user id: display name}`` for the ids the directory can name. Never raises."""
    wanted = {user_id for user_id in user_ids if user_id}
    if not tenant_id or not wanted:
        return {}
    try:
        names = _tenant_names(tenant_id)
    except Exception as error:  # noqa: BLE001 - naming a person must not fail a read
        logger.warning("People directory read failed", extra={"error": str(error)})
        return {}
    return {user_id: names[user_id] for user_id in wanted if names.get(user_id)}

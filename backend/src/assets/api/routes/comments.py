"""Asset comment routes.

Ad-hoc discussion comments on an asset OR on an asset segment of it — distinct
from review annotations. The route is addressed by the OWNING asset; the
``subject`` (a platform ref) says which thread: the whole asset (default) or a
segment. ``GET …/comments`` returns the asset's whole thread — every subject on
it, chronological — or one subject's thread with ``?subject=<refKey>``. These
delegate to the subject-agnostic comment engine (``shared_utilities.comments``)
via the asset ``SubjectAdapter``; all the threading/mention/cap/tombstone rules
and the event + realtime side effects live in the shared service.

Authorization: the custom authorizer gates these routes on
``assets.comments:{read,write}`` (route→permission map). Delete-by-non-author
additionally requires ``assets.comments:moderate``, checked here.
"""

from __future__ import annotations

import time
from typing import Any

from comments_adapter import AssetSubjectAdapter
from handler import app, tracer

from models import CreateCommentRequest, UpdateCommentRequest
from shared_utilities import (
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.comments import CommentService, MentionTarget
from shared_utilities.directory import list_tenant_users
from shared_utilities.event_constants import EventSources
from shared_utilities.exceptions import ValidationError
from shared_utilities.refs import REGION_SCALE, RefError, owning_asset_id, parse_ref, ref_key

_MODERATE_SCOPE = "assets.comments:moderate"
_SOURCE_SERVICE = "AssetsService"

#: Short-lived cache of the tenant user directory, keyed by tenant.
#:
#: Resolving author display names and re-validating mentions both need this list.
#: Without a cache a single ``POST`` made TWO SigV4 round-trips to the Users
#: service (once in the mention validator, once to build the response DTO), which
#: is latency on the write path for one name lookup. The TTL is deliberately
#: short: a display name that is at most a minute stale is harmless, while the
#: bound keeps a warm Lambda from serving indefinitely old data.
#:
#: Keyed by tenant so one tenant's directory can never be served to another.
_USER_INDEX_TTL_SECONDS = 60
_user_index_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _tenant_user_index(tenant_id: str) -> dict[str, dict[str, Any]]:
    """Tenant users keyed by userId, cached briefly per tenant (see above)."""
    now = time.monotonic()
    cached = _user_index_cache.get(tenant_id)
    if cached is not None and (now - cached[0]) < _USER_INDEX_TTL_SECONDS:
        return cached[1]
    index = {
        u["userId"]: u
        for u in list_tenant_users(tenant_id, source_service=_SOURCE_SERVICE)
        if u.get("userId")
    }
    # Only cache a non-empty result: an empty list usually means the directory was
    # unreachable, and caching that would extend a transient failure into a minute
    # of unresolved names and unvalidated mentions.
    if index:
        _user_index_cache[tenant_id] = (now, index)
    return index


def _display_name(user: dict[str, Any] | None) -> str:
    """Friendly label: "Given Family" → email → "" (caller falls back to the id)."""
    if not user:
        return ""
    name = f"{user.get('givenName', '')} {user.get('familyName', '')}".strip()
    return name or user.get("email", "") or ""


def _validate_mentions(tenant_id: str, mentions: list[MentionTarget]) -> list[MentionTarget]:
    """Keep only mentions that resolve to real same-tenant principals.

    Validates ``user`` targets against the tenant user directory; unknown users
    are dropped (never persisted or notified). ``team`` targets pass through —
    the notification fan-out resolves and validates teams when it expands them
    to members.
    """
    user_ids = set(_tenant_user_index(tenant_id).keys())
    if not user_ids:
        # Directory unavailable — don't silently drop everything; trust as-given
        # (the mention is still author-supplied and capped). Fan-out honors prefs.
        return mentions
    return [m for m in mentions if m.kind != "user" or m.id in user_ids]


_service = CommentService(
    AssetSubjectAdapter(),
    event_source=EventSources.ASSETS,
    mention_validator=_validate_mentions,
)


#: OTIO's own vocabulary inside an extent stays as written through the camelCase pass.
_PRESERVE = frozenset({"timeRange"})


def _subject_for(asset_id: str, raw: dict[str, Any] | None) -> dict[str, Any]:
    """The subject a request names, defaulting to the whole asset; must be ON this asset.

    The route is addressed by the owning asset, so a subject naming another asset is
    a contradiction, not a redirect — refused with 400.
    """
    if raw is None:
        return {"kind": "asset", "assetId": asset_id}
    try:
        ref = parse_ref(raw)
    except RefError as exc:
        raise ValidationError(f"Invalid subject: {exc}", field="subject") from None
    if owning_asset_id(ref) != asset_id:
        raise ValidationError(
            "The comment subject must be this asset or a segment of it", field="subject"
        )
    return raw


def _subject_from_key(asset_id: str, key: str) -> dict[str, Any]:
    """``?subject=<refKey>`` → the matching ref, which must be on this asset.

    Every extent kind is reconstructible from its canonical key: region coordinates are
    stored in millionths (``REGION_SCALE``) and the frame time in microseconds (``-``
    when absent). The final re-canonicalisation check refuses any key the parser would
    have written differently.
    """
    if key == f"ASSET#{asset_id}":
        return {"kind": "asset", "assetId": asset_id}
    prefix = f"ASEG#{asset_id}#"
    if not key.startswith(prefix):
        raise ValidationError("subject must name this asset or a segment of it", field="subject")
    rest = key[len(prefix) :].split("#")
    try:
        if rest[0] == "T" and len(rest) == 3:
            start_us, end_us = int(rest[1]), int(rest[2])
            extent = {
                "kind": "time_range",
                "timeRange": {
                    "start_time": {"value": start_us, "rate": 1_000_000},
                    "duration": {"value": end_us - start_us, "rate": 1_000_000},
                },
            }
        elif rest[0] == "P" and len(rest) == 2:
            extent = {"kind": "time_point", "time": {"value": int(rest[1]), "rate": 1_000_000}}
        elif rest[0] == "G" and len(rest) == 3:
            extent = {"kind": "page_range", "pageStart": int(rest[1]), "pageEnd": int(rest[2])}
        elif rest[0] == "R" and len(rest) == 6:
            x, y, w, h = (int(v) / REGION_SCALE for v in rest[1:5])
            extent = {"kind": "region", "box": {"x": x, "y": y, "width": w, "height": h}}
            if rest[5] != "-":
                extent["frameTime"] = {"value": int(rest[5]), "rate": 1_000_000}
        else:
            raise ValueError("unsupported")
    except ValueError:
        raise ValidationError(
            "subject key is not a time-range, time-point or page-range segment of this asset",
            field="subject",
        ) from None
    subject = {"kind": "asset_segment", "assetId": asset_id, "extent": extent}
    try:
        canonical = ref_key(parse_ref(subject))
    except RefError:
        canonical = None
    if canonical != key:
        raise ValidationError("subject key does not canonicalise", field="subject")
    return subject


def _dto(comment, users: dict[str, Any] | None = None) -> dict[str, Any]:
    """Serialize a Comment for the API boundary (camelCased by json_response).

    Adds ``authorDisplayName`` so the UI never has to render a raw user id. This
    is resolved SERVER-side on purpose: the client-side resolver depends on the
    admin-only ``users:list`` scope, so ordinary roles (Editors/Viewers) saw raw
    Cognito subs as the author label. Resolving here
    fixes it for every role and every subject type without widening permissions.

    Falls back to an empty string when the directory is unavailable; the client
    then shows its own fallback rather than a wrong name.
    """
    data = comment.model_dump(mode="json", by_alias=True, exclude_none=True)
    if users is not None:
        data["author_display_name"] = _display_name(users.get(comment.author.id))
    return data


@app.post("/assets/<asset_id>/comments")
@tracer.capture_method
def create_comment(asset_id: str) -> Any:
    ctx = get_current_context()
    body = parse_request_body(app, CreateCommentRequest)
    mentions = [MentionTarget(kind=m.kind, id=m.id) for m in body.mentions]
    comment = _service.create_comment(
        ctx,
        _subject_for(asset_id, body.subject),
        body=body.body,
        parent_comment_id=body.parent_comment_id,
        mentions=mentions,
        idempotency_key=body.idempotency_key,
        author_label=body.author_label,
    )
    return json_response(
        data=_dto(comment, _tenant_user_index(ctx.tenant_id)),
        status_code=201,
        preserve_keys=_PRESERVE,
    )


@app.get("/assets/<asset_id>/comments")
@tracer.capture_method
def list_comments(asset_id: str) -> Any:
    """The asset's whole thread, or one subject's with ``?subject=<refKey>``."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    subject_key = params.get("subject")
    if subject_key:
        comments = _service.list_comments(ctx, _subject_from_key(asset_id, subject_key))
    else:
        comments = _service.list_owner_comments(ctx, {"kind": "asset", "assetId": asset_id})
    # One directory read for the whole page, then a local lookup per comment.
    users = _tenant_user_index(ctx.tenant_id) if comments else {}
    items = [_dto(c, users) for c in comments]
    return paginated_response(items, page_size=len(items), preserve_keys=_PRESERVE)


@app.put("/assets/<asset_id>/comments/<comment_id>")
@tracer.capture_method
def update_comment(asset_id: str, comment_id: str) -> Any:
    ctx = get_current_context()
    body = parse_request_body(app, UpdateCommentRequest)
    comment = _service.edit_comment(
        ctx, _subject_for(asset_id, body.subject), comment_id, body=body.body
    )
    return json_response(
        data=_dto(comment, _tenant_user_index(ctx.tenant_id)), preserve_keys=_PRESERVE
    )


@app.delete("/assets/<asset_id>/comments/<comment_id>")
@tracer.capture_method
def delete_comment(asset_id: str, comment_id: str) -> Any:
    """Delete a comment; ``?subject=<refKey>`` names the thread (default: the asset)."""
    ctx = get_current_context()
    can_moderate = ctx.has_permission(_MODERATE_SCOPE)
    params = app.current_event.query_string_parameters or {}
    subject_key = params.get("subject")
    subject = (
        _subject_from_key(asset_id, subject_key)
        if subject_key
        else {"kind": "asset", "assetId": asset_id}
    )
    _service.delete_comment(ctx, subject, comment_id, can_moderate=can_moderate)
    return no_content_response()

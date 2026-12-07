"""Pure decision logic for the AgentInterruptOpened → notification bridge.

This module holds the *policy* for turning an ``AgentInterruptOpened`` event
into approver notifications. It is pure: no
``boto3``, no network, no clock — the caller resolves the recipients (expanding
approver teams best-effort) and this function decides whether and whom to
notify, caps the list, and builds the tokenless interrupt link.

Rules encoded here:

* Only a *task* or *external* root run (children included) is
  notified; a chat-rooted interrupt notifies nobody (it shows in the chat).
* At most 50 recipients; above 50 the extra are dropped and
  ``notify_truncated`` is set. Order is first-seen; duplicates are removed.
* A *relayed* interrupt (``relayed_from`` present) is never
  notified again; the child's interrupt already was.
* The only link is ``{uiBaseUrl}/interrupts/{interruptId}`` and it
  carries no token or query string.

The best-effort team-member lookup is impure and lives in the handler.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: Root run kinds whose interrupts are notified. The rule is on the
#: ROOT run: a child of a task or external run is notified, a child of a chat
#: run is not, so the event's ``root_run_kind`` decides, never ``run_kind``.
NOTIFIABLE_RUN_KINDS = frozenset({"task", "external"})

#: The approver fan-out cap.
MAX_RECIPIENTS = 50


@dataclass
class InterruptNotificationPlan:
    """The decision for one ``AgentInterruptOpened`` event."""

    should_notify: bool = False
    recipients: list[str] = field(default_factory=list)
    notify_truncated: bool = False
    action_url: str = ""
    #: Why nothing is notified, for logging (empty when ``should_notify``).
    skip_reason: str = ""


def _dedupe_cap(user_ids: list[str]) -> tuple[list[str], bool]:
    """De-duplicate (first-seen order) and cap at :data:`MAX_RECIPIENTS`."""
    seen: set[str] = set()
    ordered: list[str] = []
    for uid in user_ids:
        if uid and uid not in seen:
            seen.add(uid)
            ordered.append(uid)
    truncated = len(ordered) > MAX_RECIPIENTS
    return ordered[:MAX_RECIPIENTS], truncated


def interrupt_link(ui_base_url: str, interrupt_id: str) -> str:
    """``{uiBaseUrl}/interrupts/{interruptId}`` — no token, no query."""
    return f"{ui_base_url.rstrip('/')}/interrupts/{interrupt_id}"


def is_notifiable_root(root_run_kind: str) -> bool:
    """True when the interrupt's root run is a task or external run."""
    return root_run_kind in NOTIFIABLE_RUN_KINDS


def build_interrupt_plan(
    detail: dict[str, Any],
    *,
    resolved_recipients: list[str],
    ui_base_url: str,
) -> InterruptNotificationPlan:
    """Decide the notification plan for one interrupt event.

    ``resolved_recipients`` is the caller-resolved recipient list — the named
    approver user, or the members the caller expanded from the approver teams
    (best-effort). This function applies the policy only.
    """
    # A relayed copy was already notified via the child's interrupt.
    if detail.get("relayed_from"):
        return InterruptNotificationPlan(skip_reason="relayed")

    # Chat-rooted interrupts show in the chat only. An event without
    # root_run_kind is not notified: guessing could page someone about a chat.
    root_kind = detail.get("root_run_kind") or ""
    if not is_notifiable_root(root_kind):
        return InterruptNotificationPlan(skip_reason=f"root_run_kind:{root_kind or 'missing'}")

    recipients, truncated = _dedupe_cap(resolved_recipients)
    if not recipients:
        return InterruptNotificationPlan(skip_reason="no_recipients")

    return InterruptNotificationPlan(
        should_notify=True,
        recipients=recipients,
        notify_truncated=truncated,
        action_url=interrupt_link(ui_base_url, detail.get("interrupt_id") or ""),
    )

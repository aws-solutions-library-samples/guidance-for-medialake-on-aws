"""The values a type's endpoint profile needs, written in the type definition.

A connector endpoint's policy is built from a small map of values (the audience a token
must name, the sender it must come from). Some of them are known only when the connector
exists (the endpoint's own address), and the rule that builds them belongs to the type
(a service account named after the connector), not to the platform. So the type's
``webhook`` block carries ``context``: a map of context field to a text template over a
closed list of facts::

    webhook:
      profile: some_profile
      context:
        audience: "{endpoint_url}"
        sender: "push-{connector_short_id}@{setting:projectId}.example"

The facts are ``{endpoint_url}``, ``{connector_short_id}``, ``{aws_account_id}``,
``{role_name}`` and ``{setting:<declared setting>}``. Anything else in braces is refused when
the type is read, not when a connector is made.

Pure: no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "CONTEXT_FACTS",
    "CONTEXT_FIELDS",
    "ContextError",
    "parse_profile_context",
    "render_profile_context",
]

#: The fields the webhooks service accepts in a profile context (``ProfileContext``).
CONTEXT_FIELDS = ("audience", "sender")
#: The facts a template may name, besides ``setting:<name>``.
CONTEXT_FACTS = ("endpoint_url", "connector_short_id", "aws_account_id", "role_name")

_SETTING_PREFIX = "setting:"
_MAX_TEMPLATE = 512
_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")


class ContextError(ValueError):
    """A context block the platform refuses, or one that cannot be rendered."""


def _check_template(where: str, text: Any, settings: frozenset[str]) -> None:
    if not isinstance(text, str) or not text or len(text) > _MAX_TEMPLATE:
        raise ContextError(f"{where} must be a text of 1 to {_MAX_TEMPLATE} characters")
    # A brace that is not a whole placeholder is a typo, never literal text.
    if _PLACEHOLDER.sub("", text).count("{") or _PLACEHOLDER.sub("", text).count("}"):
        raise ContextError(f"{where} has an unmatched brace")
    for name in _PLACEHOLDER.findall(text):
        if name in CONTEXT_FACTS:
            continue
        if name.startswith(_SETTING_PREFIX) and name[len(_SETTING_PREFIX) :] in settings:
            continue
        raise ContextError(
            f"{where} names {{{name}}}, which is not one of {list(CONTEXT_FACTS)} "
            f"or {_SETTING_PREFIX}<declared setting>"
        )


def parse_profile_context(raw: Any, setting_names: Sequence[str]) -> tuple[tuple[str, str], ...]:
    """The ``webhook.context`` map as ``(field, template)`` pairs, in field order.

    ``setting_names`` are the type's declared top-level settings: a ``{setting:x}``
    must name one of them.
    """
    if raw is None:
        return ()
    if not isinstance(raw, Mapping) or not raw:
        raise ContextError("webhook.context must be a map of field to text template")
    settings = frozenset(setting_names)
    pairs: list[tuple[str, str]] = []
    for field_name in raw:
        if field_name not in CONTEXT_FIELDS:
            raise ContextError(f"webhook.context may only have the fields {list(CONTEXT_FIELDS)}")
        _check_template(f"webhook.context.{field_name}", raw[field_name], settings)
        pairs.append((field_name, raw[field_name]))
    return tuple(sorted(pairs))


def _setting_text(settings: Mapping[str, Any], name: str) -> str:
    value = settings.get(name)
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ContextError(f"setting {name!r} is not set to a plain value")
    text = str(value)
    if not text:
        raise ContextError(f"setting {name!r} is empty")
    return text


def render_profile_context(declaration: Any, facts: Mapping[str, Any]) -> dict[str, str]:
    """The profile context of one connector: each field's template with the facts put in.

    ``facts`` holds the four facts of :data:`CONTEXT_FACTS` and ``settings``, the
    connector's own settings. A missing fact or setting raises :class:`ContextError`:
    a context with a hole in it would build a policy that matches the wrong sender.
    Nothing is rendered for a type that declares no context.
    """
    webhook = getattr(declaration, "webhook", None)
    pairs = getattr(webhook, "context", ()) if webhook is not None else ()
    settings = facts.get("settings")
    settings = settings if isinstance(settings, Mapping) else {}
    rendered: dict[str, str] = {}
    for field_name, template in pairs:

        def put(match: re.Match[str]) -> str:
            name = match.group(1)
            if name.startswith(_SETTING_PREFIX):
                return _setting_text(settings, name[len(_SETTING_PREFIX) :])
            value = facts.get(name)
            if not isinstance(value, str) or not value:
                raise ContextError(f"the fact {name!r} is missing")
            return value

        text = _PLACEHOLDER.sub(put, template)
        if len(text) > _MAX_TEMPLATE:
            raise ContextError(f"the rendered {field_name} is longer than {_MAX_TEMPLATE}")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
            raise ContextError(f"the rendered {field_name} has a control character")
        rendered[field_name] = text
    return rendered

"""Persistent cluster settings — the ``action.auto_create_index`` exclusions.

design.md 20.6. One setting today:

    action.auto_create_index: "-assets_*,-segments_*,-entities_*,-vectors_*,+*"

It is what makes a missing per-tenant content index STAY missing. Without it a write to
``assets_{t}`` before its reconciler has created it would auto-create an index with
dynamic mappings — every string analyzed as ``text``, so later ``term`` filters match
nothing — and a late write after a tenant's erasure would bring the deleted index back.
With it the write fails ``index_not_found`` and the indexer parks it (design.md 21.10).

Applied as the FIRST provisioning step, before the ISM policies, because every later step
and every runtime write depends on it, and PERSISTENT rather than transient so it survives
a full cluster restart. The write is skipped when the live persistent value already
matches, and the PUT's own response is read back, so a setting the cluster accepted but did
not record fails the deploy instead of being reported as applied.
"""

import json
import logging

from diffing import is_desired_subset

logger = logging.getLogger(__name__)

_SETTINGS_PATH = "/_cluster/settings"
#: ``flat_settings`` keeps the response keyed by the dotted name the payload declares,
#: instead of the nested tree OpenSearch returns by default.
_READ_PATH = f"{_SETTINGS_PATH}?include_defaults=true&flat_settings=true"
_WRITE_PATH = f"{_SETTINGS_PATH}?flat_settings=true"


def _flat(response: object, section: str) -> dict:
    """One section of a settings response, flattened to dotted keys.

    ``flat_settings=true`` is honoured by current engines, but a nested section is
    flattened here anyway: a silently nested response would otherwise read as "the
    setting is absent" and the provisioner would PUT on every deploy.
    """
    section_value = response.get(section) if isinstance(response, dict) else None
    if not isinstance(section_value, dict):
        return {}

    flattened: dict[str, object] = {}

    def walk(prefix: str, value: object) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                walk(f"{prefix}.{key}" if prefix else str(key), child)
        else:
            flattened[prefix] = value

    walk("", section_value)
    return flattened


def apply_cluster_settings(client, settings: dict) -> str:
    """Make ``settings`` the live PERSISTENT cluster settings.

    Args:
        client: An authenticated OpenSearch client.
        settings: Dotted setting names to values, e.g.
            ``{"action.auto_create_index": "-assets_*,...,+*"}``.

    Returns:
        ``"unchanged"`` when the live persistent values already match, else
        ``"updated"``.

    Raises:
        RuntimeError: when the PUT response does not carry the values it was given,
            which means the cluster took the request and recorded something else.
        Exception: any transport or application error from the client, so the deploy
            fails loudly (the provisioner's retry wrapper decides what is transient).
    """
    if not settings:
        return "unchanged"

    live = _flat(client.transport.perform_request("GET", _READ_PATH), "persistent")
    if is_desired_subset(settings, live):
        logger.info("Cluster settings already up to date — skipping write: %s", sorted(settings))
        return "unchanged"

    response = client.transport.perform_request(
        "PUT",
        _WRITE_PATH,
        body=json.dumps({"persistent": settings}),
    )
    applied = _flat(response, "persistent")
    missing = {
        name: value
        for name, value in settings.items()
        if name not in applied or not is_desired_subset(value, applied[name])
    }
    if missing:
        raise RuntimeError(
            "PUT _cluster/settings did not record "
            f"{sorted(missing)}: the response carried {applied or 'nothing'}. "
            "Without the auto_create_index exclusions a write to a missing per-tenant "
            "index would create a dynamic-mapped one (design.md 20.6)."
        )
    logger.info("Applied persistent cluster settings: %s", sorted(settings))
    return "updated"

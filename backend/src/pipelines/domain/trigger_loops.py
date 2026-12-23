"""Self-loop detection between a pipeline's triggers and the facts its body writes.

A pipeline that triggers on ``AssetMetadataUpdated`` for namespace ``X`` and whose
body writes namespace ``X`` on the subject asset restarts itself on every run — an
infinite loop with no error anywhere, only a bill. Same for a pipeline triggered by
a registered ``proxy/viewing`` representation that registers one.

Full static cycle detection across pipelines needs a ``produces`` declaration on
every node manifest, which does not exist yet. What CAN be decided
from one pipeline body alone is the self-loop, and that is what this module does:

* **listened facts** — read from the trigger nodes:
  ``asset-conditions-trigger`` conditions, ``metadata-trigger``, ``representation-registered-trigger``
  ``representation_types``, a ``service-event-trigger`` on the assets
  service whose ``event_types`` name a metadata or representation event, and a
  ``connector-ingest-trigger`` (or a ``connector-event-trigger`` on ingest events)
  with its ``connectors``.
* **written facts** — read from the body: ``update-asset-metadata``'s
  ``namespace`` / ``segmentsNamespace``, ``representation-register``'s
  ``addPurposes`` / ``outputPurposes``, and a ``start-connector-sync`` with
  ``mode: copy`` on its ``connector_id`` (a ``count`` sync only lists, so it
  ingests nothing and writes no fact).

A templated value (``{{...}}``) cannot be compared statically and is skipped; a
trigger with no filter listens to EVERY value of that fact, which loops with any
writer of that kind.

Pure Python — no AWS imports — so both the deploy worker and the validate route
run the same check.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from domain.trigger_provisioner import CONNECTOR_INGEST_EVENTS
from domain.validation import ValidationResult

#: Error code for a trigger/body self-loop.
SELF_LOOP_CODE = "PIPE_SELF_LOOP"

#: Fact kinds. A namespace fact is "metadata for this namespace reached production";
#: a purpose fact is "a representation with this purpose was registered".
FACT_NAMESPACE = "namespace"
FACT_PURPOSE = "purpose"
#: A connector fact is "this connector ingested an object" — what a copy sync causes.
FACT_CONNECTOR = "connector_sync"

#: Marker for "any value of this kind" (a filterless trigger).
ANY = "*"

#: Assets-domain events whose subscription is a fact listener.
_METADATA_EVENTS = frozenset({"AssetMetadataUpdated", "MetadataAliasUpdated"})
_REPRESENTATION_EVENTS = frozenset(
    {"RepresentationRegistered", "RepresentationSuperseded", "RepresentationReaffirmed"}
)

_ASSETS_SERVICE = "media-lake.assets"
_REVIEWS_SERVICE = "media-lake.reviews"

#: Connector events a copy sync causes: each ingested object fires them.
_CONNECTOR_INGEST_EVENTS = frozenset(CONNECTOR_INGEST_EVENTS)

#: The only sync mode that ingests; ``count`` lists the source and writes nothing.
_SYNC_WRITE_MODE = "copy"

#: Body nodes that open a review.
_REVIEW_NODES = frozenset({"human-review", "identity-review"})


@dataclass(frozen=True)
class Fact:
    kind: str
    value: str

    def overlaps(self, other: Fact) -> bool:
        if self.kind != other.kind:
            return False
        return ANY in (self.value, other.value) or self.value == other.value


@dataclass
class FactSet:
    """Facts attributed to the node that carries them, for the error message."""

    facts: dict[Fact, list[str]] = field(default_factory=dict)

    def add(self, fact: Fact, node_label: str) -> None:
        self.facts.setdefault(fact, []).append(node_label)

    def __bool__(self) -> bool:
        return bool(self.facts)


def _is_templated(value: str) -> bool:
    return "{{" in value


def _strings(value: Any) -> list[str]:
    """Normalise a config value to a list of concrete strings.

    Accepts a string (optionally comma-separated) or a list. Templated entries and
    non-strings are dropped: they cannot be compared at deploy time.
    """
    if isinstance(value, str):
        items: Iterable[Any] = value.split(",")
    elif isinstance(value, list | tuple):
        items = value
    else:
        return []
    out: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if text and not _is_templated(text):
            out.append(text)
    return out


def _node_label(node: Any) -> str:
    alias = getattr(node, "alias", None)
    instance_id = getattr(node, "instance_id", None) or ""
    node_type = getattr(node, "node_type", "")
    return f"'{alias or instance_id}' ({node_type})"


def _config(node: Any) -> dict[str, Any]:
    cfg = getattr(node, "configuration", None)
    return cfg if isinstance(cfg, dict) else {}


# ---------------------------------------------------------------------------
# Written facts
# ---------------------------------------------------------------------------


def written_facts(nodes: Iterable[Any]) -> FactSet:
    """Facts the pipeline body writes on its subject asset."""
    out = FactSet()
    for node in nodes:
        node_type = str(getattr(node, "node_type", ""))
        cfg = _config(node)
        label = _node_label(node)
        if node_type == "update-asset-metadata":
            for key in ("namespace", "segmentsNamespace"):
                for ns in _strings(cfg.get(key)):
                    out.add(Fact(FACT_NAMESPACE, ns), label)
        elif node_type == "representation-register":
            for key in ("addPurposes", "outputPurposes"):
                for purpose in _strings(cfg.get(key)):
                    out.add(Fact(FACT_PURPOSE, purpose), label)
        elif node_type == "start-connector-sync":
            if cfg.get("mode") != _SYNC_WRITE_MODE:
                continue
            for connector_id in _strings(cfg.get("connector_id")):
                out.add(Fact(FACT_CONNECTOR, connector_id), label)
    return out


# ---------------------------------------------------------------------------
# Listened facts
# ---------------------------------------------------------------------------


def _filter_values(detail_filter: Any, key: str) -> list[str] | None:
    """Concrete string values an EventBridge detail filter pins for ``key``.

    ``None`` means the key is unconstrained (matches any value). An empty list
    means the key IS constrained but with matchers this check cannot evaluate
    (``prefix``, ``anything-but`` …) — treated as unknowable, not as "any", so a
    narrowing filter never produces a false refusal.
    """
    if not isinstance(detail_filter, dict) or key not in detail_filter:
        return None
    raw = detail_filter.get(key)
    values = raw if isinstance(raw, list) else [raw]
    return [v for v in values if isinstance(v, str) and v]


def _add_connectors(out: FactSet, cfg: dict[str, Any], label: str) -> None:
    """A connector filter: its concrete ids, or ANY when the trigger has none.

    A filter whose every entry is templated is unknowable, not ANY, so it adds
    nothing rather than refusing every sync.
    """
    raw = cfg.get("connectors")
    connectors = _strings(raw)
    if connectors:
        for connector_id in connectors:
            out.add(Fact(FACT_CONNECTOR, connector_id), label)
    elif not raw:
        out.add(Fact(FACT_CONNECTOR, ANY), label)


def listened_facts(trigger_nodes: Iterable[Any]) -> FactSet:
    """Facts whose occurrence starts this pipeline."""
    out = FactSet()
    for node in trigger_nodes:
        node_type = str(getattr(node, "node_type", ""))
        cfg = _config(node)
        label = _node_label(node)

        if node_type == "asset-conditions-trigger":
            for cond in cfg.get("conditions") or []:
                if not isinstance(cond, dict):
                    continue
                if cond.get("kind") == "metadata":
                    for ns in _strings(cond.get("namespace")):
                        out.add(Fact(FACT_NAMESPACE, ns), label)
                elif cond.get("kind") == "representation":
                    purposes = _strings(cond.get("purposes"))
                    if purposes:
                        for purpose in purposes:
                            out.add(Fact(FACT_PURPOSE, purpose), label)
                    else:
                        out.add(Fact(FACT_PURPOSE, ANY), label)

        elif node_type == "metadata-trigger":
            # Fires on its namespace's production writes: a pipeline that writes the
            # namespace it watches is a loop, exactly as an asset-conditions metadata
            # condition is.
            for ns in _strings(cfg.get("namespace")):
                out.add(Fact(FACT_NAMESPACE, ns), label)

        elif node_type == "representation-registered-trigger":
            purposes = _strings(cfg.get("representation_types"))
            if purposes:
                for purpose in purposes:
                    out.add(Fact(FACT_PURPOSE, purpose), label)
            else:
                out.add(Fact(FACT_PURPOSE, ANY), label)

        elif node_type == "connector-ingest-trigger":
            # Every event this trigger can select is an ingest.
            _add_connectors(out, cfg, label)

        elif node_type == "connector-event-trigger":
            if set(_strings(cfg.get("event_types"))) & _CONNECTOR_INGEST_EVENTS:
                _add_connectors(out, cfg, label)

        elif node_type == "service-event-trigger":
            if str(cfg.get("service") or "") != _ASSETS_SERVICE:
                continue
            event_types = set(_strings(cfg.get("event_types")))
            detail_filter = cfg.get("detail_filter")
            if event_types & _METADATA_EVENTS:
                values = _filter_values(detail_filter, "namespace")
                if values is None:
                    out.add(Fact(FACT_NAMESPACE, ANY), label)
                else:
                    for ns in values:
                        out.add(Fact(FACT_NAMESPACE, ns), label)
            if event_types & _REPRESENTATION_EVENTS:
                values = _filter_values(detail_filter, "purposes")
                if values is None:
                    out.add(Fact(FACT_PURPOSE, ANY), label)
                else:
                    for purpose in values:
                        out.add(Fact(FACT_PURPOSE, purpose), label)
    return out


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------


def split_triggers(nodes: Iterable[Any]) -> tuple[list[Any], list[Any]]:
    """``(trigger_nodes, body_nodes)`` by category, for callers without a catalog."""
    triggers: list[Any] = []
    body: list[Any] = []
    for node in nodes:
        if str(getattr(node, "category", "")) == "trigger":
            triggers.append(node)
        else:
            body.append(node)
    return triggers, body


def find_self_loops(
    trigger_nodes: Iterable[Any], body_nodes: Iterable[Any]
) -> list[tuple[Fact, list[str], Fact, list[str]]]:
    """Every (listened fact, listeners, written fact, writers) pair that overlaps.

    The split is the caller's: the deploy worker reclassifies nodes the canvas saved
    with the wrong category once it has the catalog, and that corrected split is the
    one that must be checked.
    """
    listened = listened_facts(trigger_nodes)
    written = written_facts(body_nodes)
    if not listened or not written:
        return []
    loops = []
    for l_fact, listeners in listened.facts.items():
        for w_fact, writers in written.facts.items():
            if l_fact.overlaps(w_fact):
                loops.append((l_fact, listeners, w_fact, writers))
    return loops


_FACT_NOUNS = {FACT_NAMESPACE: "namespace", FACT_PURPOSE: "purpose", FACT_CONNECTOR: "connector"}


def _describe(fact: Fact) -> str:
    noun = _FACT_NOUNS[fact.kind]
    return f"any {noun}" if fact.value == ANY else f"{noun} '{fact.value}'"


def _loop_message(l_fact: Fact, listeners: list[str], w_fact: Fact, writers: list[str]) -> str:
    trigger = f"Trigger {', '.join(listeners)} starts this pipeline on {_describe(l_fact)}"
    if w_fact.kind == FACT_CONNECTOR:
        return (
            f"{trigger}, and node {', '.join(writers)} starts a copy sync of "
            f"{_describe(w_fact)}, whose ingests start it again — every run would start "
            "another. Trigger on a different connector, or sync a different one."
        )
    return (
        f"{trigger}, and node {', '.join(writers)} writes {_describe(w_fact)} on the "
        "same asset — every run would start another. Trigger on a different fact, or "
        "write a different namespace/purpose."
    )


def validate_no_self_loop(
    trigger_nodes: Iterable[Any], body_nodes: Iterable[Any]
) -> ValidationResult:
    """``PIPE_SELF_LOOP`` for each fact the pipeline both triggers on and writes."""
    result = ValidationResult()
    for loop in find_self_loops(trigger_nodes, body_nodes):
        result.add(SELF_LOOP_CODE, _loop_message(*loop))
    return result


# ---------------------------------------------------------------------------
# Self-review advice (Q28)
# ---------------------------------------------------------------------------

#: Warning code: a pipeline triggers on review events and opens reviews itself.
SELF_REVIEW_CODE = "PIPE_SELF_REVIEW"


def self_review_warnings(
    trigger_nodes: Iterable[Any], body_nodes: Iterable[Any]
) -> ValidationResult:
    """``PIPE_SELF_REVIEW`` when a review-event trigger meets a body that opens reviews.

    A WARNING by contract, never a refusal: the trigger worker drops review events
    whose review this same pipeline opened, so no loop runs, and the pipeline may
    still want other pipelines' reviews. One warning per pipeline.
    """
    listeners = [
        _node_label(node)
        for node in trigger_nodes
        if str(getattr(node, "node_type", "")) == "service-event-trigger"
        and str(_config(node).get("service") or "") == _REVIEWS_SERVICE
    ]
    reviewers = [
        _node_label(node)
        for node in body_nodes
        if str(getattr(node, "node_type", "")) in _REVIEW_NODES
    ]
    result = ValidationResult()
    if listeners and reviewers:
        result.add(
            SELF_REVIEW_CODE,
            f"Trigger {', '.join(listeners)} starts this pipeline on review events, and "
            f"node {', '.join(reviewers)} opens reviews: this pipeline's own reviews never "
            "start it. Only reviews opened elsewhere do.",
        )
    return result


# ---------------------------------------------------------------------------
# Governed-namespace advice (finding N3)
# ---------------------------------------------------------------------------

#: Warning code: a metadata condition waits on a namespace whose writes land as
#: candidates, so the condition holds only after promotion.
GOVERNED_NAMESPACE_CODE = "PIPE_GOVERNED_NAMESPACE"

#: Write modes under which a producer's write is a candidate, not production.
GOVERNED_WRITE_MODES = frozenset({"gated", "review"})


def listened_namespaces(trigger_nodes: Iterable[Any]) -> dict[str, list[str]]:
    """Concrete namespaces the triggers wait on, keyed to the nodes that name them."""
    out: dict[str, list[str]] = {}
    for fact, labels in listened_facts(trigger_nodes).facts.items():
        if fact.kind == FACT_NAMESPACE and fact.value != ANY:
            out.setdefault(fact.value, []).extend(labels)
    return out


def governed_namespace_warnings(
    trigger_nodes: Iterable[Any],
    write_mode_of: Callable[[str], str | None],
) -> ValidationResult:
    """``PIPE_GOVERNED_NAMESPACE`` for each listened namespace the tenant governs.

    ``write_mode_of`` answers ``direct`` / ``gated`` / ``review`` or ``None`` for
    "could not tell"; only a definite governed answer warns. The result's errors
    are WARNINGS by contract — callers surface them, never refuse on them.
    """
    result = ValidationResult()
    for namespace, labels in sorted(listened_namespaces(trigger_nodes).items()):
        mode = write_mode_of(namespace)
        if mode in GOVERNED_WRITE_MODES:
            result.add(
                GOVERNED_NAMESPACE_CODE,
                f"Trigger {', '.join(labels)} waits for namespace '{namespace}' to reach "
                f"production, but this tenant governs it (writeMode '{mode}'): producer "
                "writes land as candidates and the condition holds only once one is "
                "promoted. The pipeline will start on promotion, not on the write.",
            )
    return result

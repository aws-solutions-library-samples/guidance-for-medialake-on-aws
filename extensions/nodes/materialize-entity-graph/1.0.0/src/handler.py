"""Materialize Entity Graph node handler (1.17.0) — turn ONE analysis item into an
entity plus its typed edges, using endpoints another step already resolved; apply
a batch of outbox actions a live-hour pipeline decided (``mode: actions``); or
reconcile a whole asset with the items a run committed (``mode: reconcile``).

**What 1.17.0 adds** (item mode): main's 1.6.0 options on this line, with one
implementation each. ``edges[].supersededBy`` drops a planned edge the same item also
links with a stronger type (``edges_superseded``); ``root.onlyWhen`` and
``edges[].onlyWhen`` gate the root and each edge on the item (an item without a root
still writes its asset edges; ``edges_without_root``); ``root.matchWindow`` is read by
the same window matcher as ``root.matchOverlapping`` (1.9.0), keeps 1.6.0's guard that
a short item sharing a start time with a longer interview keys on
``{externalId}~{end}``, renames a reused root to this run's name, and moves the item's
earlier-window asset links through the same removal as ``replaceOverlapping``
(``edges_moved``). 1.6.0's ``contains-interview`` removal fix is the one 1.9.0 already
made (an asset-sourced link is removed from its target); its 120 s timeout is below this
line's 300 s.

**What 1.16.0 adds** (actions mode only): ``summarize_interview`` renames the interview
to its result's ``title`` (``summarize-live-interview`` 1.3.0, written from the whole
interview) when the current name is one the pipeline wrote (the request's subject or
boundary reason, or ``Interview``); the old name is kept as an alias and a name someone
edited stays. The result reports ``renamed``. Item and reconcile modes are 1.15.1's.

**What 1.15.1 fixes** (reconcile mode only): a participant link kept because this run
names the same person over the same window now carries this run's ``speakerId`` and
``nameSource``. The item mode treats a link with the same endpoints and window as
already there, so an earlier run's speaker id stayed on it, and the person's Voice
showed another speaker's turns. A kept link whose values differ is replaced.

**What 1.15.0 changes** (reconcile mode only): a ``describeTemplate`` part keeps its own
spaces, so " as {role}" no longer joins as "cardas"; an on-screen description a pipeline
wrote that starts with the template's first part is the template's earlier text and is
replaced when it differs; and an earlier participant kept because its speaker is unnamed
in this run is removed when the run names that person as another speaker of the asset.

**What 1.14.0 adds:** ``mode: reconcile`` (``reconcile.py``), run once after the item
Map. The item mode sees one item, so a re-run left the asset's earlier interviews over
windows no current interview has, appearances over moved or vanished windows, a
participant whose speaker is no longer in the interview, and every earlier on-screen
appearance. The reconcile pass archives the stale interviews, keeps each interview's
participants and the asset's appearances in step with the run, and describes on-screen
people who have no description. Item and actions modes are unchanged.

**What 1.13.0 adds** (item mode; a re-run that leaves a speaker unnamed):

* ``replaceUnplanned.keepUnclaimed`` — the metadata field that names a participant's
  slot (``speakerId``). An earlier pipeline-made link whose slot no link this run plans
  claims is kept, with its asset links: the run left that speaker unnamed, which is not
  evidence of a different person. On 1.12.0 a re-run whose lower-third read missed a
  co-anchor's name removed her from every interview on the asset. Only a run that names
  a different person for the slot (or an earlier link without a slot) still replaces it.
* ``replaceUnplanned.orphanWindowsOf`` — a relationship type from the asset to its roots
  (``contains-interview``). The asset's earlier pipeline-made link of the edge's type,
  to any target, whose window contains the item's window and is no active root's window
  is removed (reason ``orphan_window``): the appearance of an interview that shrank,
  left on a person this run did not name. A target this run links from the asset is
  left to ``replaceOverlapping``.

Every 1.12.0 configuration makes the same calls.

**What 1.12.0 fixes** (item mode; a re-run whose interview shrank or was split):

* ``replaceOverlapping.containedExceptWindowsOf`` also removes an earlier pipeline-made
  link whose window CONTAINS this link's window. A re-run that shrank an interview back
  (22:46-37:17 to 22:46-29:24, with 29:25-36:53 now a separate interview) kept the
  earlier, larger link: its overlap with the new window was below ``minOverlap`` and only
  a window inside the new one was removed, so the person kept an appearance no interview
  has. As for a contained window, a link whose window is another active root's is kept,
  and a link a person made is never removed.

Every 1.11.0 configuration makes the same calls, apart from the removed containing links.

**What 1.11.0 fixes and adds** (item mode; a re-run over an asset it already processed):

* The existing-link cache no longer mistakes a link this invocation queued for the whole
  list of an entity it never read. ``link`` used to seed the cache of both endpoints with
  just the new key, so after a moved ``contains-interview`` link was replaced the root's
  and each participant's relationship rows read as empty: the interview -> person links
  were re-posted, and ``replaceOverlapping`` found nothing to replace on exactly the
  re-runs it exists for (an interview whose window moved). Queued keys are now kept apart
  and added to what is read.
* ``replaceOverlapping.containedExceptWindowsOf`` — an earlier link whose window lies
  inside this link's window is removed too (an interview that grew over a neighbour the
  earlier run had as a separate one), unless that window is another active root's.
* ``edges[].replaceUnplanned`` — on a root-sourced edge, the root's earlier pipeline-made
  links to a target this run does not plan are removed, with that target's asset links
  over the item's window: a re-run that resolved a participant to a different person no
  longer leaves the old person in the interview beside the new one.

Every 1.10.0 configuration makes the same calls, apart from the corrected cache.

**What 1.10.0 adds** (item mode; a re-run that reuses an interview whose window moved):

* ``edges[].replaceOverlapping`` — an asset-sourced timed link replaces the asset's
  earlier link to the same target whose window overlaps its own (intersection over
  union, ``minOverlap`` default 0.6). Up to 1.9.0 the window was part of the link's
  identity, so every re-run that moved an interview's end added one more
  asset -> person ``has-participant`` link and kept the old one: a person's appearances
  multiplied with each re-run. Links this run plans itself are never removed.
* Rewrites of an existing root and ``describeTargetPath`` descriptions now carry the
  run's generation contributions, so the version holding a re-run's summary credits the
  summary prompt and model as a new entity's creation stamp does.
* ``edges[].targetUnverifiedWhenPath`` / ``targetUnverifiedMetadata`` — when the source
  object flags the target (a spelling the model normalised), the description write also
  sets that metadata (``nameReviewNote``), so replacing a description that held the
  spelling note keeps the review flag.

Every 1.9.0 configuration makes the same calls, apart from the forwarded contributions.

**What 1.9.0 adds** (item mode; a whole-asset run over an asset it already processed):

* An asset-sourced stale link is removed through its target entity. ``removeRelationship``
  proves membership in the addressed entity's own partition and an asset has none, so a
  removal addressed to the asset answered ``NOT_FOUND`` and the replacement was refused
  with ``SCHEMA-024``: every re-run whose interview window moved failed.
* ``root.matchOverlapping`` — when no root has the item's external id (a start-keyed id
  and a boundary that moved by 0.35 s), the asset's existing root whose link window
  overlaps the item's is taken instead of minting a second one over the same span.
* ``root.metadataNamespace`` now also rewrites an existing root found by external id or
  window, gated by ``root.rewriteWhen``, so a re-run gives an interview the summary it
  lacked.
* ``edges[].describeTargetPath`` — the edge's target gets the description its edge
  carries, under the live chain's rule (none yet, or a pipeline's; never a human edit).
  Up to 1.8.0 only an entity the run created was described.

Every 1.8.0 configuration produces the same calls, apart from the corrected removal.

**What 1.8.0 adds** (live): the generic action kinds ``upsert_entity``,
``update_entity_metadata``, ``set_links``, ``delete_links`` and ``summarize_story``
(``actions.py``). A generic metadata write names its namespace or fails
``MISSING_NAMESPACE``; it is skipped when the stored block's ``lastAnalysedAt`` is newer;
``delete_links`` looks the link up from its source; ``set_links`` with
``skipIfEitherDirection`` writes a pair once. Actions that name every endpoint need no
``assetId`` (the stories-only run passes ``null``). Everything else is 1.7.1's.

**What 1.7.0 adds:** the ``summarize_interview`` action (``actions.py``; pipeline-state). ``summarize-live-interview`` puts its ``result`` on the action;
this writes the interview's own-type block with the multi-sentence description
(``summaryStatus: summarized``) and the summary's generation contribution, and gives each
participant person the one sentence written for them, unless their description is a
human edit (a user's or an agent's). A skipped summary writes the metadata recording why.
The governed metadata write now forwards ``contributions``. Everything else is 1.6.0's.

**What 1.6.0 adds:** ``faultInjection`` (``faults.py``), off when empty. In ``mode: actions`` an entry
``{"point": "fail_action", "hourAssetId": ..., "kinds": [...], "actionIds": [...]}``
whose ``hourAssetId`` is this step's ``assetId`` refuses the matching actions with a 400
(``FAULT_INJECTED``) before any service call, reported per action like any permanent
failure, so the acknowledging step dead-letters them after its attempt limit while the
hour still finalizes. Actions that depend on one fail with it (424). Everything else is
1.5.0's.

**What 1.5.0 adds:** ``actions``, the batch as a value (normally
``{{nodes.decide.output.pending_actions}}``), read instead of ``itemPath`` when set. The
live hour stores its voiceprints between the step that decided the actions and this
one, and a step's ``itemPath`` can only reach its direct input, so the batch is wired
by reference. Everything else is 1.4.0's.

**What 1.4.0 adds**:

* ``root.mintKeyTemplate`` — the root is minted by key (``POST /entities`` with
  ``mintKey``), never searched: the service derives the id from the key and answers
  a repeat with the existing row. An existing root whose declared metadata moved
  (a live interview's status) is rewritten through the governed metadata write
  (``root.metadataNamespace``), which versions it.
* ``edges[].positionIdentity: "open"`` — the edge is an open-identity link, keyed on
  its start, ``sourceAssetId`` and ``hourAssetId``; its end and ``live`` flag are
  updated in place by the service. Without it every link is written closed, with
  start and end in its identity, exactly as before.
* ``mode: actions`` — the item is a list of outbox actions (``actions.py``):
  interview upserts and closes, participant and mention links, retractions,
  merges, archives, renames and voice evidence. Each action is idempotent by key and
  a permanent per-action error is reported, not raised.

**Where this sits.** ``collect-entities`` runs once before the fan-out and
resolves every entity the whole list refers to, emitting a lookup map. A
``map-items`` Map then runs THIS node once per item. So the only writes here are
the item's own root entity and the edges touching it — which is what makes
``write_scope: item_isolated`` a property of the design rather than a hopeful
label. Two things had to move for that to be true:

* the shared endpoints (people, topics, organisations, places) are created in the
  pre-pass, because entity search is eventually consistent and two concurrent
  iterations that both miss create two rows;
* the ASSET-level edges are created in the pre-pass too, because they are facts
  about the whole asset: a presenter in nine items would otherwise produce nine
  relationship rows for one edge.

**Entities first, then relationships.** The root is resolved before any edge is
touched, and the edges are planned in full before any of them is written. An edge
is only meaningful once both endpoints exist, and an entity that already exists
must be linked rather than created again — so "find or create the entity, then go
back and add the missing links" is the whole shape of this node, and of the
pre-pass that feeds it.

**Why it is idempotent by reading, not by hoping.** The Entity Service mints a
fresh ``rel-{uuid}`` for every link and enforces no uniqueness, so posting the
same edge twice creates a SECOND row and bumps both endpoints' counters again.
There is no 409 to catch. The only honest way to be re-runnable is therefore to
read the existing links first and skip the ones already present — one GET per
distinct source entity, cached for the invocation. The root itself is keyed on a
declared external id so a redrive finds it instead of creating a twin.

**Why a re-run may REPLACE a link (1.2.2).** The time anchors are part of a link's
identity, which is right for a many-to-many edge (one person in two interviews is
two links) and wrong for an edge whose type allows ONE link at an endpoint. When an
upstream re-run nudges an item's window (re-diarization moved an interview's end by
ten seconds), the new key matches nothing, the POST is a second
``contains-interview`` into the same interview, and the Entity Service refuses it
with SCHEMA-024 — so every re-run of a previously materialised asset failed. A
constrained endpoint that already holds a link of this type BETWEEN THE SAME TWO
ENTITIES is therefore the same fact at a new position: it is deleted and re-posted
with the new anchors. One held by a DIFFERENT entity is a real conflict and still
fails, naming both.

**How it writes (1.3.2).** Every create, link and unlink goes through the shared entity
batch client (``POST /v1/entities/batch``): the root is one batch, the edges another,
in request order (a stale link is removed before its replacement is added). The client
chunks at 100 operations, derives each ``batchId`` from the run id, this step and the
chunk index so a redrive of the same run replays instead of writing again (the service
keeps that for 24 hours), sends the run as provenance, and resubmits only operations the
service did not attempt. If any operation is rejected the node fails and the error lists
every operation (ref, operation, entity, status, code, cause).

**Why it names no domain.** Everything is declared: which field says the item is
worth materialising, how to build the root, and one entry per edge saying where
its two endpoints come from. The same code serves a bulletin's stories, or any
other partition, by changing a preset. Only the preset knows what an interview
is.

**What it deliberately does not do.** It never invents an endpoint. An edge whose
target is absent from the lookup is skipped and counted, because the graph
projection merges edges with ``MATCH (a) MATCH (b) MERGE (a)-[r]->(b)`` — a
missing endpoint is not an error there, it is a silent no-op, and silence is the
one outcome worth refusing.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
except ImportError:  # pragma: no cover - only outside Lambda
    from pathlib import Path

    _LAYER = Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    sys.path.insert(0, str(_LAYER))
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

import actions as _actions  # noqa: E402 — the source directory is the import root
import faults as _faults  # noqa: E402
import reconcile as _reconcile  # noqa: E402
from medialake_node_core.entity_batch import (  # noqa: E402
    EntityBatchClient,
    OperationOutcome,
    raise_for_outcomes,
)
from node_middleware import NodeTransientError  # noqa: E402
from node_middleware.provenance import produced_by  # noqa: E402

logger = logging.getLogger(__name__)

JOURNAL_MATERIALIZED = "MATERIALIZE_ENTITY_GRAPH_MATERIALIZED"
JOURNAL_SKIPPED = "MATERIALIZE_ENTITY_GRAPH_SKIPPED"
JOURNAL_LINK_REPLACED = "MATERIALIZE_ENTITY_GRAPH_LINK_REPLACED"
JOURNAL_LINK_KEPT = "MATERIALIZE_ENTITY_GRAPH_LINK_KEPT"
JOURNAL_ACTIONS = "MATERIALIZE_ENTITY_GRAPH_ACTIONS_APPLIED"
JOURNAL_ROOT_MATCHED = "MATERIALIZE_ENTITY_GRAPH_ROOT_MATCHED"
JOURNAL_TARGET_DESCRIBED = "MATERIALIZE_ENTITY_GRAPH_TARGETS_DESCRIBED"

#: The open position identity: the edge metadata key and value, and the
#: two identity fields the service requires beside ``startTime``.
_POSITION_IDENTITY = "positionIdentity"
_OPEN = "open"
_OPEN_REQUIRED = ("sourceAssetId", "hourAssetId")

#: Default metadata namespace of a root whose status moves (interview-entity-type).
_DEFAULT_METADATA_NAMESPACE = "entity.interview"

#: Default ``policyRef`` recorded on the transitions an action makes (archive, merge,
#: voice evidence). A pipeline overrides it with ``policyRef``.
_DEFAULT_POLICY_REF = "pipeline:materialize-entity-graph"

#: The keys an edge endpoint may declare. A closed set, mirrored by
#: ``additionalProperties: false`` on the ``edges`` config schema, because an
#: unrecognised endpoint key is not a no-op worth tolerating: it produces no edge, no
#: finding and no error, so the graph is simply missing a link nobody asked after.
_SIDE_KEYS = frozenset({"root", "asset", "entityIdPath", "lookupKey", "namePath"})


def _entities_base_url() -> str:
    """Entity Service base URL — mirrors create-entity / collect-entities."""
    base = os.environ.get("ENTITY_SERVICE_URL", "") or os.environ.get("ASSET_SERVICE_URL", "")
    if not base:
        raise RuntimeError(
            "materialize-entity-graph requires ENTITY_SERVICE_URL or "
            "ASSET_SERVICE_URL in the environment."
        )
    return base.rstrip("/")


def _walk(data: Any, path: str | None) -> Any:
    """Dot-path walk through dicts AND lists; a numeric segment indexes.

    List indexing is what lets ``itemPath: 'items.0'`` address the single item a
    Map chunk carries: the middleware hands a processor
    ``{items, chunk_index, ...}`` regardless of chunk size.
    """
    if not path:
        return data
    node = data
    for part in path.split("."):
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, (list, tuple)) and part.isdigit():
            idx = int(part)
            node = node[idx] if idx < len(node) else None
        else:
            return None
        if node is None:
            return None
    return node


def _as_json(value: Any) -> Any:
    """Parse a value that may still be a verbatim JSON string.

    An LLM node returns the model answer as text, and a ``{{nodes.*}}`` reference
    can therefore deliver a string where a dict is expected. Parsing here beats
    failing on a shape nothing walked into.
    """
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text[0] not in "[{":
        return value
    import json as _json

    try:
        return _json.loads(text)
    except ValueError:
        return value


def _as_list(value: Any) -> list[Any]:
    """Normalise a resolved path to a list of source objects."""
    if value is None:
        return []
    if isinstance(value, list):
        return [v for v in value if v is not None]
    return [value]


def _render(template: str, source: dict[str, Any], extra: dict[str, str]) -> str:
    """Fill ``{field}`` placeholders from ``extra`` then from the source object.

    A placeholder that resolves to nothing empties the whole template rather than
    producing a half-built key: a partial external id collides with every other
    partial, which is worse than having none.
    """
    out = template
    for key, value in extra.items():
        out = out.replace("{" + key + "}", str(value))
    while "{" in out and "}" in out:
        start = out.index("{")
        if "}" not in out[start:]:
            break
        end = out.index("}", start)
        field = out[start + 1 : end]
        resolved = _walk(source, field)
        if resolved is None or str(resolved).strip() == "":
            return ""
        out = out[:start] + str(resolved).strip() + out[end + 1 :]
    return out.strip()


def _matches(item: dict[str, Any], condition: Any) -> bool:
    """Whether the item satisfies a declared ``onlyWhen`` gate.

    The gate exists because a partition covers everything: on real material only
    a third of the segments are interviews, the rest are studio links, monologues,
    clips and silence. Those must be walked past, not failed on — a Map runs the
    processor for every chunk, so refusing an item is normal control flow.
    """
    if not isinstance(condition, dict):
        return True
    value = _walk(item, condition.get("path") or None)
    allowed = condition.get("equals")
    if allowed is None:
        return value is not None
    if not isinstance(allowed, list):
        allowed = [allowed]
    return value in allowed


def _collect_metadata(
    spec: dict[str, Any],
    source: dict[str, Any] | None,
    *,
    item: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Static metadata merged with values read from the source object.

    Two path blocks, because an edge that declares ``each`` has TWO objects worth
    reading and only one of them was reachable:

    * ``metadataPaths`` resolve against ``source`` — the per-``each`` object (a
      participant, a mention). This is the original behaviour and is unchanged.
    * ``itemMetadataPaths`` resolve against ``item`` — the whole thing this
      invocation is materialising (the interview).

    Without the second block, a fact that belongs to the ITEM could not be put on an
    edge that iterates a list inside it. The interview's start and end are exactly
    that: the asset -> participant edge is "this person speaks in THIS interview", so
    the window is the interview's, not the participant's. Declaring it as a
    ``metadataPaths`` entry silently produced nothing — ``start_time`` is not a field
    of a participant — and a missing path is indistinguishable from a path whose value
    is absent, so the failure was invisible until the edges were read back.

    The alternative was copying the interview's window onto every participant upstream,
    which duplicates a per-interview fact onto N people and states it as though it were
    theirs. Reading it from where it lives keeps the model honest.

    ``metadataPaths`` is applied SECOND, so on a key collision the more specific
    (per-source) value wins over the item-level one.
    """
    metadata: dict[str, Any] = dict(spec.get("metadata") or {})
    if item is not None:
        for target, path in (spec.get("itemMetadataPaths") or {}).items():
            value = _walk(item, path)
            if value is not None and str(value).strip() != "":
                metadata[target] = value
    if source is None:
        return metadata
    for target, path in (spec.get("metadataPaths") or {}).items():
        value = _walk(source, path)
        if value is not None and str(value).strip() != "":
            metadata[target] = value
    return metadata


#: Rows per relationships page (the service's largest page).
_RELATIONSHIP_PAGE_SIZE = 500
#: Pages one filtered read may follow before it refuses to decide (1.17.2).
_RELATIONSHIP_MAX_PAGES = 50


class _Client:
    """Entity Service calls plus the existing-link cache that makes re-runs safe."""

    def __init__(
        self, ctx: NodeContext, *, page_size: int, produced_by_body: dict[str, Any] | None = None
    ) -> None:
        self._ctx = ctx
        self._base = _entities_base_url()
        self._page_size = page_size
        #: Provenance every create and link carries: this run and the contributions
        #: that reached it (the Entity Service verifies the run and stamps the record).
        self._produced_by = produced_by_body or None
        #: entity id -> {_link_key(...)} of the links this invocation queued (1.11.0). Kept
        #: apart from the read cache: seeding that cache with a queued key made an entity
        #: whose list was never read look read, with no rows.
        self._pending: dict[str, set[tuple[str, ...]]] = {}
        #: Reads only; writes are counted by the batch client (:attr:`requests`).
        self.calls = 0
        self._batch = EntityBatchClient(
            ctx.http,
            self._base,
            run=self._produced_by,
            step=str(getattr(ctx, "step_name", "") or getattr(ctx, "instance_id", "") or ""),
        )
        #: Queued removals and links, written together by :meth:`flush`.
        self._ops: list[dict[str, Any]] = []
        self._link_refs: list[str] = []
        #: Relationship ids removed by this invocation but still returned by a read.
        self._removed: set[str] = set()
        self._cardinality: dict[str, str] = {}
        #: (entity, type, counterpart, direction) -> the rows READ from the service.
        self._rows: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}

    # -- reads ----------------------------------------------------------------

    def _get(self, url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        self.calls += 1
        response = self._ctx.http.get(url, params=params or {})
        if not 200 <= response.status_code < 300:
            raise RuntimeError(
                f"materialize-entity-graph: GET {url} failed with status {response.status_code}."
            )
        return response.json() or {}

    def published_relationship_types(self) -> set[str]:
        """The relationship types this tenant can actually link with.

        Read BEFORE anything is written. A type the tenant has not imported is a
        404 on the link call, and discovering that mid-way leaves the item half
        built: the root and the earlier edges are already committed, the run
        fails, and the retry repeats exactly the same partial write. Measured on
        real material — one unimported type broke 7 of 8 interviews that way,
        each of them after creating the interview and four of its edges.

        It is a configuration fact, knowable up front for the price of one call,
        so the honest place to fail is before the first write.
        """
        payload = self._get(f"{self._base}/v1/entities/relationship-types")
        rows = (payload.get("data") or {}).get("items")
        if rows is None:
            rows = payload.get("data") or []
        self._cardinality = {
            str(r.get("id") or ""): str(r.get("cardinality") or "")
            for r in rows
            if isinstance(r, dict)
        }
        return {str(r.get("id") or "") for r in rows if isinstance(r, dict)}

    def cardinality(self, relationship_type: str) -> str:
        """The type's declared cardinality, or ``""`` when it was never read."""
        return self._cardinality.get(relationship_type, "")

    def find_by_external_id(
        self, *, entity_type_id: str, ext_key: str, ext_value: str
    ) -> dict[str, Any] | None:
        """Find the root by EXACT external id, or ``None``.

        Only the external id counts, never search rank and never the name. A root
        is a per-item record whose name is a rendered label, so two different
        items can legitimately render the same one; the external id is the only
        key that says "this is the same item".
        """
        if not (ext_key and ext_value):
            return None
        payload = self._get(
            f"{self._base}/v1/entities",
            {"q": ext_value, "type": entity_type_id, "pageSize": str(self._page_size)},
        )
        for candidate in (payload.get("data") or {}).get("items") or []:
            # 1.9.0: a root in Trash (or merged away) is not this item's root any more;
            # writing to it fails, and re-creating beats reviving it silently.
            if str(candidate.get("status") or "active") != "active":
                continue
            # 1.14.0: nor is one a reconcile pass archived (search hides it by default).
            if str(candidate.get("lifecycleState") or "active") in ("archived", "merged"):
                continue
            if str((candidate.get("externalIds") or {}).get(ext_key, "")) == ext_value:
                return candidate
        return None

    def _relationship_rows(
        self,
        entity_id: str,
        *,
        relationship_type: str | None = None,
        counterpart_id: str | None = None,
        direction: str | None = None,
    ) -> list[dict[str, Any]]:
        """The entity's relationship rows that match, every page, cached (1.17.2).

        ``GET /entities/{id}/relationships`` is paged and filtered in the service: a
        channel's organisation entity links to every interview it appears in, and
        reading all 1,718 of its links in one response answered 504 every time, so
        no routed run whose graph touched it could finish. A question about one link
        ("is this person already affiliated with this organisation?") now asks for
        that type and that counterpart only, and follows ``nextCursor`` to the end.

        The filters are applied here again, so a service that ignores one answers
        the same. A row this invocation removed is left out.
        """
        key = (entity_id, relationship_type or "", counterpart_id or "", direction or "")
        cached = self._rows.get(key)
        if cached is not None:
            return cached
        params: dict[str, str] = {"pageSize": str(_RELATIONSHIP_PAGE_SIZE)}
        if relationship_type:
            params["relationshipType"] = relationship_type
        if counterpart_id:
            params["counterpartId"] = counterpart_id
        if direction:
            params["direction"] = direction
        rows: list[dict[str, Any]] = []
        cursor = ""
        for _ in range(_RELATIONSHIP_MAX_PAGES):
            page = {**params, **({"cursor": cursor} if cursor else {})}
            data = (
                self._get(f"{self._base}/v1/entities/{entity_id}/relationships", page).get("data")
                or {}
            )
            for row in data.get("items") or []:
                if not isinstance(row, dict):
                    continue
                if str(row.get("relationshipId") or "") in self._removed:
                    continue
                if relationship_type and str(row.get("relationshipType") or "") != (
                    relationship_type
                ):
                    continue
                ends = (str(row.get("sourceId") or ""), str(row.get("targetId") or ""))
                if counterpart_id and counterpart_id not in ends:
                    continue
                if direction == "outgoing" and ends[0] != entity_id:
                    continue
                if direction == "incoming" and ends[1] != entity_id:
                    continue
                rows.append(row)
            cursor = str((data.get("pagination") or {}).get("nextCursor") or "")
            if not cursor:
                break
        else:
            raise RuntimeError(
                f"materialize-entity-graph: {entity_id}'s relationships did not end within "
                f"{_RELATIONSHIP_MAX_PAGES} pages; refusing to decide on a partial list."
            )
        self._rows[key] = rows
        return rows

    def existing_links(
        self, entity_id: str, *, relationship_type: str, counterpart_id: str
    ) -> set[tuple[str, ...]]:
        """The ``relationship_type`` links between ``entity_id`` and ``counterpart_id``.

        Either direction, keyed by :func:`_link_key`, which includes the time anchors:
        two interviews' asset -> person edges are two links (two windows), and must not
        hide each other. The links this invocation queued are added (1.11.0).
        """
        found = {
            _link_key(
                str(row.get("relationshipType") or ""),
                str(row.get("sourceId") or ""),
                str(row.get("targetId") or ""),
                row.get("metadata"),
            )
            for row in self._relationship_rows(
                entity_id, relationship_type=relationship_type, counterpart_id=counterpart_id
            )
        }
        return found | self._pending.get(entity_id, set())

    def core_version(self, entity_id: str) -> int:
        """The entity's current ``coreVersion`` (what an ``updateCore`` must name)."""
        payload = self._get(f"{self._base}/v1/entities/{entity_id}")
        version = (payload.get("data") or {}).get("coreVersion")
        return int(version) if isinstance(version, int) and version >= 1 else 1

    def rows_of_type(
        self,
        entity_id: str,
        relationship_type: str,
        *,
        counterpart_id: str | None = None,
        direction: str | None = None,
    ) -> list[dict[str, Any]]:
        """Relationship rows of one type on an entity, narrowed as the caller asks."""
        return list(
            self._relationship_rows(
                entity_id,
                relationship_type=relationship_type,
                counterpart_id=counterpart_id,
                direction=direction,
            )
        )

    def rows_all(self, entity_id: str, *, direction: str | None = None) -> list[dict[str, Any]]:
        """Every relationship row on an entity (1.14.0, reconcile), every page."""
        return list(self._relationship_rows(entity_id, direction=direction))

    def unlink(
        self,
        *,
        source_id: str,
        relationship_id: str,
        target_id: str,
        is_asset_source: bool = False,
    ) -> None:
        """Queue the removal of one link, addressed through an ENTITY endpoint.

        ``removeRelationship`` proves membership by reading the link in the addressed
        entity's own partition. An entity-sourced link is removed from its source. An
        asset-sourced link is removed from its TARGET (1.9.0): an asset id has no
        entity partition, so up to 1.8.0 the removal answered ``NOT_FOUND``, which
        flush treats as already gone, and the replacement that followed was refused
        with ``SCHEMA-024`` because the stale link was still there. That failed every
        re-run whose interview window had moved.

        The removal is written with the edges, before the replacement that follows it.
        The cached rows of both endpoints are dropped and the id is remembered as gone,
        so a later read in this invocation does not see the link again.
        """
        addressed = target_id if is_asset_source else source_id
        self._ops.append(
            {
                "ref": f"unlink-{len(self._ops)}",
                "type": "removeRelationship",
                "payload": {"entityId": addressed, "relationshipId": relationship_id},
            }
        )
        self._removed.add(relationship_id)
        for cached in [k for k in self._rows if k[0] in (source_id, target_id)]:
            del self._rows[cached]

    # -- writes ---------------------------------------------------------------

    def read_entity(self, entity_id: str) -> dict[str, Any]:
        """``GET /v1/entities/{id}`` — the stored entity, to compare its metadata (1.9.0)."""
        return self._get(f"{self._base}/v1/entities/{entity_id}").get("data") or {}

    def asset_links(self, asset_id: str, relationship_type: str) -> list[dict[str, Any]]:
        """The asset's whole-asset links of one type, every page (1.9.0).

        ``GET /v1/entities/assets/{assetId}/relationships`` groups the asset's links by
        type; each link carries the target ``entityId``, ``entityType``,
        ``entityStatus`` and the link's ``attributes`` (its window).
        """
        links: list[dict[str, Any]] = []
        cursor = ""
        while True:
            params = {"pageSize": "200", **({"cursor": cursor} if cursor else {})}
            data = (
                self._get(f"{self._base}/v1/entities/assets/{asset_id}/relationships", params).get(
                    "data"
                )
                or {}
            )
            for group in data.get("groups") or []:
                if isinstance(group, dict) and group.get("relationshipType") == relationship_type:
                    links.extend(row for row in group.get("links") or [] if isinstance(row, dict))
            cursor = str((data.get("pagination") or {}).get("nextCursor") or "")
            if not cursor:
                return links

    def create_entity(self, body: dict[str, Any]) -> dict[str, Any]:
        """Create one entity through the batch endpoint; returns ``{entityId, existed}``."""
        outcomes = self._batch.submit(
            [{"ref": "root", "type": "create", "payload": body}], phase="root"
        )
        result = outcomes[0].result
        return {"entityId": result.get("entityId"), "existed": bool(result.get("existed"))}

    def mint_entity(self, body: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Create by ``mintKey`` through the batch endpoint: ``(entity, created)``.

        A repeat converges on the existing row, which the batch reports as ``existed``;
        that entity is then read (``GET /v1/entities/{id}``) so the caller can compare
        its metadata. A first mint answers ``{entityId}`` and ``created=True``.
        """
        created = self.create_entity(body)
        entity_id = str(created.get("entityId") or "")
        if not created["existed"] or not entity_id:
            return {"entityId": entity_id}, True
        existing = self._get(f"{self._base}/v1/entities/{entity_id}").get("data") or {}
        return {**existing, "entityId": entity_id}, False

    def write_metadata(self, entity_id: str, namespace: str, value: dict[str, Any]) -> None:
        """PATCH /v1/entities/{id}/metadata — the system envelope (versioned replace)."""
        self.calls += 1
        response = self._ctx.http.patch(
            f"{self._base}/v1/entities/{entity_id}/metadata",
            json={
                "namespace": namespace,
                "value": value,
                "createdByRunId": str(getattr(self._ctx, "node_run_id", "") or ""),
                # 1.10.0: the contributions that reached this run (a re-run's summary
                # prompt), as a create carries them in producedBy. Without them the
                # version holding the summary credited no prompt or model.
                **({"contributions": self.contributions} if self.contributions else {}),
            },
        )
        if response.status_code >= 500 or response.status_code == 429:
            raise NodeTransientError(
                f"materialize-entity-graph: metadata write failed with status "
                f"{response.status_code}. {_detail(response)}".strip()
            )
        if not 200 <= response.status_code < 300:
            raise RuntimeError(
                f"materialize-entity-graph: metadata write on {entity_id} failed with "
                f"status {response.status_code}. {_detail(response)}".strip()
            )

    def rename(self, *, entity_id: str, name: str, expected_version: int) -> None:
        """Queue a rename, written first in the edge batch."""
        self._ops.insert(
            0,
            {
                "ref": "rename-root",
                "type": "updateCore",
                "payload": {
                    "entityId": entity_id,
                    "name": name,
                    "expectedVersion": expected_version,
                },
            },
        )

    def link(
        self,
        *,
        source_id: str,
        target_id: str,
        relationship_type: str,
        metadata: dict[str, Any],
        is_asset_source: bool,
    ) -> None:
        """Queue one typed link. The caller has already ruled out duplicates."""
        ref = f"link-{len(self._ops)}"
        if is_asset_source:
            operation, payload = "addAssetRelationship", {"assetId": source_id}
        else:
            operation, payload = "addRelationship", {"entityId": source_id}
        self._ops.append(
            {
                "ref": ref,
                "type": operation,
                "payload": {
                    **payload,
                    "relationshipType": relationship_type,
                    "targetEntityId": target_id,
                    "metadata": metadata,
                },
            }
        )
        self._link_refs.append(ref)
        key = _link_key(relationship_type, source_id, target_id, metadata)
        # Under BOTH endpoints: an asset-sourced edge is checked on its target. In
        # ``_pending``, not the read cache (1.11.0): an endpoint whose list was never
        # read must still be read, or its existing rows are invisible.
        self._pending.setdefault(source_id, set()).add(key)
        self._pending.setdefault(target_id, set()).add(key)

    def flush(self) -> list[OperationOutcome]:
        """Write every queued removal and link in order.

        A removal whose link is already gone (``NOT_FOUND``) is the state we wanted. Any
        other rejected or unattempted operation fails the node with the outcome table.
        """
        if not self._ops:
            return []
        # 1.17.0 (main's 1.6.0 order): a rename first, then every removal, then the
        # links, so an earlier window is gone before any replacement is written. Stable,
        # so each group keeps its queued order.
        rank = {"updateCore": 0, "removeRelationship": 1}
        self._ops.sort(key=lambda op: rank.get(str(op.get("type")), 2))
        outcomes = self._batch.submit_collect(self._ops, phase="edges")
        self._ops = []
        # 1.17.0 (main's 1.6.0): rejections that are all the service failing are retried
        # (EntityBatchRetryable, a transient error) instead of failing the step.
        raise_for_outcomes(
            outcomes,
            tolerated=lambda o: o.operation == "removeRelationship" and o.code == "NOT_FOUND",
        )
        return outcomes

    @property
    def contributions(self) -> list[dict[str, Any]]:
        """The generation contributions that reached this run (``producedBy``)."""
        raw = (self._produced_by or {}).get("contributions")
        return [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []

    @property
    def requests(self) -> int:
        """Entity Service write requests sent (batches, including resubmits)."""
        return self._batch.requests

    def link_outcomes(self, outcomes: list[OperationOutcome]) -> tuple[int, int]:
        """``(created, already_there)`` among the link operations of a flush."""
        refs = set(self._link_refs)
        created = existing = 0
        for outcome in outcomes:
            if outcome.ref not in refs:
                continue
            if outcome.status == "replayed" or outcome.result.get("existed"):
                existing += 1
            else:
                created += 1
        return created, existing


#: Edge metadata keys that make two links between one pair different links — the
#: same anchors the Entity Service derives a link's identity from
#: (`domain/relationship_identity.py`): media position and calendar range.
_ANCHOR_KEYS = (
    ("startTime", "start_time"),
    ("endTime", "end_time"),
    ("startDate", "start_date"),
    ("endDate", "end_date"),
)


def _link_key(rel: str, source_id: str, target_id: str, metadata: Any) -> tuple[str, ...]:
    """What counts as "this link already exists": endpoints, type and time anchors.

    Without the anchors, the second interview's asset -> person edge looked like the
    first one's and was skipped, so a person kept only whichever window was written
    first — and two concurrent invocations could still both write. Descriptive
    metadata (confidence, speaker handle) is deliberately not part of the key.
    """
    meta = metadata if isinstance(metadata, dict) else {}
    anchors: list[str] = []
    for keys in _ANCHOR_KEYS:
        value = next((meta[k] for k in keys if meta.get(k) not in (None, "")), None)
        anchors.append("" if value is None or isinstance(value, bool) else str(value).strip())
    return (rel, source_id, target_id, *anchors)


#: Cardinalities under which a TARGET may hold at most one link of the type —
#: mirrors ``entities.domain.relationship_types.target_is_constrained``.
_TARGET_CONSTRAINED = {"one_to_many", "one_to_one"}


def _target_is_constrained(cardinality: str) -> bool:
    return cardinality.strip().lower() in _TARGET_CONSTRAINED


def _replace_stale_link(
    client: Any,
    rel: str,
    source_id: str,
    target_id: str,
    *,
    log: Any,
    is_asset_source: bool = False,
) -> bool:
    """Delete the target's existing single link of ``rel`` when it is this same edge.

    Returns True when a stale link was removed. Raises when the target's one link
    comes from a DIFFERENT source: that is a genuine conflict (the item claims an
    entity another source already owns), and replacing it would silently move the
    entity between owners.
    """
    inbound = [
        row
        for row in client.rows_of_type(target_id, rel, direction="incoming")
        if str(row.get("targetId") or "") == target_id
    ]
    if not inbound:
        return False
    foreign = [row for row in inbound if str(row.get("sourceId") or "") != source_id]
    if foreign:
        raise RuntimeError(
            f"materialize-entity-graph: {target_id} already has its one {rel!r} link, "
            f"from {foreign[0].get('sourceId')!r}, not {source_id!r}. Refusing to move "
            "it: the item and the existing link disagree about who owns this entity."
        )
    for row in inbound:
        relationship_id = str(row.get("relationshipId") or "")
        if not relationship_id:
            continue
        client.unlink(
            source_id=source_id,
            relationship_id=relationship_id,
            target_id=target_id,
            is_asset_source=is_asset_source,
        )
        log.info(
            JOURNAL_LINK_REPLACED,
            extra={
                "relationship_type": rel,
                "source_id": source_id,
                "target_id": target_id,
                "replaced_relationship_id": relationship_id,
                "previous_metadata": row.get("metadata"),
            },
        )
    return True


#: ``root.matchOverlapping.minOverlap`` default: intersection over union of the two
#: windows. A boundary nudged by a re-run (0.35 s on a six-minute interview) is ~0.999;
#: one interview split into two halves is 0.5 for each, so neither half takes it over.
_DEFAULT_MIN_OVERLAP = 0.6


def _seconds(value: Any) -> float | None:
    """A media position in seconds: a number, ``"SS.mmm"``, ``"MM:SS"`` or ``"HH:MM:SS.mmm"``."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        parts = [float(p) for p in text.split(":")]
    except ValueError:
        return None
    if len(parts) > 3:
        return None
    total = 0.0
    for part in parts:
        total = total * 60 + part
    return total


def _find_overlapping_root(
    client: Any,
    spec: dict[str, Any],
    item: dict[str, Any],
    *,
    asset_id: str,
    entity_type_id: str,
) -> dict[str, Any] | None:
    """The asset's existing root whose window is this item's, when the key missed (1.9.0).

    A root keyed on its start (``{assetId}:{start_time}``) is only found again when a
    re-run reproduces that start to the millisecond. Re-partitioning moves boundaries by
    fractions of a second, and each move minted a second interview over the same span.
    This reads the asset's ``spec.relationshipType`` links (``contains-interview``) and
    takes the active root of this type whose link window overlaps the item's window the
    most, when that overlap (intersection over union) reaches ``minOverlap``.
    """
    if not asset_id:
        return None
    rel = str(spec.get("relationshipType") or "").strip()
    start = _seconds(_walk(item, str(spec.get("startPath") or "start_time")))
    end = _seconds(_walk(item, str(spec.get("endPath") or "end_time")))
    if not rel or start is None or end is None or end <= start:
        return None
    try:
        threshold = float(spec.get("minOverlap", _DEFAULT_MIN_OVERLAP))
    except (TypeError, ValueError):
        threshold = _DEFAULT_MIN_OVERLAP
    best: tuple[float, dict[str, Any]] | None = None
    for link in client.asset_links(asset_id, rel):
        # A link that does not name its target's type is taken as this type (1.6.0).
        if str(link.get("entityType") or entity_type_id) != entity_type_id:
            continue
        if str(link.get("entityStatus") or "active") != "active" or not link.get("entityId"):
            continue
        attributes = link.get("attributes") if isinstance(link.get("attributes"), dict) else {}
        other_start = _seconds(attributes.get("startTime"))
        other_end = _seconds(attributes.get("endTime"))
        if other_start is None or other_end is None or other_end <= other_start:
            continue
        inter = min(end, other_end) - max(start, other_start)
        if inter <= 0:
            continue
        score = inter / (max(end, other_end) - min(start, other_start))
        if score >= threshold and (best is None or score > best[0]):
            best = (score, link)
    if best is None:
        return None
    return {"entityId": str(best[1]["entityId"]), "name": best[1].get("name"), "overlap": best[0]}


def _window(metadata: Any) -> tuple[float, float] | None:
    """A link's ``(start, end)`` in seconds from its metadata, or ``None``."""
    meta = metadata if isinstance(metadata, dict) else {}
    start = _seconds(meta.get("startTime", meta.get("start_time")))
    end = _seconds(meta.get("endTime", meta.get("end_time")))
    if start is None or end is None or end <= start:
        return None
    return start, end


def _overlap(one: tuple[float, float], other: tuple[float, float]) -> float:
    """Intersection over union of two windows (0 when they do not meet)."""
    inter = min(one[1], other[1]) - max(one[0], other[0])
    if inter <= 0:
        return 0.0
    return inter / (max(one[1], other[1]) - min(one[0], other[0]))


def _replace_overlapping_links(
    client: Any,
    spec: Any,
    rel: str,
    source_id: str,
    target_id: str,
    metadata: dict[str, Any],
    *,
    planned_keys: set[tuple[str, ...]],
    log: Any,
    other_windows: list[tuple[float, float]] | None = None,
    pipeline_id: str | None = None,
) -> int:
    """Remove this source's earlier links to ``target_id`` over the same window (1.10.0).

    ``edges[].replaceOverlapping`` (``{}`` or ``{minOverlap}``). A timed link's window
    is part of its identity, so when a re-run reuses an interview whose end moved, the
    asset -> person link with the new window matched nothing and was added beside the
    old one; every such re-run added one more, and the person's appearances multiplied.
    A link of ``rel`` from the same source to the same target whose window overlaps this
    link's at least ``minOverlap`` (intersection over union, default 0.6) is the same
    appearance at an earlier position, and is removed. A link this run plans itself is
    never removed, and a link in another window (a second interview) is untouched.

    1.11.0 ``containedExceptWindowsOf``: an earlier link whose window lies inside this
    link's window is the same appearance too (the interview grew over a neighbour the
    earlier run had as a separate interview), unless its window is one of
    ``other_windows`` (another active root's window, overlap at least ``minOverlap``):
    the appearance in that interview is kept.

    1.12.0: under the same setting, an earlier pipeline-made link whose window CONTAINS
    this link's window is removed too (the interview shrank, or was split in two), with
    the same exception for another active root's window.
    1.17.0: with ``pipeline_id`` (root.matchWindow's moves) only a link this pipeline
    wrote is removed; another producer's link is not this item's to move.
    Returns the number of links removed.
    """
    if not isinstance(spec, dict):
        return 0
    threshold = _DEFAULT_MIN_OVERLAP
    if spec.get("minOverlap") is not None:
        try:
            threshold = float(spec["minOverlap"])
        except (TypeError, ValueError):
            threshold = _DEFAULT_MIN_OVERLAP
    window = _window(metadata)
    if window is None:
        return 0
    removed = 0
    for row in client.rows_of_type(target_id, rel, counterpart_id=source_id):
        if str(row.get("sourceId") or "") != source_id:
            continue
        if str(row.get("targetId") or "") != target_id:
            continue
        relationship_id = str(row.get("relationshipId") or "")
        if not relationship_id:
            continue
        if _link_key(rel, source_id, target_id, row.get("metadata")) in planned_keys:
            continue
        if pipeline_id is not None and not _written_by(row, pipeline_id):
            continue
        other = _window(row.get("metadata"))
        if other is None:
            continue
        reason = "overlapping_window"
        if _overlap(window, other) < threshold:
            if not spec.get("containedExceptWindowsOf"):
                continue
            if _contains(window, other):
                reason = "contained_window"
            elif _contains(other, window) and _pipeline_made(row):
                # 1.12.0: the interview shrank (or was split) and the earlier, larger
                # window is no interview's any more. Only a pipeline's link: a person's
                # wider appearance is theirs to keep.
                reason = "containing_window"
            else:
                continue
            if any(_overlap(other, w) >= threshold for w in other_windows or []):
                continue
        client.unlink(
            source_id=source_id,
            relationship_id=relationship_id,
            target_id=target_id,
            is_asset_source=True,
        )
        removed += 1
        log.info(
            JOURNAL_LINK_REPLACED,
            extra={
                "relationship_type": rel,
                "source_id": source_id,
                "target_id": target_id,
                "replaced_relationship_id": relationship_id,
                "previous_metadata": row.get("metadata"),
                "reason": reason,
            },
        )
    return removed


#: Slack, in seconds, when testing that one window lies inside another: boundaries a
#: re-run re-partitions move by fractions of a second.
_CONTAIN_SLACK = 1.0


def _contains(outer: tuple[float, float], inner: tuple[float, float]) -> bool:
    """True when ``inner`` lies inside ``outer`` (within :data:`_CONTAIN_SLACK`)."""
    return inner[0] >= outer[0] - _CONTAIN_SLACK and inner[1] <= outer[1] + _CONTAIN_SLACK


def _root_windows(
    client: Any, rel: str, *, asset_id: str, root_id: str
) -> list[tuple[float, float]]:
    """The windows of the asset's OTHER active roots linked by ``rel`` (1.11.0)."""
    windows: list[tuple[float, float]] = []
    if not asset_id or not rel:
        return windows
    for link in client.asset_links(asset_id, rel):
        if str(link.get("entityId") or "") in ("", root_id):
            continue
        if str(link.get("entityStatus") or "active") != "active":
            continue
        window = _window(link.get("attributes"))
        if window is not None:
            windows.append(window)
    return windows


def _pipeline_made(row: dict[str, Any]) -> bool:
    """True when a link was written by a pipeline run, not by a person (1.11.0)."""
    provenance = row.get("provenance") if isinstance(row.get("provenance"), dict) else {}
    return provenance.get("origin") == "pipeline" or isinstance(provenance.get("writerRun"), dict)


def _replace_unplanned_links(
    client: Any,
    spec: dict[str, Any],
    rel: str,
    root_id: str,
    planned_targets: set[str],
    item: dict[str, Any],
    *,
    asset_id: str,
    log: Any,
    claimed_slots: set[str] | None = None,
) -> int:
    """Remove the root's earlier links of ``rel`` to targets this run does not plan (1.11.0).

    ``edges[].replaceUnplanned`` on a root-sourced edge (``interview -> person``
    ``has-participant``). A re-run that resolves a participant to a different person
    entity (another spelling of the same name) linked the new person and left the old
    one, so a two-person interview listed three participants. Only links a pipeline
    made are removed, never one a person added, and nothing is removed when this run
    plans no link of the edge (an extraction that found nobody is not evidence that
    everybody left). The removed target's asset-sourced links of ``rel`` whose window
    overlaps the item's window (``startPath``/``endPath``, at least ``minOverlap``) go
    with it: they are the same appearance.

    1.13.0 ``keepUnclaimed`` (a metadata field, ``speakerId``): an earlier link whose
    slot is set and is not in ``claimed_slots`` (the slots this run's planned links of
    the type carry) is kept, with its asset links. The run left that speaker unnamed,
    which is not evidence that a different person spoke.
    """
    if not planned_targets:
        return 0
    slot_key = str(spec.get("keepUnclaimed") or "").strip()
    threshold = _DEFAULT_MIN_OVERLAP
    if spec.get("minOverlap") is not None:
        try:
            threshold = float(spec["minOverlap"])
        except (TypeError, ValueError):
            threshold = _DEFAULT_MIN_OVERLAP
    start = _seconds(_walk(item, str(spec.get("startPath") or "start_time")))
    end = _seconds(_walk(item, str(spec.get("endPath") or "end_time")))
    item_window = (start, end) if start is not None and end is not None and end > start else None
    removed = 0
    for row in client.rows_of_type(root_id, rel, direction="outgoing"):
        target_id = str(row.get("targetId") or "")
        relationship_id = str(row.get("relationshipId") or "")
        if str(row.get("sourceId") or "") != root_id or not target_id or not relationship_id:
            continue
        if target_id in planned_targets or not _pipeline_made(row):
            continue
        if slot_key:
            row_meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            slot = str(row_meta.get(slot_key) or "").strip()
            if slot and slot not in (claimed_slots or set()):
                log.info(
                    JOURNAL_LINK_KEPT,
                    extra={
                        "relationship_type": rel,
                        "source_id": root_id,
                        "target_id": target_id,
                        "kept_relationship_id": relationship_id,
                        "slot": slot,
                        "reason": "unclaimed_slot",
                    },
                )
                continue
        dropped = [(relationship_id, row, False)]
        if item_window is not None and asset_id:
            for asset_row in client.rows_of_type(target_id, rel, counterpart_id=asset_id):
                asset_link_id = str(asset_row.get("relationshipId") or "")
                if str(asset_row.get("sourceId") or "") != asset_id or not asset_link_id:
                    continue
                if str(asset_row.get("targetId") or "") != target_id:
                    continue
                if not _pipeline_made(asset_row):
                    continue
                window = _window(asset_row.get("metadata"))
                if window is None or _overlap(item_window, window) < threshold:
                    continue
                dropped.append((asset_link_id, asset_row, True))
        for link_id, link_row, is_asset in dropped:
            client.unlink(
                source_id=asset_id if is_asset else root_id,
                relationship_id=link_id,
                target_id=target_id,
                is_asset_source=is_asset,
            )
            removed += 1
            log.info(
                JOURNAL_LINK_REPLACED,
                extra={
                    "relationship_type": rel,
                    "source_id": asset_id if is_asset else root_id,
                    "target_id": target_id,
                    "replaced_relationship_id": link_id,
                    "previous_metadata": link_row.get("metadata"),
                    "reason": "unplanned_target",
                },
            )
    return removed


def _remove_orphan_windows(
    client: Any,
    spec: dict[str, Any],
    rel: str,
    root_id: str,
    item: dict[str, Any],
    *,
    asset_id: str,
    asset_targets: set[str],
    planned_keys: set[tuple[str, ...]],
    log: Any,
) -> int:
    """Remove the asset's links of ``rel`` over a window no interview has any more (1.13.0).

    ``replaceUnplanned.orphanWindowsOf`` names the asset -> root type
    (``contains-interview``). An earlier run linked a person over an interview that a
    later run shrank (22:46-37:17 to 22:46-29:24, with 29:25-36:53 a separate interview).
    ``replaceOverlapping`` replaces that wider link only for a person this run names
    again, so a person the run left unnamed kept an appearance no interview has. Here
    the asset's pipeline-made link of ``rel``, to any target, whose window contains the
    item's window and overlaps no active root's window (this root's included) by at least
    ``minOverlap`` is removed. Targets this run links from the asset (``asset_targets``)
    are left to ``replaceOverlapping``, and a link this run plans is never removed.
    """
    roots_rel = str(spec.get("orphanWindowsOf") or "").strip()
    if not roots_rel or not asset_id:
        return 0
    threshold = _DEFAULT_MIN_OVERLAP
    if spec.get("minOverlap") is not None:
        try:
            threshold = float(spec["minOverlap"])
        except (TypeError, ValueError):
            threshold = _DEFAULT_MIN_OVERLAP
    start = _seconds(_walk(item, str(spec.get("startPath") or "start_time")))
    end = _seconds(_walk(item, str(spec.get("endPath") or "end_time")))
    if start is None or end is None or end <= start:
        return 0
    item_window = (start, end)
    root_windows = [
        item_window,
        *_root_windows(client, roots_rel, asset_id=asset_id, root_id=root_id),
    ]

    def _orphan(window: tuple[float, float] | None) -> bool:
        if window is None or not _contains(window, item_window):
            return False
        return all(_overlap(window, w) < threshold for w in root_windows)

    candidates = {
        str(link.get("entityId") or "")
        for link in client.asset_links(asset_id, rel)
        if _orphan(_window(link.get("attributes")))
    }
    candidates.discard("")
    removed = 0
    for target_id in sorted(candidates - asset_targets):
        for row in client.rows_of_type(target_id, rel, counterpart_id=asset_id):
            relationship_id = str(row.get("relationshipId") or "")
            if str(row.get("sourceId") or "") != asset_id or not relationship_id:
                continue
            if str(row.get("targetId") or "") != target_id or not _pipeline_made(row):
                continue
            if _link_key(rel, asset_id, target_id, row.get("metadata")) in planned_keys:
                continue
            if not _orphan(_window(row.get("metadata"))):
                continue
            client.unlink(
                source_id=asset_id,
                relationship_id=relationship_id,
                target_id=target_id,
                is_asset_source=True,
            )
            removed += 1
            log.info(
                JOURNAL_LINK_REPLACED,
                extra={
                    "relationship_type": rel,
                    "source_id": asset_id,
                    "target_id": target_id,
                    "replaced_relationship_id": relationship_id,
                    "previous_metadata": row.get("metadata"),
                    "reason": "orphan_window",
                },
            )
    return removed


def _superseded_by(edge: dict[str, Any]) -> list[str] | None:
    """An edge's ``supersededBy`` (1.6.0), validated; ``None`` when absent.

    Malformed is a config bug, raised before any Entity Service call: a list that
    silently matched nothing would write the very edge it was meant to drop.
    """
    if "supersededBy" not in edge:
        return None
    value = edge["supersededBy"]
    if not isinstance(value, list) or not all(isinstance(t, str) and t.strip() for t in value):
        raise ValueError(
            "materialize-entity-graph: an edge's supersededBy must be a list of non-empty "
            f"relationship type ids, got {value!r}"
        )
    return [t.strip() for t in value]


def _only_when(value: Any, where: str) -> dict[str, Any] | None:
    """A ``root.onlyWhen`` or edge ``onlyWhen`` (1.6.0), validated; ``None`` when absent.

    Malformed is a config bug, raised before any Entity Service call. The node-level
    gate treats a non-object as "always", which for these two would be the wrong
    silence: a typo would create a root for every item, or write an edge the config
    meant to restrict.
    """
    if value is None:
        return None
    if not isinstance(value, dict) or not (
        isinstance(value.get("path"), str) and value["path"].strip()
    ):
        raise ValueError(
            f"materialize-entity-graph: {where} must be an object with a non-empty "
            f"string 'path' (and an optional 'equals'), got {value!r}"
        )
    return value


#: The lowest ``root.matchWindow.minOverlap`` accepted. Above one half, two disjoint
#: windows can never both overlap the same earlier window that much, which is what
#: lets parallel Map chunks reuse roots without coordinating.
_MIN_WINDOW_OVERLAP = 0.5


def _match_window(value: Any) -> dict[str, Any] | None:
    """A ``root.matchWindow`` (1.6.0), validated; ``None`` when absent.

    Raised before any Entity Service call when malformed: a typo that silently
    matched nothing would create a twin root on every re-run, which is the
    behaviour the option exists to stop.
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError(
            f"materialize-entity-graph: root.matchWindow must be an object, got {value!r}"
        )
    out: dict[str, Any] = {}
    for key in ("relationshipType", "startPath", "endPath"):
        field = value.get(key)
        if not isinstance(field, str) or not field.strip():
            raise ValueError(
                f"materialize-entity-graph: root.matchWindow.{key} must be a non-empty string"
            )
        out[key] = field.strip()
    overlap = value.get("minOverlap", _MIN_WINDOW_OVERLAP)
    if (
        isinstance(overlap, bool)
        or not isinstance(overlap, (int, float))
        or not _MIN_WINDOW_OVERLAP <= overlap < 1
    ):
        raise ValueError(
            "materialize-entity-graph: root.matchWindow.minOverlap must be a number from "
            f"{_MIN_WINDOW_OVERLAP} up to (not including) 1, got {overlap!r}"
        )
    out["minOverlap"] = float(overlap)
    return out


def _match_window_as_overlap(spec: dict[str, Any] | None) -> dict[str, Any] | None:
    """A validated ``root.matchWindow`` (1.6.0's name) as a ``root.matchOverlapping``.

    1.17.0 has ONE window-matching implementation (:func:`_find_overlapping_root`, the
    live-source line's 1.9.0). 1.6.0 required strictly more than ``minOverlap``; the
    shared matcher takes at least, so the floor is nudged up by a hair to keep 1.6.0's
    rule that two halves of one interview (0.5 each) never both claim it.
    """
    if spec is None:
        return None
    return {
        "relationshipType": spec["relationshipType"],
        "startPath": spec["startPath"],
        "endPath": spec["endPath"],
        "minOverlap": spec["minOverlap"] + 1e-9,
    }


def _written_by(row: dict[str, Any], pipeline_id: str) -> bool:
    """Whether a link was written by this pipeline (its provenance actor).

    A link without provenance (written before the service stamped it) counts as ours:
    the asset, type, target and window already tie it to this item.
    """
    actor = (row.get("provenance") or {}).get("actor") or {}
    if not isinstance(actor, dict) or not actor.get("id"):
        return True
    return str(actor.get("id")) == str(pipeline_id or "")


def _is_root_side(side: Any) -> bool:
    """Whether an edge side resolves to the item's root (omitted, or ``root: true``)."""
    return side is None or not isinstance(side, dict) or bool(side.get("root"))


def _detail(response: Any) -> str:
    """Best-effort error message from a service response."""
    try:
        return str((response.json().get("error") or {}).get("message", ""))
    except Exception:  # noqa: BLE001
        return ""


def _lookup(lookup: dict[str, Any], key: str, name: str) -> dict[str, Any] | None:
    """Resolve one endpoint from the pre-pass lookup, by case-folded name.

    ``collect-entities`` indexes each record under BOTH its identity (an external
    id when it declared one) and its case-folded name, precisely so this side can
    resolve by the only key an item actually carries — the name — without
    re-implementing the other node's identity rule.
    """
    bucket = lookup.get(key)
    if not isinstance(bucket, dict):
        return None
    record = bucket.get(name.casefold())
    return record if isinstance(record, dict) else None


def _resolve_lookup(configured: Any, data: dict[str, Any]) -> dict[str, Any]:
    """The entity lookup, whether it arrives as a value or as a path.

    ``lookupPath`` is declared as a variable-bearing field, so in a pipeline it
    holds ``{{nodes.collect_entities.output.lookup}}`` — and the middleware
    substitutes that in the CONFIG before the handler runs. By the time this code
    sees it, the field is the lookup MAP itself, not a path to it.

    Treating it as a path regardless is what produced
    ``'dict' object has no attribute 'split'`` on every real interview, while the
    segments the gate rejected passed cleanly because they return before reading
    it — which is exactly the shape of "some chunks pass, others fail". The tests
    missed it because they wired a dot-path, the one form a pipeline never sends.

    So: a mapping is used as-is; a string is a dot-path into this node's input, or
    a JSON document when the reference resolved to serialised text.
    """
    if isinstance(configured, dict):
        return configured
    if not isinstance(configured, str) or not configured.strip():
        return {}
    parsed = _as_json(configured)
    if isinstance(parsed, dict):
        return parsed
    walked = _as_json(_walk(data, configured))
    return walked if isinstance(walked, dict) else {}


def _endpoint(
    side: Any,
    *,
    source: dict[str, Any],
    root_id: str,
    asset_id: str,
    lookup: dict[str, Any],
) -> tuple[str | None, bool, str | None]:
    """Resolve one side of an edge to ``(entity_id, is_asset, declared_name)``.

    FOUR declarable kinds, and no guessing beyond an omitted side meaning the
    root — the one case where there is nothing else it could be.

    The return distinguishes two failures that look alike and are not. A side
    whose source declares NO name comes back with ``declared_name=None``: nothing
    was asked for, so nothing is missing, and a presenter with a null affiliation
    is simply a person who stated none. A side that declares a name the lookup
    cannot resolve comes back with the name and no id — that one is a finding.
    Collapsing the two filled the report with non-events on real material, one or
    two per interview, which is how an honesty channel stops being read.

    ``entityIdPath`` (1.2.0) is the fourth kind: the source object already HOLDS
    the target's entity id, so there is nothing to find and nothing to create.
    That is the normal case for anything an upstream resolver already identified —
    the people a face pipeline bound to a ``personId``, the speakers a diarization
    identified — and name resolution is the wrong tool for it twice over. It
    cannot distinguish two people with one name, and it would mint a second entity
    for every spelling or casing variant of a name that is already resolved.

    It is also the only endpoint form that is unconditionally Map-safe on a SHARED
    target. A ``lookupKey`` target is find-or-create, so several iterations reach
    one entity at once, all read "not linked" and all create it; a known id has
    no create step to race on.

    An ``entityIdPath`` that resolves to nothing comes back as ``declared_name``
    of ``None`` — "the resolver named nobody here", not a finding — matching how
    an absent name is treated. An id that is present but unusable is a finding.
    """
    if side is None or not isinstance(side, dict) or side.get("root"):
        return (root_id or None, False, "root")
    # A side that declares something, none of it recognised, is a TYPO — and until
    # 1.2.0 it fell through to the no-name branch and produced no edge, no finding
    # and no error. The config schema closes the same hole at save time; this closes
    # it for a config built any other way, which is the one that reaches production.
    declared = set(side)
    if declared and not (declared & _SIDE_KEYS):
        raise ValueError(
            f"materialize-entity-graph: edge endpoint declares {sorted(declared)}, none "
            f"of which is an endpoint form. Expected one of {sorted(_SIDE_KEYS)}. An "
            "unrecognised endpoint used to yield no edge and no error."
        )
    if side.get("asset"):
        return (asset_id or None, True, "asset")
    if side.get("entityIdPath"):
        raw = _walk(source, side["entityIdPath"])
        entity_id = str(raw).strip() if raw is not None else ""
        if not entity_id:
            return (None, False, None)
        return (entity_id, False, entity_id)
    key = str(side.get("lookupKey") or "").strip()
    name = _walk(source, side.get("namePath"))
    name = str(name).strip() if name is not None else ""
    if not key or not name:
        return (None, False, None)
    record = _lookup(lookup, key, name)
    if record is None or not record.get("entity_id"):
        return (None, False, name)
    return (str(record["entity_id"]), False, name)


class _FaultingApplier:
    """``fail_action``: refuse the fault's actions with a 400 before any service call."""

    def __init__(self, inner: Any, fault: dict[str, Any], asset_id: str, log: Any) -> None:
        self._inner = inner
        self._kinds = set(fault["kinds"])
        self._ids = set(fault["actionIds"])
        self._asset_id = asset_id
        self._log = log

    def apply(self, action: dict[str, Any]) -> dict[str, Any]:
        kind = str(action.get("kind") or "")
        action_id = str(action.get("id") or "")
        if kind in self._kinds or action_id in self._ids:
            self._log.warning(
                "LiveHourFaultInjected",
                extra={"point": "fail_action", "hour_asset_id": self._asset_id,
                       "action_id": action_id, "kind": kind},
            )  # fmt: skip
            raise _actions.ActionFailed(
                400, "FAULT_INJECTED", f"fail_action injected for {kind} {action_id}"
            )
        return self._inner.apply(action)


def _apply_outbox(
    ctx: NodeContext,
    inputs: NodeInput,
    config: dict[str, Any],
    data: dict[str, Any],
    log: Any,
) -> NodeOutput:
    """``mode: actions`` — apply a batch of outbox actions (``actions.py``).

    The batch is the value at ``itemPath`` (a list, ``{actions: [...]}`` or one action),
    so the same node runs as a map-items processor over chunks of actions or once over
    the whole outbox. Applied in order; a permanent failure is reported against its
    action id and never fails the run ("Poison actions").
    """
    configured = config.get("actions")
    if isinstance(configured, str) and "{{" in configured:
        raise ValueError(f"materialize-entity-graph: actions {configured[:80]!r} did not resolve")
    if configured not in (None, ""):
        # 1.5.0: the batch as a value (a reference to the step that decided it).
        raw = _as_json(configured)
    else:
        raw = _as_json(_walk(data, config.get("itemPath") or None))
    if isinstance(raw, dict) and isinstance(raw.get("actions"), list):
        batch = raw["actions"]
    elif isinstance(raw, dict) and raw.get("kind"):
        batch = [raw]
    elif isinstance(raw, list):
        batch = raw
    else:
        batch = []

    asset_id = str(config.get("assetId") or "").strip()
    fault = _faults.matching(_faults.parse(config.get("faultInjection")), "fail_action", asset_id)
    applier = _actions.ActionApplier(
        ctx,
        base_url=_entities_base_url(),
        produced_by_body=produced_by(ctx, inputs, inputs.data or {}),
        policy_ref=str(config.get("policyRef") or _DEFAULT_POLICY_REF),
        default_namespace=str(config.get("metadataNamespace") or _DEFAULT_METADATA_NAMESPACE),
        asset_id=asset_id,
    )
    target: Any = applier if fault is None else _FaultingApplier(applier, fault, asset_id, log)
    try:
        outcome = _actions.apply_actions(target, batch)
    except _actions.TransientServiceError as exc:
        raise NodeTransientError(f"materialize-entity-graph: {exc}") from exc

    log.info(
        JOURNAL_ACTIONS,
        extra={
            "actions": len(batch),
            "applied": len(outcome["applied"]),
            "failed": len(outcome["failed"]),
            "service_calls": applier.calls,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
        },
    )
    for failure in outcome["failed"]:
        log.warning(
            "MATERIALIZE_ENTITY_GRAPH_ACTION_FAILED",
            extra={
                "action_id": failure["id"],
                "kind": failure["kind"],
                "status": failure["status"],
                "code": failure["code"],
            },
        )
    return NodeOutput(
        data={
            "skipped": False,
            "mode": "actions",
            "applied": outcome["applied"],
            "failed": outcome["failed"],
            "results": outcome["results"],
            "service_calls": applier.calls,
        }
    )


def _describe_targets(
    ctx: NodeContext,
    config: dict[str, Any],
    descriptions: dict[str, str],
    *,
    asset_id: str,
    log: Any,
    extra: dict[str, dict[str, Any]] | None = None,
    contributions: list[dict[str, Any]] | None = None,
) -> dict[str, list[Any]]:
    """Give each edge target its description (1.9.0, ``edges[].describeTargetPath``).

    Up to 1.8.0 a whole-asset run described only the people it CREATED: collect-entities
    writes metadata on a mint and never on a match, so every person an earlier run or the
    live channel had created kept no description, or the pipeline note it was minted
    with. The live chain's rule applies (:meth:`ActionApplier.describe_entity`): written
    when the target has none or a pipeline wrote the one it has, never over a user's or
    an agent's edit. A target that cannot be read or written is reported and does not
    fail the item; a 5xx or 429 retries the step.

    1.10.0: ``extra`` (``targetUnverifiedMetadata``, a review flag) is written with the
    description, and ``contributions`` (the run's) ride on the write, so the version
    credits the prompt that wrote the sentence.
    """
    outcome: dict[str, list[Any]] = {"written": [], "unchanged": [], "human_edit": [], "failed": []}
    if not descriptions:
        return outcome
    applier = _actions.ActionApplier(
        ctx,
        base_url=_entities_base_url(),
        produced_by_body=None,
        policy_ref=str(config.get("policyRef") or _DEFAULT_POLICY_REF),
        default_namespace=str(config.get("metadataNamespace") or _DEFAULT_METADATA_NAMESPACE),
        asset_id=asset_id,
    )
    for target_id, text in descriptions.items():
        try:
            result = applier.describe_entity(
                target_id,
                text[: _actions.PERSON_DESCRIPTION_MAX],
                extra=(extra or {}).get(target_id),
                contributions=contributions,
            )
        except _actions.TransientServiceError as exc:
            raise NodeTransientError(f"materialize-entity-graph: {exc}") from exc
        except _actions.ActionFailed as exc:
            outcome["failed"].append(
                {
                    "entityId": target_id,
                    "status": exc.status,
                    "code": exc.code,
                    "message": exc.message[:300],
                }
            )
            continue
        outcome[result].append(target_id)
    log.info(
        JOURNAL_TARGET_DESCRIBED,
        extra={key: len(value) for key, value in outcome.items()} | {"asset_id": asset_id},
    )
    return outcome


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Materialise one item: its root entity plus every declared edge."""
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = inputs.data or {}

    if str(config.get("mode") or "item") == "actions":
        return _apply_outbox(ctx, inputs, config, data, log)
    if str(config.get("mode") or "item") == "reconcile":
        # 1.14.0: one whole-asset pass after the item Map (reconcile.py).
        return _reconcile.run(sys.modules[__name__], ctx, inputs, config, data, log)

    root_spec = config.get("root")
    if not isinstance(root_spec, dict) or not str(root_spec.get("entityTypeId") or "").strip():
        raise ValueError("materialize-entity-graph: 'root.entityTypeId' is required")

    item = _as_json(_walk(data, config.get("itemPath") or None))
    if not isinstance(item, dict):
        raise ValueError(
            f"materialize-entity-graph: no object at itemPath={config.get('itemPath')!r}"
        )

    asset_id = str(config.get("assetId") or "").strip()
    extra = {"assetId": asset_id}

    # A partition covers everything, so most items are not worth an entity.
    # Walking past them is control flow, not failure.
    if not _matches(item, config.get("onlyWhen")):
        log.info(
            JOURNAL_SKIPPED,
            extra={
                "reason": "onlyWhen",
                "asset_id": asset_id,
                "tenant_id": ctx.tenant_id,
                "execution_id": ctx.execution_id,
            },
        )
        return NodeOutput(
            data={
                "skipped": True,
                "skipped_reason": "onlyWhen",
                "entity_id": "",
                "created": False,
                "edges_created": 0,
                "edges_existing": 0,
                "edges_unresolved": [],
            }
        )

    # 1.17.0 (main's 1.6.0): every edge's supersededBy and onlyWhen and root.onlyWhen /
    # root.matchWindow are validated before the first Entity Service call.
    superseders = [_superseded_by(e) for e in (config.get("edges") or []) if isinstance(e, dict)]
    reports_superseded = any(sup is not None for sup in superseders)
    root_gate = _only_when(root_spec.get("onlyWhen"), "root.onlyWhen")
    for e in config.get("edges") or []:
        if isinstance(e, dict):
            _only_when(
                e.get("onlyWhen"),
                f"the {str(e.get('relationshipType') or '').strip()!r} edge's onlyWhen",
            )
    # An item that fails root.onlyWhen becomes no entity; its asset edges still count.
    root_skipped = root_gate is not None and not _matches(item, root_gate)
    match_window = _match_window(root_spec.get("matchWindow"))
    if match_window and not asset_id:
        raise ValueError(
            "materialize-entity-graph: root.matchWindow needs 'assetId': it matches the "
            "root among the asset's existing links"
        )
    item_window: tuple[Any, Any] | None = (
        (_walk(item, match_window["startPath"]), _walk(item, match_window["endPath"]))
        if match_window
        else None
    )

    lookup = _resolve_lookup(config.get("lookupPath"), data)

    client = _Client(
        ctx,
        page_size=int(config.get("pageSize") or 50),
        produced_by_body=produced_by(ctx, inputs, inputs.data or {}),
    )

    # --- before any write: are the declared edge types even linkable? --------
    declared = {
        str(e.get("relationshipType") or "").strip()
        for e in (config.get("edges") or [])
        if isinstance(e, dict)
    }
    declared.discard("")
    if declared:
        available = client.published_relationship_types()
        missing = sorted(declared - available) if available else []
        if missing:
            raise ValueError(
                "materialize-entity-graph: relationship types "
                f"{missing} are not published for this tenant, so linking them "
                "would 404 after the entity was already created. Import the "
                "schema (or remove the edge from the preset) and re-run."
            )

    # --- root: find by external id, else create ------------------------------
    entity_type_id = str(root_spec["entityTypeId"]).strip()
    name = ""
    ext_value = ""
    root: dict[str, Any] = {}
    created = False
    root_id = ""
    root_updated = False
    #: 1.17.0 (root.matchWindow): how the root was found and whether it was renamed.
    root_match = ""
    root_overlap: float | None = None
    root_renamed = False
    # 1.17.0 (main's 1.6.0): an item that fails root.onlyWhen is not an entity.
    # Nothing is looked up or created; root-sided edges are skipped below.
    if not root_skipped:
        ext_key = str(root_spec.get("externalIdKey") or "").strip()
        ext_value = ""
        if ext_key and root_spec.get("externalIdTemplate"):
            ext_value = _render(str(root_spec["externalIdTemplate"]), item, extra)
        if ext_key and not ext_value:
            # Without the key there is nothing to recognise on a redrive, and the
            # node would create a twin every run. Refusing beats duplicating.
            raise ValueError(
                "materialize-entity-graph: root.externalIdTemplate resolved to "
                "nothing; the item is missing a field the template needs"
            )

        name = ""
        if root_spec.get("nameTemplate"):
            name = _render(str(root_spec["nameTemplate"]), item, extra)
        if not name:
            # `is None`, not `or ""`: a path that resolves to the INTEGER ZERO is a value, not
            # an absence, and `0 or ""` is the empty string — so the FIRST item of any lane
            # indexed from zero was refused, every run. Measured on a scene lane whose
            # `nameTemplate` depends on an optional field: 83 scenes assembled, 82 entities
            # written, and the missing one was index 0. `_render` was already right; it tests
            # `resolved is None or str(resolved).strip() == ""`.
            resolved = _walk(item, root_spec.get("namePath"))
            name = "" if resolved is None else str(resolved).strip()
        if not name:
            raise ValueError("materialize-entity-graph: the root entity has no resolvable name")

        root_body = {
            "entityTypeId": entity_type_id,
            "name": name,
            "aliases": [
                str(a).strip()
                for path in (root_spec.get("aliasPaths") or [])
                if (a := _walk(item, path)) is not None and str(a).strip()
            ],
            "externalIds": {ext_key: ext_value} if ext_key and ext_value else {},
            "metadata": _collect_metadata(root_spec, item),
        }
        if root_spec.get("mintKeyTemplate"):
            # 1.4.0: minted by key, never searched. The service derives the id from the
            # key, so a replay (or a concurrent iteration) converges on one row without
            # the eventually consistent search that let two writers both miss.
            mint_key = _render(str(root_spec["mintKeyTemplate"]), item, extra)
            if not mint_key:
                raise ValueError(
                    "materialize-entity-graph: root.mintKeyTemplate resolved to nothing; the "
                    "item is missing a field the template needs"
                )
            root, created = client.mint_entity({**root_body, "mintKey": mint_key})
            namespace = str(root_spec.get("metadataNamespace") or "").strip()
            desired = root_body["metadata"]
            if (
                not created
                and namespace
                and desired
                and _actions.metadata_differs(root, namespace, desired)
            ):
                # The interview already exists and its declared fields moved (its status
                # under `on_open`, a later boundary): the governed write versions them.
                client.write_metadata(str(root.get("entityId") or ""), namespace, desired)
                root_updated = True
        else:
            existing = client.find_by_external_id(
                entity_type_id=entity_type_id, ext_key=ext_key, ext_value=ext_value
            )
            matched_by = "external_id" if existing else ""
            if existing and match_window:
                # 1.17.0 (main's 1.6.0): the same start time, but not the same interview.
                # A re-run put a short item where the earlier interview began and gave
                # most of it to the next item, which claims it by window. Ownership is
                # the overlap, never the start alone, so two chunks cannot both take it
                # (found live: both renamed it, one failed on VERSION_CONFLICT). The
                # short item keys on {externalId}~{end} and finds or creates its own.
                held = next(
                    (
                        link
                        for link in client.asset_links(asset_id, match_window["relationshipType"])
                        if str(link.get("entityId") or "") == str(existing.get("entityId") or "")
                    ),
                    None,
                )
                held_span = _window(held.get("attributes")) if held is not None else None
                own_span = _window({"startTime": item_window[0], "endTime": item_window[1]})
                if (
                    held_span is not None
                    and own_span is not None
                    and _overlap(own_span, held_span) <= match_window["minOverlap"]
                ):
                    ext_value = f"{ext_value}~{item_window[1]}"
                    root_body["externalIds"] = {ext_key: ext_value}
                    existing = client.find_by_external_id(
                        entity_type_id=entity_type_id, ext_key=ext_key, ext_value=ext_value
                    )
                    matched_by = "external_id" if existing else ""
            # One window matcher: root.matchOverlapping, or 1.6.0's root.matchWindow.
            overlap_spec = root_spec.get("matchOverlapping") or _match_window_as_overlap(
                match_window
            )
            if not existing and isinstance(overlap_spec, dict):
                existing = _find_overlapping_root(
                    client, overlap_spec, item, asset_id=asset_id, entity_type_id=entity_type_id
                )
                matched_by = "overlap" if existing else ""
            root_match = {"external_id": "exact", "overlap": "window"}.get(matched_by, "created")
            if matched_by == "overlap" and existing:
                root_overlap = existing.pop("overlap", None)
            if existing:
                root = existing
                created = False
                namespace = str(root_spec.get("metadataNamespace") or "").strip()
                desired = root_body["metadata"]
                if namespace and desired and _matches(item, root_spec.get("rewriteWhen")):
                    # 1.9.0: an existing root found by key or by window gets the declared
                    # metadata this run produced (a summary where it had a label, a moved
                    # boundary), through the governed write that versions it. Read from the
                    # service, not the search hit, which may lag the last write.
                    stored = client.read_entity(str(root.get("entityId") or ""))
                    if _actions.metadata_differs(stored, namespace, desired):
                        client.write_metadata(str(root.get("entityId") or ""), namespace, desired)
                        root_updated = True
                log.info(
                    JOURNAL_ROOT_MATCHED,
                    extra={
                        "entity_id": root.get("entityId"),
                        "matched_by": matched_by,
                        "external_id": ext_value,
                        "updated": root_updated,
                        "asset_id": asset_id,
                    },
                )
            else:
                root = client.create_entity(root_body)
                # `existed`: the service converged on an entity an earlier attempt of this
                # same create already made (a redrive of this run), so nothing new was
                # written.
                created = not root.get("existed")
        root_id = str(root.get("entityId") or "")
        if not root_id:
            raise RuntimeError(
                "materialize-entity-graph: the Entity Service returned no entityId for the root entity"
            )
        # 1.17.0 (main's 1.6.0 root.matchWindow): a reused root takes this run's name,
        # so the entity and the lane agree.
        if match_window and root_match in ("exact", "window") and name and root.get("name") != name:
            client.rename(
                entity_id=root_id, name=name, expected_version=client.core_version(root_id)
            )
            root_renamed = True

    # --- edges: plan them all, then read, then write -------------------------
    #
    # The root exists by now and every shared endpoint was created by the
    # pre-pass, so this phase only adds links. It is written as three passes on
    # purpose: resolving every endpoint before any write means a mis-wired lookup
    # is reported in full rather than discovered halfway through, and collecting
    # the distinct source entities before reading their links makes the number of
    # reads a property of the plan instead of an accident of iteration order.
    edges_created = 0
    edges_existing = 0
    edges_replaced = 0
    unresolved: list[dict[str, Any]] = []
    #: (relationship_type, source_id, target_id) -> (is_asset_source, metadata)
    planned: dict[tuple[str, str, str], tuple[bool, dict[str, Any]]] = {}
    #: 1.9.0 ``describeTargetPath``: target entity id -> the description its edge carries.
    descriptions: dict[str, str] = {}
    #: 1.10.0 ``targetUnverifiedMetadata``: target id -> metadata written with it.
    describe_extra: dict[str, dict[str, Any]] = {}
    #: 1.10.0 ``replaceOverlapping``: (rel, source, target) -> the edge's setting.
    replace_specs: dict[tuple[str, str, str], Any] = {}
    #: 1.11.0 ``replaceUnplanned``: rel -> (the edge's setting, targets its edge planned).
    unplanned_specs: dict[str, tuple[dict[str, Any], set[str]]] = {}
    #: 1.11.0: types whose ``replaceUnplanned`` edge had an endpoint it could not resolve.
    unresolved_rels: set[str] = set()
    #: 1.17.0 (main's 1.6.0 supersededBy): planned keys -> the types that supersede them.
    supersedable: dict[tuple[str, str, str], list[str]] = {}
    edges_superseded = 0
    #: 1.17.0 (main's 1.6.0 root.onlyWhen): (edge, source) pairs skipped without a root.
    edges_without_root = 0
    #: 1.17.0: planned keys whose earlier-window copies root.matchWindow moves.
    moved_keys: set[tuple[str, str, str]] = set()

    for edge in config.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        rel = str(edge.get("relationshipType") or "").strip()
        if not rel:
            raise ValueError("materialize-entity-graph: every edge needs 'relationshipType'")
        superseded_by = _superseded_by(edge)
        # 1.17.0 (main's 1.6.0): an entry gated off for this item is not planned, so it
        # cannot supersede anything either.
        if not _matches(item, _only_when(edge.get("onlyWhen"), rel)):
            continue
        touches_root = _is_root_side(edge.get("from")) or _is_root_side(edge.get("to"))
        if isinstance(edge.get("replaceUnplanned"), dict) and not created and not root_skipped:
            # A root this run created has no earlier links to reconcile.
            unplanned_specs.setdefault(rel, (edge["replaceUnplanned"], set()))
        each = edge.get("each")
        sources = _as_list(_walk(item, each)) if each else [item]
        for source in sources:
            if not isinstance(source, dict):
                source = {"value": source}
            if root_skipped and touches_root:
                # No root on this item (root.onlyWhen): counted, never reported as
                # unresolved, because nothing that was asked for is missing.
                edges_without_root += 1
                continue
            source_id, is_asset, from_name = _endpoint(
                edge.get("from"),
                source=source,
                root_id=root_id,
                asset_id=asset_id,
                lookup=lookup,
            )
            target_id, target_is_asset, to_name = _endpoint(
                edge.get("to"),
                source=source,
                root_id=root_id,
                asset_id=asset_id,
                lookup=lookup,
            )
            if source_id is None or target_id is None:
                missing = "from" if source_id is None else "to"
                declared = from_name if missing == "from" else to_name
                if declared is None:
                    # Nothing was declared on that side, so nothing is missing.
                    continue
                # Declared and not resolvable: reported, never invented. The
                # graph projection merges an edge with MATCH (a) MATCH (b) MERGE,
                # so a missing endpoint is a silent no-op there — here is the
                # only place it can be noticed.
                unresolved.append(
                    {
                        "relationship_type": rel,
                        "from": from_name,
                        "to": to_name,
                        "missing": missing,
                    }
                )
                if isinstance(edge.get("replaceUnplanned"), dict):
                    # Only this edge's own misses: another edge of the type (on-screen
                    # names the participants already cover) misses by design.
                    unresolved_rels.add(rel)
                continue
            if source_id == target_id:
                # A self-link is rejected by the service for every shipped type;
                # it happens when two lists on one item name the same thing.
                continue
            metadata = _collect_metadata(edge, source, item=item)
            if edge.get("positionIdentity") == _OPEN:
                metadata[_POSITION_IDENTITY] = _OPEN
                missing = [
                    key for key in ("startTime", *_OPEN_REQUIRED) if metadata.get(key) in (None, "")
                ]
                if missing:
                    # The service refuses it with 400 anyway; refusing here names the
                    # edge and the fields instead of a status code.
                    raise ValueError(
                        f"materialize-entity-graph: open-identity edge {rel!r} needs "
                        f"{missing} in its metadata (map them with metadataPaths or "
                        "itemMetadataPaths)"
                    )
            key = (rel, source_id, target_id)
            if superseded_by and key not in planned:
                supersedable[key] = superseded_by
            planned.setdefault(key, (is_asset, metadata))
            if (
                rel in unplanned_specs
                and source_id == root_id
                and isinstance(edge.get("replaceUnplanned"), dict)
            ):
                unplanned_specs[rel][1].add(target_id)
            if is_asset and isinstance(edge.get("replaceOverlapping"), dict):
                replace_specs.setdefault((rel, source_id, target_id), edge["replaceOverlapping"])
            elif (
                is_asset
                and match_window
                and _window(metadata) is not None
                and _window(metadata)
                == _window({"startTime": item_window[0], "endTime": item_window[1]})
            ):
                # 1.17.0: 1.6.0's root.matchWindow also moved the item's asset links that
                # carry an earlier window of it. One implementation: the same removal as
                # replaceOverlapping, at matchWindow's floor (strictly above it).
                replace_specs.setdefault(key, {"minOverlap": match_window["minOverlap"] + 1e-9})
                moved_keys.add(key)
            describe_path = str(edge.get("describeTargetPath") or "").strip()
            if describe_path and not target_is_asset and target_id != root_id:
                text = " ".join(str(_walk(source, describe_path) or "").split())
                if text:
                    descriptions.setdefault(target_id, text)
                    flag_path = str(edge.get("targetUnverifiedWhenPath") or "").strip()
                    flag_meta = edge.get("targetUnverifiedMetadata")
                    if (
                        flag_path
                        and isinstance(flag_meta, dict)
                        and _walk(source, flag_path) in (True, "true")
                    ):
                        describe_extra.setdefault(target_id, dict(flag_meta))

    # 1.17.0 (main's 1.6.0 supersededBy): an edge the same item also plans as a stronger
    # type between the same two entities is not written. A person named in an interview
    # who also speaks in it is a participant; a mentions edge beside has-participant
    # would say the interview merely names them.
    for key, types in supersedable.items():
        _rel, source_id, target_id = key
        if any((t, source_id, target_id) in planned for t in types if t != _rel):
            del planned[key]
            replace_specs.pop(key, None)
            moved_keys.discard(key)
            edges_superseded += 1

    #: Every link this invocation writes or keeps: never removed as an overlap.
    planned_keys = {
        _link_key(rel, source_id, target_id, metadata)
        for (rel, source_id, target_id), (_, metadata) in planned.items()
    }

    # 1.11.0: participants an earlier run linked and this run resolved to nobody. Not
    # when a declared endpoint of the type went unresolved: that participant may be the
    # one an earlier link names. Every root-sourced target of the type is kept, whichever
    # edge planned it.
    for rel, (unplanned_spec, edge_targets) in unplanned_specs.items():
        if not edge_targets or rel in unresolved_rels:
            continue
        slot_key = str(unplanned_spec.get("keepUnclaimed") or "").strip()
        claimed_slots = {
            str(metadata.get(slot_key)).strip()
            for (r, s_id, _t), (_, metadata) in planned.items()
            if slot_key and r == rel and s_id == root_id and metadata.get(slot_key)
        }
        edges_replaced += _replace_unplanned_links(
            client,
            unplanned_spec,
            rel,
            root_id,
            {t for (r, s_id, t) in planned if r == rel and s_id == root_id},
            item,
            asset_id=asset_id,
            log=log,
            claimed_slots=claimed_slots,
        )
        edges_replaced += _remove_orphan_windows(
            client,
            unplanned_spec,
            rel,
            root_id,
            item,
            asset_id=asset_id,
            asset_targets={t for (r, s_id, t) in planned if r == rel and s_id == asset_id},
            planned_keys=planned_keys,
            log=log,
        )

    #: 1.11.0 ``containedExceptWindowsOf``: rel -> the asset's other roots' windows.
    other_root_windows: dict[str, list[tuple[float, float]]] = {}
    #: 1.17.0 (root.matchWindow): earlier-window asset links moved to this run's window.
    edges_moved = 0

    for (rel, source_id, target_id), (is_asset, metadata) in planned.items():
        # An asset is not an entity and has no relationship list of its own worth
        # reading here. The TARGET's list returns both directions, so an inbound
        # asset edge is visible on it without reading the asset, which on a long
        # programme would also return every other item's link.
        #
        # The target, not the root (1.2.1). Reading the root was right only for
        # asset -> root (contains-interview), where the two are the same entity. For
        # asset -> person the root's list never contains the edge, so every redrive
        # re-posted every asset -> person link, and the Entity Service, which minted
        # a fresh id per POST, stored each one again.
        if metadata.get(_POSITION_IDENTITY) == _OPEN:
            # An open link's id does not cover its end, so "already linked" is not the
            # question: the service updates the same row in place when the end or the
            # liveness moved, and converges when nothing did.
            client.link(
                source_id=source_id,
                target_id=target_id,
                relationship_type=rel,
                metadata=metadata,
                is_asset_source=is_asset,
            )
            edges_created += 1
            continue
        read_from = target_id if is_asset else source_id
        spec = replace_specs.get((rel, source_id, target_id))
        if spec is not None:
            roots_rel = str(spec.get("containedExceptWindowsOf") or "").strip()
            if roots_rel and roots_rel not in other_root_windows:
                other_root_windows[roots_rel] = _root_windows(
                    client, roots_rel, asset_id=asset_id, root_id=root_id
                )
            # Before the "already linked" check, so a run whose window is unchanged
            # still clears the copies earlier re-runs left beside it.
            removed_here = _replace_overlapping_links(
                client,
                spec,
                rel,
                source_id,
                target_id,
                metadata,
                planned_keys=planned_keys,
                log=log,
                other_windows=other_root_windows.get(roots_rel) if roots_rel else None,
                pipeline_id=(
                    str(ctx.pipeline_id or "")
                    if (rel, source_id, target_id) in moved_keys
                    else None
                ),
            )
            if (rel, source_id, target_id) in moved_keys:
                edges_moved += removed_here
            else:
                edges_replaced += removed_here
        known = client.existing_links(
            read_from,
            relationship_type=rel,
            counterpart_id=source_id if read_from == target_id else target_id,
        )
        key = _link_key(rel, source_id, target_id, metadata)
        if key in known:
            edges_existing += 1
            continue
        if _target_is_constrained(client.cardinality(rel)) and _replace_stale_link(
            client, rel, source_id, target_id, log=log, is_asset_source=is_asset
        ):
            edges_replaced += 1
        client.link(
            source_id=source_id,
            target_id=target_id,
            relationship_type=rel,
            metadata=metadata,
            is_asset_source=is_asset,
        )

    # One ordered batch for every removal and link. It raises, naming every operation,
    # when any is rejected or the service never attempted it.
    link_created, link_existing = client.link_outcomes(client.flush())
    edges_created += link_created
    edges_existing += link_existing

    described = _describe_targets(
        ctx,
        config,
        descriptions,
        asset_id=asset_id,
        log=log,
        extra=describe_extra,
        contributions=client.contributions,
    )

    log.info(
        JOURNAL_MATERIALIZED,
        extra={
            "entity_id": root_id,
            "entity_type_id": entity_type_id,
            "root_created": created,
            "edges_created": edges_created,
            "edges_existing": edges_existing,
            "edges_replaced": edges_replaced,
            "edges_unresolved": len(unresolved),
            "edges_superseded": edges_superseded,
            "edges_without_root": edges_without_root,
            "root_match": root_match,
            "edges_moved": edges_moved,
            "service_calls": client.calls + client.requests,
            "asset_id": asset_id,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
        },
    )

    # 1.17.0 (main's 1.6.0): each key only when its option is declared.
    superseded_out = {"edges_superseded": edges_superseded} if reports_superseded else {}
    match_out = (
        {
            "root_match": root_match,
            "root_window_overlap": None if root_overlap is None else round(root_overlap, 3),
            "root_renamed": root_renamed,
            "edges_moved": edges_moved,
        }
        if match_window and not root_skipped
        else ({"edges_moved": edges_moved} if match_window else {})
    )
    root_gate_out = (
        {"edges_without_root": edges_without_root, "root_skipped": root_skipped}
        if root_gate is not None
        else {}
    )
    return NodeOutput(
        data={
            "skipped": False,
            "entity_id": root_id,
            "entity_type_id": entity_type_id,
            "name": name if root_renamed else (root.get("name") or name),
            "external_id": ext_value,
            "created": created,
            # 1.4.0: an existing minted root whose declared metadata was rewritten.
            "updated": root_updated,
            "edges_created": edges_created,
            # Already present, so a redrive is a no-op rather than a doubling.
            "edges_existing": edges_existing,
            # Single-link edges whose anchors moved on a re-run: the stale link was
            # deleted and this run's posted in its place (counted in edges_created).
            "edges_replaced": edges_replaced,
            # Declared but not resolvable. Reported because the graph projection
            # would accept and silently drop them.
            "edges_unresolved": unresolved,
            # 1.9.0: edge targets given the description their edge carries
            # (describeTargetPath): written, unchanged, human_edit (left alone), failed.
            "targets_described": described,
            **superseded_out,
            **root_gate_out,
            **match_out,
            "service_calls": client.calls + client.requests,
        }
    )

/**
 * The entity graph read — `GET /v1/entities/{id}/graph`.
 *
 * Types mirror `contracts/entity-graph/graph.schema.json`, which is the pinned
 * graph contract. Kept in this file rather than in `types.ts` so the
 * shape and the fetch that produces it move together; the contract is closed, so
 * these interfaces are exhaustive rather than a convenient subset.
 *
 * ## The query fires on LAUNCH, never on page render
 *
 * That is an acceptance clause, not an optimisation: *"the first graph query
 * fires on launch (never page render)"*. It is enforced by the `enabled`
 * argument, which the modal passes its own `isOpen` — the same lazy shape
 * `useAssetGraph` uses for the asset-detail modal. The catch with that
 * shape: a read gated on `enabled` sits at `pending` / `fetchStatus: idle`
 * forever until it is allowed to run, so nothing derived from it may treat
 * `isPending` as "settled with nothing".
 *
 * ## Server policy is READ, never assumed
 *
 * `truncation.nodes.cap` and `truncation.edgePageSize` are echoed by the server
 * precisely so the client does not hardcode 500/25. The footer renders what
 * arrived.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, ApiError, API_ERROR_CODES, type ApiResponse } from '@/shared/api';
import type { GraphEdge, GraphNode, GraphTruncation } from '@/shared/components/graph';
import { shouldRetryQuery } from '@/lib/queryClient';

/**
 * The vertex, edge and truncation shapes are the SHARED ones, by alias.
 *
 * They were declared here and re-declared, field for field, in asset detail's graph
 * — two structurally identical contracts that disagreed on names (`title` vs `name`,
 * `relationshipType` vs `label`) and therefore could not share a renderer. Aliasing
 * the shared types instead of restating them means this feature cannot drift from the
 * component that draws it: a field added to one is added to both, and a field renamed
 * in one fails to compile in the other.
 *
 * Only {@link EntityGraphFocus} stays local — the focus is this endpoint's own
 * vocabulary (`entityId`), and the shared package deliberately takes a plain
 * `focusId` argument rather than learning any caller's focus shape.
 *
 * What the aliased fields mean, since the definitions now live elsewhere:
 * `subtype` is the type WITHIN `kind` — an entity type slug for entities, a MEDIA
 * type for assets, which is why it is not called `entityType`. `undisplayedEdgeCount`
 * is the incident edges the server withheld, rendered as a count-only chip because
 * there is no cursor to load a node's next edge page yet.
 */
export type EntityGraphNode = GraphNode;
export type EntityGraphEdge = GraphEdge;
export type EntityGraphTruncation = GraphTruncation;

/** Which surface a node deep-links to. Widened to `string` by the shared contract. */
export type GraphNodeKind = EntityGraphNode['kind'];

export interface EntityGraphFocus {
  entityId: string;
  /** As {@link EntityGraphNode.subtype} — the focus may be an asset. */
  subtype: string | null;
  title: string | null;
  /** `false` = the entity exists but was never projected — the empty state. */
  present: boolean;
}

export interface EntityGraph {
  focus: EntityGraphFocus;
  nodes: EntityGraphNode[];
  edges: EntityGraphEdge[];
  truncation: EntityGraphTruncation;
}

export interface EntityGraphParams {
  /** 1-5. The modal seeds this from the view's `graph.defaultDepth`. */
  depth: number;
  /**
   * The active relationship-type filter. EMPTY means unfiltered — the parameter
   * is omitted entirely rather than sent blank, because the server treats a
   * present-but-empty list as a typed 400 (it refuses to silently stop
   * filtering).
   */
  relationshipTypes: readonly string[];
}

/** Query key — carries every parameter that changes the response. */
export function entityGraphKey(entityId: string, params: EntityGraphParams) {
  return [
    'entities',
    entityId,
    'graph',
    params.depth,
    // Sorted so two selections of the same types in a different click order are
    // ONE cache entry rather than two.
    [...params.relationshipTypes].sort().join(','),
  ] as const;
}

// Boundary mapper

const asArray = <T>(value: unknown): T[] => (Array.isArray(value) ? (value as T[]) : []);
const asRecord = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
const asString = (value: unknown): string => (typeof value === 'string' ? value : '');
const asNullableString = (value: unknown): string | null =>
  typeof value === 'string' ? value : null;
const asCount = (value: unknown): number =>
  typeof value === 'number' && Number.isFinite(value) ? value : 0;

function toNode(raw: unknown): EntityGraphNode {
  const node = asRecord(raw);
  return {
    id: asString(node.id),
    // Anything other than the two known kinds is treated as an entity, which is
    // the navigable default; an unknown kind must not become a broken deep link.
    kind: node.kind === 'asset' ? 'asset' : 'entity',
    subtype: asNullableString(node.subtype),
    title: asNullableString(node.title),
    tombstone: node.tombstone === true,
    undisplayedEdgeCount: asCount(node.undisplayedEdgeCount),
  };
}

function toEdge(raw: unknown): EntityGraphEdge {
  const edge = asRecord(raw);
  return {
    id: asString(edge.id),
    source: asString(edge.source),
    target: asString(edge.target),
    relationshipType: asString(edge.relationshipType),
    startDate: asNullableString(edge.startDate),
    endDate: asNullableString(edge.endDate),
  };
}

/**
 * Normalise the wire payload into a real {@link EntityGraph}.
 *
 * This module used to return `response.data` directly, which made `EntityGraph` a
 * TypeScript *claim* about a payload nobody checked — and every consumer was then
 * written against a type the runtime did not guarantee. That produced three real
 * crashes of the same shape (a payload with `edges` and no `nodes` passing an
 * `Array.isArray(graph.edges)` guard and then throwing inside a `graph.nodes`
 * loop), each fixed at its own call site. The fourth consumer would have written
 * the fourth guard, and a green unit suite would not have caught it, because the
 * fixtures are hand-written and well-formed by construction.
 *
 * So the shape is guaranteed HERE, at the boundary, matching the rest of the
 * feature (`toRelationshipType` and friends in `./index.ts`) — graph was the one
 * exception, which made this an inconsistency as well as a risk.
 *
 * Every field is given a definite type rather than trusted: `nodes`/`edges`
 * become arrays, `truncation` an object of numbers, and `focus.present` a
 * definite boolean. `present` defaults to FALSE for a missing value, because
 * `false` means "the entity exists but was never projected" — the empty state,
 * which is the safe thing to draw for a payload that did not say.
 *
 * Note that the exported pure functions in `../view-renderer/graph/` KEEP their
 * own guards. They are not redundant: those take a graph argument from any
 * caller, and their guards are pinned by regression tests that pass `undefined`
 * and `{ nodes: [] }` deliberately. What this mapper removes is the need for a
 * NEW consumer of the hook to add one.
 */
export function toEntityGraph(raw: unknown): EntityGraph {
  const data = asRecord(raw);
  const focus = asRecord(data.focus);
  const truncation = asRecord(data.truncation);
  const nodeTruncation = asRecord(truncation.nodes);

  return {
    focus: {
      entityId: asString(focus.entityId),
      subtype: asNullableString(focus.subtype),
      title: asNullableString(focus.title),
      present: focus.present === true,
    },
    nodes: asArray<unknown>(data.nodes).map(toNode),
    edges: asArray<unknown>(data.edges).map(toEdge),
    truncation: {
      nodes: {
        loaded: asCount(nodeTruncation.loaded),
        total: asCount(nodeTruncation.total),
        cap: asCount(nodeTruncation.cap),
        truncated: nodeTruncation.truncated === true,
      },
      edgePageSize: asCount(truncation.edgePageSize),
    },
  };
}

/**
 * The neighborhood, fetched only while `enabled`.
 *
 * No `placeholderData`: a depth or filter change is a different neighborhood, not a
 * next page, so keeping the previous one would paint edges that the new parameters
 * exclude, and here that would be actively misleading: a
 * graph whose lines do not match its filter chips.
 *
 * `staleTime` is 60s because depth is a control a reader SWEEPS: 2, then 3, then back
 * to 2 to compare. Depth rides in the query key, so each is its own entry, and at the
 * default `staleTime: 0` every step back re-walked a graph the cache was already
 * holding — the most expensive read on the page, repeated to show the same answer. A
 * minute is long enough to make a comparison free and short enough that a reader who
 * has just linked something sees it. Matches the asset graph hook and the entity name
 * map.
 */
/**
 * Whether a failed graph read was a timeout (504 or the client's own deadline).
 *
 * A timed-out read is the most expensive one on the page, and retrying it reruns the same
 * walk three more times: on a test deployment a 504 at depth 2 kept the modal on "Loading" for about
 * two minutes. The reader is told instead, and offered a shallower depth.
 */
export function isGraphTimeout(error: unknown): boolean {
  if (!ApiError.isApiError(error)) return false;
  return (
    Number(error.status) === 504 ||
    error.code === API_ERROR_CODES.TIMEOUT ||
    error.code === API_ERROR_CODES.UPSTREAM_TIMEOUT
  );
}

type RetryOption = boolean | number | ((failureCount: number, error: unknown) => boolean);

/**
 * Retry a failed graph read as the client's other queries are, except a timeout.
 *
 * `fallback` is the client's own default retry policy, so a client that turned retries
 * off (tests do) keeps them off here too.
 */
export function shouldRetryGraphRead(
  failureCount: number,
  error: unknown,
  fallback: RetryOption | undefined = shouldRetryQuery
): boolean {
  if (isGraphTimeout(error)) return false;
  if (typeof fallback === 'function') return fallback(failureCount, error);
  if (typeof fallback === 'number') return failureCount < fallback;
  return fallback !== false;
}

export function useEntityGraph(entityId: string, params: EntityGraphParams, enabled: boolean) {
  const queryClient = useQueryClient();
  const fallback = queryClient.getDefaultOptions().queries?.retry as RetryOption | undefined;
  return useQuery<EntityGraph>({
    queryKey: entityGraphKey(entityId, params),
    enabled: enabled && entityId !== '',
    staleTime: 60 * 1000,
    retry: (failureCount, error) => shouldRetryGraphRead(failureCount, error, fallback),
    queryFn: async () => {
      const search = new URLSearchParams({ depth: String(params.depth) });
      if (params.relationshipTypes.length > 0) {
        search.set('relationshipTypes', [...params.relationshipTypes].join(','));
      }
      // No leading slash (repo rule); the client owns the base path.
      const response = await api.get<ApiResponse<unknown>>(
        `entities/${encodeURIComponent(entityId)}/graph?${search.toString()}`
      );
      // Mapped, never trusted — see `toEntityGraph`.
      return toEntityGraph(response.data);
    },
  });
}

/**
 * useContextPayload — Constructs the Context Payload from current app state.
 *
 * Reads from:
 * - Current route (window.location.pathname)
 * - Asset Bin selection (assetBinStore)
 * - Active page context derived from the route
 * - React Query cache for asset detail data (storage URIs, metadata)
 *
 * Returns a structured payload matching the ContextPayload contract.
 */

import { useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useAssetBinItems } from '@/features/asset-bin/store/assetBinStore';
import { owningAssetId } from '@/shared/types/ref';
import { getFocusedRepresentationId } from '@/features/asset-detail/store/assetDetailStore';
import { getSelectedProfileId } from '@/features/search/store';
import { logger } from '@/utils/logger';
import { collectionIdFromPath } from '@/features/collections/paths';
import type { ResolvedReference } from '../mentions/types';

/** Maximum context payload size (256 KB transport limit). */
const MAX_PAYLOAD_BYTES = 256 * 1024;

/**
 * A resolved `@`-mention as carried in the context payload's `mentionedEntities`
 * section. CamelCase per the wire format; matches the
 * `contracts/context-payload/context-payload.schema.json` entry shape. Entries
 * carry only identifiers/display strings — never metadata values.
 */
export interface MentionedEntity {
  type: string;
  key: string;
  value: string;
  id: string;
  displayValue: string;
}

export interface ContextPayload {
  schemaVersion: string;
  currentPage: string;
  assetBinSelection: {
    /** Owning asset ids, deduped (an asset and a segment of it count once here). */
    assetIds: string[];
    /** Canonical reference keys of every item — a segment keeps its extent. */
    refKeys: string[];
    count: number;
  } | null;
  activePageContext: Record<string, unknown> | null;
  navigationHistory: Array<{ path: string; timestamp: string }>;
  actionHistory: Array<{ action: string; target: string; timestamp: string }>;
  /**
   * Resolved mentions from the composer. Optional: present only
   * when at least one mention resolved; omitted entirely for an empty array.
   */
  mentionedEntities?: MentionedEntity[];
}

/**
 * Resolve the source_original storage URI from the React Query cache
 * for a given asset ID. Returns undefined if not cached.
 */
function resolveAssetStorageUri(
  queryClient: { getQueryData: (key: unknown[]) => unknown },
  assetId: string
): string | undefined {
  try {
    // The asset detail query uses key ["assets", "detail", assetId]
    const cached = queryClient.getQueryData(['assets', 'detail', assetId]) as
      | {
          data?: {
            representations?: Array<{
              purposes?: string[];
              components?: Array<{
                locations?: Array<{ uri?: string; storageStatus?: string }>;
              }>;
            }>;
          };
        }
      | undefined;

    if (!cached?.data?.representations) return undefined;

    // Find source_original representation's URI
    for (const rep of cached.data.representations) {
      if (rep.purposes?.includes('source/original')) {
        for (const comp of rep.components || []) {
          for (const loc of comp.locations || []) {
            if (loc.uri && loc.storageStatus === 'available') {
              return loc.uri;
            }
          }
        }
      }
    }

    // Fallback: first available URI from any representation
    for (const rep of cached.data.representations) {
      for (const comp of rep.components || []) {
        for (const loc of comp.locations || []) {
          if (loc.uri && loc.storageStatus === 'available') {
            return loc.uri;
          }
        }
      }
    }
  } catch {
    // Cache miss or structure mismatch — that's fine
  }
  return undefined;
}

/**
 * Derive the active page context type from the current route.
 * Uses the queryClient to enrich with data from the React Query cache.
 */
export function derivePageContext(
  pathname: string,
  queryClient: { getQueryData: (key: unknown[]) => unknown }
): Record<string, unknown> | null {
  // Asset detail: /assets/{assetId}
  const assetDetailMatch = pathname.match(/^\/assets\/([^/]+)$/);
  if (assetDetailMatch) {
    const assetId = assetDetailMatch[1];
    const representationId = getFocusedRepresentationId();
    return {
      type: 'asset_detail',
      assetId,
      storageUri: resolveAssetStorageUri(queryClient, assetId),
      // The representation in focus, so a model-backed edit acts on what the user
      // is looking at instead of always defaulting to `source_original`. Omitted
      // rather than sent as null when nothing is focused — the agent should not be
      // handed an id that was never chosen. It is an identifier only: the runtime
      // still resolves the bytes server-side against this tenant's asset tree.
      ...(representationId ? { representationId } : {}),
    };
  }

  // Assets list/search: /assets
  if (pathname === '/assets' || pathname.startsWith('/assets?')) {
    return {
      type: 'search',
      query: new URLSearchParams(window.location.search).get('q') || '',
    };
  }

  // The search page itself: /search
  //
  // Previously absent, so the one page whose entire purpose is a query contributed NO
  // context and fell through to `return null` — asking the assistant "why so few
  // results?" while looking at a search sent it nothing about that search. `/assets`
  // above already reported `type: 'search'`, which made the omission easy to miss.
  //
  // Carries the query, the semantic flag and the chosen profile, because those three
  // decide what the results ARE: the same words under a different profile, or with
  // semantic off, are a different search. Identifiers only — never result rows or
  // metadata values.
  if (pathname === '/search' || pathname.startsWith('/search?')) {
    const params = new URLSearchParams(window.location.search);
    const profileId = getSelectedProfileId();
    return {
      type: 'search',
      query: params.get('q') || '',
      semantic: params.get('semantic') === 'true',
      // Omitted rather than `null` when following the tenant default: the assistant
      // should not be told an id that was never chosen.
      ...(profileId ? { profileId } : {}),
    };
  }

  // Pipeline canvas: /workflows/canvas/{pipelineId}, or /workflows/canvas for a new one.
  // (An `executionId` turns it into the read-only replay, which the assistant cannot edit.)
  // The graph itself is not sent here: the assistant reads it with `canvas_get_pipeline`.
  const canvasMatch =
    pathname.match(/^\/workflows\/canvas(?:\/([^/]+))?\/?$/) ??
    pathname.match(/^\/workflows\/pipelines\/([^/]+)\/canvas/);
  const replay = new URLSearchParams(window.location.search).has('executionId');
  if (canvasMatch && !replay) {
    return {
      type: 'canvas',
      ...(canvasMatch[1] ? { pipelineId: canvasMatch[1] } : {}),
      definitionTruncated: false,
    };
  }

  // Pipeline detail: /workflows/pipelines/{id}
  const pipelineMatch = pathname.match(/^\/workflows\/pipelines\/([^/]+)$/);
  if (pipelineMatch) {
    return {
      type: 'canvas',
      pipelineId: pipelineMatch[1],
    };
  }

  // Collections: one collection's page (the static list, types and orphaned pages are not one)
  const collectionId = collectionIdFromPath(pathname);
  if (collectionId) {
    return {
      type: 'collection',
      collectionId,
    };
  }

  // Upload page
  if (pathname.startsWith('/uploads')) {
    return { type: 'upload', status: 'idle' };
  }

  // Settings
  if (pathname.startsWith('/settings')) {
    return { type: 'settings' };
  }

  // Dashboard
  if (pathname === '/' || pathname === '') {
    return { type: 'dashboard' };
  }

  return null;
}

/**
 * Map the composer's `ResolvedReference[]` to the wire `mentionedEntities`
 * entries. A pure structural projection — carries only identifiers/display
 * strings, never metadata values.
 */
function toMentionedEntities(resolvedMentions: ResolvedReference[]): MentionedEntity[] {
  return resolvedMentions.map((m) => ({
    type: m.type,
    key: m.key,
    value: m.value,
    id: m.id,
    displayValue: m.displayValue,
  }));
}

/**
 * Attach `mentionedEntities` to the payload, budget-counted within the 256 KB
 * cap. If the payload with mentions would exceed the cap, drop mentions from
 * the END of the array until it fits (logging the dropped count); the other
 * context sections are never truncated to make room for mentions. An empty
 * array leaves the key absent entirely (the contract marks it optional).
 */
function attachMentionedEntities(
  payload: ContextPayload,
  resolvedMentions: ResolvedReference[]
): void {
  if (resolvedMentions.length === 0) {
    return;
  }

  const entries = toMentionedEntities(resolvedMentions);
  payload.mentionedEntities = entries;

  let dropped = 0;
  while (
    payload.mentionedEntities.length > 0 &&
    JSON.stringify(payload).length > MAX_PAYLOAD_BYTES
  ) {
    // Drop from the END — earlier mentions are kept preferentially.
    payload.mentionedEntities.pop();
    dropped += 1;
  }

  if (dropped > 0) {
    logger.warn('[Chat] Dropped mentions from context payload to fit 256KB cap', {
      droppedCount: dropped,
      keptCount: payload.mentionedEntities.length,
    });
  }

  // If every mention was dropped, omit the key entirely.
  if (payload.mentionedEntities.length === 0) {
    delete payload.mentionedEntities;
  }
}

/**
 * Hook that builds the current context payload on demand.
 * Called at message-send time (not on every render).
 *
 * Uses useQueryClient to access cached asset/pipeline/collection data
 * so the context payload includes storage URIs and metadata without
 * extra API calls. Accepts the composer's resolved `@`-mentions and, when
 * present, attaches them as the `mentionedEntities` section.
 */
export function useContextPayload(): (resolvedMentions?: ResolvedReference[]) => ContextPayload {
  const binItems = useAssetBinItems();
  const queryClient = useQueryClient();

  const buildPayload = useCallback(
    (resolvedMentions: ResolvedReference[] = []): ContextPayload => {
      const pathname = window.location.pathname;

      // Build Asset Bin selection
      const assetBinSelection =
        binItems.length > 0
          ? {
              assetIds: Array.from(
                new Set(
                  binItems.flatMap((item) => {
                    const id = owningAssetId(item.ref);
                    return id ? [id] : [];
                  })
                )
              ),
              refKeys: binItems.map((item) => item.refKey),
              count: binItems.length,
            }
          : null;

      // Build active page context (enriched from query cache)
      const activePageContext = derivePageContext(pathname, queryClient);

      const payload: ContextPayload = {
        schemaVersion: '1.0.0',
        currentPage: pathname,
        assetBinSelection,
        activePageContext,
        navigationHistory: [],
        actionHistory: [],
      };

      // Enforce 256 KB transport limit
      const serialized = JSON.stringify(payload);
      if (serialized.length > MAX_PAYLOAD_BYTES) {
        // Truncate the largest field (usually canvas definition)
        if (payload.activePageContext?.type === 'canvas') {
          payload.activePageContext = {
            ...payload.activePageContext,
            definition: null,
            definitionTruncated: true,
          };
        }
      }

      // Attach resolved mentions last, budget-counted within the same cap.
      attachMentionedEntities(payload, resolvedMentions);

      return payload;
    },
    [binItems, queryClient]
  );

  return buildPayload;
}

/**
 * Per-representation version history + restore.
 *
 * `GET  /assets/{id}/representations/{rep}/versions` → `{currentVersionId, versions[]}`
 * `POST /assets/{id}/representations/{rep}/versions/{versionId}/restore` answers 202:
 * the connector copies the bytes back in storage and the restored bytes appear shortly
 * after as a NEW version through ingest. Restore never overwrites history.
 *
 * History is fetched lazily (the deck's ⧗ fan enables the query on expand).
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { assetDetailKeys } from './keys';

/** A derived representation rendered from a given source version. */
export interface ProducedDerivative {
  representationId: string;
  purposes: string[];
  renderedAt?: string | null;
  runId?: string | null;
}

/** One version row of a representation. `label` (v1, v2, …) is a position and may shift. */
export interface RepresentationVersion {
  versionId: string;
  /** Display label: the version's position in storage order. May shift; never an identity. */
  label: string;
  /** Sort key; the API returns rows in ascending storage order. */
  orderKey: string;
  current: boolean;
  changelog?: string | null;
  /** When this version was registered (every row has it, the first one included). */
  createdAt?: string | null;
  updatedAt?: string | null;
  updatedBy?: string | null;
  /** Producing execution id when the version was run-produced. */
  createdByRunId?: string | null;
  /** The versionId this version was restored from. */
  restoredFrom?: string | null;
  sizeBytes?: number | null;
  contentHash?: string | null;
  technical?: Record<string, unknown>;
  /** The S3 object version these bytes are, when known. */
  objectVersionId?: string | null;
  /**
   * False when the version's bytes no longer exist: overwritten in an unversioned
   * bucket, or removed from S3. The row stays; play, download and restore do not.
   */
  restorable?: boolean;
  /** When S3 removed the version (`restorable` is then false). */
  removedAt?: string | null;
  /** Recorded from the bucket's version history on sync, not from an event. */
  imported?: boolean;
  /** Recorded from a late storage event. */
  late?: boolean;
  /** Renditions produced from this version. */
  derivatives?: ProducedDerivative[];
}

/** The current version's identity, as the version list reports it. */
export interface CurrentVersionDetail {
  versionId: string;
  label: string;
  objectVersionId?: string | null;
  /** When the same bytes were last seen again, and as which S3 object version. */
  lastSeenAt?: string | null;
  lastSeenObjectVersionId?: string | null;
  sizeBytes?: number | null;
  updatedAt?: string | null;
  derivatives?: ProducedDerivative[];
}

/**
 * The representation's restore request. One is in flight at a
 * time: `requested` until the copy registers (`completed`, naming the new version),
 * the Worker reports it failed (`failed`), or it has neither after five minutes
 * (`expired`).
 */
export interface RestoreRequestState {
  status: 'requested' | 'completed' | 'failed' | 'expired';
  /** The version being restored. */
  versionId: string;
  requestedAt: string;
  /** The version the copy registered as (`completed`). */
  resultVersionId?: string | null;
  /** Why the copy failed (`failed`), e.g. `NoSuchVersion`. */
  error?: string | null;
  failedAt?: string | null;
}

export interface RepresentationVersionHistory {
  currentVersionId: string;
  currentDetail?: CurrentVersionDetail;
  /** The retention last applied: versions kept (current included; 0 = all), and why. */
  retention?: { maxVersions: number; source: string };
  /** Storage order, ascending. INCLUDES the current version. */
  versions: RepresentationVersion[];
  /** The latest restore request, when there has been one. */
  restoreRequest?: RestoreRequestState | null;
}

/** What `POST .../versions/{versionId}/restore` answers (202). */
export interface RestoreRequested {
  assetId: string;
  representationId: string;
  versionId: string;
  connectorId: string;
  objectVersionId?: string | null;
  status: 'requested';
  requestedAt?: string;
  /** True when the same restore was already in flight and nothing was copied again. */
  duplicate?: boolean;
}

export const versionHistoryKey = (assetId: string, repId: string) =>
  [...assetDetailKeys.detail(assetId), 'representations', repId, 'versions'] as const;

/**
 * Lazily fetch a representation's version history (enable on fan expand).
 * Rows arrive in storage order (ascending); the deck renders newest-first by `orderKey`.
 */
export function useRepresentationVersions(
  assetId: string | undefined,
  repId: string | undefined,
  enabled: boolean
) {
  return useQuery({
    queryKey: versionHistoryKey(assetId ?? '', repId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<RepresentationVersionHistory>>(
        `assets/${encodeURIComponent(assetId!)}/representations/${encodeURIComponent(repId!)}/versions`
      );
      return response.data;
    },
    enabled: !!assetId && !!repId && enabled,
    staleTime: 15 * 1000,
    // While a restore is in flight the listing is polled, so the deck sees the copy
    // register (or the Worker report it failed) without a manual refresh.
    refetchInterval: (query) =>
      query.state.data?.restoreRequest?.status === 'requested' ? RESTORE_POLL_INTERVAL_MS : false,
  });
}

/** How often the version listing is polled while a restore is in flight. */
export const RESTORE_POLL_INTERVAL_MS = 3000;

/** How long to wait before refreshing after a restore request: ingest is asynchronous. */
export const RESTORE_REFRESH_DELAY_MS = 4000;

/**
 * Request a restore of one version. The answer is 202: nothing has changed yet. The
 * connector copies the bytes back and ingest records a new version shortly after, so
 * the version list and the asset are invalidated immediately and again after a delay.
 * 409 means the bytes are gone, or (`RESTORE_IN_PROGRESS`) another version of this file is
 * being restored; 422 CONNECTOR_READ_ONLY means the connector cannot write. A repeat of a
 * restore already in flight answers 202 with `duplicate: true` and copies nothing.
 */
export function useRestoreRepresentationVersion(assetId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ repId, versionId }: { repId: string; versionId: string }) => {
      const response = await api.post<ApiResponse<RestoreRequested>>(
        `assets/${encodeURIComponent(assetId)}/representations/${encodeURIComponent(repId)}/versions/${encodeURIComponent(versionId)}/restore`
      );
      return response.data;
    },
    onSuccess: (_data, { repId }) => {
      const refresh = () => {
        queryClient.invalidateQueries({ queryKey: versionHistoryKey(assetId, repId) });
        queryClient.invalidateQueries({ queryKey: assetDetailKeys.detail(assetId), exact: true });
        queryClient.invalidateQueries({
          queryKey: [...assetDetailKeys.detail(assetId), 'playback'],
        });
      };
      refresh();
      // The new version arrives through ingest, a moment after the 202.
      setTimeout(refresh, RESTORE_REFRESH_DELAY_MS);
    },
  });
}

/** What `POST /assets/{id}/link-as-version` answers. */
export interface LinkAsVersionResult {
  /** The asset that gained the version (the target). */
  assetId: string;
  representationId: string;
  versionId: string;
  previousVersionId: string | null;
  /** The asset that was merged in, and no longer exists. */
  mergedAssetId: string;
  movedDerivatives: number;
}

/**
 * Make `assetId` the next version of `targetAssetId`: its file
 * becomes the target's newest source version and the asset itself is deleted. The
 * caller should navigate to the target afterwards, since this asset is gone.
 */
export function useLinkAsVersion(assetId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ targetAssetId }: { targetAssetId: string }) => {
      const response = await api.post<ApiResponse<LinkAsVersionResult>>(
        `assets/${encodeURIComponent(assetId)}/link-as-version`,
        { targetAssetId }
      );
      return response.data;
    },
    onSuccess: (result) => {
      queryClient.removeQueries({ queryKey: assetDetailKeys.detail(assetId) });
      queryClient.invalidateQueries({ queryKey: assetDetailKeys.detail(result.assetId) });
      queryClient.invalidateQueries({ queryKey: assetDetailKeys.lists() });
    },
  });
}

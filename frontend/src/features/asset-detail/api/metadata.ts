/**
 * Asset Metadata tab data plane.
 *
 * - `useAssetMetadataRead` — the RAW one-call read (`GET /assets/{id}/metadata`):
 *   mirror values with user keys verbatim + per-namespace
 *   version metadata (active/candidate/count/provenance). This is the
 *   consumer shape — unlike the legacy normalized hook it drops nothing.
 * - `usePromoteMetadataVersion` — `POST …/metadata/{ns}/versions/{n}/promote`
 *   (repoint) for the ⚠ candidate banner's Review action.
 * - `useUpdateAssetCore` — PATCH `/assets/{id}`: the title (core plane).
 * - `useUpdateAssetBase` — PATCH `/assets/{id}/base`: description and tags, the
 *   asset's `descriptive.base` metadata.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { Provenance } from '@/shared/provenance/types';
import { api } from '@/shared/api';
import type { ApiListResponse, ApiResponse } from '@/shared/api';
import { assetDetailKeys } from './keys';

/** Per-namespace version metadata from the alias-resolved read. */
export interface MetadataNamespaceEntry {
  namespace: string;
  activeVersion: number | null;
  versionCount: number;
  /** Parked gate-held version awaiting promote (⚠ banner). */
  candidateVersion: number | null;
  provenance: MetadataProvenance | null;
  updatedAt: string | null;
  complianceStatus: string;
}

/**
 * Attribution for the version a namespace card is showing — production when one
 * is promoted, otherwise the parked candidate (`state` says which, so candidate
 * attribution is never read as the live value's).
 *
 * `createdByRunId` is a **node**-run id and cannot be turned into a name by any
 * read API; `executionId` is the producing pipeline execution, which resolves to
 * a friendly pipeline name. Carries no metadata values.
 */
export interface MetadataProvenance {
  origin?: string;
  createdBy?: string;
  createdByRunId?: string;
  executionId?: string;
  modelId?: string;
  confidence?: number;
  createdAt?: string;
  version?: number;
  state?: 'production' | 'candidate';
  /**
   * The ONE provenance stamp recorded on the version that wrote the value
   * (contracts/events/provenance.defs.schema.json): who wrote it, the verified
   * writer run, and every model call whose output is in it — with every name as it
   * was when written.
   */
  provenance?: Provenance | null;
}

/** The raw one-call metadata read (user keys under `metadata` are verbatim). */
export interface AssetMetadataRead {
  metadata: Record<string, Record<string, unknown>>;
  namespaces: MetadataNamespaceEntry[];
  schemas: unknown[];
  complianceStatus: string;
  validationErrors: unknown[];
}

const metadataReadKey = (assetId: string) =>
  [...assetDetailKeys.metadata(assetId), 'read'] as const;

/** Fetch the raw alias-resolved metadata read (consumer shape). */
export function useAssetMetadataRead(assetId: string | undefined) {
  return useQuery({
    queryKey: metadataReadKey(assetId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<AssetMetadataRead>>(
        `assets/${encodeURIComponent(assetId!)}/metadata`
      );
      return response.data;
    },
    enabled: !!assetId,
    staleTime: 30 * 1000,
  });
}

/** Promote a namespace version to production (repoint). */
export function usePromoteMetadataVersion(assetId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ namespace, version }: { namespace: string; version: number }) => {
      const response = await api.post<
        ApiResponse<{ assetId: string; namespace: string; version: number }>
      >(
        `assets/${encodeURIComponent(assetId)}/metadata/${encodeURIComponent(namespace)}/versions/${version}/promote`
      );
      return response.data;
    },
    onSuccess: (_data, { namespace }) => {
      queryClient.invalidateQueries({ queryKey: metadataReadKey(assetId) });
      queryClient.invalidateQueries({
        queryKey: [...assetDetailKeys.metadata(assetId), 'versions', namespace],
      });
    },
  });
}

/** Per-namespace gate outcome from a user patch (`results[]`). */
export interface MetadataWriteResult {
  namespace: string;
  version: number | null;
  /** `production` (mirror advanced) or `candidate` (parked, ⚠ review). */
  state: 'production' | 'candidate';
  writeMode?: string;
  versioned?: boolean;
}

/** Response of a successful user-patch write. */
export interface MetadataPatchResponse {
  assetId: string;
  complianceStatus: string;
  results: MetadataWriteResult[];
}

/**
 * Single-field user patch on a namespace (user-patch form).
 *
 * The write is `{ [namespace]: { [field]: value } }` — the four-step server
 * enforcement (validate → editability → grants → gate) decides whether the
 * write lands as `production` or `candidate`. The mutation resolves with the
 * per-namespace `results[]` so the caller can key the candidate-outcome toast
 * off `results[].state`; a 422 rejects with an `ApiError` carrying
 * `validationErrors` (field-level), a 403 with the grant `FORBIDDEN` message.
 * Optimistic-off: the read is invalidated only on success.
 */
export function useUpdateNamespaceField(assetId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      namespace,
      field,
      value,
    }: {
      namespace: string;
      field: string;
      value: unknown;
    }) => {
      const response = await api.patch<ApiResponse<MetadataPatchResponse>>(
        `assets/${encodeURIComponent(assetId)}/metadata`,
        { [namespace]: { [field]: value } }
      );
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: metadataReadKey(assetId) });
    },
  });
}

/** One MetaVersion row from the namespace history (newest-first list). */
/**
 * One committed version of a namespace, as `GET …/metadata/{ns}/versions` sends it.
 *
 * camelCase, because that is the wire. This type used to declare snake_case
 * (`created_by`, `created_at`) against a camelCase response, so every read of
 * an author or a date was `undefined` and the history rows rendered with neither
 * — the panel showed a list of version numbers and nothing about who wrote them
 * or when. Nothing typechecked wrong; the shape was simply not the payload.
 */
export interface MetadataVersionRecord {
  version: number;
  value: Record<string, unknown> | null;
  origin: string | null;
  createdBy: string | null;
  /** Node-run id — cannot be resolved to a name by any read API. */
  createdByRunId: string | null;
  /** `user | api_key | service | workflow` — what kind of actor wrote it. */
  createdByType?: 'user' | 'api_key' | 'service' | 'workflow' | null;
  /** The producing pipeline execution, for a workflow write. */
  executionId?: string | null;
  /** The ONE provenance stamp recorded on this version. */
  provenance?: Provenance | null;
  confidence: number | null;
  createdAt: string | null;
}

const metadataVersionsKey = (assetId: string, namespace: string) =>
  [...assetDetailKeys.metadata(assetId), 'versions', namespace] as const;

/**
 * A namespace's MetaVersion history, newest-first (`GET …/metadata/{ns}/versions`).
 *
 * Lazy: gated by `enabled` so history only loads when the slide-over opens
 * (mirrors `useRepresentationVersions`). First page only — the slide-over is a
 * bounded review surface, not an infinite feed.
 */
export function useMetadataNamespaceVersions(
  assetId: string,
  namespace: string | null,
  enabled: boolean
) {
  return useQuery({
    queryKey: metadataVersionsKey(assetId, namespace ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiListResponse<MetadataVersionRecord>>(
        `assets/${encodeURIComponent(assetId)}/metadata/${encodeURIComponent(namespace!)}/versions`
      );
      return response.data.items;
    },
    enabled: enabled && !!namespace,
    staleTime: 15 * 1000,
  });
}

/** One field-level change row from the two-version diff. */
export interface MetadataDiffChange {
  field: string;
  change: 'added' | 'removed' | 'modified';
  oldValue?: unknown;
  newValue?: unknown;
}

/** The two-version namespace diff document (`GET …/metadata/{ns}/diff`). */
export interface MetadataDiff {
  namespace: string;
  fromVersion: number;
  toVersion: number;
  changes: MetadataDiffChange[];
}

const metadataDiffKey = (assetId: string, namespace: string, from: number, to: number) =>
  [...assetDetailKeys.metadata(assetId), 'diff', namespace, from, to] as const;

/**
 * Two-version namespace diff (`GET …/metadata/{ns}/diff?from=&to=`).
 *
 * Grant-gated: a caller without a `write`/`promote`/`rollback` grant on the
 * namespace gets a 403 (surfaced by the consumer as an explanatory read-only
 * state). Enabled only when both versions are selected.
 */
export function useMetadataDiff(
  assetId: string,
  namespace: string | null,
  from: number | null,
  to: number | null
) {
  return useQuery({
    queryKey: metadataDiffKey(assetId, namespace ?? '', from ?? -1, to ?? -1),
    queryFn: async () => {
      const params = new URLSearchParams({ from: String(from), to: String(to) });
      const response = await api.get<ApiResponse<MetadataDiff>>(
        `assets/${encodeURIComponent(assetId)}/metadata/${encodeURIComponent(namespace!)}/diff?${params.toString()}`
      );
      return response.data;
    },
    enabled: !!namespace && from != null && to != null,
    staleTime: 15 * 1000,
    retry: false, // a 403 grant denial must not retry-storm
  });
}

/** Roll production back to a historical namespace version (repoint). */
export function useRollbackMetadataVersion(assetId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ namespace, version }: { namespace: string; version: number }) => {
      const response = await api.post<
        ApiResponse<{ assetId: string; namespace: string; version: number }>
      >(
        `assets/${encodeURIComponent(assetId)}/metadata/${encodeURIComponent(namespace)}/versions/${version}/rollback`
      );
      return response.data;
    },
    onSuccess: (_data, { namespace }) => {
      queryClient.invalidateQueries({ queryKey: metadataReadKey(assetId) });
      queryClient.invalidateQueries({ queryKey: metadataVersionsKey(assetId, namespace) });
    },
  });
}

/**
 * Rename the asset (the title is core identity, not metadata).
 *
 * The PATCH names the asset revision it edits (`expectedRev`); the current one is read
 * just before sending, because the cached detail may be older than a concurrent edit.
 */
export function useUpdateAssetCore(assetId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (updates: { title: string }) => {
      const path = `assets/${encodeURIComponent(assetId)}`;
      const current = await api.get<ApiResponse<{ rev?: number }>>(path);
      const expectedRev = typeof current?.data?.rev === 'number' ? current.data.rev : 0;
      const response = await api.patch<ApiResponse<Record<string, unknown>>>(path, {
        ...updates,
        expectedRev,
      });
      return response.data;
    },
    onSuccess: () => {
      // The asset RESOURCE changed; its sub-resources did not. `detail(id)` is
      // also the prefix of playback, marker bars, metadata and permissions, so a
      // prefix invalidation here re-signed the proxy URL (media reload) and
      // refetched every panel for a title edit (measured live).
      queryClient.invalidateQueries({ queryKey: assetDetailKeys.detail(assetId), exact: true });
    },
  });
}

/** A change to the asset's `descriptive.base` metadata. */
export interface AssetBaseUpdate {
  description?: string;
  addTags?: string[];
  removeTags?: string[];
}

/**
 * Change the description or tags (`descriptive.base`, PATCH /assets/{id}/base).
 *
 * The PATCH names the base version it edits (`expectedVersion`), read just before
 * sending; tag additions and removals apply to that version, so two editors' tags do
 * not overwrite each other. A stale version answers 409 `VERSION_CONFLICT`.
 */
export function useUpdateAssetBase(assetId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (update: AssetBaseUpdate) => {
      const path = `assets/${encodeURIComponent(assetId)}`;
      const current = await api.get<ApiResponse<{ base?: { version?: number } }>>(path);
      const expectedVersion =
        typeof current?.data?.base?.version === 'number' ? current.data.base.version : 0;
      const response = await api.patch<
        ApiResponse<{ base: { description: string; tags: string[]; version: number } }>
      >(`${path}/base`, { ...update, expectedVersion });
      return response.data;
    },
    onSuccess: () => {
      // The base view rides the asset resource, and the namespace card reads the metadata.
      queryClient.invalidateQueries({ queryKey: assetDetailKeys.detail(assetId), exact: true });
      queryClient.invalidateQueries({ queryKey: metadataReadKey(assetId) });
    },
  });
}

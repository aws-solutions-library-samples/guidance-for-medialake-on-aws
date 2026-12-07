/** Interactive segment editing through the server-authoritative copy-on-write command. */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiError, ApiResponse } from '@/shared/api';
import { invalidateSegmentPlane, type SegmentAlias } from './segments';

/** A preference may follow policy or tighten a write to candidate; it never escalates. */
export type SegmentDestination = 'auto' | 'candidate';
export type SegmentFieldValue = string | number | boolean | null;

export interface SaveMarkerEditInput {
  namespace: string;
  segmentId: string;
  /** The row's start (relative ms): the server reads only the chunk holding it. */
  startMs: number;
  /** The row's `digest` as read: the edit is refused only if that row changed. */
  baseDigest: string;
  changes: Record<string, SegmentFieldValue>;
  destination: SegmentDestination;
  /** The bar the editor was opened from — kept for the conflict message only. */
  base: { alias: SegmentAlias; version: number };
}

interface WriteSegmentResponse {
  namespace: string;
  version: number;
  alias: string;
  gateReason?: string | null;
  segmentCount: number;
}

/** What the command actually did, as reported by the server. */
export interface MarkerSaveOutcome {
  namespace: string;
  version: number;
  alias: string;
  published: boolean;
  gateReason: string | null;
  segmentCount: number;
}

/** The 409 raised when the base alias or expected candidate moved. */
export class StaleBaseError extends Error {
  readonly code: string;
  readonly namespace: string;
  readonly baseAlias: SegmentAlias;
  readonly baseVersion: number | null;
  readonly currentVersion: number | null;
  readonly diff: string | null;

  constructor(detail: {
    code?: string;
    namespace: string;
    baseAlias: SegmentAlias;
    baseVersion: number | null;
    currentVersion: number | null;
    diff?: string | null;
  }) {
    super(
      `'${detail.namespace}' ${detail.baseAlias} moved from version ${detail.baseVersion} to ${detail.currentVersion}`
    );
    this.name = 'StaleBaseError';
    this.code = detail.code ?? 'SEGMENT_CHUNK_CONFLICT';
    this.namespace = detail.namespace;
    this.baseAlias = detail.baseAlias;
    this.baseVersion = detail.baseVersion;
    this.currentVersion = detail.currentVersion;
    this.diff = detail.diff ?? null;
  }
}

/** Read a stale-base or stale-candidate conflict from the standard error envelope. */
export function asStaleBase(
  error: unknown,
  fallbackBaseVersion?: number | null
): StaleBaseError | null {
  if (error instanceof StaleBaseError) return error;
  const candidate = error as Partial<ApiError> & { details?: Record<string, unknown> };
  if (!candidate || candidate.status !== 409) return null;
  const detail = (candidate.details ?? {}) as Record<string, unknown>;
  const code = candidate.code ?? (detail.code as string | undefined);
  // SEGMENT_CHUNK_CONFLICT: the row this edit was based on changed since it was read
  // (the lane model's only edit conflict). The older codes are kept for a server that
  // still answers them during a mixed deploy.
  if (
    code !== 'SEGMENT_CHUNK_CONFLICT' &&
    code !== 'SEGMENT_STALE_BASE' &&
    code !== 'SEGMENT_STALE_CANDIDATE' &&
    code !== 'SEGMENT_CANDIDATE_MOVED'
  )
    return null;
  const candidateConflict =
    code === 'SEGMENT_STALE_CANDIDATE' || code === 'SEGMENT_CANDIDATE_MOVED';
  const nullableVersion = (key: string, fallback: number | null = null): number | null => {
    if (!(key in detail)) return fallback;
    const value = detail[key];
    return typeof value === 'number' || value === null ? value : fallback;
  };
  const baseVersion = candidateConflict
    ? nullableVersion('expectedCandidateVersion', fallbackBaseVersion ?? null)
    : nullableVersion('baseVersion', fallbackBaseVersion ?? null);
  const currentVersion = candidateConflict
    ? nullableVersion('currentCandidateVersion')
    : nullableVersion('currentVersion');
  return new StaleBaseError({
    code,
    namespace: typeof detail.namespace === 'string' ? detail.namespace : '',
    baseAlias: candidateConflict || detail.baseAlias === 'candidate' ? 'candidate' : 'production',
    baseVersion,
    currentVersion,
    diff: typeof detail.diff === 'string' ? detail.diff : null,
  });
}

/** Recover field-specific validation messages without dropping the user's draft. */
export function segmentFieldErrors(error: unknown): Record<string, string> {
  const candidate = error as Omit<Partial<ApiError>, 'code'> & {
    code?: string;
    details?: Record<string, unknown>;
    field?: string;
    validationErrors?: Array<{ field?: string; message?: string }>;
  };
  const details = candidate?.details ?? {};
  if (candidate?.code === 'SEGMENT_FIELD_NOT_EDITABLE') {
    const validationErrors = Object.fromEntries(
      (candidate.validationErrors ?? []).flatMap((entry) => {
        if (!entry.field || !entry.message) return [];
        const parts = entry.field.split('.');
        return [[parts[parts.length - 1] ?? entry.field, entry.message]];
      })
    );
    if (Object.keys(validationErrors).length > 0) return validationErrors;

    const detailFields = Array.isArray(details.fields)
      ? details.fields.filter((field): field is string => typeof field === 'string')
      : [];
    const singleField =
      candidate.field ?? (typeof details.field === 'string' ? details.field : undefined);
    const fields = detailFields.length > 0 ? detailFields : singleField ? [singleField] : [];
    const message = typeof details.message === 'string' ? details.message : candidate.message;
    if (!message) return {};
    return Object.fromEntries(
      fields.map((field) => {
        const parts = field.split('.');
        return [parts[parts.length - 1] ?? field, message];
      })
    );
  }
  if (!candidate || candidate.status !== 422) return {};
  const listed = Object.fromEntries(
    (candidate.validationErrors ?? []).flatMap((entry) => {
      if (!entry.field || !entry.message) return [];
      const parts = entry.field.split('.');
      const field = parts[parts.length - 1] ?? entry.field;
      return [[field, entry.message]];
    })
  );
  if (Object.keys(listed).length > 0) return listed;
  const source = details.fieldErrors ?? details.errors;
  if (!source || typeof source !== 'object' || Array.isArray(source)) return {};
  return Object.fromEntries(
    Object.entries(source).flatMap(([field, message]) =>
      typeof message === 'string' ? [[field, message]] : []
    )
  );
}

function editEndpoint(assetId: string, endpoint?: string | null): string {
  const fallback = `assets/${encodeURIComponent(assetId)}/segments/edit`;
  if (!endpoint) return fallback;
  const resolved = endpoint.replace('{assetId}', encodeURIComponent(assetId)).replace(/^\/+/, '');
  return resolved.endsWith('/segments/edit') ? resolved : fallback;
}

export async function saveMarkerEdit(
  assetId: string,
  input: SaveMarkerEditInput,
  endpoint?: string | null
): Promise<MarkerSaveOutcome> {
  // The wire payload: the row (id + start), its digest as the base, the delta. The bar
  // the editor opened from is not sent — the server's base is the row, not the lane.
  const body = {
    namespace: input.namespace,
    segmentId: input.segmentId,
    startMs: input.startMs,
    baseDigest: input.baseDigest,
    changes: input.changes,
    destination: input.destination,
  };
  const response = await api.post<ApiResponse<WriteSegmentResponse>>(
    editEndpoint(assetId, endpoint),
    body
  );
  const result = response.data;
  if (!result) throw new Error('segment edit returned no result');
  return {
    namespace: result.namespace,
    version: result.version,
    alias: result.alias,
    published: result.alias === 'production',
    gateReason: result.gateReason ?? null,
    segmentCount: result.segmentCount,
  };
}

export function useSaveMarkerEdit(assetId: string, endpoint?: string | null) {
  const queryClient = useQueryClient();
  return useMutation<MarkerSaveOutcome, unknown, SaveMarkerEditInput>({
    mutationFn: (input) => saveMarkerEdit(assetId, input, endpoint),
    onSuccess: () => {
      void invalidateSegmentPlane(queryClient, assetId);
    },
  });
}

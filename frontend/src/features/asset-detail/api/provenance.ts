/**
 * Provenance API
 *
 * Fetches the bounded provenance answer for one representation from
 * `GET /entities/representations/{id}/provenance`: the
 * representation → its producing NodeRun → the pipeline run → direct
 * consumed inputs. Unreadable inputs arrive as opaque `{redacted: true}`
 * stubs — cardinality is honest and they must be rendered as visibly
 * redacted entries, never dropped.
 */

import { useQuery } from '@tanstack/react-query';
import { api, ApiError } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { assetDetailKeys } from './keys';

// Types (mirror the provenance response contract, camelCase at the boundary)

export interface ProvenanceRepresentation {
  representationId: string;
  assetId: string;
  purposes: string[];
}

export interface ProvenanceNodeRun {
  nodeRunId: string;
  nodeId: string;
  nodeVersion: string;
  nodeInstanceId: string;
  status: string;
  startedAt: string;
  completedAt: string;
  isTest: boolean;
}

export interface ProvenancePipelineRun {
  pipelineRunId: string;
  pipelineId: string;
  manifestDigest: string;
  pipelineVersion: string;
  draftId: string;
}

/** A readable consumed input, or an opaque redacted stub. */
export interface ProvenanceInput {
  redacted: boolean;
  representationId?: string;
  assetId?: string;
}

export interface RepresentationProvenance {
  representation: ProvenanceRepresentation;
  producedBy: ProvenanceNodeRun | null;
  pipelineRun: ProvenancePipelineRun | null;
  inputs: ProvenanceInput[];
}

// Query

export async function fetchRepresentationProvenance(
  representationId: string
): Promise<RepresentationProvenance | null> {
  try {
    const response = await api.get<ApiResponse<RepresentationProvenance>>(
      `entities/representations/${encodeURIComponent(representationId)}/provenance`
    );
    return response.data;
  } catch (error) {
    // 404 is the contract's answer for "not in the run-graph" (e.g. a
    // connector-discovered source_original with no producing run). That is
    // a valid, cacheable "no provenance" value — not an error to retry on
    // every remount.
    if (ApiError.isApiError(error) && error.status === 404) {
      return null;
    }
    throw error;
  }
}

/** Query key: hangs off the owning asset's canonical detail key. */
export function provenanceQueryKey(assetId: string, representationId: string) {
  return [...assetDetailKeys.detail(assetId), 'provenance', representationId] as const;
}

/**
 * Hook: bounded provenance for one representation of the asset.
 *
 * 404 (representation not yet in the run-graph) resolves to `null` data —
 * a cacheable "no provenance" answer. 403 surfaces as an error; callers
 * render nothing in either case — provenance is additive to the existing
 * executed-pipelines view, never a blocker.
 */
export function useRepresentationProvenance(
  assetId: string | undefined,
  representationId: string | undefined
) {
  return useQuery({
    queryKey: provenanceQueryKey(assetId ?? '', representationId ?? ''),
    queryFn: () => fetchRepresentationProvenance(representationId!),
    enabled: !!assetId && !!representationId,
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
}

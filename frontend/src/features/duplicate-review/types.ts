/**
 * Duplicate Review types.
 *
 * Mirrors the Asset Service duplicate-review store API (camelCase responses).
 */

export type DuplicateReviewScope = 'same_connector' | 'cross_connector';

export type DuplicateReviewStatus = 'pending' | 'resolved' | 'discarded';

export type ResolutionAction =
  'confirm_link' | 'keep_independent' | 'within_connector_merge' | 'discard';

/** A quarantined `link_and_review` duplicate candidate awaiting a human decision. */
export interface DuplicateReviewCandidate {
  candidateId: string;
  status: DuplicateReviewStatus;
  scope: DuplicateReviewScope;
  connectorId?: string;
  provider?: string;
  candidateUri?: string;
  contentHash?: string;
  checksumAlgorithm?: string;
  canonicalAssetId?: string;
  canonicalSk?: string;
  effectiveStrategy?: string;
  resolution?: ResolutionAction;
  resolvedBy?: string;
  resolvedAt?: string;
  resolutionReason?: string;
  resultingAssetId?: string;
  createdAt?: string;
}

export interface ResolveDuplicateInput {
  candidateId: string;
  action: ResolutionAction;
  reason?: string;
}

export interface ResolveDuplicateResult {
  candidateId: string;
  resolution: ResolutionAction;
  status: DuplicateReviewStatus;
  resultingAssetId: string | null;
  canonicalAssetId: string | null;
}

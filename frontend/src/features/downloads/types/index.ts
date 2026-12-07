/**
 * Download types — the `/downloads` API's wire shapes (camelCase).
 *
 * A URL never appears on a job: it is minted when the user presses Download
 * (`POST downloads/{id}/url`), so a job that waited hours for a restore never hands
 * out a link that already expired.
 */

import type { Extent } from '@/shared/types/ref';

export type DownloadJobState =
  | 'restore_required'
  | 'restoring'
  | 'rendering'
  | 'queued'
  | 'hashing'
  | 'assembling'
  | 'ready'
  | 'failed'
  | 'cancelled'
  | 'expired';

export type RetrievalTier = 'Expedited' | 'Standard' | 'Bulk';

/** Which copy a segment clip is cut from: what the player shows, or the original. */
export type DownloadQuality = 'viewing' | 'original';

/** What one item in a download request asks for. Omit everything to get the viewer copy. */
export interface DownloadItem {
  assetId: string;
  /** e.g. `proxy/viewing`, `source/original` */
  purpose?: string;
  /** Pin an exact representation (the one the player is showing, or a Files-rail deck). */
  representationId?: string;
  versionId?: string;
  /** One component of a multi-file representation. */
  componentId?: string;
  /** A part of the asset: a time range is rendered as a clip (asset segments). */
  extent?: Extent;
}

export interface DownloadRequest {
  items: DownloadItem[];
  includeMetadata?: boolean;
  archiveName?: string;
  restoreTier?: RetrievalTier;
  quality?: DownloadQuality;
}

export interface DownloadUrl {
  url: string;
  filename: string;
  size?: number | null;
  contentType?: string;
  /** ISO timestamp: the URL must be STARTED before this; a running download is not cut off. */
  expiresAt: string;
  assetId?: string;
}

export interface DownloadRejection {
  assetId: string;
  code: string;
  reason: string;
  /** Which segment, when the rejected item was a part of the asset. */
  extent?: Extent;
}

export interface RestoreTierOption {
  tier: RetrievalTier;
  minMinutes: number;
  maxMinutes: number;
}

export interface RestoreOptions {
  required: boolean;
  fileCount?: number;
  totalBytes?: number;
  tiers?: RestoreTierOption[];
}

export interface DownloadVolume {
  index: number;
  name: string;
  size: number;
  fileCount: number;
}

export interface DownloadJob {
  jobId: string;
  name: string;
  kind: 'direct' | 'zip';
  state: DownloadJobState;
  isActive: boolean;
  includeMetadata?: boolean;
  fileCount: number;
  assetCount?: number;
  totalBytes: number;
  archivedCount?: number;
  restorePending?: number;
  restoreTier?: RetrievalTier | null;
  restore?: RestoreOptions;
  rejected?: DownloadRejection[];
  volumes?: DownloadVolume[];
  partsTotal?: number;
  partsDone?: number;
  crcTotal?: number;
  crcDone?: number;
  /** Segment clips this job renders, and how many have finished or failed. */
  renderTotal?: number;
  renderDone?: number;
  renderFailed?: number;
  errorCode?: string;
  errorMessage?: string;
  createdAt: string;
  updatedAt?: string;
  readyAt?: string;
  expiresAt?: string;
}

export interface DownloadJobFile {
  assetId: string;
  archivePath: string;
  size: number;
  contentType?: string;
  storageClass?: string;
  tier?: string;
  restoreState?: string;
  restoreExpiry?: string | null;
  /** Set on a segment clip: the cut, as timecodes. */
  segment?: {
    extent: Extent;
    startTimecode: string;
    endTimecode: string;
    quality: DownloadQuality;
    media: 'video' | 'audio';
  };
  renderState?: string;
  sizeEstimated?: boolean;
}

export type StartDownloadResult =
  | { mode: 'direct'; files: DownloadUrl[]; rejected: DownloadRejection[] }
  | {
      /** Some files are archived: nothing was created; resend with `restoreTier` to commit. */
      mode: 'restore_required';
      name: string;
      fileCount: number;
      archivedCount: number;
      totalBytes: number;
      restore: RestoreOptions;
      rejected: DownloadRejection[];
    }
  | {
      mode: 'job';
      reused?: boolean;
      job: DownloadJob;
      files?: DownloadJobFile[];
      rejected: DownloadRejection[];
    };

export interface DownloadJobList {
  items: DownloadJob[];
  nextCursor?: string | null;
}

export const ACTIVE_STATES: ReadonlySet<DownloadJobState> = new Set([
  'restore_required',
  'restoring',
  'rendering',
  'queued',
  'hashing',
  'assembling',
]);

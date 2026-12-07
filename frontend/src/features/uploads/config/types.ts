/**
 * Upload system types
 * Requirements: 7.1; Upload Service v2 (contexts + connector/alias targets)
 */

export type UploadContext = 'assets' | 'scratch';

/**
 * A destination the caller may upload to (grant-filtered by the backend —
 * visibility == eligibility). `connector` targets allow folder choice inside
 * the connector's prefix jail; `alias` targets fix the destination and hide
 * the connector entirely.
 */
export interface UploadTarget {
  type: 'connector' | 'alias';
  id: string;
  displayName?: string;
  allowedTypes?: string[];
}

/**
 * Who may upload to a target. `open` (the default): anyone holding
 * `uploads:create`. `restricted`: only the users and teams granted on it.
 * `closed`: nobody.
 */
export type UploadAccessMode = 'open' | 'restricted' | 'closed';

export const UPLOAD_ACCESS_MODES: readonly UploadAccessMode[] = ['open', 'restricted', 'closed'];

/** A target's access mode and allow-lists. */
export interface UploadAccess {
  mode: UploadAccessMode;
  users: string[];
  teams: string[];
}

/** A remembered upload location (recents top-3 + favorites). */
export interface UploadLocation {
  targetType: 'connector' | 'alias';
  targetId: string;
  folder: string;
  displayName?: string;
}

/**
 * The destination selected for an upload session. `undefined` target = the
 * managed media library (the default asset context).
 */
export interface UploadDestination {
  target?: UploadTarget;
  /** Connector targets only: folder inside the prefix jail. */
  destinationPrefix?: string;
}

export interface UploadConfig {
  context: UploadContext;
  maxFiles: number;
  maxFileSize: number;
  allowedTypes: string[];
  multipartThreshold: number; // bytes, above this → multipart
  /**
   * Transfer parallelism knobs (config-driven with defaults — Upload Service
   * v2 perf decision). `limit` caps concurrent CONNECTIONS (Uppy AwsS3 —
   * multipart uses many requests per file, so this is the true parallelism
   * dial; it is what makes 500 small files fast). `retryDelays` are the
   * per-chunk retry backoff intervals (ms); also applied to signPart.
   */
  limit: number;
  retryDelays: number[];
}

export interface UploadResult {
  uploadId: string;
  s3Key: string;
  fileName: string;
  fileSize: number;
  fileType: string;
}

/**
 * Simplified file state for tracking upload progress
 * No resumability tracking needed per design
 */
export interface UploadFileState {
  id: string;
  name: string;
  size: number;
  type: string;
  progress: number;
  status: 'pending' | 'uploading' | 'complete' | 'error';
  error?: string;
}

/**
 * Presigned URL response from backend
 */
export interface PresignedUrlResponse {
  uploadId: string;
  s3Key: string;
  isMultipart: boolean;
  context?: string;
  url?: string; // For single-part uploads
  headers?: Record<string, string>;
  s3UploadId?: string; // For multipart uploads
  expiresIn: number;
}

/**
 * Sign part response from backend
 */
export interface SignPartResponse {
  url: string;
  headers: Record<string, string>;
  expiresIn: number;
}

/**
 * Complete upload response from backend
 */
export interface CompleteUploadResponse {
  s3Key: string;
  fileName: string;
  fileSize: number;
  fileType: string;
  /** Asset context: the registration core's assetId. */
  resourceId?: string;
  resourceUrl?: string;
}

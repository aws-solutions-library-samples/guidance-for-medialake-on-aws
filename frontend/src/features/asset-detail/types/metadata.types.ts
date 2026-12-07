/**
 * Metadata Types
 *
 * Types for technical and AI-generated metadata.
 */

/**
 * Base metadata present on all assets
 */
export interface BaseMetadata {
  /** File information */
  file: {
    /** Original filename */
    filename: string;
    /** MIME type */
    mimeType: string;
    /** File size in bytes */
    size: number;
    /** File checksum (MD5 or SHA256) */
    checksum: string;
    /** ISO timestamp when file was uploaded */
    uploadedAt: string;
  };
  /** Administrative metadata */
  administrative: {
    /** Asset owner user ID */
    owner: string;
    /** User ID who created the asset */
    createdBy: string;
    /** User ID who last modified the asset */
    modifiedBy: string;
    /** ISO timestamp when created */
    createdAt: string;
    /** ISO timestamp when last modified */
    updatedAt: string;
  };
}

/**
 * Technical metadata for media assets
 */
export interface TechnicalMetadata extends BaseMetadata {
  /** Media-specific technical details */
  media?: {
    /** Duration in seconds (video/audio) */
    duration?: number;
    /** Width in pixels (video/image) */
    width?: number;
    /** Height in pixels (video/image) */
    height?: number;
    /** Frame rate (video) */
    frameRate?: number;
    /** Codec name (video/audio) */
    codec?: string;
    /** Bitrate in bps (video/audio) */
    bitrate?: number;
    /** Aspect ratio string (e.g., "16:9") */
    aspectRatio?: string;
    /** Sample rate in Hz (audio) */
    sampleRate?: number;
    /** Number of audio channels */
    channels?: number;
    /** Color space (image) */
    colorSpace?: string;
    /** DPI (image) */
    dpi?: number;
    /** Page count (PDF/document) */
    pageCount?: number;
  };
}

/**
 * Video-specific metadata extending technical metadata
 */
export interface VideoMetadata extends TechnicalMetadata {
  video: {
    duration: number;
    width: number;
    height: number;
    frameRate: number;
    codec: string;
    bitrate: number;
    aspectRatio: string;
  };
}

/**
 * Transcript segment from AI analysis
 */
export interface TranscriptSegment {
  /** Start time in seconds */
  start: number;
  /** End time in seconds */
  end: number;
  /** Transcribed text */
  text: string;
  /** Speaker identifier (if available) */
  speaker?: string;
  /** Confidence score (0-1) */
  confidence: number;
}

/**
 * Detected object from AI analysis
 */
export interface DetectedObject {
  /** Object label/name */
  label: string;
  /** Confidence score (0-1) */
  confidence: number;
  /** Timestamps where object appears (in seconds) */
  timestamps: number[];
  /** Bounding box coordinates (if available) */
  boundingBox?: {
    x: number;
    y: number;
    width: number;
    height: number;
  };
}

/**
 * Scene description from AI analysis
 */
export interface SceneDescription {
  /** Start time in seconds */
  start: number;
  /** End time in seconds */
  end: number;
  /** Scene description text */
  description: string;
  /** Tags associated with the scene */
  tags: string[];
}

/**
 * AI analysis status
 */
export type AIAnalysisStatus = 'pending' | 'processing' | 'complete' | 'failed';

/**
 * AI-generated metadata
 */
export interface AIMetadata {
  /** Current analysis status */
  status: AIAnalysisStatus;
  /** Estimated completion time (ISO timestamp) */
  estimatedCompletion?: string;
  /** Transcript segments */
  transcript?: TranscriptSegment[];
  /** Detected objects */
  objects?: DetectedObject[];
  /** Scene descriptions */
  scenes?: SceneDescription[];
  /** AI-generated summary */
  summary?: string;
  /** Sentiment analysis result */
  sentiment?: string;
  /** Error message if analysis failed */
  error?: string;
}

/**
 * User-editable metadata fields
 */
export interface EditableMetadata {
  /** Asset title */
  title: string;
  /** Asset description */
  description: string;
  /** Tags/keywords */
  tags: string[];
  /** Custom user-defined fields */
  customFields: Record<string, string>;
}

/**
 * Complete metadata structure for an asset
 */
export interface AssetMetadata {
  /** Technical metadata */
  technical: TechnicalMetadata;
  /** AI-generated metadata */
  ai: AIMetadata;
  /** User-editable metadata */
  editable: EditableMetadata;
}

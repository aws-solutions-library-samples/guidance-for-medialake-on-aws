/**
 * Asset Types
 *
 * Core types for asset data structures.
 * Uses a discriminated union pattern on the `type` field so that
 * narrowing on `asset.type === 'video'` gives access to `VideoMetadata`.
 */

import type { BaseEntity } from '@/shared/api/types';
import type { Provenance } from '@/shared/provenance/types';
import type { FieldUnit } from '@/features/schema/jobs';
import type { MediaClock } from '@/shared/utils/wallClock';

/**
 * Supported asset types in Media Lake
 *
 * The rendering vocabulary the player/card registries key on. Backend
 * `MediaType` values (assets/domain/models.py) are translated into this
 * union by `ASSET_TYPE_MAP` (features/assets/utils/transformAsset.ts):
 * `model` → `3d`, `project` → `project` (routed to the 3D viewer only when
 * its proxy actually is a GLB), `timed_text` (and legacy `caption`) →
 * `timed_text`, `data`/`other` → `unknown`. `text` is never mapped from an
 * asset type — it is the PLAYER type text-document proxies route to by
 * proxy format (effectivePlayerType): a `document`/`unknown` asset whose
 * viewing proxy is txt/md/csv/json renders in the text viewer.
 */
export type AssetType =
  | 'video'
  | 'audio'
  | 'image'
  | '3d'
  | 'pdf'
  | 'cad'
  | 'vector'
  | 'code'
  | 'archive'
  | 'document'
  | 'timed_text'
  | 'text'
  | 'project'
  | 'unknown';

/**
 * Asset permissions based on JWT claims
 */
export interface AssetPermissions {
  /** Whether the user can edit the asset */
  canEdit: boolean;
  /** Whether the user can delete the asset */
  canDelete: boolean;
  /** Whether the user can share the asset */
  canShare: boolean;
  /** Whether the user can download the asset */
  canDownload: boolean;
  /** List of field names that the user can edit */
  editableFields: string[];
}

/**
 * Asset status — canonical 11-value set matching backend `shared/enums.py`.
 * All values are lowercase snake_case.
 */
export type AssetStatus =
  | 'draft'
  | 'uploading'
  | 'processing'
  | 'active'
  | 'published'
  | 'in_review'
  | 'approved'
  | 'quarantined'
  | 'archived'
  | 'deleted'
  // Asset lifecycle states: an asset is active, archived,
  // trashed or purging. The other values are ingestion progress reported by WS frames.
  | 'trashed'
  | 'purging'
  | 'error';

// Type-specific metadata interfaces

/**
 * Metadata specific to video assets
 */
export interface VideoMetadata {
  /** Duration in seconds */
  duration?: number;
  /** Width in pixels */
  width?: number;
  /** Height in pixels */
  height?: number;
  /**
   * Frame rate (fps) as the probe reports it — a decimal LABEL, e.g. `29.97`.
   *
   * Not the rate timecode arithmetic needs: `29.97` denotes 30000/1001, and the
   * difference accumulates to ~3.6 s per hour. Pass this through
   * `frameRateFromFps` (shared/utils/timecode) to get the rational form before
   * computing frames or timecode from it.
   */
  frameRate?: number;
  /**
   * Total frames the probe counted.
   *
   * Kept because it cross-checks the rate: `frameCount / duration` must agree
   * with `frameRate`, which is how a wrong rate becomes visible rather than
   * silently producing plausible timecodes.
   */
  frameCount?: number;
  /** Video codec (e.g., "H.264") */
  codec?: string;
  /** `Progressive` or an interlaced field order, when the probe reports one. */
  scanType?: string;
}

/**
 * Metadata specific to image assets
 */
export interface ImageMetadata {
  /** Width in pixels */
  width?: number;
  /** Height in pixels */
  height?: number;
  /** Color space (e.g., "sRGB") */
  colorSpace?: string;
  /** Dots per inch */
  dpi?: number;
}

/**
 * Metadata specific to audio assets
 */
export interface AudioMetadata {
  /** Duration in seconds */
  duration?: number;
  /** Sample rate in Hz */
  sampleRate?: number;
  /** Number of audio channels */
  channels?: number;
  /** Bitrate in bps */
  bitrate?: number;
  /** Bit rate as the probe key spells it (`bitRate`), when present. */
  bitRate?: number;
  /** Audio codec (e.g., "mp3", "AAC"). */
  codec?: string;
}

// Base interface and discriminated union variants

/**
 * A representation of an asset (a usable variant: source_original, viewing_proxy,
 * thumbnail, …). Size is carried per-representation.
 */
/** One physical copy of a component. */
export interface RepresentationLocation {
  locationId: string;
  provider?: string;
  uri?: string;
  /** 'managed' (Derived bucket, served via /media/*), 'connector', or 'external' (the Original). */
  origin?: string;
  storageClass?: string | null;
  /** `available` or `deleted` on an Original; the storage state of the bytes otherwise. */
  storageStatus?: string | null;
  /** Intelligent-Tiering access tier (`ARCHIVE_ACCESS` and `DEEP_ARCHIVE_ACCESS` are offline). */
  accessTier?: string | null;
  /** The storage class a lifecycle rule will move the object to (a colder move queued). */
  tierTag?: string | null;
  /** When a retrieved copy stops being readable. */
  restoreExpiry?: string | null;
  /** The storage root the object lives in. */
  rootId?: string | null;
  /** The object key within the root. */
  key?: string | null;
  /** The S3 object version these bytes are, when the bucket is versioned. */
  objectVersionId?: string | null;
}

/**
 * What a provider said about a rendition, a component or a technical entry, kept as the
 * provider said it: `data`'s keys are the provider's own and are never re-cased.
 */
export interface ProviderFacts {
  provider: string;
  schema: string;
  data: Record<string, unknown>;
}

/** What a declared audio channel carries. Never inferred from a position alone. */
export type ChannelContent =
  'dialogue' | 'music' | 'effects' | 'mix' | 'commentary' | 'description' | 'other';

/** One audio channel of an entry, from declared metadata (or, later, detection). */
export interface ChannelDetail {
  index: number;
  position?: string | null;
  label?: string | null;
  content?: ChannelContent | null;
  contentSource: 'declared' | 'detected';
}

/**
 * One video, audio or text entry of the technical shape. Every other key a tool wrote
 * stays on the entry as written.
 */
export interface TechnicalEntry {
  codec?: string | null;
  format?: string | null;
  language?: string | null;
  trackId?: string | null;
  label?: string | null;
  bitRate?: number | null;
  componentId?: string | null;
  providerFacts?: ProviderFacts | null;
  // video
  width?: number | null;
  height?: number | null;
  frameRate?: number | null;
  scanType?: string | null;
  // audio
  channels?: number | null;
  channelLayout?: string | null;
  samplingRate?: number | null;
  default?: boolean | null;
  channelsDetail?: ChannelDetail[] | null;
  [key: string]: unknown;
}

/**
 * The technical shape every representation carries (assets `domain/technical.py`):
 * `video` is ONE object, `audio` and `text` are lists, bit rates are bit/s.
 */
export interface TechnicalShape {
  general?: (Record<string, unknown> & { segmentDurationSeconds?: number | null }) | null;
  video?: TechnicalEntry | null;
  audio?: TechnicalEntry[];
  text?: TechnicalEntry[];
  [key: string]: unknown;
}

/** A rendition's own block: the provider's description of it. */
export interface AssetSourceRendition {
  externalId: string;
  label?: string | null;
  description?: string | null;
  /** `growing` | `stopped` | `descriptive`. */
  state?: string | null;
  timerange?: Record<string, unknown> | null;
  createdAt?: string | null;
  updatedAt?: string | null;
  observedAt?: string | null;
  playing?: boolean | null;
  playbackRef?: string | null;
  providerFacts?: ProviderFacts | null;
}

/** What the provider said about one part of a rendition. */
export interface ComponentSourceRendition {
  externalId: string;
  providerFacts?: ProviderFacts | null;
}

/** A live source asset's renditions summary (`sourceRenditions` on the asset read). */
export interface SourceRenditionsSummary {
  revision: number;
  provider?: string | null;
  observedAt?: string | null;
  /** The rendition the player plays; `null` when the playback gate is closed. */
  playingExternalId?: string | null;
  playingRepresentationId?: string | null;
  representationCount: number;
  removedCount: number;
}

/** One of the origin's renditions, as a derived asset's read serves it. */
export interface OriginSourceRendition extends AssetRepresentation {
  coversRange?: boolean;
  coveredRange?: Record<string, unknown> | null;
  madeFrom?: boolean;
}

/** A derived asset's origin renditions, by reference (`originSourceRenditions`). */
export interface OriginSourceRenditions {
  originAssetId: string;
  provider?: string | null;
  observedAt?: string | null;
  playingExternalId?: string | null;
  representations: OriginSourceRendition[];
}

/** One essence unit (file / sequence) with its locations. */
export interface RepresentationComponent {
  componentId: string;
  kind?: string | null;
  format?: string | null;
  contentHash?: string | null;
  /** The component's role in its representation (`video.{id}` on a rendition). */
  role?: string | null;
  /** `removed` only on a removed rendition's components. */
  status?: string | null;
  sourceRendition?: ComponentSourceRendition | null;
  locations: RepresentationLocation[];
  /**
   * The Original (`origin: 'external'`): where the file lives in the system it was copied
   * from. A record only, shown beside the locations and kept out of them so that no play,
   * download or other byte path ever sees it. Present only when the read asked for it
   * (`include=externalLocations`) and the component has one.
   */
  externalLocations?: RepresentationLocation[];
}

/** ⭑ original marker — creation provenance of the connector-discovered rep. */
export interface OriginalSource {
  provider?: string | null;
  connectorId?: string | null;
  classifiedAs?: string | null;
}

export interface AssetRepresentation {
  /** Representation identifier (e.g. "rep-c68e7651"). */
  representationId: string;
  /** What this representation is for (source_original, viewing_proxy, …). */
  purposes: string[];
  /** Total essence size in bytes, or null when unknown. */
  sizeBytes?: number | null;
  /** single_file | multi_track_package | frame_sequence | … */
  structure?: string | null;
  /** `active` | `removed` (a removed source rendition is still shown). */
  status?: string | null;
  /** Present on a source rendition only: the provider's description of it. */
  sourceRendition?: AssetSourceRendition | null;
  /** Id of the current version (resolve its label via the version list). */
  currentVersionId?: string | null;
  /**
   * The current version's label and the version count, computed server-side for the
   * representation's current set of versions, so a collapsed card can show them before
   * the version list loads. Absent or null when the server does not know them.
   */
  versionSummary?: { currentLabel?: string | null; versionCount?: number | null } | null;
  /** The source version this representation was derived from, when it is a derivative. */
  freshness?: { sourceVersionId?: string | null } | null;
  /** Technical spec map (codec, resolution, frame rate, …). */
  technical?: Record<string, unknown>;
  /**
   * The type and unit of each quantity the producer reported in `technical`, by key as stored
   * (`sizeBytes`, `cueCount`, …). A key with no entry has no declared format and is drawn by
   * its runtime type; the nested groups are never listed.
   */
  technicalFormats?: Record<string, { type: 'integer' | 'number'; unit: FieldUnit | null }>;
  /** Storage rollups for the deck pills (🧊 archived). */
  effectiveStorageClass?: string | null;
  effectiveStorageStatus?: string | null;
  /** ⭑ original marker — exactly one rep carries it. */
  originalSource?: OriginalSource | null;
  /**
   * The ONE provenance stamp recorded when the representation was registered.
   * For a saved generation: the model and provider by name when written, the
   * prompt as sent, the parameters, the sources and the user who saved it.
   */
  provenance?: Provenance | null;
  /** Components with their locations (Files expander). */
  components?: RepresentationComponent[];
}

/**
 * Base asset fields common to every asset type.
 * Use this in generic contexts where the specific asset variant is not needed.
 */
export interface AssetBase extends BaseEntity {
  /** Unique asset identifier */
  assetId: string;
  /** Asset display name */
  name: string;
  /** MIME type of the asset file */
  mimeType?: string;
  /** URL to access the asset file */
  url?: string;
  /**
   * The viewing-proxy component's file format (e.g. "pdf", "webp", "glb"),
   * lower-cased, derived on the detail read from the same `proxy/viewing`
   * representation that yields {@link url}.
   *
   * Lets the player layer pick a viewer by what the proxy actually IS on the
   * single-read fast path — where `url` is embedded and the on-demand
   * `POST /resolve` (which would otherwise report the format) is never made.
   * Critical for `document`/`unknown` assets, whose viewer is chosen from the
   * proxy format: an office document's proxy is a converted PDF, a PDF-source
   * document's proxy is a rendered webp. Absent ⇒ the resolve fallback fills it.
   */
  proxyFormat?: string;
  /** URL to the asset thumbnail */
  thumbnailUrl?: string;
  /**
   * Thumbnail-ladder srcset entries, ascending by width.
   * Derived from representations on the detail read; pre-derived server-side
   * (`thumbnail_src_set`) on the LIST read, which carries no representations.
   * Absent ⇒ renderers fall back to `thumbnailUrl`.
   */
  thumbnailSrcSet?: Array<{ url: string; width: number }>;
  /**
   * Unsigned /media/tiles/* path to the DZI tile-pyramid descriptor, when a
   * `tiles` representation exists (imaging spec A-9). Drives the viewer's
   * tiled path; absent ⇒ the viewing proxy renders untiled.
   */
  dziPath?: string;
  /** File size in bytes */
  size: number;
  /**
   * User who created the asset. Empty for a connector-discovered asset: the S3
   * connector registers with no user, so the author is `connectorId` instead.
   */
  createdBy?: string | null;
  /** User who last changed the asset core. */
  updatedBy?: string | null;
  /** Connector that discovered the asset, when a connector did. */
  connectorId?: string | null;
  /** Current processing/workflow status */
  status: AssetStatus;
  /**
   * The asset's effective storage status rollup. ``receiving``: its upload is still in
   * progress and only the first part has landed (S3 GetPart first-part intake).
   */
  effectiveStorageStatus?: string | null;
  /** Live processing progress 0..100 (patched in by WS status frames). */
  progress?: number;
  /** User permissions for this asset */
  permissions?: AssetPermissions;
  /** Asset version number */
  version?: string;
  /** Collection ID if asset belongs to a collection */
  collectionId?: string;
  /** Collection name if asset belongs to a collection */
  collectionName?: string;
  /** Tags associated with the asset */
  tags?: string[];
  /** Inventory identifier from backend */
  inventoryId?: string;
  /** Representations (variants) of this asset; each carries its own size. */
  representations?: AssetRepresentation[];
  /** First-class description (AssetCore). */
  description?: string | null;
  /** Collection membership ids (status strip chips). */
  collections?: string[];
  /** Project membership ids (status strip chips). */
  projects?: string[];
  /**
   * Where a live-source asset's media stands (a connector that watches sources
   * registered it). Absent for every other asset.
   */
  mediaTimeline?: MediaTimeline | null;
  /** The connector's own ref for the source this asset is. Live-source assets only. */
  sourceRef?: string | null;
  /**
   * A live source asset's derived assets, per derivation rule: the earliest start and the
   * latest end they were registered over (ns strings). Source assets only.
   */
  derivedRanges?: DerivedRange[] | null;
  /** A live source asset's renditions summary. Absent for an asset that watches nothing. */
  sourceRenditions?: SourceRenditionsSummary | null;
  /** A derived asset's origin renditions, by reference. Derived live-source assets only. */
  originSourceRenditions?: OriginSourceRenditions | null;
}

/** One derivation rule's registered span on a source asset (`derivedRanges` item). */
export interface DerivedRange {
  ruleId: string;
  from: string;
  until: string;
}

/** Where a live-source asset's media stands: `live` | `stalled` | `complete`. */
export type MediaLiveness = 'live' | 'stalled' | 'complete';

/**
 * A live-source asset's media timeline, as the assets service serves it. Instants are
 * Unix-epoch nanoseconds as decimal strings; `end` is `null` while the source is open.
 * `liveness` is derived on read.
 */
export interface MediaTimeline {
  start: string;
  head: string;
  end: string | null;
  headUpdatedAt?: string | null;
  segmentDuration?: number | null;
  liveness: MediaLiveness;
  /**
   * The earliest instant the store still holds media for (ns string); it only moves
   * later. Absent from a store that never reports it, which reads as `start`.
   */
  availableFrom?: string | null;
  /**
   * How far the source has been announced for analysis (ns string); `null` before the
   * first window is planned.
   */
  windowCursor?: string | null;
  /**
   * The clock the timeline's instants are on: `epoch_utc`, `epoch_tai` (wall time) or
   * `unknown`, with a declared `offsetSeconds`. Absent reads as `unknown`.
   */
  clock?: MediaClock | null;
}

/**
 * A video asset with optional video-specific metadata
 */
export interface VideoAsset extends AssetBase {
  type: 'video';
  typeMetadata?: VideoMetadata;
}

/**
 * An image asset with optional image-specific metadata
 */
export interface ImageAsset extends AssetBase {
  type: 'image';
  typeMetadata?: ImageMetadata;
}

/**
 * An audio asset with optional audio-specific metadata
 */
export interface AudioAsset extends AssetBase {
  type: 'audio';
  typeMetadata?: AudioMetadata;
}

/**
 * A generic asset for all other asset types
 */
export interface GenericAsset extends AssetBase {
  type: Exclude<AssetType, 'video' | 'image' | 'audio'>;
  typeMetadata?: Record<string, unknown>;
}

/**
 * Core asset data structure — discriminated union on the `type` field.
 *
 * Backward-compatible: all existing fields are on `AssetBase`, `type` is still
 * `AssetType`, and the new `typeMetadata` field is optional.
 */
export type Asset = VideoAsset | ImageAsset | AudioAsset | GenericAsset;

/**
 * Navigation context passed from originating page
 */
export interface NavigationContext {
  /** Source of navigation */
  source: 'search' | 'collection' | 'workflow' | 'direct';
  /** ID of the source (collection ID, search query hash, etc.) */
  sourceId?: string;
  /** Display name of the source */
  sourceName?: string;
  /** List of asset IDs for prev/next navigation */
  assetIds?: string[];
  /** Current position in the asset list */
  currentIndex?: number;
}

/**
 * View history item for recently viewed assets
 */
export interface ViewHistoryItem {
  /** Asset ID */
  assetId: string;
  /** Asset display name */
  assetName: string;
  /** Asset thumbnail URL */
  thumbnail?: string;
  /** Timestamp when asset was viewed (ISO 8601 string) */
  viewedAt: string;
  /** Asset type for icon display */
  assetType: AssetType;
}

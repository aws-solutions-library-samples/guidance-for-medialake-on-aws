/**
 * Asset Transform Utilities
 *
 * Pure functions that bridge backend API response field names to frontend types.
 * Zero side effects — safe to call from any context.
 */

import type {
  Asset,
  AssetType,
  AssetPermissions,
  AssetStatus,
  AssetRepresentation,
  AssetSourceRendition,
  ComponentSourceRendition,
  DerivedRange,
  MediaLiveness,
  MediaTimeline,
  OriginSourceRenditions,
  RepresentationLocation,
  SourceRenditionsSummary,
} from '@/features/asset-detail/types';
import type { Provenance } from '@/shared/provenance/types';
import type { AssetCardData } from '@/shared/components/cards';
import type { AssetSearchItem } from '@/features/search/types';
import { formatDate } from '@/shared/utils/format';
import { resolveAssetFrameRate } from '@/shared/utils/assetFrameRate';
import { formatDuration, formatFileSize } from '@/features/asset-detail/utils/metadata-formatters';
import { isGoneFromStore } from '@/features/asset-detail/utils/liveSource';

// Backend Response Shape

/** A location as returned nested on the asset-detail read. */
export interface BackendLocationResponse {
  locationId: string;
  provider?: string;
  uri?: string;
  /** 'managed' (Derived bucket, served via /media/*) or 'connector'. */
  origin?: string;
  storageClass?: string | null;
  storageStatus?: string | null;
  /** Storage tiering: Intelligent-Tiering access tier, the `medialake-tier` tag last
   *  written (a queued colder move) and the restored copy's expiry. The Files rail's
   *  tier pill is derived from these; dropping them here hid every queued move. */
  accessTier?: string | null;
  tierTag?: string | null;
  restoreExpiry?: string | null;
  rootId?: string | null;
  key?: string | null;
  objectVersionId?: string | null;
}

/** The `origin` of an Original location: a record of the source file, not bytes. */
export const EXTERNAL_LOCATION_ORIGIN = 'external';

function isExternalLocation(location: BackendLocationResponse): boolean {
  return location.origin === EXTERNAL_LOCATION_ORIGIN;
}

function hasExternalLocation(locations: BackendLocationResponse[] | undefined): boolean {
  return (locations ?? []).some(isExternalLocation);
}

function toLocation(l: BackendLocationResponse): RepresentationLocation {
  return {
    locationId: l.locationId,
    provider: l.provider,
    uri: l.uri,
    origin: l.origin,
    storageClass: l.storageClass ?? null,
    storageStatus: l.storageStatus ?? null,
    accessTier: l.accessTier ?? null,
    tierTag: l.tierTag ?? null,
    restoreExpiry: l.restoreExpiry ?? null,
    rootId: l.rootId ?? null,
    key: l.key ?? null,
    objectVersionId: l.objectVersionId ?? null,
  };
}

/** A component as returned nested on the asset-detail read. */
export interface BackendComponentResponse {
  componentId: string;
  kind?: string | null;
  format?: string | null;
  contentHash?: string | null;
  role?: string | null;
  status?: string | null;
  sourceRendition?: ComponentSourceRendition | null;
  locations?: BackendLocationResponse[];
}

/** A representation as returned on the asset-detail read (GET /assets/{id}). */
export interface BackendRepresentationResponse {
  representationId: string;
  /** The ONE provenance stamp recorded at registration (contract `provenance`). */
  provenance?: Provenance | null;
  purposes?: string[];
  structure?: string | null;
  sizeBytes?: number | null;
  status?: string | null;
  sourceRendition?: AssetSourceRendition | null;
  currentVersionId?: string | null;
  versionSummary?: { currentLabel?: string | null; versionCount?: number | null } | null;
  freshness?: { sourceVersionId?: string | null } | null;
  technical?: Record<string, unknown>;
  effectiveStorageClass?: string | null;
  effectiveStorageStatus?: string | null;
  originalSource?: {
    provider?: string | null;
    connectorId?: string | null;
    classifiedAs?: string | null;
  } | null;
  components?: BackendComponentResponse[];
}

/** Raw shape returned by GET /assets and GET /assets/{id} */
export interface BackendAssetResponse {
  assetId: string;
  tenantId: string;
  inventoryId: string;
  title: string;
  assetType: string;
  status: AssetStatus;
  version: number;
  fileSize: number | null;
  createdAt: string;
  updatedAt: string;
  createdBy: string;
  updatedBy?: string;
  /** Search hits carry the denormalized tags; the detail read carries them under `base`. */
  tags?: string[];
  contentHash?: string;
  componentCount?: number;
  connectorId?: string;
  /**
   * MIME classification. The API boundary camelizes ALL dict keys
   * (shared_utilities json_response/to_camel_case_dict), so when a route
   * emits this it arrives as `mimeType`; `mime_type` is kept only as a
   * legacy/defensive fallback. NOTE: the detail read (AssetTreeResponse)
   * currently omits classification entirely — mimeType then defaults below.
   */
  classification?: { mimeType?: string; mime_type?: string };
  collectionId?: string;
  storageClass?: string;
  storageStatus?: string;
  /** The asset-level storage rollup (``receiving`` while an upload is in progress). */
  effectiveStorageStatus?: string | null;
  // Present on the detail read; absent on the list. Size lives per-representation.
  representations?: BackendRepresentationResponse[];
  /** Unsigned /media/thumb/* path — LIST-read enrichment (no representations there). */
  thumbnailPath?: string | null;
  /** Unsigned /media/proxy/* path for the viewing proxy — LIST-read enrichment. */
  proxyPath?: string | null;
  /** Pre-derived thumbnail-ladder srcset entries — LIST-read enrichment. */
  thumbnailSrcSet?: Array<{ url: string; width: number }> | null;
  /** Live processing progress 0..100 (patched in by WS status frames). */
  progress?: number;
  /** Search hits carry the denormalized description; the detail read has it under `base`. */
  description?: string | null;
  /**
   * The asset's `descriptive.base` metadata on the detail read: description, tags and the
   * production version a base edit sends back as `expectedVersion`.
   */
  base?: { description?: string; tags?: string[]; version?: number };
  /** The asset command revision a rename sends back as `expectedRev`. */
  rev?: number;
  /** Collection / project membership ids (status strip chips). */
  collections?: string[];
  projects?: string[];
  /** A live-source asset's media timeline (detail and list); absent for every other asset. */
  mediaTimeline?: MediaTimeline | null;
  /** The source this asset is, in its connector's terms. Live-source assets only. */
  sourceRef?: string | null;
  /** A live source asset's per-rule derived spans. Source assets only. */
  derivedRanges?: DerivedRange[] | null;
  /** A live source asset's renditions summary. */
  sourceRenditions?: SourceRenditionsSummary | null;
  /** A derived asset's origin renditions, by reference. */
  originSourceRenditions?: OriginSourceRenditions | null;
}

// Constants

/**
 * Maps backend `asset_type` values to frontend rendering AssetType values.
 *
 * INPUT vocabulary is the backend's closed `MediaType` enum
 * (backend/src/assets/domain/models.py — schema/domain/axes.py
 * MEDIA_TYPE_VALUES): video, audio, image, timed_text, document, project,
 * model, data, archive, other. Every one of those MUST have an entry here —
 * an absent key silently becomes 'unknown' → FallbackViewer, which is how
 * the caption→timed_text rename regressed captions to a download card.
 *
 * `caption` is the pre-migration spelling of `timed_text` (the media-type &
 * asset-service-events migration renamed it). Assets written by S3 connector
 * ≤ 3.0.1 — and search documents indexed before the rename — still carry it,
 * so it stays as an accepted alias.
 *
 * The `3d`/`pdf`/`cad`/`vector`/`code` keys are legacy inputs the backend
 * enum never emits; kept as harmless aliases for mock data and older
 * payloads.
 */
const ASSET_TYPE_MAP: Record<string, AssetType> = {
  video: 'video',
  audio: 'audio',
  image: 'image',
  '3d': '3d',
  // Backend classifies GLB/OBJ/USD uploads as "model" (see the connector's
  // asset_type classification); the frontend player type for those is '3d'.
  model: '3d',
  // Authoring projects (.blend/.prproj/.aep/.indd/.fcp). NOT folded to '3d':
  // only blender_project has a pipeline (Default-Blender-Pipeline converts
  // the .blend to a GLB proxy + thumbnail), so the detail player routes
  // `project` by what its viewing proxy actually IS (effectivePlayerType) —
  // a GLB proxy reaches the Babylon viewer, a Premiere/AE/InDesign project
  // (no proxy) gets the fallback instead of a 3D loader error. Cards render
  // `project` with the same thumbnail-or-icon renderer as '3d', so Blender
  // thumbnails keep drawing.
  project: 'project',
  pdf: 'pdf',
  cad: 'cad',
  vector: 'vector',
  code: 'code',
  archive: 'archive',
  document: 'document',
  // Captions/subtitles (.vtt/.srt/…). `caption` is the legacy spelling.
  timed_text: 'timed_text',
  caption: 'timed_text',
  // No dedicated viewer exists for these — explicitly 'unknown' (Fallback)
  // rather than accidentally falling through, so the next vocabulary change
  // is a conscious decision here instead of a silent regression.
  data: 'unknown',
  other: 'unknown',
};

/** Read-only permission set applied when backend doesn't provide permissions */
const DEFAULT_PERMISSIONS: AssetPermissions = {
  canEdit: false,
  canDelete: false,
  canShare: false,
  canDownload: true,
  editableFields: [],
};

// Transform Functions

/**
 * Transform a raw backend asset response into a frontend Asset object.
 *
 * Maps field names, normalises types, and applies safe defaults.
 * Does NOT mutate the input object.
 */
/**
 * Pick the asset's headline size from its representations: the source_original
 * representation's size if present, else the first representation that reports a
 * size. Size lives per-representation, so this is only a convenience for the
 * places that still read a single `asset.size` (e.g. fallback viewers).
 */
function primaryRepresentationSize(reps: AssetRepresentation[]): number | undefined {
  const source = reps.find((r) => r.purposes.includes('source/original') && r.sizeBytes != null);
  if (source?.sizeBytes != null) return source.sizeBytes;
  return reps.find((r) => r.sizeBytes != null)?.sizeBytes ?? undefined;
}

// Managed media paths (mirrors backend index_assets/logic.py)

const MEDIA_THUMB_PREFIX = '/media/thumb/';
const MEDIA_PROXY_PREFIX = '/media/proxy/';
const MEDIA_TILES_PREFIX = '/media/tiles/';
const THUMBNAIL_PURPOSE_PREFIX = 'thumbnail';
const VIEWING_PROXY_PURPOSE = 'proxy/viewing';
const TILES_PURPOSE = 'tiles';

/** Return the object key from an `s3://bucket/key` URI ('' if absent). */
function s3Key(uri: string): string {
  const rest = uri.startsWith('s3://') ? uri.slice('s3://'.length) : uri;
  const slash = rest.indexOf('/');
  return slash === -1 ? '' : rest.slice(slash + 1);
}

/**
 * Unsigned `/media/{kind}/{key}` path for the first managed Location of a
 * representation matching the purpose predicate. Mirrors the backend search
 * indexer's `_extract_thumbnail_path` (index_assets/logic.py): these paths are
 * served by the same CloudFront distribution as the SPA (the /media/*
 * behavior) and resolve with the tenant media-session cookie — no signing.
 */ function extractManagedMediaPath(
  reps: AssetRepresentation[],
  purposeMatches: (purpose: string) => boolean,
  mediaPrefix: string
): string | undefined {
  for (const rep of reps) {
    if (!rep.purposes.some(purposeMatches)) continue;
    for (const comp of rep.components ?? []) {
      for (const loc of comp.locations) {
        if (loc.origin === 'managed' && loc.uri) {
          const key = s3Key(loc.uri);
          if (key) return `${mediaPrefix}${key.replace(/^\/+/, '')}`;
        }
      }
    }
  }
  return undefined;
}

/**
 * The viewing-proxy component's file format (lower-cased), from the same
 * `proxy/viewing` representation {@link extractManagedMediaPath} derives `url`
 * from. Prefers the component that carries the managed location (the one whose
 * bytes `url` points at), so the format always describes what the player will
 * actually fetch.
 *
 * This is what lets the player pick a viewer on the single-read fast path: `url`
 * is embedded by the read and the on-demand resolve that would otherwise report
 * the format is never called, so a `document` proxy (a converted PDF, a rendered
 * webp) had no format to route on and fell through to the fallback viewer.
 */
function extractViewingProxyFormat(reps: AssetRepresentation[]): string | undefined {
  for (const rep of reps) {
    if (!rep.purposes.includes(VIEWING_PROXY_PURPOSE)) continue;
    // A source rendition plays through its provider's descriptor, never a managed
    // file, so its component format says nothing about the viewer to pick.
    if (rep.sourceRendition) continue;
    // Prefer the component holding the managed location `url` resolves to.
    const managed = (rep.components ?? []).find((comp) =>
      comp.locations.some((loc) => loc.origin === 'managed' && loc.uri)
    );
    const chosen = managed ?? (rep.components ?? [])[0];
    const format = chosen?.format;
    if (format) return format.toLowerCase();
  }
  return undefined;
}

/**
 * Unsigned `/media/tiles/{key}` path to the DZI descriptor of a `tiles`
 * representation (imaging spec A-9). The pyramid representation carries
 * many tile objects — the descriptor is the one whose key ends `.dzi`.
 */
function extractDziPath(reps: AssetRepresentation[]): string | undefined {
  for (const rep of reps) {
    if (!rep.purposes.includes(TILES_PURPOSE)) continue;
    for (const comp of rep.components ?? []) {
      for (const loc of comp.locations) {
        if (loc.origin === 'managed' && loc.uri && loc.uri.endsWith('.dzi')) {
          const key = s3Key(loc.uri);
          if (key) return `${MEDIA_TILES_PREFIX}${key.replace(/^\/+/, '')}`;
        }
      }
    }
  }
  return undefined;
}

/**
 * Thumbnail-ladder entries for `srcset`: every managed
 * location of every thumbnail-purpose representation whose filename carries
 * its long-edge width (`.../{width}.webp` — the ladder node's key shape).
 * Sorted ascending; single-tier (legacy 300px `thumbnail.webp`) assets yield
 * no entries and renderers fall back to `thumbnail`.
 */
function extractThumbnailSrcSet(
  reps: AssetRepresentation[]
): Array<{ url: string; width: number }> | undefined {
  const entries: Array<{ url: string; width: number }> = [];
  const seenWidths = new Set<number>();
  for (const rep of reps) {
    if (!rep.purposes.some((p) => p.startsWith(THUMBNAIL_PURPOSE_PREFIX))) continue;
    for (const comp of rep.components ?? []) {
      for (const loc of comp.locations) {
        if (loc.origin !== 'managed' || !loc.uri) continue;
        const key = s3Key(loc.uri);
        const match = /(?:^|\/)(\d{2,4})\.webp$/.exec(key);
        if (!match) continue;
        const width = Number(match[1]);
        if (seenWidths.has(width)) continue;
        seenWidths.add(width);
        entries.push({ url: `${MEDIA_THUMB_PREFIX}${key.replace(/^\/+/, '')}`, width });
      }
    }
  }
  if (entries.length === 0) return undefined;
  return entries.sort((a, b) => a.width - b.width);
}

// Per-type technical metadata (typeMetadata)

/**
 * Where the probe's technical facts live, and why they are read from here.
 *
 * `typeMetadata` is the field the player and the frame-stepping controls read
 * (`asset.typeMetadata?.frameRate`), and NOTHING populated it — `GET /assets/{id}`
 * carries no such object. So both consumers fell through to their `?? 25`
 * default and rendered `HH:MM:SS:FF` at 25 fps on 29.97 fps media: frame numbers
 * that disagree with the source, and frame stepping that moves 40 ms instead of
 * 33.4 ms.
 *
 * The facts were never missing — they are on each representation's `technical`
 * map, which this read already returns. So this derives `typeMetadata` from the
 * representations rather than asking the backend for a new field, exactly as
 * `thumbnailSrcSet`, `url` and `dziPath` are derived a few functions up.
 *
 * SOURCE PREFERENCE: the `source/original` representation wins. A transcode can
 * legitimately differ from its master — a 1080p H.264 proxy of a 29.97 source may
 * be conformed to 30 — and a timecode has to describe the master a QC note or an
 * edit refers to, not our derivative of it.
 */
const SOURCE_ORIGINAL_PURPOSE = 'source/original';

/** Read a number out of a probe map, tolerating the strings MediaInfo emits. */
function technicalNumber(block: unknown, key: string): number | undefined {
  if (!block || typeof block !== 'object') return undefined;
  const raw = (block as Record<string, unknown>)[key];
  if (typeof raw === 'number') return Number.isFinite(raw) ? raw : undefined;
  if (typeof raw === 'string') {
    const parsed = Number.parseFloat(raw);
    return Number.isFinite(parsed) ? parsed : undefined;
  }
  return undefined;
}

/** Read a string out of a probe map. */
function technicalString(block: unknown, key: string): string | undefined {
  if (!block || typeof block !== 'object') return undefined;
  const raw = (block as Record<string, unknown>)[key];
  return typeof raw === 'string' && raw.length > 0 ? raw : undefined;
}

/**
 * The technical blocks to consult, most authoritative first.
 *
 * Each representation exposes `general` (container-level), `video` (one object, the
 * representation's picture) and `audio` (a list). A field can appear in either —
 * `frameRate` is on both — so both are searched, stream first because a
 * container-level rate is a summary of whatever stream it picked.
 */
function technicalBlocks(reps: AssetRepresentation[], stream: 'video' | 'audio'): unknown[] {
  const ordered = [
    ...reps.filter((r) => r.purposes.includes(SOURCE_ORIGINAL_PURPOSE)),
    ...reps.filter((r) => !r.purposes.includes(SOURCE_ORIGINAL_PURPOSE)),
  ];
  const blocks: unknown[] = [];
  for (const rep of ordered) {
    const technical = rep.technical as Record<string, unknown> | undefined;
    if (!technical) continue;
    const streams = technical[stream];
    if (Array.isArray(streams)) blocks.push(...streams);
    else if (streams && typeof streams === 'object') blocks.push(streams);
    if (technical.general) blocks.push(technical.general);
  }
  return blocks;
}

/** First defined numeric value for `key` across the ordered technical blocks. */
function firstTechnicalNumber(blocks: unknown[], key: string): number | undefined {
  for (const block of blocks) {
    const value = technicalNumber(block, key);
    if (value != null) return value;
  }
  return undefined;
}

/** First defined string value for `key` across the ordered technical blocks. */
function firstTechnicalString(blocks: unknown[], key: string): string | undefined {
  for (const block of blocks) {
    const value = technicalString(block, key);
    if (value != null) return value;
  }
  return undefined;
}

/**
 * Derive the per-type technical metadata for an asset from its representations.
 *
 * Every field stays optional and absent-when-unknown. A consumer that needs a
 * frame rate must handle its absence (see `formatMediaPosition`, which falls back
 * to millisecond media time) — inventing one here would recreate the `?? 25` bug
 * one layer down, where it would be harder to see.
 */
function extractTypeMetadata(
  type: AssetType,
  reps: AssetRepresentation[]
): Record<string, unknown> | undefined {
  if (reps.length === 0) return undefined;

  if (type === 'video') {
    const blocks = technicalBlocks(reps, 'video');
    const metadata = {
      duration: firstTechnicalNumber(blocks, 'durationSeconds'),
      width: firstTechnicalNumber(blocks, 'width'),
      height: firstTechnicalNumber(blocks, 'height'),
      frameRate: firstTechnicalNumber(blocks, 'frameRate'),
      frameCount: firstTechnicalNumber(blocks, 'frameCount'),
      codec: firstTechnicalString(blocks, 'format') ?? firstTechnicalString(blocks, 'codecId'),
      scanType: firstTechnicalString(blocks, 'scanType'),
    };
    return Object.values(metadata).some((v) => v != null) ? metadata : undefined;
  }

  if (type === 'audio') {
    const blocks = technicalBlocks(reps, 'audio');
    const metadata = {
      duration: firstTechnicalNumber(blocks, 'durationSeconds'),
      sampleRate: firstTechnicalNumber(blocks, 'sampleRate'),
      channels: firstTechnicalNumber(blocks, 'channels'),
      bitRate: firstTechnicalNumber(blocks, 'bitRate'),
      codec: firstTechnicalString(blocks, 'format') ?? firstTechnicalString(blocks, 'codecId'),
    };
    return Object.values(metadata).some((v) => v != null) ? metadata : undefined;
  }

  if (type === 'image') {
    const blocks = technicalBlocks(reps, 'video');
    const metadata = {
      width: firstTechnicalNumber(blocks, 'width'),
      height: firstTechnicalNumber(blocks, 'height'),
      colorSpace: firstTechnicalString(blocks, 'colorSpace'),
    };
    return Object.values(metadata).some((v) => v != null) ? metadata : undefined;
  }

  return undefined;
}

export function transformApiAsset(raw: BackendAssetResponse): Asset {
  const type: AssetType = ASSET_TYPE_MAP[raw.assetType?.toLowerCase()] ?? 'unknown';

  const representations: AssetRepresentation[] = (raw.representations ?? []).map((r) => ({
    representationId: r.representationId,
    purposes: r.purposes ?? [],
    sizeBytes: r.sizeBytes ?? null,
    structure: r.structure ?? null,
    ...(r.status ? { status: r.status } : {}),
    ...(r.sourceRendition ? { sourceRendition: r.sourceRendition } : {}),
    currentVersionId: r.currentVersionId ?? null,
    versionSummary: r.versionSummary ?? null,
    freshness: r.freshness ?? null,
    technical: r.technical ?? {},
    effectiveStorageClass: r.effectiveStorageClass ?? null,
    effectiveStorageStatus: r.effectiveStorageStatus ?? null,
    originalSource: r.originalSource ?? null,
    provenance: r.provenance ?? null,
    components: (r.components ?? []).map((c) => ({
      componentId: c.componentId,
      kind: c.kind ?? null,
      format: c.format ?? null,
      contentHash: c.contentHash ?? null,
      ...(c.role ? { role: c.role } : {}),
      ...(c.status ? { status: c.status } : {}),
      ...(c.sourceRendition ? { sourceRendition: c.sourceRendition } : {}),
      // The Original (`origin: external`, asked for with `include=externalLocations`) is a
      // record of where the file came from, never bytes Media Lake reads. It is kept apart
      // from `locations`, which every play, download, tier and read path walks, so none of
      // them can ever be handed it.
      locations: (c.locations ?? []).filter((l) => !isExternalLocation(l)).map(toLocation),
      ...(hasExternalLocation(c.locations)
        ? { externalLocations: (c.locations ?? []).filter(isExternalLocation).map(toLocation) }
        : {}),
    })),
  }));

  const base = {
    assetId: raw.assetId,
    tenantId: raw.tenantId,
    name: raw.title,
    mimeType:
      raw.classification?.mimeType ?? raw.classification?.mime_type ?? 'application/octet-stream',
    size: raw.fileSize ?? primaryRepresentationSize(representations) ?? 0,
    representations,
    // Unsigned managed media paths, derived from representations the same way
    // the search indexer derives thumbnail_path. The LIST read has no
    // representations — it carries a pre-derived thumbnailPath instead.
    thumbnailUrl:
      extractManagedMediaPath(
        representations,
        (p) => p.startsWith(THUMBNAIL_PURPOSE_PREFIX),
        MEDIA_THUMB_PREFIX
      ) ??
      raw.thumbnailPath ??
      undefined,
    // srcset ladder: derived from representations when we have them (detail
    // read), else the list read's server-side pre-derivation — the LIST
    // response carries no representations, so without the fallback the grid
    // (the surface srcset exists FOR) never got a ladder at all.
    thumbnailSrcSet: extractThumbnailSrcSet(representations) ?? raw.thumbnailSrcSet ?? undefined,
    url:
      extractManagedMediaPath(
        representations,
        (p) => p === VIEWING_PROXY_PURPOSE,
        MEDIA_PROXY_PREFIX
      ) ??
      raw.proxyPath ??
      undefined,
    // Viewing-proxy format, derived from the same representation as `url`. On the
    // fast path (embedded `url`, no resolve) this is the only signal the player
    // has for choosing a viewer for a `document`/`unknown` asset.
    proxyFormat: extractViewingProxyFormat(representations),
    // DZI tile-pyramid descriptor (imaging spec A-9) — drives the viewer's
    // tiled path when an image-dzi-tiles run registered a representation.
    dziPath: extractDziPath(representations),
    status: raw.status,
    effectiveStorageStatus: raw.effectiveStorageStatus ?? null,
    progress: raw.progress,
    // The tree read has no top-level version; String(undefined) rendered a
    // literal "vundefined" chip in the header. Absent stays absent.
    version: raw.version != null ? String(raw.version) : undefined,
    createdAt: raw.createdAt,
    updatedAt: raw.updatedAt,
    createdBy: raw.createdBy,
    updatedBy: raw.updatedBy,
    // The author of a connector-discovered asset: `createdBy` is empty for those
    // by design, so dropping this here left the detail page nothing to name.
    connectorId: raw.connectorId,
    permissions: DEFAULT_PERMISSIONS,
    tags: raw.base?.tags ?? raw.tags ?? [],
    inventoryId: raw.inventoryId,
    collectionId: raw.collectionId,
    description: raw.base?.description || raw.description || null,
    collections: raw.collections ?? [],
    projects: raw.projects ?? [],
    // Live-source assets only; left absent (not null) for every other asset.
    ...(raw.mediaTimeline ? { mediaTimeline: raw.mediaTimeline } : {}),
    ...(raw.sourceRef ? { sourceRef: raw.sourceRef } : {}),
    ...(raw.derivedRanges ? { derivedRanges: raw.derivedRanges } : {}),
    ...(raw.sourceRenditions ? { sourceRenditions: raw.sourceRenditions } : {}),
    ...(raw.originSourceRenditions ? { originSourceRenditions: raw.originSourceRenditions } : {}),
  };

  return { ...base, type, typeMetadata: extractTypeMetadata(type, representations) } as Asset;
}

// File Type Label

/** Mime-type prefix → human-readable label */
const MIME_LABEL_MAP: Record<string, string> = {
  'video/': 'Video',
  'audio/': 'Audio',
  'image/': 'Image',
  'application/pdf': 'PDF',
  'text/': 'Text',
};

/** Derive a short file-type label from mimeType or asset type */
function deriveFileTypeLabel(mimeType: string | undefined, assetType: AssetType): string {
  // Ignore the generic octet-stream default — it carries no type information,
  // so a known assetType (e.g. "video") should win over an "OCTET-STREAM" label.
  if (mimeType && mimeType !== 'application/octet-stream') {
    for (const [prefix, label] of Object.entries(MIME_LABEL_MAP)) {
      if (mimeType.startsWith(prefix)) return label;
    }
    // Extract subtype as fallback (e.g. "application/zip" → "ZIP")
    const subtype = mimeType.split('/')[1];
    if (subtype) return subtype.toUpperCase();
  }
  return assetType === 'unknown' ? 'File' : assetType.charAt(0).toUpperCase() + assetType.slice(1);
}

// Card Data Transform

/** The card's `liveness` for a known value; nothing at all for any other asset. */
function livenessField(value: string | null | undefined): { liveness?: MediaLiveness } {
  return value === 'live' || value === 'stalled' || value === 'complete' ? { liveness: value } : {};
}

/** ISO timestamp → epoch ms sort key; undefined for missing/unparseable input. */
function toEpochMs(value: string | null | undefined): number | undefined {
  if (!value) return undefined;
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? undefined : ms;
}

/**
 * Transform a frontend Asset into the shape needed by card components.
 *
 * Passes through everything the card system can display — visibility is a
 * field preference (FIELD_REGISTRY + cardPreferencesStore), not a transform
 * concern. `isFavorited` is deliberately NOT set here: the grid orchestrator
 * merges it from one useFavorites() Set.
 *
 * Does NOT mutate the input object.
 */
export function transformAssetToCardData(asset: Asset): AssetCardData {
  return {
    id: asset.assetId,
    filename: asset.name,
    fileType: deriveFileTypeLabel(asset.mimeType, asset.type),
    fileSize: asset.size > 0 ? formatFileSize(asset.size) : undefined,
    sizeBytes: asset.size > 0 ? asset.size : undefined,
    dateCreated: formatDate(asset.createdAt),
    dateModified: formatDate(asset.updatedAt),
    createdAtMs: toEpochMs(asset.createdAt),
    updatedAtMs: toEpochMs(asset.updatedAt),
    type: asset.type,
    thumbnail: asset.thumbnailUrl,
    thumbnailSrcSet: asset.thumbnailSrcSet,
    mediaUrl: asset.url,
    /*
      The same resolution the asset-detail player uses, through the same helper, so a
      card preview and the detail player cannot disagree about the timebase — and so
      the card's inline player never has to infer it.

      This is reachable HERE and not on the other card producers because it needs the
      full `Asset`: the rate comes from `typeMetadata`, which `transformApiAsset`
      derives from the representations' technical maps. A search hit and an entity's
      art batch do not carry it on the wire, so those surfaces still probe.

      `?.value` is the rational's decimal (30000/1001 for the 29.97 label), which is
      what `useOmakasePlayer` accepts. `undefined` for audio and for video whose probe
      reported no rate — passed through as absent rather than defaulted, because a
      guessed rate is the bug this helper was written to end.
    */
    frameRate: resolveAssetFrameRate(asset)?.value,
    status: asset.status,
    storageStatus: asset.effectiveStorageStatus ?? undefined,
    progress: asset.progress,
    description: asset.description ?? undefined,
    owner: asset.createdBy ? { id: asset.createdBy, name: asset.createdBy } : undefined,
    tags: asset.tags ?? [],
    ...livenessField(asset.mediaTimeline?.liveness),
    // Search hits carry only liveness (the index does not project the timeline), so only
    // an asset read can say its media is gone from the store.
    ...(isGoneFromStore(asset.mediaTimeline) ? { notInStore: true } : {}),
  };
}

// Search Result → Card Data Transform

/** Known asset statuses — guards the search index's untyped status string. */
const ASSET_STATUS_VALUES: ReadonlySet<string> = new Set([
  'draft',
  'uploading',
  'processing',
  'active',
  'published',
  'in_review',
  'approved',
  'quarantined',
  'archived',
  'deleted',
  'trashed',
  'purging',
  'error',
]);

/** Map the backend media-type axis onto the card AssetType union.
 *  Legacy `caption` (renamed `timed_text` by the media-type migration; still
 *  present in pre-migration search documents) resolves through the same map. */
function toSearchAssetType(assetType?: string): AssetType {
  if (!assetType) return 'unknown';
  return ASSET_TYPE_MAP[assetType.toLowerCase()] ?? 'unknown';
}

/**
 * Project an ASSET search hit onto the AssetCard data shape — the canonical
 * replacement for the inline `toCardData` that used to live in search.tsx.
 *
 * Takes :type:`AssetSearchItem`, not any content hit: a blended page also contains
 * timeline moments, and a moment has no title, no thumbnail and no created date, so
 * projecting one here would render a card that is blank in every field a card shows.
 * Narrow with ``isMomentItem`` before calling this.
 *
 * The card is keyed on ``assetId`` rather than ``docId``. ``docId`` is the pagination
 * identity (``"{tenant}:{assetId}"``), while selection, favorites, the asset bin and
 * live status patching all match on the asset id.
 *
 * The unsigned thumbnailPath is served by the same CloudFront distribution as
 * the SPA (the /media/* behavior), so it resolves with the tenant
 * media-session cookie.
 */
export function transformSearchResultToCardData(result: AssetSearchItem): AssetCardData {
  return {
    id: result.assetId,
    filename: result.title || result.assetId,
    // Show the media type (e.g. "Video"), not a container format. `format` is
    // a per-representation property, so a single asset-level format label is
    // misleading. Mirrors the assets list, which labels by media type.
    fileType: result.assetType
      ? result.assetType.charAt(0).toUpperCase() + result.assetType.slice(1)
      : 'File',
    dateCreated: result.createdAt ? formatDate(result.createdAt) : '',
    dateModified: result.updatedAt ? formatDate(result.updatedAt) : '',
    createdAtMs: toEpochMs(result.createdAt),
    updatedAtMs: toEpochMs(result.updatedAt),
    type: toSearchAssetType(result.assetType),
    thumbnail: result.thumbnailPath ?? undefined,
    // The managed viewing-proxy path the player streams. Present ⇒ the card plays
    // with no follow-up resolve/sign call; absent ⇒ the player resolves on demand.
    mediaUrl: result.proxyPath ?? undefined,
    status:
      result.status && ASSET_STATUS_VALUES.has(result.status)
        ? (result.status as AssetStatus)
        : undefined,
    storageStatus: result.effectiveStorageStatus ?? undefined,
    owner: result.createdBy ? { id: result.createdBy, name: result.createdBy } : undefined,
    progress: result.progress,
    tags: result.tags,
    ...livenessField(result.mediaTimeline?.liveness),
    ...technicalCardFields(result),
  };
}

/**
 * Card size / dimensions / duration for a search hit.
 *
 * Read from the projected `metadata.technical` (the media-info node's output) when present,
 * and otherwise from the asset's REPRESENTATIONS, which record their own size and technical
 * facts at registration. Without the fallback a corpus the media-info node never ran over
 * (test deployment) showed Type and Created only, although every asset knew its size, resolution and
 * length. Every value is omitted rather than defaulted when absent, so the card's omit-empty
 * rule hides the row instead of rendering "0 B" or "0:00".
 */
function technicalCardFields(
  result: AssetSearchItem
): Pick<AssetCardData, 'fileSize' | 'sizeBytes' | 'dimensions' | 'duration'> {
  const out: Pick<AssetCardData, 'fileSize' | 'sizeBytes' | 'dimensions' | 'duration'> = {};
  const technical = result.metadata?.technical;
  // Track lists flatten in the index; the first track is the primary picture.
  const video = technical
    ? Array.isArray(technical.video)
      ? technical.video[0]
      : technical.video
    : undefined;

  const reps = result.representations ?? [];
  const byPurpose = (prefix: string) =>
    reps.find((rep) => (rep.purposes ?? []).some((purpose) => purpose.startsWith(prefix)));
  // The ORIGINAL is the asset's size; the viewing proxy is the best evidence of its picture
  // and length when the original carries none (registration often records only its bytes).
  const original = byPurpose('source/');
  const viewing = byPurpose('proxy/viewing');
  const positive = (n: unknown): n is number => typeof n === 'number' && n > 0;

  const bytes = [
    technical?.general?.fileSize,
    original?.sizeBytes,
    original?.technical?.fileSizeBytes,
  ].find(positive);
  if (bytes !== undefined) {
    out.sizeBytes = bytes;
    out.fileSize = formatFileSize(bytes);
  }

  const picture = [video, original?.technical, original?.technical?.resolution]
    .concat([viewing?.technical, viewing?.technical?.resolution])
    .find((p) => positive(p?.width) && positive(p?.height));
  if (picture) out.dimensions = `${picture.width} × ${picture.height}`;

  const seconds = [
    technical?.general?.duration,
    video?.duration,
    original?.technical?.durationSeconds,
    viewing?.technical?.durationSeconds,
  ].find(positive);
  if (seconds !== undefined) out.duration = formatDuration(seconds);
  return out;
}

// Re-exports for convenience

export { ASSET_TYPE_MAP, DEFAULT_PERMISSIONS };
export type { AssetType, AssetPermissions, AssetStatus };

/**
 * Card System — Shared Type Definitions
 *
 * Central type definitions shared across all card components.
 * All card types, sizing, and interaction state are defined here.
 */

import type { ComponentType } from 'react';
import type { AssetType, AssetStatus } from '@/features/asset-detail/types/asset.types';
import type { MetadataFieldId } from './fields/registry';

// Sizing & Display

/** Card size variants */
export type CardSize = 'small' | 'medium' | 'large';

/** Aspect ratio for card media areas */
export type AspectRatio = 'portrait' | 'square' | 'landscape';

/** How thumbnails are scaled within the media area */
export type ThumbnailScale = 'fit' | 'fill';

/** Card layout orientation (derived from screen context, overridable). */
export type CardOrientation = 'vertical' | 'horizontal';

/** Compact-card vertical density. */
export type CardDensity = 'compact' | 'comfortable';

/** 'minimal' suppresses the action bar + selection (pickers, agent output). */
export type CardInteractionMode = 'full' | 'minimal';

/** Where a card grid is rendered — drives orientation + available actions. */
export type CardScreenContext =
  | 'search'
  | 'assets'
  | 'collections'
  | 'collection-detail'
  | 'entity'
  | 'entities'
  | 'dashboard-widget'
  | 'picker'
  | 'asset-bin'
  | 'agent';

// Grid-level Card Config (served through CardConfigContext)

/** Resolved, immutable per-grid config served through CardConfigContext. */
export interface CardConfig {
  size: CardSize;
  aspectRatio: AspectRatio;
  thumbnailScale: ThumbnailScale;
  orientation: CardOrientation;
  showMetadata: boolean;
  /** Ordered visible metadata fields. */
  visibleFields: MetadataFieldId[];
  density: CardDensity;
  interactionMode: CardInteractionMode;
  screenContext: CardScreenContext;
}

// Card Actions

/**
 * Every action a card can expose. compare/versions/approve are intentionally
 * excluded — no backend capability exists for them yet.
 */
export type CardActionId =
  | 'open'
  | 'favorite'
  | 'addToCollection'
  | 'download'
  | 'share'
  | 'addToBin'
  | 'delete';

/**
 * A resolved, renderable card action. Generic over the card data shape —
 * asset cards use the CardAction alias below; collection/entity action
 * hooks produce the same structure over their own data types.
 */
export interface GenericCardAction<TData> {
  id: string;
  /** i18n key under assets:CARD_ACTIONS.* */
  labelKey: string;
  icon: ComponentType<{ className?: string }>;
  /**
   * 'inline' = icon button in the ActionBar; 'overflow' = menu item;
   * 'primary' = centered labeled button (e.g. "Details" on asset cards).
   */
  placement: 'inline' | 'overflow' | 'primary';
  variant?: 'default' | 'danger';
  /** Reflects live state, e.g. favorite → isFavorited. */
  isActive?: (data: TData) => boolean;
  isDisabled?: (data: TData) => boolean;
  onAction: (data: TData) => void | Promise<void>;
}

/** A resolved asset-card action (wired to a REAL mutation hook). */
export interface CardAction extends GenericCardAction<AssetCardData> {
  id: CardActionId;
}

/**
 * A resolved action on an ASSET SEGMENT card.
 *
 * The subject is the segment itself — an `AssetSegmentRef` built from the card's interval
 * — not the owning asset dressed up as `AssetCardData`. "Add to bin" on a moment adds the
 * moment; "Open" opens the asset AT the moment; "Open asset" (segment-only) opens the
 * whole file. Actions a surface cannot yet honour for a segment are omitted, never
 * silently redirected to the asset.
 */
export interface SegmentCardAction extends GenericCardAction<SegmentCardData> {
  id: CardActionId | 'openAsset';
}

// Interaction State

/** Shared hover/focus state for card components */
export interface CardInteractionState {
  isHovered: boolean;
  isFocused: boolean;
}

// Base Card Props

/** Props shared by all card components */
export interface BaseCardProps {
  className?: string;
  size?: CardSize;
}

// Asset Card Data

/** Everything a card needs to render an asset */
export interface AssetCardData {
  id: string;
  filename: string;
  fileType: string;
  /** Pre-formatted headline size (e.g. "12.4 MB"); visibility is a field pref. */
  fileSize?: string;
  /** Raw size in bytes — the SORT key ("12.4 MB" strings can't be compared). */
  sizeBytes?: number;
  /** Locale-formatted display date (presentation only — never sort on this). */
  dateCreated: string;
  /** Locale-formatted display date (presentation only — never sort on this). */
  dateModified: string;
  /** Raw epoch-ms creation time — the SORT key (locale strings don't parse). */
  createdAtMs?: number;
  /** Raw epoch-ms modification time — the SORT key. */
  updatedAtMs?: number;
  type: AssetType;
  dimensions?: string;
  duration?: string;
  /** Unsigned /media/thumb/* path (media CloudFront plane) or absolute URL. */
  thumbnail?: string;
  /**
   * Thumbnail ladder for `srcset`; absent ⇒ renderers
   * fall back to `thumbnail`. Sorted ascending by width.
   */
  thumbnailSrcSet?: Array<{ url: string; width: number }>;
  /** Unsigned /media/proxy/* path for hover playback; absent ⇒ static thumbnail. */
  mediaUrl?: string;
  tags?: string[];
  description?: string;
  /** Merged in by the grid orchestrator (one useFavorites Set) — NOT by transforms. */
  isFavorited?: boolean;
  /**
   * Seconds into the media the inline player should be CUED to once it is ready —
   * a seek, never an autoplay. For art that stands for a moment inside a longer
   * file: an interview's primary video is the whole programme, and the poster
   * should open on the interview, not on the first frame of the newscast. Absent
   * means the file's start, which is what every asset card wants.
   */
  cueSeconds?: number;
  /**
   * The end of the range the card's time belongs to (an interview's end), in seconds.
   * With `cueSeconds`, the card's full player marks the range in its scrubber.
   */
  cueEndSeconds?: number;
  /** A joined interview's parts, in seconds; the ad breaks are the gaps between them. */
  cueParts?: { startSeconds: number; endSeconds: number }[];
  /**
   * Where the marked range begins when `cueSeconds` is later: an interview card is cued at
   * the guest's first turn while its range still starts at the interview's start.
   */
  cueRangeStartSeconds?: number;
  /** The guest's first turn, in seconds, marked "guest joins" on the card player's bar. */
  cueGuestSeconds?: number;
  /** `story` when the range is a story's (its bar is labelled as a story). */
  cueRangeKind?: 'story';
  /**
   * The media's frame rate in fps, when the producing surface knows it.
   *
   * This is a CORRECTNESS hint, not a display one — the card renders no timecode.
   * Omakase's progressive load requires a frame rate, and when the caller supplies
   * none it asks its bundled prober for `firstVideoTrackFrameRate`; if that comes
   * back empty it fails the load outright with "Could not infer frame rate and none
   * was provided", and the card silently falls back to its poster. Inference means
   * `computePacketStats()` — a scan of the track's packets over signed CloudFront,
   * not a header read — so whether a preview renders ends up depending on a large
   * ranged read succeeding. That is why the asset-detail player has never shown this
   * symptom: it passes a rate from the asset's `typeMetadata`.
   *
   * Absent is a legitimate answer and leaves today's behaviour exactly as it was
   * (the player probes). Audio has no frame rate and must not carry one — see
   * `resolveAssetFrameRate`, which refuses it even when a stem's technical map
   * reports one.
   */
  frameRate?: number;
  owner?: { id: string; name: string; avatar?: string };
  /** Drives the StatusChip + live WS updates. */
  status?: AssetStatus;
  /**
   * The asset's effective storage status. ``receiving`` means its upload is still in
   * progress (only the first part has landed) and shows the Uploading chip.
   */
  storageStatus?: string;
  /** 0..100; renders the determinate ProgressBar when defined. */
  progress?: number;
  /**
   * Where a live-source asset's media stands. `live` and `stalled` show the card's Live
   * badge; absent for every asset that is not a live source.
   */
  liveness?: 'live' | 'stalled' | 'complete';
  /**
   * The store has deleted all of this live-source asset's media (the "Not in store"
   * badge); the asset and its analysis stay. Absent for every other asset.
   */
  notInStore?: boolean;
}

// Segment Card Data

/**
 * Everything a card needs to render one timeline MOMENT.
 *
 * Deliberately not `AssetCardData` with fields left blank. A moment has no
 * filename, no size and no created date, and the fields it DOES have — an
 * interval, the text that matched there, the lane that produced it — have no
 * equivalent on an asset. Projecting one through the asset shape produced a card
 * that was empty in every slot a card shows.
 *
 * Positions are RAW MILLISECONDS, never pre-formatted strings. The card formats
 * them, because how a position reads depends on the owning asset's timebase:
 * SMPTE `HH:MM:SS:FF` for video at its real frame rate, `HH:MM:SS.mmm` for audio,
 * which has no frames to number.
 */
export interface SegmentCardData {
  /** Stable row identity — the search document id. */
  id: string;
  /** The owning asset, for navigation and for resolving its poster/timebase. */
  assetId: string;
  /** Denormalised asset title, so naming the owner needs no join. */
  assetTitle?: string;
  /**
   * The asset's kind as the search document reports it — a raw string, not the
   * `AssetType` union, because the projection is open: a connector can index a
   * kind this build has no member for, and narrowing here would drop it.
   */
  assetType?: string;
  /** The text that matched: the segment's own label, or its longer notes form. */
  text?: string;
  /** In point, milliseconds from media start. */
  startMs?: number;
  /** Out point, milliseconds from media start. */
  endMs?: number;
  /** Governed lane that produced this segment (e.g. `audio.speaker-turns`). */
  namespace?: string;
  /** The lane row this moment was lifted from — provenance, not identity. */
  sourceRowId?: string;
  /** The lane version that row belongs to. */
  sourceVersion?: number;
  /** Provider-scoped speaker label (`SPEAKER_02`) — never a resolved person. */
  speaker?: string;
  /** Producing model's 0..1 confidence. */
  confidence?: number;
  /** Whether the moment merge combined overlapping contributors into this row. */
  merged?: boolean;
  /**
   * How many contributors the merge combined into this row.
   *
   * A count rather than the contributor records: the card only says how many
   * agreed, and carrying the full records would put a second copy of segment text
   * in every card's props for something nothing renders.
   */
  contributorCount?: number;
  /** Lanes represented among the contributors. */
  contributingNamespaces?: string[];
  /**
   * The owning asset as an asset card would show it, when the search returned its facts —
   * what the Fields menu's selection (size, dimensions, duration, dates, tags) renders from.
   */
  asset?: AssetCardData;
}

// Collection Card Data

/** Everything a card needs to render a collection */
export interface CollectionCardData {
  id: string;
  name: string;
  description?: string;
  /**
   * Unsigned `/media/display/*` path for the cover art, when one is set.
   *
   * No longer "resolved" from anything: the API returns this path directly on
   * `coverArt[slot].mediaPath`. It used to be a presigned URL derived from an
   * asset reference, which expired and disappeared when the asset left the
   * collection.
   */
  coverImage?: string;
  assetCount: number;
  /**
   * Recursive count including sub-collections. Optional because the subtree
   * rollup is not computed yet — render `totalAssetCount ?? assetCount`.
   */
  totalAssetCount?: number;
  subCollectionCount: number;
  isShared: boolean;
  /**
   * private = owner only; team = team-owned; shared = shared with specific
   * users/teams. There is deliberately no `public`: cross-tenant/public sharing
   * is out of scope in the backend model.
   */
  shareScope?: 'private' | 'team' | 'shared';
  sharedBy?: string;
  /** Per-user favorite flag (the Collections favorites feature). */
  isFavorite: boolean;
  tags?: string[];
  owner: { id: string; name: string; avatar?: string };
  createdAt: string;
  updatedAt: string;
  lastActivityAt?: string;
  permissions?: { canEdit: boolean; canDelete: boolean; canShare: boolean };
  color?: string;
  /**
   * manual = curated by hand; dynamic = populated by rules; hybrid = both.
   * Surfaced on the card because a rule-populated collection cannot be curated
   * the same way, and users need to know which kind they are looking at.
   */
  membershipType?: 'manual' | 'dynamic' | 'hybrid';
}

/**
 * CARD_MEDIA_REGISTRY — asset type → media renderer with capability flags.
 *
 * Replaces the pre-redesign switch dispatch. Capability flags let grid
 * logic reason about a type ("does hovering do anything?") without
 * hardcoding types. Unknown types resolve to FALLBACK_MEDIA_ENTRY.
 *
 * The detail-page PLAYER_REGISTRY is a separate, untouched system.
 */

import type { ComponentType } from 'react';
import type { AssetType } from '@/features/asset-detail/types/asset.types';
import type { AssetCardData, CardSize, ThumbnailScale } from '../types';
import type { CardPlayerArmOn } from './useCardPlayerSlot';
import { ImageRenderer } from './renderers/ImageRenderer';
import { VideoRenderer } from './renderers/VideoRenderer';
import { AudioRenderer } from './renderers/AudioRenderer';
import { ModelRenderer } from './renderers/ModelRenderer';
import { DocumentRenderer } from './renderers/DocumentRenderer';
import { FallbackRenderer } from './renderers/FallbackRenderer';

/** Uniform props contract every card media renderer implements. */
export interface CardMediaRendererProps {
  data: AssetCardData;
  size: CardSize;
  thumbnailScale: ThumbnailScale;
  /**
   * When the inline player may mount. Defaults to `in-view` — the assets grid's moving
   * thumbnails.
   *
   * A surface whose STILL is the point passes `hover`: an entity card showing the frame at
   * that entity's own moment has already said everything, and arming a player over it
   * replaces a correct picture with a black box while the engine loads and seeks. See
   * `CardPlayerArmOn`.
   */
  armOn?: CardPlayerArmOn;
  /**
   * Which player arms. `preview` (default) is the card player (`CardVideoPlayer`, every
   * card): its bar sits at the bottom of the card's media area, opens at `cueSeconds` and
   * marks `cueSeconds`–`cueEndSeconds` (or an interview's parts) on that bar. `full` is the
   * asset page's own player (`EmbeddedAssetPlayer`, default theme), for the feature-size
   * entity hero only. It fills the hero's box whatever its aspect (16:10, 4:5, 2:3), so
   * its bar sits at the box bottom and only the picture letterboxes; under 200 px wide its
   * theme hides the bar, so no card uses it.
   */
  player?: CardMediaPlayer;
}

export type CardMediaPlayer = 'preview' | 'full';

export interface CardMediaEntry {
  component: ComponentType<CardMediaRendererProps>;
  /** The renderer can play its media inline (hover preview / controls). */
  supportsInlinePlay: boolean;
  /** Hovering the card changes what the media area shows. */
  supportsHoverPreview: boolean;
}

const IMAGE_ENTRY: CardMediaEntry = {
  component: ImageRenderer,
  supportsInlinePlay: false,
  supportsHoverPreview: false,
};

const DOCUMENT_ENTRY: CardMediaEntry = {
  component: DocumentRenderer,
  supportsInlinePlay: false,
  supportsHoverPreview: false,
};

export const FALLBACK_MEDIA_ENTRY: CardMediaEntry = {
  component: FallbackRenderer,
  supportsInlinePlay: false,
  supportsHoverPreview: false,
};

export const CARD_MEDIA_REGISTRY: Record<AssetType, CardMediaEntry> = {
  image: IMAGE_ENTRY,
  // Video and audio mount Omakase players in view — playback is driven by
  // the player's own controls (stamp / compact-audio chroming), not hover.
  video: { component: VideoRenderer, supportsInlinePlay: true, supportsHoverPreview: false },
  audio: { component: AudioRenderer, supportsInlinePlay: true, supportsHoverPreview: false },
  // 3D is ALWAYS static in grids — no per-card WebGL.
  '3d': { component: ModelRenderer, supportsInlinePlay: false, supportsHoverPreview: false },
  // Authoring projects use the same thumbnail-or-icon renderer as '3d': a
  // Blender project's pipeline registers a rendered thumbnail (which this
  // renderer draws), and a Premiere/AE/InDesign project without one gets the
  // static cube. Grids never mount WebGL either way.
  project: { component: ModelRenderer, supportsInlinePlay: false, supportsHoverPreview: false },
  pdf: DOCUMENT_ENTRY,
  cad: DOCUMENT_ENTRY,
  vector: DOCUMENT_ENTRY,
  code: DOCUMENT_ENTRY,
  archive: DOCUMENT_ENTRY,
  document: DOCUMENT_ENTRY,
  // Captions/subtitles (backend `timed_text`, legacy `caption`) — text-ish,
  // so they get the document card treatment like code/archive.
  timed_text: DOCUMENT_ENTRY,
  // Text documents (the text viewer's player type) — same document card.
  text: DOCUMENT_ENTRY,
  unknown: FALLBACK_MEDIA_ENTRY,
};

/** Resolve a registry entry — total (unknown/unregistered types fall back). */
export function resolveMediaEntry(type: AssetType | string | undefined): CardMediaEntry {
  return (type && CARD_MEDIA_REGISTRY[type as AssetType]) || FALLBACK_MEDIA_ENTRY;
}

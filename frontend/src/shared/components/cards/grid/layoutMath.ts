/**
 * Pure grid layout math — extracted for property testing.
 */

import {
  ASPECT_RATIO_VALUES,
  ACTION_BAR_ESTIMATE,
  GRID_GAP,
  METADATA_PADDING_ESTIMATE,
  METADATA_ROW_ESTIMATE,
  PROGRESS_BAR_ESTIMATE,
  TITLE_ESTIMATE,
} from './constants';
import type { AspectRatio } from '../types';

/**
 * Column count for a container width: floor((w+gap)/(min+gap)), clamped
 * to [1, maxColumns]. Total column widths + inner gaps never exceed the
 * container (for count > 1).
 */
export function computeColumnCount(
  containerWidth: number,
  minColumnWidth: number,
  gap: number,
  maxColumns: number
): number {
  if (containerWidth <= 0 || minColumnWidth <= 0) return 1;
  const raw = Math.floor((containerWidth + gap) / (minColumnWidth + gap));
  return Math.max(1, Math.min(raw, maxColumns));
}

/** Actual column width once the count is fixed. */
export function computeColumnWidth(
  containerWidth: number,
  columnCount: number,
  gap: number
): number {
  return Math.max(0, (containerWidth - gap * (columnCount - 1)) / columnCount);
}

/**
 * Deterministic row-height estimate: aspect-locked media + estimated
 * chrome. The media box is CSS aspect-ratio-locked, so image loads never
 * change real heights — estimates only need to be near, not exact
 * (measureElement corrects them without loops).
 */
export function estimateRowHeight(options: {
  columnWidth: number;
  aspectRatio: AspectRatio;
  showMetadata: boolean;
  visibleFieldCount: number;
  hasActionBar: boolean;
}): number {
  const { columnWidth, aspectRatio, showMetadata, visibleFieldCount, hasActionBar } = options;
  const mediaHeight = columnWidth / ASPECT_RATIO_VALUES[aspectRatio];
  const metadataHeight = showMetadata
    ? TITLE_ESTIMATE +
      METADATA_PADDING_ESTIMATE +
      Math.max(0, visibleFieldCount - 1) * METADATA_ROW_ESTIMATE
    : 0;
  return Math.ceil(
    mediaHeight +
      PROGRESS_BAR_ESTIMATE +
      metadataHeight +
      (hasActionBar ? ACTION_BAR_ESTIMATE : 0) +
      GRID_GAP
  );
}

/**
 * Dedupe items by id (cursor pagination can deliver duplicates across
 * pages — they break React keys and range math), preserving first
 * occurrence order.
 */
export function dedupeById<T extends { id: string }>(items: readonly T[]): T[] {
  const seen = new Set<string>();
  const out: T[] = [];
  for (const item of items) {
    if (!seen.has(item.id)) {
      seen.add(item.id);
      out.push(item);
    }
  }
  return out;
}

/** Chunk items into rows of columnCount. */
export function chunkIntoRows<T>(items: readonly T[], columnCount: number): T[][] {
  const safeCount = Math.max(1, Math.floor(columnCount));
  const rows: T[][] = [];
  for (let i = 0; i < items.length; i += safeCount) {
    rows.push(items.slice(i, i + safeCount));
  }
  return rows;
}

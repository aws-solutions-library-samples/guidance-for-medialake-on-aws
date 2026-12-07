/**
 * A crop plan shown on the player while one of its segments is selected.
 *
 * Crop plans are segment lanes (`reframe.crop.<ratio>`), so they appear in the Segments
 * tab and on the lane strip like any other lane. Selecting one of their segments there
 * used to show only the numbers: the box itself was drawn only in Reframe mode. This draws
 * the selected lane's box, read-only, for the span under the playhead, so playing on shows
 * the crop moving span by span exactly as the render will cut it.
 *
 * It reads the same bar and rows the tab and the lane read (one cache), and steps aside
 * while Reframe mode is open: the editor draws its own, editable, box.
 */
import { createPortal } from 'react-dom';

import { useI18n } from '@/i18n';

import { segmentsFromPages, useMarkerBars, useNamespaceSegments } from '../api/segments';
import { useSelectedMarker } from '../store';
import { useDetailPlayerCurrentTime } from '../store/detailPlayerTimeStore';
import { CropOverlay } from './CropOverlay';
import {
  CROP_LANE_PREFIX,
  fromSegmentItems,
  ratioFromNamespace,
  sourceSizeOf,
  spanIndexAt,
  type SourceSize,
} from './cropPlanModel';

function sourceOf(typeMetadata: unknown): SourceSize | null {
  const meta = (typeMetadata ?? {}) as { width?: unknown; height?: unknown };
  const width = Number(meta.width);
  const height = Number(meta.height);
  return width > 0 && height > 0 ? { width, height } : null;
}

export interface CropLaneViewerProps {
  assetId: string;
  typeMetadata?: unknown;
}

/** The selected crop lane's box at the playhead, or nothing for any other selection. */
export function CropLaneViewer({ assetId, typeMetadata }: CropLaneViewerProps) {
  const { t } = useI18n(['assets']);
  const selection = useSelectedMarker(assetId);
  const { data: bars } = useMarkerBars(assetId);
  const bar = selection ? bars?.find((b) => b.id === selection.barId) : undefined;
  const isCropLane = !!bar && bar.namespace.startsWith(CROP_LANE_PREFIX);
  const lane = useNamespaceSegments(
    assetId,
    isCropLane ? bar.namespace : '',
    isCropLane ? bar.alias : null,
    { enabled: isCropLane, autoFetchAll: true }
  );
  const currentMs = useDetailPlayerCurrentTime() * 1000;

  if (!isCropLane || !bar) return null;
  const rows = segmentsFromPages(lane.data);
  const spans = fromSegmentItems(rows);
  const ratio = ratioFromNamespace(bar.namespace);
  const source = sourceSizeOf(rows) ?? sourceOf(typeMetadata);
  if (!ratio || !source || spans.length === 0) return null;
  // The span under the playhead; past either end of the plan, its nearest span.
  const index = spanIndexAt(spans, currentMs);
  const span = spans[index];
  return (
    <div className="absolute inset-0" data-testid="crop-lane-viewer">
      <CropOverlay
        box={span.box}
        source={source}
        ratio={ratio}
        onChange={() => undefined}
        readOnly
        label={t('REFRAME.VIEW_LABEL', {
          ratio: ratio.label,
          version: bar.version,
          index: index + 1,
          count: spans.length,
        })}
      />
    </div>
  );
}

/** {@link CropLaneViewer} drawn into the stage's overlay slot. */
export function CropLaneViewerPortal({
  slot,
  ...props
}: CropLaneViewerProps & { slot: HTMLElement }) {
  return createPortal(<CropLaneViewer {...props} />, slot);
}

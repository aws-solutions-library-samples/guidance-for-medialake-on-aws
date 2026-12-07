/**
 * Subject navigation dispatch — pure, no React.
 *
 * Snapping a viewer to a subject is decided by the subject's EXTENT KIND, never by
 * the viewer type: a time range or point → `seekTo(ms)`, a page range →
 * `seekToPage(page)` (falling back to `seekTo`), a region → `seekTo(frame)` when it is
 * stamped with one (video), otherwise no dispatch (the overlay highlights via the
 * active subject key). Kept separate from the SegmentRail component so it can be
 * unit-tested and so the component file only exports a component (react-refresh).
 */

import type { ReviewAsset } from '../../types/review';
import { extentFrameMs, extentWindow, subjectKeyOf } from '../../utils/subjects';
import type { AssetViewerHandle } from '../viewers/types';

export function snapToSegment(
  viewer: AssetViewerHandle | null,
  asset: ReviewAsset,
  subjectKey: string
): void {
  if (!viewer) return;
  const subject = asset.subjects.find((s) => subjectKeyOf(s) === subjectKey);
  if (!subject) return;
  const { extent } = subject.ref;
  switch (extent.kind) {
    case 'time_range':
    case 'time_point': {
      const window = extentWindow(extent);
      if (window) viewer.seekTo(window[0]);
      break;
    }
    case 'page_range':
      if (viewer.seekToPage) viewer.seekToPage(extent.pageStart);
      else viewer.seekTo(extent.pageStart);
      break;
    case 'region': {
      const frame = extentFrameMs(extent);
      if (frame != null) viewer.seekTo(frame);
      break;
    }
  }
}

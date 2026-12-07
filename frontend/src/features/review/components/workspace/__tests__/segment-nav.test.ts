/**
 * Segment-rail navigation dispatch tests.
 *
 * Proves the snap dispatch is decided by the subject's EXTENT kind, never the viewer
 * type: time → seekTo(ms), page → seekToPage(page) (with seekTo fallback), region →
 * its frame when stamped, else no dispatch.
 */

import { describe, it, expect, vi } from 'vitest';
import { snapToSegment } from '../segment-nav';
import type { ReviewAsset, ReviewSubject } from '../../../types/review';
import { refKey, type Extent } from '@/shared/types/ref';
import type { AssetViewerHandle } from '../../viewers/types';

function makeViewer(overrides: Partial<AssetViewerHandle> = {}): AssetViewerHandle {
  return {
    capabilities: {
      timeline: true,
      zoomPan: false,
      pages: false,
      frameStepping: false,
      regionDrawing: false,
      textSelection: false,
      anchorKinds: ['TIME_RANGE'],
    },
    getContentRect: () => null,
    toNormalized: () => ({ x: 0, y: 0 }),
    fromNormalized: () => ({ x: 0, y: 0 }),
    seekTo: vi.fn(),
    seekToPage: vi.fn(),
    getFrameContext: () => null,
    ...overrides,
  };
}

const asset = (subjects: ReviewAsset['subjects']): ReviewAsset => ({
  assetId: 'a1',
  role: 'primary',
  subjects,
});

const subject = (label: string, extent: Extent): ReviewSubject => ({
  ref: { kind: 'asset_segment', assetId: 'a1', extent },
  label,
});

describe('snapToSegment', () => {
  it('a time range dispatches seekTo(start ms)', () => {
    const viewer = makeViewer();
    const s = subject('Clip', {
      kind: 'time_range',
      timeRange: { start_time: { value: 4200, rate: 1000 }, duration: { value: 800, rate: 1000 } },
    });
    snapToSegment(viewer, asset([s]), refKey(s.ref));
    expect(viewer.seekTo).toHaveBeenCalledWith(4200);
    expect(viewer.seekToPage).not.toHaveBeenCalled();
  });

  it('a time point dispatches seekTo(ms)', () => {
    const viewer = makeViewer();
    const s = subject('Moment', { kind: 'time_point', time: { value: 3, rate: 2 } });
    snapToSegment(viewer, asset([s]), refKey(s.ref));
    expect(viewer.seekTo).toHaveBeenCalledWith(1500);
  });

  it('a page range dispatches seekToPage(page)', () => {
    const viewer = makeViewer();
    const s = subject('Sec', { kind: 'page_range', pageStart: 3, pageEnd: 4 });
    snapToSegment(viewer, asset([s]), refKey(s.ref));
    expect(viewer.seekToPage).toHaveBeenCalledWith(3);
    expect(viewer.seekTo).not.toHaveBeenCalled();
  });

  it('a page range falls back to seekTo when seekToPage is absent', () => {
    const viewer = makeViewer({ seekToPage: undefined });
    const s = subject('Sec', { kind: 'page_range', pageStart: 5, pageEnd: 5 });
    snapToSegment(viewer, asset([s]), refKey(s.ref));
    expect(viewer.seekTo).toHaveBeenCalledWith(5);
  });

  it('a region without a frame does not dispatch playback or page navigation', () => {
    const viewer = makeViewer();
    const s = subject('Box', { kind: 'region', box: { x: 0, y: 0, width: 0.5, height: 0.5 } });
    snapToSegment(viewer, asset([s]), refKey(s.ref));
    expect(viewer.seekTo).not.toHaveBeenCalled();
    expect(viewer.seekToPage).not.toHaveBeenCalled();
  });

  it('a region stamped with a frame seeks to that frame', () => {
    const viewer = makeViewer();
    const s = subject('Face', {
      kind: 'region',
      box: { x: 0, y: 0, width: 0.5, height: 0.5 },
      frameTime: { value: 41200, rate: 1000 },
    });
    snapToSegment(viewer, asset([s]), refKey(s.ref));
    expect(viewer.seekTo).toHaveBeenCalledWith(41200);
  });

  it('is a no-op for a null viewer or unknown subject', () => {
    const viewer = makeViewer();
    expect(() => snapToSegment(null, asset([]), 'ASEG#a1#P#0')).not.toThrow();
    snapToSegment(viewer, asset([]), 'missing');
    expect(viewer.seekTo).not.toHaveBeenCalled();
  });
});

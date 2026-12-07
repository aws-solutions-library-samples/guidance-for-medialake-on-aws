/**
 * SegmentRail component tests.
 *
 * Clicking a segment must both snap the viewer (seekTo dispatch) AND activate
 * the subject (so the toolbar can default `subjectKey` to it). Per-segment
 * decision state renders on each row.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { SegmentRail } from '../SegmentRail';
import type { ReviewAsset, SubjectDecisionState } from '../../../types/review';
import { refKey } from '@/shared/types/ref';
import type { AssetViewerHandle } from '../../viewers/types';

const viewer: AssetViewerHandle = {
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
  getFrameContext: () => null,
};

const assets: ReviewAsset[] = [
  {
    assetId: 'a1',
    role: 'primary',
    subjects: [
      {
        label: 'Cold open',
        ref: {
          kind: 'asset_segment',
          assetId: 'a1',
          extent: {
            kind: 'time_range',
            timeRange: {
              start_time: { value: 0, rate: 1000 },
              duration: { value: 1000, rate: 1000 },
            },
          },
        },
      },
      {
        label: 'Act two',
        ref: {
          kind: 'asset_segment',
          assetId: 'a1',
          extent: {
            kind: 'time_range',
            timeRange: {
              start_time: { value: 60000, rate: 1000 },
              duration: { value: 1000, rate: 1000 },
            },
          },
        },
      },
    ],
  },
];

const K1 = refKey(assets[0]!.subjects[0]!.ref);
const K2 = refKey(assets[0]!.subjects[1]!.ref);

const segmentStates: Record<string, SubjectDecisionState> = {
  [K1]: { decision: 'approved' },
  [K2]: { decision: 'undecided' },
};

describe('SegmentRail', () => {
  it('renders one row per segment with its label', () => {
    render(
      <SegmentRail
        assets={assets}
        segmentStates={segmentStates}
        activeSegmentId={null}
        viewer={viewer}
        onActivate={vi.fn()}
      />
    );
    expect(screen.getByText('Cold open')).toBeInTheDocument();
    expect(screen.getByText('Act two')).toBeInTheDocument();
    // Each row also says WHERE the subject is — its own line, so a narrow rail never
    // truncates the label away to fit it.
    expect(screen.getAllByTestId('segment-rail-extent').map((e) => e.textContent)).toEqual([
      '00:00:00.000 → 00:00:01.000 · 1s',
      '00:01:00.000 → 00:01:01.000 · 1s',
    ]);
  });

  it('clicking a segment snaps the viewer (seekTo) and activates it', async () => {
    const onActivate = vi.fn();
    render(
      <SegmentRail
        assets={assets}
        segmentStates={segmentStates}
        activeSegmentId={null}
        viewer={viewer}
        onActivate={onActivate}
      />
    );
    await userEvent.click(screen.getByText('Act two'));
    expect(viewer.seekTo).toHaveBeenCalledWith(60000);
    expect(onActivate).toHaveBeenCalledWith(K2);
  });

  it('marks the active segment via aria-current', () => {
    render(
      <SegmentRail
        assets={assets}
        segmentStates={segmentStates}
        activeSegmentId={K1}
        viewer={viewer}
        onActivate={vi.fn()}
      />
    );
    const active = screen.getByText('Cold open').closest('button');
    expect(active).toHaveAttribute('aria-current', 'true');
  });
});

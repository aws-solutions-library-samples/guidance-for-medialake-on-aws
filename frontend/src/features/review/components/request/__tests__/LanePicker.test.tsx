/**
 * LanePicker tests: picking lane rows yields subject drafts that
 * carry the row as provenance and the lane version they were read at.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts && 'count' in opts ? `${key}:${String(opts.count)}` : key,
  }),
}));

const rows = [
  { id: 'r1', startMs: 0, endMs: 4000, payload: { text: 'Hello there' }, timeRange: null },
  { id: 'r2', startMs: 4000, endMs: 9000, payload: { speaker: 'Speaker 2' }, timeRange: null },
];

vi.mock('@/features/asset-detail/api/segments', () => ({
  useMarkerBars: () => ({
    data: [
      { id: 'b1', namespace: 'audio.transcript', alias: 'production', label: 'Transcript' },
      { id: 'b2', namespace: 'audio.transcript', alias: 'candidate', label: 'Transcript' },
      { id: 'b3', namespace: 'broken.lane', alias: 'production', label: 'Broken' },
    ],
  }),
  useNamespaceSegments: (_asset: string, namespace: string) =>
    namespace === 'broken.lane'
      ? { data: undefined, isError: true, isLoading: false, isSuccess: false }
      : {
          data: namespace
            ? { pages: [{ namespace, alias: 'production', version: 7, items: rows }] }
            : undefined,
          isError: false,
          isLoading: false,
          isSuccess: Boolean(namespace),
        },
  segmentsFromPages: (data?: { pages: Array<{ items: unknown[] }> }) =>
    data ? data.pages.flatMap((p) => p.items) : [],
}));

import { LanePicker } from '../LanePicker';
import { draftsToSubjects } from '../segmentAnchors';

describe('LanePicker', () => {
  it('offers each production lane once', () => {
    render(<LanePicker assetId="a1" remaining={10} onPick={vi.fn()} />);
    const select = screen.getByLabelText('REQUEST.SEGMENTS.PICK_LANE_LABEL');
    // placeholder + two lanes (the candidate alias of the same lane is not offered)
    expect(select.querySelectorAll('option')).toHaveLength(3);
  });

  it('adds picked rows as drafts pinned to the lane version', async () => {
    const onPick = vi.fn();
    render(<LanePicker assetId="a1" remaining={10} onPick={onPick} />);
    await userEvent.selectOptions(
      screen.getByLabelText('REQUEST.SEGMENTS.PICK_LANE_LABEL'),
      'audio.transcript'
    );
    const boxes = screen.getAllByTestId('lane-row');
    expect(boxes).toHaveLength(2);
    await userEvent.click(boxes[1]!);
    await userEvent.click(screen.getByTestId('lane-picker-add'));

    expect(onPick).toHaveBeenCalledTimes(1);
    const drafts = onPick.mock.calls[0]![0];
    expect(drafts).toHaveLength(1);
    expect(drafts[0]).toMatchObject({
      label: 'Speaker 2',
      timeStartMs: '4000',
      timeEndMs: '9000',
      provenance: { namespace: 'audio.transcript', version: 7, rowId: 'r2' },
    });
    const [subject] = draftsToSubjects('a1', drafts);
    expect(subject!.metadata?.versions).toEqual({ 'audio.transcript': 7 });
  });

  it('stops offering rows once the remaining cap is reached', async () => {
    render(<LanePicker assetId="a1" remaining={1} onPick={vi.fn()} />);
    await userEvent.selectOptions(
      screen.getByLabelText('REQUEST.SEGMENTS.PICK_LANE_LABEL'),
      'audio.transcript'
    );
    const [first, second] = screen.getAllByTestId('lane-row');
    await userEvent.click(first!);
    expect(second).toBeDisabled();
  });

  it("says so when a lane's rows fail to load, and offers nothing to add", async () => {
    render(<LanePicker assetId="a1" remaining={10} onPick={vi.fn()} />);
    await userEvent.selectOptions(
      screen.getByLabelText('REQUEST.SEGMENTS.PICK_LANE_LABEL'),
      'broken.lane'
    );
    expect(screen.getByRole('alert').textContent).toBe('REQUEST.SEGMENTS.PICK_FAILED');
    expect(screen.queryAllByTestId('lane-row')).toHaveLength(0);
    expect(screen.getByTestId('lane-picker-add')).toBeDisabled();
  });
});

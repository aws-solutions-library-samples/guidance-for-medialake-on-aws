/**
 * LaneCompareView — the time-aligned A/B summary of two lane versions.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

let result: { data: unknown; isLoading: boolean; isError: boolean };
vi.mock('../../../../api/segments', () => ({ useLaneCompare: () => result }));

import { LaneCompareView } from '../LaneCompareView';

const report = {
  a: { namespace: 'editorial.stories.pegasus', version: 1 },
  b: { namespace: 'editorial.stories.transcript', version: 1 },
  summary: {
    rowsA: 16,
    rowsB: 14,
    matched: 12,
    onlyA: 4,
    onlyB: 2,
    meanIou: 0.81,
    meanBoundaryDriftSeconds: 3.4,
    minIou: 0.3,
  },
  fields: {
    storyType: { agree: 9, differ: 3, onlyA: 0, onlyB: 0 },
    summary: { agree: 0, differ: 0, both: 11, onlyA: 0, onlyB: 0 },
    people: { agree: 12, differ: 0, onlyA: 1, onlyB: 0 },
  },
  matched: [],
  onlyA: [],
  onlyB: [],
};

describe('LaneCompareView', () => {
  it('shows matched/only counts, overlap and drift, and agreement per field', () => {
    result = { data: report, isLoading: false, isError: false };
    render(
      <LaneCompareView
        assetId="a"
        a={{ namespace: 'editorial.stories.pegasus' }}
        b={{ namespace: 'editorial.stories.transcript' }}
        aName="Pegasus"
        bName="Transcript"
      />
    );
    expect(screen.getByTestId('lane-compare-summary')).toHaveTextContent('16 14 0.81 3.4');
    const table = screen.getByTestId('lane-compare-fields');
    const rows = within(table).getAllByRole('row');
    // Most-compared first, as "same of compared".
    expect(rows[1]).toHaveTextContent('People');
    expect(rows[1]).toHaveTextContent('COMPARE_SAME_OF 12 12');
    expect(rows[2]).toHaveTextContent('COMPARE_SAME_OF 9 12');
    expect(rows[3]).toHaveTextContent('COMPARE_PROSE 11');
    // One field is missing from one side somewhere, so the missing columns show:
    // People was filled only by Pegasus once = missing from Transcript.
    expect(
      within(table).getByText('DETAIL.SHELL.SEGMENTS.COMPARE_MISSING_FROM Transcript')
    ).toBeInTheDocument();
    expect(rows[1]).toHaveTextContent(/1\s*—$/);
    expect(screen.getByTestId('lane-compare-legend')).toHaveTextContent('COMPARE_LEGEND');
  });

  it('hides the missing columns when both lanes filled every field', () => {
    result = {
      data: {
        ...report,
        fields: { storyType: { agree: 9, differ: 3, onlyA: 0, onlyB: 0 } },
      },
      isLoading: false,
      isError: false,
    };
    render(
      <LaneCompareView
        assetId="a"
        a={{ namespace: 'x' }}
        b={{ namespace: 'y' }}
        aName="Pegasus"
        bName="Transcript"
      />
    );
    expect(screen.queryByText(/COMPARE_MISSING_FROM/)).not.toBeInTheDocument();
    expect(screen.getByTestId('lane-compare-legend')).toHaveTextContent(
      'COMPARE_LEGEND_ALL_FILLED'
    );
  });

  it('says so when the comparison fails', () => {
    result = { data: undefined, isLoading: false, isError: true };
    render(
      <LaneCompareView
        assetId="a"
        a={{ namespace: 'x' }}
        b={{ namespace: 'y' }}
        aName="A"
        bName="B"
      />
    );
    expect(screen.getByTestId('lane-compare-error')).toBeInTheDocument();
  });
});

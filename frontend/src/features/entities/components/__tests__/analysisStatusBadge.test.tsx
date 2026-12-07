/**
 * The live or final badge of an interview analysed from a live source (pipeline-state spec
 * the three wire shapes it is read from, the closed vocabulary, and the three
 * renderings (live, final, final closed early with its reason).
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

import { AnalysisStatusBadge } from '../AnalysisStatusBadge';
import { isClosedEarly, readAnalysisStatus, readInterviewParts } from '../../model/analysisStatus';

describe('readAnalysisStatus', () => {
  it('reads the flat metadata a pipeline mints with', () => {
    expect(
      readAnalysisStatus({ metadata: { analysisStatus: 'final', closedReason: 'stalled' } })
    ).toEqual({ status: 'final', closedReason: 'stalled' });
  });

  it('reads a schema-keyed sub-document', () => {
    expect(readAnalysisStatus({ metadata: { 'sch-1': { analysisStatus: 'live' } } })).toEqual({
      status: 'live',
      closedReason: null,
    });
  });

  it('prefers the governed sub-document over the flat value minted live', () => {
    expect(
      readAnalysisStatus({
        metadata: {
          analysisStatus: 'live',
          'entity.interview': { analysisStatus: 'final', closedReason: 'complete' },
        },
      })
    ).toEqual({ status: 'final', closedReason: 'complete' });
  });

  it('reads the top-level field of a search hit or a section counterpart', () => {
    expect(readAnalysisStatus({ metadata: {}, analysisStatus: 'live' })).toEqual({
      status: 'live',
      closedReason: null,
    });
    expect(
      readAnalysisStatus({ analysisStatus: 'final', closedReason: 'finalize_failed' })
    ).toEqual({ status: 'final', closedReason: 'finalize_failed' });
  });

  it('is null for an entity with no status or a value outside the vocabulary', () => {
    expect(readAnalysisStatus({ metadata: { name: 'x' } })).toBeNull();
    expect(readAnalysisStatus({ metadata: { analysisStatus: 'pending' } })).toBeNull();
    expect(readAnalysisStatus(undefined)).toBeNull();
  });

  it('never qualifies a live status with a reason', () => {
    expect(
      readAnalysisStatus({ metadata: { analysisStatus: 'live', closedReason: 'stalled' } })
    ).toEqual({ status: 'live', closedReason: null });
  });

  it('calls stalled and finalize_failed closed early, and complete not', () => {
    expect(isClosedEarly({ status: 'final', closedReason: 'stalled' })).toBe(true);
    expect(isClosedEarly({ status: 'final', closedReason: 'finalize_failed' })).toBe(true);
    expect(isClosedEarly({ status: 'final', closedReason: 'complete' })).toBe(false);
    expect(isClosedEarly(null)).toBe(false);
  });
});

describe('AnalysisStatusBadge', () => {
  it('renders nothing without a status', () => {
    const { container } = render(<AnalysisStatusBadge info={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('says live, updating while live', () => {
    render(<AnalysisStatusBadge info={{ status: 'live', closedReason: null }} />);
    const badge = screen.getByTestId('analysis-status-badge');
    expect(badge).toHaveAttribute('data-analysis-status', 'live');
    expect(badge).toHaveTextContent('ANALYSIS_STATUS.LIVE');
  });

  it('says final once settled', () => {
    render(<AnalysisStatusBadge info={{ status: 'final', closedReason: 'complete' }} />);
    const badge = screen.getByTestId('analysis-status-badge');
    expect(badge).toHaveTextContent('ANALYSIS_STATUS.FINAL');
    expect(badge).not.toHaveAttribute('title');
  });

  it('says closed early and names the reason in its tooltip and accessible text', () => {
    render(<AnalysisStatusBadge info={{ status: 'final', closedReason: 'stalled' }} />);
    const badge = screen.getByTestId('analysis-status-badge');
    expect(badge).toHaveTextContent('ANALYSIS_STATUS.CLOSED_EARLY');
    expect(badge).toHaveAttribute('title', 'ANALYSIS_STATUS.CLOSED_REASON.STALLED');
    expect(badge).toHaveTextContent('ANALYSIS_STATUS.CLOSED_REASON.STALLED');
    expect(badge).toHaveAttribute('data-closed-reason', 'stalled');
  });
});

describe('readInterviewParts', () => {
  const parts = [
    { startTime: '00:00:00.000', endTime: '00:05:00.000' },
    { startTime: '00:07:00.000', endTime: '00:11:40.000' },
  ];
  const breaks = [{ startTime: '00:05:00.000', endTime: '00:07:00.000' }];

  it('reads the parts and breaks from the governed document first', () => {
    expect(
      readInterviewParts({ metadata: { 'entity.interview': { parts, breaks }, parts: [] } })
    ).toEqual({ parts, breaks });
  });

  it('is null for an interview without a break and for other entities', () => {
    expect(readInterviewParts({ metadata: { startTime: '00:00:00.000' } })).toBeNull();
    expect(readInterviewParts(undefined)).toBeNull();
  });
});

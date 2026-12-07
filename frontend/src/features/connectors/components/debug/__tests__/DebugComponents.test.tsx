/**
 * Debug Console component tests.
 */

import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, cleanup, screen } from '@testing-library/react';

// i18n returns the provided defaultValue (falls back to the key) so labels are deterministic.
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: { defaultValue?: string }) => opts?.defaultValue ?? key,
  }),
}));

import { OutcomePill } from '../OutcomePill';
import { BreakerBadge } from '../BreakerBadge';
import { TraceTimeline } from '../TraceTimeline';
import { outcomeTone, breakerTone, latestValue } from '../tone';
import type { MetricSeries, ObjectTrace } from '../../../types';

afterEach(cleanup);

describe('outcomeTone', () => {
  it('maps success outcomes', () => {
    expect(outcomeTone('registered')).toBe('success');
    expect(outcomeTone('ingested')).toBe('success');
    expect(outcomeTone('ok')).toBe('success');
  });

  it('maps failure, pending, and review', () => {
    expect(outcomeTone('failed')).toBe('danger');
    expect(outcomeTone('pending')).toBe('warning');
    expect(outcomeTone('duplicate_review')).toBe('info');
  });

  it('maps no-op / skipped / unknown to neutral', () => {
    expect(outcomeTone('no_op')).toBe('neutral');
    expect(outcomeTone('skipped')).toBe('neutral');
    expect(outcomeTone('not_an_asset_by_design')).toBe('neutral');
    expect(outcomeTone('whatever')).toBe('neutral');
  });
});

describe('breakerTone', () => {
  it('maps breaker states to tones', () => {
    expect(breakerTone('open')).toBe('danger');
    expect(breakerTone('half_open')).toBe('warning');
    expect(breakerTone('closed')).toBe('success');
  });
});

describe('latestValue', () => {
  const series = (datapoints: Array<{ t: string; v: number }>): MetricSeries => ({
    metric: 'invocations',
    label: 'Invocations',
    unit: 'Count',
    datapoints,
  });

  it('returns the last datapoint value', () => {
    expect(
      latestValue(
        series([
          { t: 'a', v: 1 },
          { t: 'b', v: 5 },
        ])
      )
    ).toBe(5);
  });

  it('returns null when there are no datapoints (no recent activity)', () => {
    expect(latestValue(series([]))).toBeNull();
  });
});

describe('OutcomePill', () => {
  it('renders the outcome label with the mapped tone', () => {
    render(<OutcomePill outcome="failed" />);
    const pill = screen.getByText('failed');
    expect(pill).toBeInTheDocument();
    expect(pill.closest('[data-tone]')?.getAttribute('data-tone')).toBe('danger');
  });
});

describe('BreakerBadge', () => {
  it('renders open state with the waiting count', () => {
    render(
      <BreakerBadge
        breaker={{ state: 'open', waiting: 3, replayAllowed: false, label: 'OPEN + 3 waiting' }}
      />
    );
    expect(screen.getByText(/\+ 3/)).toBeInTheDocument();
  });

  it('does not show waiting when closed', () => {
    render(
      <BreakerBadge
        breaker={{ state: 'closed', waiting: 0, replayAllowed: true, label: 'closed' }}
      />
    );
    expect(screen.queryByText(/\+ /)).not.toBeInTheDocument();
  });
});

describe('TraceTimeline', () => {
  const trace: ObjectTrace = {
    connectorId: 'c1',
    storageUri: 's3://bucket/videos/clip.mp4',
    outcome: 'failed',
    anchorStage: 'asset_decision',
    noSecrets: true,
    steps: [
      { stage: 'received', status: 'ok', isAnchor: false },
      { stage: 'prefix_check', status: 'ok', isAnchor: false },
      { stage: 'classified', status: 'ok', isAnchor: false },
      {
        stage: 'asset_decision',
        status: 'failed',
        errorCode: 'ASSET_SERVICE_ERROR',
        retryability: 'retryable',
        isAnchor: true,
      },
    ],
  };

  it('renders every step and highlights the anchor + error code', () => {
    render(<TraceTimeline trace={trace} />);
    expect(screen.getByText('s3://bucket/videos/clip.mp4')).toBeInTheDocument();
    expect(screen.getByText('received')).toBeInTheDocument();
    expect(screen.getByText('asset_decision')).toBeInTheDocument();
    expect(screen.getByText(/ASSET_SERVICE_ERROR/)).toBeInTheDocument();
    // No-secrets footer present.
    expect(screen.getByText('CONNECTORS.DEBUG.TRACE.NO_SECRETS')).toBeInTheDocument();
  });
});

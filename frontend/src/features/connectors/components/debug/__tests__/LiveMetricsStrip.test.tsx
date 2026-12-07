/**
 * The live metrics strip prints each series' latest value rounded, so an interpolated
 * p95 from CloudWatch does not reach the page with thirteen decimals.
 */

import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('../../../api', () => ({
  useConnectorMetrics: () => ({
    isLoading: false,
    data: {
      series: [
        {
          metric: 'rangeReadDurationP95',
          label: 'Range read time (p95)',
          unit: 'Milliseconds',
          datapoints: [{ t: '2026-11-05T00:50:00Z', v: 810.8236900014592 }],
        },
        {
          metric: 'observations',
          label: 'Observations',
          unit: 'Count',
          datapoints: [{ t: '2026-11-05T00:50:00Z', v: 2 }],
        },
      ],
    },
  }),
}));

import { LiveMetricsStrip } from '../LiveMetricsStrip';

afterEach(cleanup);

describe('LiveMetricsStrip', () => {
  it('rounds a value to one decimal and keeps a count whole', () => {
    render(<LiveMetricsStrip connectorId="c1" />);

    expect(screen.getByText(/^810\.8 Milliseconds$/)).toBeInTheDocument();
    expect(screen.getByText(/^2$/)).toBeInTheDocument();
  });
});

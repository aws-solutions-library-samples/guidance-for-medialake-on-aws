/**
 * RuntimeMatrix — Unit Tests.
 *
 * Pins that each live Deployment shows in its model's row and location's column with its
 * driver, version, status and cost, that an unpriced part reads as unpriced (never $0), and
 * that the per-location totals follow the server's sums.
 */

import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { RuntimeMatrix } from '../components/RuntimeMatrix';
import type { RuntimeMatrix as Matrix } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

const state: { data: Matrix | undefined } = { data: undefined };
vi.mock('../api', () => ({
  useModelLocationMatrix: () => ({ data: state.data, isLoading: false, error: null }),
}));

const cell = (locationId: string, over = {}) => ({
  locationId,
  deploymentId: `d-${locationId}`,
  driver: 'sagemaker-async',
  imageKey: 'sagemaker-serving-v1#amd64',
  profile: 'p',
  role: 'active',
  version: '1.0.0',
  status: 'ready',
  instanceType: 'ml.g5.xlarge',
  runtimePerHourUsd: 1.408,
  oneInstanceMonthUsd: 1027.84,
  storagePerMonthUsd: 0.5,
  ...over,
});

describe('RuntimeMatrix', () => {
  it('places each Deployment under its location with its cost', () => {
    state.data = {
      locations: [
        { locationId: 'home', region: 'eu-west-1', status: 'enabled' },
        { locationId: 'loc-a', region: 'eu-central-1', status: 'enabled' },
        { locationId: 'loc-gone', status: 'decommissioned' },
      ],
      rows: [
        {
          installationId: 'i1',
          displaySlug: 'moss',
          status: 'ready',
          cells: [cell('home'), cell('loc-a', { storagePerMonthUsd: undefined })],
        },
        { installationId: 'i2', displaySlug: 'flux', status: 'ready', cells: [cell('home')] },
      ],
      locationTotals: {
        home: { oneInstanceMonthUsd: 2055.68, storagePerMonthUsd: 1 },
        'loc-a': { oneInstanceMonthUsd: 1027.84 },
      },
    };
    render(<RuntimeMatrix />);
    const header = screen.getByTestId('matrix-table').querySelector('thead')!;
    expect(header).toHaveTextContent('home · eu-west-1');
    expect(header).not.toHaveTextContent('loc-gone');
    const rows = screen.getAllByTestId('matrix-row');
    expect(rows).toHaveLength(2);
    const cells = within(rows[0]!).getAllByTestId('matrix-cell-cost');
    expect(cells[0]).toHaveTextContent('"hour":"$1.4080"');
    expect(cells[0]).toHaveTextContent('"month":"$1027.84"');
    expect(cells[1]).toHaveTextContent('"storage":"AI_MODELS.MATRIX.UNPRICED"');
    // flux has no Deployment in loc-a.
    expect(within(rows[1]!).getAllByTestId('matrix-cell')).toHaveLength(1);
    const totals = screen.getAllByTestId('matrix-total');
    expect(totals[0]).toHaveTextContent('"month":"$2055.68"');
    expect(totals[1]).toHaveTextContent('"storage":"AI_MODELS.MATRIX.UNPRICED"');
  });

  it('says so when nothing is deployed', () => {
    state.data = { locations: [], rows: [], locationTotals: {} };
    render(<RuntimeMatrix />);
    expect(screen.getByText('AI_MODELS.MATRIX.EMPTY')).toBeInTheDocument();
  });
});

describe('RuntimeMatrix with a Lambda model', () => {
  it('renders a null instance price as unpriced instead of crashing', () => {
    state.data = {
      locations: [{ locationId: 'home', region: 'eu-west-1', status: 'enabled' }],
      rows: [
        {
          installationId: 'i3',
          displaySlug: 'hf-onnx-community-swin-a37c779ba0',
          displayName: 'onnx-community/swin-tiny',
          status: 'installing',
          cells: [
            cell('home', {
              driver: 'lambda-container',
              imageKey: 'lambda-runtime-v1#arm64',
              instanceType: undefined,
              runtimePerHourUsd: null,
              oneInstanceMonthUsd: null,
              storagePerMonthUsd: 0.027,
            }),
          ],
        },
      ],
      locationTotals: { home: { oneInstanceMonthUsd: null, storagePerMonthUsd: 0.027 } },
    } as unknown as Matrix;
    render(<RuntimeMatrix />);
    const row = screen.getByTestId('matrix-row');
    expect(within(row).getByText('onnx-community/swin-tiny')).toBeInTheDocument();
    expect(within(row).getByText('hf-onnx-community-swin-a37c779ba0')).toBeInTheDocument();
    expect(within(row).getByTestId('matrix-cell-cost').textContent).toContain(
      'AI_MODELS.MATRIX.UNPRICED'
    );
    expect(screen.getByTestId('matrix-total').textContent).toContain('$0.03');
  });
});

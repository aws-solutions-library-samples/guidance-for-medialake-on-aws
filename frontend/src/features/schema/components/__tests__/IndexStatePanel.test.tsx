/**
 * Index state: per flagged field its mapped path, the tenant index state and the budget.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options && !('defaultValue' in options) ? `${key} ${JSON.stringify(options)}` : key,
  }),
}));

const { state, indexes, fields } = vi.hoisted(() => ({
  state: { current: {} as Record<string, unknown> },
  fields: { current: {} as Record<string, unknown> },
  indexes: { enabled: [] as boolean[] },
}));
vi.mock('../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api')>();
  return {
    schemaErrorMessage: actual.schemaErrorMessage,
    useBlockIndexState: () => state.current,
    useFieldIndexStates: () => fields.current,
    useContentIndexStates: (enabled: boolean) => {
      indexes.enabled.push(enabled);
      return { data: enabled ? { assets: 'pending-schemas' } : undefined };
    },
  };
});

import { ApiError } from '@/shared/api';
import { IndexStatePanel } from '../IndexStatePanel';

const DATA = {
  blockId: 'blk-1',
  namespace: 'custom.rights',
  kind: 'asset',
  family: 'assets',
  revision: 4,
  flaggedPaths: {
    'custom.rights.region': {
      fieldId: 'f-r',
      type: 'string',
      searchable: false,
      filterable: true,
      sortable: false,
    },
  },
  introducedAt: { region: '2026-12-01T00:00:00Z' },
  budget: { family: 'assets', used: 11000, limit: 11300 },
};

beforeEach(() => {
  indexes.enabled = [];
  state.current = { isLoading: false, data: DATA };
  fields.current = { states: { 'custom.rights.region': { state: 'applied' } }, isPolling: false };
});

describe('IndexStatePanel', () => {
  it('shows each flagged path, the index state and the budget', () => {
    render(<IndexStatePanel blockId="blk-1" canReadIndexes />);
    expect(screen.getByText('custom.rights.region')).toBeInTheDocument();
    expect(screen.getByText('SETTINGS.FLAG_FILTERABLE')).toBeInTheDocument();
    expect(screen.getByText('INDEX.STATE_PENDING_SCHEMAS')).toBeInTheDocument();
    expect(screen.getByText('INDEX.BUDGET_NEAR_LIMIT')).toBeInTheDocument();
  });

  it.each([
    ['applied', 'INDEX.FIELD_APPLIED'],
    ['pending', 'INDEX.FIELD_PENDING'],
    ['failed', 'INDEX.FIELD_FAILED'],
  ] as const)('draws a %s field in plain words', (fieldState, label) => {
    fields.current = {
      states: { 'custom.rights.region': { state: fieldState, reason: 'Limit of total fields' } },
      isPolling: fieldState === 'pending',
    };
    render(<IndexStatePanel blockId="blk-1" canReadIndexes />);
    expect(screen.getByText(label)).toBeInTheDocument();
    if (fieldState === 'failed') {
      expect(screen.getByText(/INDEX.FIELD_FAILED_REASON/)).toHaveTextContent(
        'Limit of total fields'
      );
    }
  });

  it('says a failed field has no recorded reason when the index kept none', () => {
    fields.current = {
      states: { 'custom.rights.region': { state: 'failed' } },
      isPolling: false,
    };
    render(<IndexStatePanel blockId="blk-1" canReadIndexes />);
    expect(screen.getByText('INDEX.FIELD_FAILED_NO_REASON')).toBeInTheDocument();
  });

  it('tells the reader the list is refreshing only while a field is pending', () => {
    fields.current = {
      states: { 'custom.rights.region': { state: 'pending' } },
      isPolling: true,
    };
    const { rerender } = render(<IndexStatePanel blockId="blk-1" canReadIndexes />);
    expect(screen.getByText('INDEX.REFRESHING')).toBeInTheDocument();
    fields.current = {
      states: { 'custom.rights.region': { state: 'applied' } },
      isPolling: false,
    };
    rerender(<IndexStatePanel blockId="blk-1" canReadIndexes />);
    expect(screen.queryByText('INDEX.REFRESHING')).not.toBeInTheDocument();
  });

  it('does not draw a field state when the record cannot be read', () => {
    fields.current = { states: undefined, isPolling: false };
    render(<IndexStatePanel blockId="blk-1" canReadIndexes />);
    expect(screen.queryByText('INDEX.FIELD_APPLIED')).not.toBeInTheDocument();
    expect(screen.getAllByText('INDEX.STATE_UNKNOWN').length).toBeGreaterThan(0);
  });

  it('does not read the index listing for a caller without search access', () => {
    render(<IndexStatePanel blockId="blk-1" canReadIndexes={false} />);
    expect(indexes.enabled).toEqual([false]);
    expect(screen.getAllByText('INDEX.STATE_UNKNOWN').length).toBeGreaterThan(0);
  });

  it('says a relationship block has no index', () => {
    state.current = { isLoading: false, data: { ...DATA, family: null, budget: null } };
    render(<IndexStatePanel blockId="blk-1" canReadIndexes />);
    expect(screen.getByText('INDEX.NO_DOCUMENT')).toBeInTheDocument();
  });

  it("shows the server's refusal", () => {
    state.current = {
      isLoading: false,
      data: undefined,
      error: new ApiError({
        status: 404,
        error: { code: 'SCHEMA-001', message: 'No block blk-1 in this tenant.' },
      } as never),
    };
    render(<IndexStatePanel blockId="blk-1" canReadIndexes />);
    expect(screen.getByRole('alert')).toHaveTextContent(
      'No block blk-1 in this tenant. (SCHEMA-001)'
    );
  });
});

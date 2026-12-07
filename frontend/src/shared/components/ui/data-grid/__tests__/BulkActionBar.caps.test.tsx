/**
 * BulkActionBar — each action is capped by its OWN `maxBatchSize`, falling back to the
 * shared `MAX_BATCH_SIZE` (100) for danger actions, so a bulk endpoint that accepts more
 * (asset delete: 500) is not held to the shared default.
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}${JSON.stringify(opts)}` : key,
  }),
}));

const m = vi.hoisted(() => ({ count: 0, actions: [] as unknown[] }));
vi.mock('../context', () => ({
  useDataGridContext: () => ({
    selection: { count: m.count, selectedIds: [], clear: vi.fn() },
    bulkActions: m.actions,
  }),
}));

import { BulkActionBar } from '../components/BulkActionBar';
import type { BulkAction } from '../types';

function renderBar(count: number, actions: BulkAction[]): ReturnType<typeof render> {
  m.count = count;
  m.actions = actions;
  return render(<BulkActionBar />);
}

const del = (extra: Partial<BulkAction> = {}): BulkAction => ({
  id: 'delete',
  label: 'Delete',
  variant: 'danger',
  onAction: vi.fn(),
  ...extra,
});

describe('BulkActionBar caps', () => {
  it('keeps the shared 100 cap for a danger action that sets none', () => {
    renderBar(101, [del()]);
    expect(screen.getByRole('button', { name: 'Delete' })).toBeDisabled();
    expect(screen.getByText('SELECTION.CAP_EXCEEDED{"max":100}')).toBeInTheDocument();
  });

  it('honours a larger per-action cap', () => {
    renderBar(500, [del({ maxBatchSize: 500 })]);
    expect(screen.getByRole('button', { name: 'Delete' })).toBeEnabled();
    expect(screen.queryByText(/CAP_EXCEEDED/)).toBeNull();
  });

  it('disables above the per-action cap and names that cap', () => {
    renderBar(501, [del({ maxBatchSize: 500 })]);
    expect(screen.getByRole('button', { name: 'Delete' })).toBeDisabled();
    expect(screen.getByText('SELECTION.CAP_EXCEEDED{"max":500}')).toBeInTheDocument();
  });

  it('leaves an uncapped non-danger action alone', () => {
    renderBar(1000, [{ id: 'tag', label: 'Tag', onAction: vi.fn() }]);
    expect(screen.getByRole('button', { name: 'Tag' })).toBeEnabled();
  });

  it('isDisabled still greys an action within its cap', () => {
    renderBar(2, [del({ maxBatchSize: 500, isDisabled: true })]);
    expect(screen.getByRole('button', { name: 'Delete' })).toBeDisabled();
  });
});

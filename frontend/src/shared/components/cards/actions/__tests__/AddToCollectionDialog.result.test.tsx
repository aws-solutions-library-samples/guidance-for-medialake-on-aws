/**
 * Adding to a collection reports what happened: an item already there is not "added".
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const toast = vi.hoisted(() => ({
  success: vi.fn(),
  info: vi.fn(),
  warning: vi.fn(),
  error: vi.fn(),
}));
const result = vi.hoisted(() => ({ current: {} as Record<string, { count: number }> }));

vi.mock('@/shared/toast', () => ({ toast }));
vi.mock('@/features/collections/api', () => ({
  useCollections: () => ({
    data: [{ collectionId: 'col-1', name: 'Reel', assetCount: 1 }],
    isLoading: false,
  }),
  useCreateCollection: () => ({ mutate: vi.fn(), isPending: false }),
  useBulkAddItemsToCollection: () => ({
    isPending: false,
    mutate: (_vars: unknown, opts: { onSuccess: (r: unknown) => void }) =>
      opts.onSuccess(result.current),
  }),
}));

import { AddToCollectionDialog } from '../AddToCollectionDialog';

const item = { ref: { kind: 'asset' as const, assetId: 'a-1' } };

const confirm = () => {
  render(<AddToCollectionDialog isOpen onClose={() => {}} items={[item]} />);
  fireEvent.click(screen.getByRole('option', { name: /Reel/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Add to collection' }));
};

describe('AddToCollectionDialog result', () => {
  beforeEach(() => Object.values(toast).forEach((f) => f.mockClear()));

  it('says the item is already there instead of claiming an add', () => {
    result.current = { added: { count: 0 }, skipped: { count: 1 }, failed: { count: 0 } };
    confirm();
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.info).toHaveBeenCalledWith('Already in this collection');
  });

  it('reports a plain add as added', () => {
    result.current = { added: { count: 1 }, skipped: { count: 0 }, failed: { count: 0 } };
    confirm();
    expect(toast.success).toHaveBeenCalledWith(expect.stringMatching(/added/i));
  });
});

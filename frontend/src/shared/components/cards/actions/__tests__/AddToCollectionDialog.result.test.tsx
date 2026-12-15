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
const result = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));

vi.mock('@/shared/toast', () => ({ toast }));
vi.mock('@/features/collections/api', () => ({
  useCollections: () => ({
    data: [{ id: 'col-1', name: 'Reel', parentId: null, counts: { itemCount: 1 } }],
    isLoading: false,
  }),
  useCreateCollection: () => ({ mutate: vi.fn(), isPending: false }),
  useAddItems: () => ({
    isPending: false,
    mutate: (_vars: unknown, opts: { onSuccess: (r: unknown) => void }) =>
      opts.onSuccess(result.current),
  }),
}));

import { AddToCollectionDialog } from '../AddToCollectionDialog';

const item = { kind: 'asset' as const, assetId: 'a-1' };

const confirm = () => {
  render(<AddToCollectionDialog isOpen onClose={() => {}} items={[item]} />);
  fireEvent.click(screen.getByRole('option', { name: /Reel/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Add to collection' }));
};

describe('AddToCollectionDialog result', () => {
  beforeEach(() => Object.values(toast).forEach((f) => f.mockClear()));

  it('says the item is already there instead of claiming an add', () => {
    result.current = { summary: { added: 0, removed: 0, skipped: 1, failed: 0 } };
    confirm();
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.info).toHaveBeenCalledWith('Already in this collection');
  });

  it('says why an item was not added', () => {
    result.current = {
      summary: { added: 0, removed: 0, skipped: 0, failed: 1 },
      results: [
        {
          refKey: 'ASSET#a-1',
          status: 'failed',
          transition: 'none',
          error: { code: 'REF_NOT_FOUND', message: 'The item does not exist' },
        },
      ],
    };
    confirm();
    expect(toast.error).toHaveBeenCalledWith(
      expect.stringContaining('It no longer exists, or you cannot add it.')
    );
  });

  it('reports a plain add as added', () => {
    result.current = { summary: { added: 1, removed: 0, skipped: 0, failed: 0 } };
    confirm();
    expect(toast.success).toHaveBeenCalledWith(expect.stringMatching(/added/i));
  });
});

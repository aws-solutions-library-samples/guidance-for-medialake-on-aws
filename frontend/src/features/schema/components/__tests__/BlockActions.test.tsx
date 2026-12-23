/**
 * Copy for any block (a system block is forked, and the dialog says so); delete only for a
 * block never published, with the reason when it is not offered.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key} ${JSON.stringify(options)}` : key,
  }),
}));

const { copy, remove, navigate } = vi.hoisted(() => ({
  copy: vi.fn(),
  remove: vi.fn(),
  navigate: vi.fn(),
}));
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => navigate }));
vi.mock('../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api')>();
  return {
    schemaErrorMessage: actual.schemaErrorMessage,
    useBlockConfig: () => ({ isLoading: false, data: { appliesTo: [] } }),
    useCopySchemaBlock: () => ({ mutate: copy, isPending: false }),
    useDeleteSchemaBlock: () => ({ mutate: remove, isPending: false }),
  };
});
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  toast: { success: vi.fn(), error: vi.fn() },
}));

import { ApiError } from '@/shared/api';
import { BlockActions } from '../BlockActions';
import type { SchemaBlock } from '../../types';

const TENANT = {
  blockId: 'blk-1',
  namespace: 'acme.editorial',
  displayName: 'Editorial',
  scope: 'asset',
  origin: 'tenant',
} as SchemaBlock;
const SYSTEM = {
  ...TENANT,
  blockId: 'blk-sys',
  namespace: 'entity.person',
  scope: 'entity',
  origin: 'system',
} as SchemaBlock;

beforeEach(() => {
  copy.mockReset();
  remove.mockReset();
  navigate.mockReset();
});

describe('BlockActions', () => {
  it('copies a tenant block to a new namespace and opens the copy', async () => {
    copy.mockImplementation((_input, { onSuccess }) =>
      onSuccess({
        block: { blockId: 'blk-2', namespace: 'acme.editorial-next' },
        hasDraft: true,
        superseded: TENANT,
        review: { note: 'Update pipelines.' },
      })
    );
    render(<BlockActions block={TENANT} canCopy canDelete={false} published />);
    await userEvent.click(screen.getByText('BLOCKS.COPY'));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('BLOCKS.COPY_SUPERSEDE_DESC')).toBeInTheDocument();
    await userEvent.type(
      within(dialog).getByRole('textbox', { name: 'BLOCKS.COPY_NAMESPACE' }),
      'acme.editorial-next'
    );
    await userEvent.click(within(dialog).getByRole('button', { name: 'BLOCKS.COPY' }));
    expect(copy.mock.calls[0][0]).toEqual({ namespace: 'acme.editorial-next' });
    expect(within(dialog).getByText('Update pipelines.')).toBeInTheDocument();
    await userEvent.click(within(dialog).getByText('BLOCKS.OPEN_COPY'));
    expect(navigate).toHaveBeenCalledWith(
      expect.objectContaining({ params: { blockId: 'blk-2' } })
    );
  });

  it('says a copy of a system block is a fork, and applies the ontology rule', async () => {
    render(<BlockActions block={SYSTEM} canCopy canDelete={false} published />);
    await userEvent.click(screen.getByText('BLOCKS.COPY'));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('BLOCKS.COPY_FORK_DESC')).toBeInTheDocument();
    await userEvent.type(
      within(dialog).getByRole('textbox', { name: 'BLOCKS.COPY_NAMESPACE' }),
      'acme.person'
    );
    expect(
      within(dialog).getByText('BLOCKS.NAMESPACE_INVALID_ONTOLOGY {"scope":"entity"}')
    ).toBeInTheDocument();
  });

  it('disables delete on a published block, with the reason', () => {
    render(<BlockActions block={TENANT} canCopy={false} canDelete published />);
    expect(screen.getByRole('button', { name: 'common:ACTIONS.DELETE' })).toBeDisabled();
    expect(screen.getByText('BLOCKS.DELETE_PUBLISHED')).toBeInTheDocument();
  });

  it("deletes a never-published block and shows the server's refusal", async () => {
    remove.mockImplementation((_id, { onError }) =>
      onError(
        new ApiError({
          status: 409,
          error: { code: 'SCHEMA-075', message: 'has 1 published version(s)' },
        } as never)
      )
    );
    render(<BlockActions block={TENANT} canCopy={false} canDelete published={false} />);
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.DELETE' }));
    const dialog = screen.getByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'common:ACTIONS.DELETE' }));
    expect(remove).toHaveBeenCalledWith('blk-1', expect.anything());
    expect(within(dialog).getByRole('alert')).toHaveTextContent(
      'has 1 published version(s) (SCHEMA-075)'
    );
  });

  it('offers nothing to a role that may neither copy nor delete', () => {
    render(<BlockActions block={TENANT} canCopy={false} canDelete={false} published={false} />);
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });
});

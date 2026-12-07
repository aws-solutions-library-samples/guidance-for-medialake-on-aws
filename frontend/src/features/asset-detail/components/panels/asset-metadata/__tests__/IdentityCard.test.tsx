/**
 * IdentityCard — Component Tests.
 *
 * The title renames the asset (PATCH /assets/{id}); description and tags are
 * descriptive.base metadata (PATCH /assets/{id}/base); CASL gating (read-only hides
 * affordances).
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

const canUpdateMock = vi.fn(() => true);
vi.mock('@/authorization', () => ({
  useAssetPermissions: () => ({ canUpdate: canUpdateMock() }),
}));

const coreMutate = vi.fn();
const baseMutate = vi.fn();
vi.mock('../../../../api/metadata', () => ({
  useUpdateAssetCore: () => ({ mutate: coreMutate, isPending: false }),
  useUpdateAssetBase: () => ({ mutate: baseMutate, isPending: false }),
}));

import { IdentityCard } from '../IdentityCard';
import type { Asset } from '../../../../types';

const asset = {
  assetId: 'ast-1',
  name: 'Aurora',
  description: 'Dawn flight',
  tags: ['drone'],
  type: 'video',
} as unknown as Asset;

afterEach(() => {
  cleanup();
  coreMutate.mockReset();
  baseMutate.mockReset();
  canUpdateMock.mockReturnValue(true);
});

describe('IdentityCard', () => {
  it('renames on the core plane', async () => {
    render(<IdentityCard asset={asset} />);

    await userEvent.click(
      screen.getByRole('button', { name: /EDIT_FIELD DETAIL.SHELL.METADATA.TITLE/ })
    );
    const input = screen.getByDisplayValue('Aurora');
    await userEvent.clear(input);
    await userEvent.type(input, 'Aurora — coastal aerial');
    await userEvent.click(screen.getByRole('button', { name: /SAVE/ }));

    expect(coreMutate).toHaveBeenCalledWith(
      { title: 'Aurora — coastal aerial' },
      expect.anything()
    );
    expect(baseMutate).not.toHaveBeenCalled();
  });

  it('edits the description as base metadata', async () => {
    render(<IdentityCard asset={asset} />);

    await userEvent.click(
      screen.getByRole('button', { name: /EDIT_FIELD DETAIL.SHELL.METADATA.DESCRIPTION/ })
    );
    const input = screen.getByDisplayValue('Dawn flight');
    await userEvent.clear(input);
    await userEvent.type(input, 'Dawn flight over the coast');
    await userEvent.click(screen.getByRole('button', { name: /SAVE/ }));

    expect(baseMutate).toHaveBeenCalledWith(
      { description: 'Dawn flight over the coast' },
      expect.anything()
    );
    expect(coreMutate).not.toHaveBeenCalled();
  });

  it('adds and removes tags as base metadata', async () => {
    render(<IdentityCard asset={asset} />);

    await userEvent.click(screen.getByRole('button', { name: /REMOVE_TAG drone/ }));
    expect(baseMutate).toHaveBeenCalledWith({ removeTags: ['drone'] }, expect.anything());

    await userEvent.click(screen.getByRole('button', { name: 'DETAIL.SHELL.METADATA.ADD_TAG' }));
    const input = screen.getByRole('textbox', { name: 'DETAIL.SHELL.METADATA.ADD_TAG' });
    await userEvent.type(input, 'coast{Enter}');
    expect(baseMutate).toHaveBeenCalledWith({ addTags: ['coast'] }, expect.anything());
  });

  it('renders read-only without edit affordances when CASL denies update', () => {
    canUpdateMock.mockReturnValue(false);
    render(<IdentityCard asset={asset} />);

    expect(screen.queryByRole('button', { name: /EDIT_FIELD/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /REMOVE_TAG/ })).toBeNull();
    expect(screen.queryByRole('button', { name: 'DETAIL.SHELL.METADATA.ADD_TAG' })).toBeNull();
    expect(screen.getByText('Aurora')).toBeInTheDocument();
  });
});

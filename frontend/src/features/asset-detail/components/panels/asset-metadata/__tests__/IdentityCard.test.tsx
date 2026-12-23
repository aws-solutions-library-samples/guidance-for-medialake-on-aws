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
const promoteMutate = vi.fn();
vi.mock('../../../../api/metadata', () => ({
  useUpdateAssetCore: () => ({ mutate: coreMutate, isPending: false }),
  useUpdateAssetBase: () => ({ mutate: baseMutate, isPending: false }),
  usePromoteMetadataVersion: () => ({ mutate: promoteMutate, isPending: false }),
}));

import { IdentityCard } from '../IdentityCard';
import type { Asset } from '../../../../types';
import type { MetadataNamespaceEntry } from '../../../../api/metadata';

const baseEntry = (over: Partial<MetadataNamespaceEntry> = {}): MetadataNamespaceEntry => ({
  namespace: 'descriptive.base',
  activeVersion: 2,
  versionCount: 2,
  candidateVersion: null,
  provenance: null,
  updatedAt: null,
  complianceStatus: 'compliant',
  ...over,
});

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
  promoteMutate.mockReset();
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
  it('opens the description and tags history from its versions pill', async () => {
    const onOpenHistory = vi.fn();
    render(<IdentityCard asset={asset} baseEntry={baseEntry()} onOpenHistory={onOpenHistory} />);

    await userEvent.click(screen.getByTestId('versions-pill-descriptive.base'));

    expect(onOpenHistory).toHaveBeenCalledWith('descriptive.base');
  });

  it('shows no versions pill before description or tags have a version', () => {
    render(<IdentityCard asset={asset} baseEntry={baseEntry({ versionCount: 0 })} />);
    expect(screen.queryByTestId('versions-pill-descriptive.base')).toBeNull();

    cleanup();
    render(<IdentityCard asset={asset} />);
    expect(screen.queryByTestId('versions-pill-descriptive.base')).toBeNull();
  });

  it('shows an edit held for review and promotes it', async () => {
    render(<IdentityCard asset={asset} baseEntry={baseEntry({ candidateVersion: 3 })} />);

    expect(screen.getByTestId('candidate-banner')).toHaveTextContent('CANDIDATE_BANNER 3');
    await userEvent.click(screen.getByRole('button', { name: 'DETAIL.SHELL.METADATA.REVIEW' }));

    expect(promoteMutate).toHaveBeenCalledWith(
      { namespace: 'descriptive.base', version: 3 },
      expect.anything()
    );
  });

  it('shows no review banner when nothing is held', () => {
    render(<IdentityCard asset={asset} baseEntry={baseEntry()} />);
    expect(screen.queryByTestId('candidate-banner')).toBeNull();
  });
});

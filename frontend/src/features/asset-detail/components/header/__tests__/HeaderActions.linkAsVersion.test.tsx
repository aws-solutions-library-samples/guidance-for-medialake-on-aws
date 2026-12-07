/**
 * HeaderActions — the "Link as a new version of…" entry needs edit AND delete,
 * because the merge deletes this asset.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
const caslPermissions = { canShare: true, canDownload: true, canUpdate: true, canDelete: true };
vi.mock('@/authorization', () => ({ useAssetPermissions: () => caslPermissions }));
vi.mock('../../../hooks/useInPlayerDownload', () => ({
  useInPlayerDownload: () => ({ downloadInPlayer: vi.fn(), isStarting: false, canDownload: true }),
}));

import { HeaderActions } from '../HeaderActions';

const permissions = {
  canEdit: true,
  canDelete: true,
  canShare: true,
  canDownload: true,
  editableFields: [],
};

afterEach(() => {
  cleanup();
  caslPermissions.canDelete = true;
});

async function openMenu() {
  await userEvent.click(screen.getByRole('button', { name: 'ACTIONS.MORE' }));
}

describe('HeaderActions link as version', () => {
  it('offers the link with edit and delete, and calls the handler', async () => {
    const onLink = vi.fn();
    render(
      <HeaderActions permissions={permissions} assetId="a" assetUrl="" onLinkAsVersion={onLink} />
    );
    await openMenu();
    await userEvent.click(screen.getByTestId('menu-link-as-version'));
    expect(onLink).toHaveBeenCalledTimes(1);
  });

  it('hides the link without delete authority', async () => {
    caslPermissions.canDelete = false;
    render(
      <HeaderActions permissions={permissions} assetId="a" assetUrl="" onLinkAsVersion={vi.fn()} />
    );
    await openMenu();
    expect(screen.queryByTestId('menu-link-as-version')).toBeNull();
  });
});

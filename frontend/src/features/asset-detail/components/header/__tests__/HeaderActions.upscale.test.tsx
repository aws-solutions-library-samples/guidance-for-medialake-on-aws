/**
 * HeaderActions — the Upscale entry appears only when the caller offers it
 * (image and video assets) and the user can edit.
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
  caslPermissions.canUpdate = true;
});

const openMenu = () => userEvent.click(screen.getByRole('button', { name: 'ACTIONS.MORE' }));

describe('HeaderActions upscale', () => {
  it('offers Upscale and calls the handler', async () => {
    const onUpscale = vi.fn();
    render(
      <HeaderActions permissions={permissions} assetId="a" assetUrl="" onUpscale={onUpscale} />
    );
    await openMenu();
    await userEvent.click(screen.getByTestId('menu-upscale'));
    expect(onUpscale).toHaveBeenCalledTimes(1);
  });

  it('offers Upscale with the default asset permissions a real asset carries', async () => {
    // transformAsset gives every asset DEFAULT_PERMISSIONS (canEdit false); the role
    // check alone decides, or no user ever sees the item (found on dev17).
    render(
      <HeaderActions
        permissions={{ ...permissions, canEdit: false, canDelete: false }}
        assetId="a"
        assetUrl=""
        onUpscale={vi.fn()}
      />
    );
    await openMenu();
    expect(screen.getByTestId('menu-upscale')).toBeTruthy();
  });

  it('hides Upscale when the caller does not offer it', async () => {
    render(<HeaderActions permissions={permissions} assetId="a" assetUrl="" />);
    await openMenu();
    expect(screen.queryByTestId('menu-upscale')).toBeNull();
  });

  it('hides Upscale without edit authority', async () => {
    caslPermissions.canUpdate = false;
    render(<HeaderActions permissions={permissions} assetId="a" assetUrl="" onUpscale={vi.fn()} />);
    await openMenu();
    expect(screen.queryByTestId('menu-upscale')).toBeNull();
  });
});

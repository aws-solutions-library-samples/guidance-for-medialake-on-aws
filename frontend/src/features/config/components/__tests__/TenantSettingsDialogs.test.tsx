/**
 * The tenant create and edit dialogs read and send `apiKeysEnabled` under `settings`.
 * The user-facing label is "settings", not "features".
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Tenant } from '../../types/config.types';

vi.mock('@/features/users/api', () => ({
  useGlobalUsers: () => ({ data: { data: { items: [] } } }),
}));
vi.mock('@/features/tenants/api/tenantHooks', () => ({
  useTenantMembers: () => ({ data: [], isLoading: false }),
  useAddTenantMember: () => ({ mutate: vi.fn(), isPending: false }),
  useRemoveTenantMember: () => ({ mutate: vi.fn() }),
  useUpdateTenantMemberRole: () => ({ mutate: vi.fn() }),
}));
vi.mock('@/hooks/useDebouncedValue', () => ({ useDebouncedValue: <T,>(v: T) => v }));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), error: vi.fn(), warn: vi.fn(), debug: vi.fn() },
}));

const { TenantCreateModal } = await import('../TenantCreateModal');
const { TenantEditModal } = await import('../TenantEditModal');

const tenant: Tenant = {
  tenantId: 't-1',
  name: 'Acme',
  isDefault: false,
  status: 'active',
  limits: { maxUsers: 1, maxStorageGb: 1, maxAssets: 1, maxCollections: 1 },
  settings: { apiKeysEnabled: true },
  branding: {},
};

describe('TenantCreateModal settings', () => {
  beforeEach(() => vi.clearAllMocks());

  it('sends apiKeysEnabled under settings', async () => {
    const onSubmit = vi.fn();
    const user = userEvent.setup();
    render(<TenantCreateModal isOpen onClose={vi.fn()} onSubmit={onSubmit} isPending={false} />);

    await user.type(screen.getByRole('textbox', { name: 'TENANTS.TENANT_NAME' }), 'New Org');
    await user.click(screen.getByRole('button', { name: 'TENANTS.FIRST_ADMIN_NEW' }));
    await user.type(screen.getByRole('textbox', { name: /email/i }), 'admin@new-org.example');
    await user.click(screen.getByRole('switch', { name: 'TENANTS.API_KEYS' }));
    await user.click(screen.getByRole('button', { name: 'TENANTS.ADD_TENANT' }));

    const sent = onSubmit.mock.calls[0][0];
    expect(sent.settings).toEqual({ apiKeysEnabled: true });
    expect(sent).not.toHaveProperty('featureFlags');
  });

  it('titles the section "settings"', () => {
    render(<TenantCreateModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} isPending={false} />);

    expect(screen.getByText('TENANTS.SETTINGS_TAB')).toBeInTheDocument();
    expect(screen.queryByText('TENANTS.FEATURES_TAB')).toBeNull();
  });
});

describe('TenantEditModal settings', () => {
  beforeEach(() => vi.clearAllMocks());

  it('shows a Settings tab and reads apiKeysEnabled from tenant.settings', async () => {
    const user = userEvent.setup();
    render(
      <TenantEditModal
        isOpen
        onClose={vi.fn()}
        tenant={tenant}
        onUpdateName={vi.fn()}
        onUpdateLimits={vi.fn()}
        onUpdateSettings={vi.fn()}
        onUpdateBranding={vi.fn()}
        isPending={false}
      />
    );

    await user.click(screen.getByRole('tab', { name: 'TENANTS.SETTINGS_TAB' }));

    expect(screen.getByRole('switch', { name: 'TENANTS.API_KEYS' })).toBeChecked();
    expect(screen.queryByRole('tab', { name: 'TENANTS.FEATURES_TAB' })).toBeNull();
  });

  it('sends the toggled apiKeysEnabled to onUpdateSettings', async () => {
    const onUpdateSettings = vi.fn();
    const user = userEvent.setup();
    render(
      <TenantEditModal
        isOpen
        onClose={vi.fn()}
        tenant={tenant}
        onUpdateName={vi.fn()}
        onUpdateLimits={vi.fn()}
        onUpdateSettings={onUpdateSettings}
        onUpdateBranding={vi.fn()}
        isPending={false}
      />
    );

    await user.click(screen.getByRole('tab', { name: 'TENANTS.SETTINGS_TAB' }));
    await user.click(screen.getByRole('switch', { name: 'TENANTS.API_KEYS' }));
    await user.click(screen.getByRole('button', { name: 'ACTIONS.SAVE_CHANGES' }));

    expect(onUpdateSettings).toHaveBeenCalledWith({ apiKeysEnabled: false });
  });
});

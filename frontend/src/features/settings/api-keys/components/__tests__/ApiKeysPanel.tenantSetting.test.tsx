/**
 * ApiKeysPanel and the tenant setting `apiKeysEnabled`.
 *
 * - On, or a failed read: the panel looks as it always did.
 * - Not answered yet: no Create control, no Rotate item and no notice, so nothing is
 *   offered and then taken away when the answer is "off".
 * - Off: one plain notice, no Create control and no Rotate item. The key list and
 *   Revoke stay, so an admin can clean up (the server allows it). A key that would
 *   otherwise read "Active" reads "Turned off", because the server refuses it.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

type MemberSettingsRead = {
  data?: { tenantId: string; apiKeysEnabled: boolean };
  isLoading?: boolean;
  isError?: boolean;
};

const memberSettings = vi.hoisted(() => ({ value: {} as MemberSettingsRead }));
const activeTenant = vi.hoisted(() => ({ value: { isLoading: false } }));
const keys = vi.hoisted(() => ({ value: [] as Array<Record<string, unknown>> }));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({ logger: { info: vi.fn(), error: vi.fn(), warn: vi.fn() } }));
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  usePermission: () => ({ can: () => true }),
}));
vi.mock('@/features/tenants/api/tenantHooks', () => ({
  useMemberTenantSettings: () => memberSettings.value,
}));
vi.mock('@/features/config/api/configHooks', () => ({
  useActiveTenant: () => activeTenant.value,
}));
vi.mock('../../api/apiKeyHooks', () => ({
  useApiKeys: () => ({ isLoading: false, data: keys.value }),
  useRevokeApiKey: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));
vi.mock('../CreateApiKeyDialog', () => ({ CreateApiKeyDialog: () => null }));
vi.mock('../RotateApiKeyDialog', () => ({ RotateApiKeyDialog: () => null }));

import { ApiKeysPanel } from '../ApiKeysPanel';

const key = (keyId: string, name: string, status: string) => ({
  keyId,
  name,
  keyPrefix: `ml_${keyId}`,
  status,
  expiresAt: null,
  allowedActions: ['assets:read'],
});

const ON: MemberSettingsRead = { data: { tenantId: 't', apiKeysEnabled: true } };
const OFF: MemberSettingsRead = { data: { tenantId: 't', apiKeysEnabled: false } };

/** The list row that holds the key called `name`. */
const row = (name: string) => screen.getByText(name).closest('li') as HTMLElement;

beforeEach(() => {
  memberSettings.value = ON;
  activeTenant.value = { isLoading: false };
  keys.value = [key('k1', 'CI key', 'active')];
});

describe('ApiKeysPanel with API keys on', () => {
  it('shows Create and no notice', () => {
    render(<ApiKeysPanel />);
    expect(screen.getByRole('button', { name: /API_KEYS.CREATE.BUTTON/ })).toBeInTheDocument();
    expect(screen.queryByText('API_KEYS.DISABLED')).toBeNull();
  });

  it('offers Rotate in the row menu', async () => {
    render(<ApiKeysPanel />);
    await userEvent.setup().click(screen.getByRole('button', { name: 'API_KEYS.ROW_ACTIONS' }));
    expect(await screen.findByRole('menuitem', { name: 'API_KEYS.ROTATE.MENU' })).toBeVisible();
  });

  it('marks an active key "Active"', () => {
    render(<ApiKeysPanel />);
    expect(within(row('CI key')).getByText('API_KEYS.STATUS.ACTIVE')).toBeInTheDocument();
    expect(screen.queryByText('API_KEYS.STATUS.TURNED_OFF')).toBeNull();
  });
});

describe('ApiKeysPanel when the read failed', () => {
  beforeEach(() => {
    memberSettings.value = { data: undefined, isLoading: false, isError: true };
  });

  it('shows Create and no notice, as it always did', () => {
    render(<ApiKeysPanel />);
    expect(screen.getByRole('button', { name: /API_KEYS.CREATE.BUTTON/ })).toBeInTheDocument();
    expect(screen.queryByText('API_KEYS.DISABLED')).toBeNull();
  });

  it('offers Rotate in the row menu', async () => {
    render(<ApiKeysPanel />);
    await userEvent.setup().click(screen.getByRole('button', { name: 'API_KEYS.ROW_ACTIONS' }));
    expect(await screen.findByRole('menuitem', { name: 'API_KEYS.ROTATE.MENU' })).toBeVisible();
  });
});

describe.each([
  ['the member-settings read is in flight', { data: undefined, isLoading: true }, false],
  ['the active tenant is still loading', { data: undefined, isLoading: false }, true],
] as const)('ApiKeysPanel while %s', (_name, read, tenantLoading) => {
  beforeEach(() => {
    memberSettings.value = read;
    activeTenant.value = { isLoading: tenantLoading };
  });

  it('shows neither Create nor the notice', () => {
    render(<ApiKeysPanel />);
    expect(screen.queryByRole('button', { name: /API_KEYS.CREATE.BUTTON/ })).toBeNull();
    expect(screen.queryByText('API_KEYS.DISABLED')).toBeNull();
  });

  it('lists the keys with Revoke but not Rotate', async () => {
    render(<ApiKeysPanel />);
    expect(screen.getByText('CI key')).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: 'API_KEYS.ROW_ACTIONS' }));
    expect(await screen.findByRole('menuitem', { name: 'API_KEYS.REVOKE.MENU' })).toBeVisible();
    expect(screen.queryByRole('menuitem', { name: 'API_KEYS.ROTATE.MENU' })).toBeNull();
  });

  it('does not call an active key "Turned off" before the answer is in', () => {
    render(<ApiKeysPanel />);
    expect(within(row('CI key')).getByText('API_KEYS.STATUS.ACTIVE')).toBeInTheDocument();
  });
});

describe('ApiKeysPanel with API keys off', () => {
  beforeEach(() => {
    memberSettings.value = OFF;
  });

  it('shows one notice and no Create control', () => {
    render(<ApiKeysPanel />);
    expect(screen.getAllByText('API_KEYS.DISABLED')).toHaveLength(1);
    expect(screen.queryByRole('button', { name: /API_KEYS.CREATE.BUTTON/ })).toBeNull();
  });

  it('still lists the existing keys', () => {
    render(<ApiKeysPanel />);
    expect(screen.getByText('CI key')).toBeInTheDocument();
  });

  it('offers Revoke but not Rotate', async () => {
    render(<ApiKeysPanel />);
    await userEvent.setup().click(screen.getByRole('button', { name: 'API_KEYS.ROW_ACTIONS' }));
    expect(await screen.findByRole('menuitem', { name: 'API_KEYS.REVOKE.MENU' })).toBeVisible();
    expect(screen.queryByRole('menuitem', { name: 'API_KEYS.ROTATE.MENU' })).toBeNull();
  });

  it('marks an active key "Turned off", not "Active"', () => {
    render(<ApiKeysPanel />);
    expect(within(row('CI key')).getByText('API_KEYS.STATUS.TURNED_OFF')).toBeInTheDocument();
    expect(screen.queryByText('API_KEYS.STATUS.ACTIVE')).toBeNull();
  });

  it('leaves expired and revoked keys with their own status', () => {
    keys.value = [key('k2', 'Old key', 'expired'), key('k3', 'Gone key', 'revoked')];
    render(<ApiKeysPanel />);
    expect(within(row('Old key')).getByText('API_KEYS.STATUS.EXPIRED')).toBeInTheDocument();
    expect(within(row('Gone key')).getByText('API_KEYS.STATUS.REVOKED')).toBeInTheDocument();
    expect(screen.queryByText('API_KEYS.STATUS.TURNED_OFF')).toBeNull();
  });

  it('keeps the answer "off" when a later refetch fails over the stored answer', () => {
    memberSettings.value = { ...OFF, isError: true };
    render(<ApiKeysPanel />);
    expect(screen.getAllByText('API_KEYS.DISABLED')).toHaveLength(1);
    expect(screen.queryByRole('button', { name: /API_KEYS.CREATE.BUTTON/ })).toBeNull();
  });
});

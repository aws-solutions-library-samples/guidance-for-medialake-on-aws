/**
 * The Settings overview offers the API keys card only while the member's tenant has
 * API keys on. While the read loads or fails, the card shows as it always did.
 */
import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const memberSettings = vi.hoisted(() => ({
  value: { data: undefined } as { data?: { tenantId: string; apiKeysEnabled: boolean } },
}));

vi.mock('@tanstack/react-router', () => ({
  createFileRoute: () => (options: Record<string, unknown>) => ({ ...options }),
  Link: ({ to, children }: { to: string; children: React.ReactNode }) => (
    <a href={to}>{children}</a>
  ),
}));
vi.mock('framer-motion', () => ({
  motion: { div: ({ children }: { children: React.ReactNode }) => <div>{children}</div> },
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: () => true }),
}));
vi.mock('@/features/config/components/TenantOverview', () => ({ TenantOverview: () => null }));
vi.mock('@/features/tenants/hooks/useTenantContext', () => ({
  useTenantContext: () => ({ currentTenantId: 't-1' }),
}));
vi.mock('@/features/tenants/api/tenantHooks', () => ({
  useTenant: () => ({ data: undefined, isLoading: false }),
  useMemberTenantSettings: () => memberSettings.value,
}));

import { Route } from '../index';
import { clearSpacesFlag, setSpacesFlag, WithSpacesFlag } from '@/test/spacesFlag';

const Overview = (Route as unknown as { component: () => React.ReactElement }).component;
// The page reads the `spaces` release flag (for the Spaces assign card), so it needs the latch.
const Page = () => (
  <WithSpacesFlag>
    <Overview />
  </WithSpacesFlag>
);

beforeEach(async () => {
  memberSettings.value = { data: undefined };
  await setSpacesFlag(false);
});
afterEach(clearSpacesFlag);

describe('settings overview Spaces assign card', () => {
  it('is hidden while the `spaces` flag is off, and other cards stay', () => {
    render(<Page />);
    expect(screen.queryByRole('link', { name: 'common:SPACES.ASSIGN_TITLE' })).toBeNull();
    expect(screen.getByRole('link', { name: 'settings:PERMISSIONS.TITLE' })).toBeInTheDocument();
  });

  it('shows while the flag is on, for a user who can read Permission', async () => {
    await setSpacesFlag(true);
    render(<Page />);
    expect(screen.getByRole('link', { name: 'common:SPACES.ASSIGN_TITLE' })).toBeInTheDocument();
  });
});

describe('settings overview API keys card', () => {
  it('shows while the member settings have not loaded', () => {
    render(<Page />);
    expect(screen.getByRole('link', { name: 'settings:API.TITLE' })).toBeInTheDocument();
  });

  it('shows when the tenant has API keys on', () => {
    memberSettings.value = { data: { tenantId: 't-1', apiKeysEnabled: true } };
    render(<Page />);
    expect(screen.getByRole('link', { name: 'settings:API.TITLE' })).toBeInTheDocument();
  });

  it('is hidden when the tenant has API keys off, and other cards stay', () => {
    memberSettings.value = { data: { tenantId: 't-1', apiKeysEnabled: false } };
    render(<Page />);
    expect(screen.queryByRole('link', { name: 'settings:API.TITLE' })).toBeNull();
    expect(screen.getByRole('link', { name: 'settings:WEBHOOKS.TITLE' })).toBeInTheDocument();
  });
});

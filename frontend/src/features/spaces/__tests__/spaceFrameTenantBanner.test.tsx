/**
 * A platform administrator in a switched tenant sees the tenant banner, with its "Return to
 * Platform View" button, in the Space frame at /s/agents/. The tenant context is mocked the
 * way `TenantContextBanner.test.tsx` mocks it; the banner itself is the real component.
 */
import { fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { describe, expect, it, vi } from 'vitest';

const mockSwitchTenant = vi.fn().mockResolvedValue({ tenantId: 't-home' });
const tenantContext = vi.hoisted(() => ({ isPlatformAdmin: true, isSwitched: true }));

vi.mock('@/features/config/hooks/useTenantSwitch', () => ({
  useTenantSwitch: () => ({
    switchTenant: mockSwitchTenant,
    isPending: false,
    isError: false,
    error: null,
  }),
}));
vi.mock('@/features/tenants/hooks/useTenantContext', () => ({
  useTenantContext: () => ({
    ...tenantContext,
    currentTenantId: 't-current',
    homeTenantId: 't-home',
  }),
}));
vi.mock('@/features/tenants/api/tenantHooks', () => ({
  useTenant: () => ({ data: { name: 'Example News' } }),
}));
vi.mock('@/features/config/api/configHooks', () => ({
  useMyTenants: () => ({ data: [] }),
  useActiveTenant: () => ({ data: { tenantId: 't-current', name: 'Example News', role: 'admin' } }),
}));
vi.mock('@/features/notifications/components/NotificationBell', () => ({
  NotificationBell: () => null,
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, string>) =>
      ({
        'PLATFORM.CONTEXT_BANNER.MANAGING': `Managing: ${params?.tenantName ?? ''}`,
        'PLATFORM.CONTEXT_BANNER.RETURN': 'Return to Platform View',
      })[key] ?? key,
  }),
}));
vi.mock('@/features/config/components/TenantSwitcher', () => ({ TenantSwitcher: () => null }));
// The profile needs the whole app (sign-in, profile); a stand-in shows where the bar draws it.
vi.mock('@/features/spaces/components/ProfileButton', () => ({
  ProfileButton: () => <div data-testid="profile-button" />,
}));
vi.mock('@/features/config/hooks/useTenantBranding', () => ({
  useTenantBranding: () => undefined,
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { useEffect } from 'react';
import profileButtonSource from '../components/ProfileButton.tsx?raw';
import { ClaimFullHeight } from '../components/ClaimFullHeight';
import { SpaceFrame } from '../components/SpaceFrame';
import { useFullHeightFrame } from '../frameRoom';

/** How many times the Space content was mounted: a remount would clear its own claim. */
const mounts = { count: 0 };

function SpaceContent({ claim }: { claim: boolean }) {
  useEffect(() => {
    mounts.count += 1;
  }, []);
  return (
    <>
      {claim && <ClaimFullHeight />}
      <p>space content</p>
    </>
  );
}

function renderAt(path: string, claim = false) {
  const root = createRootRoute({ component: SpaceFrame });
  const space = createRoute({
    getParentRoute: () => root,
    path: '/s/$spaceId/$',
    component: () => <SpaceContent claim={claim} />,
  });
  const router = createRouter({
    routeTree: root.addChildren([space]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  return render(<RouterProvider router={router} />);
}

const fullHeightNow = () => renderHook(useFullHeightFrame).result.current;

describe('the tenant banner in the Space frame', () => {
  it('shows for a platform administrator in a switched tenant, with a working return button', async () => {
    renderAt('/s/agents/');
    expect(await screen.findByText('space content')).toBeInTheDocument();
    expect(screen.getByText(/Managing: Example News/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Return to Platform View/ }));
    await waitFor(() => expect(mockSwitchTenant).toHaveBeenCalledWith('t-home'));
  });

  it('does not show when the administrator is in their home tenant', async () => {
    tenantContext.isSwitched = false;
    renderAt('/s/agents/');
    expect(await screen.findByText('space content')).toBeInTheDocument();
    expect(screen.queryByText(/Managing:/)).toBeNull();
    tenantContext.isSwitched = true;
  });
});

describe('the Space area reaches the bottom: the profile is in the top bar', () => {
  it('keeps no bottom strip for any Space', async () => {
    renderAt('/s/library/');
    const area = (await screen.findByText('space content')).closest('main')!;
    expect(area.className).not.toMatch(/(^|\s)pb-/);
    expect(area).not.toHaveAttribute('role');
    expect(area).not.toHaveAttribute('data-full-height');
  });

  it('has no floating profile button left to keep clear of', () => {
    expect(profileButtonSource).not.toMatch(/\bfixed\b/);
    expect(profileButtonSource).not.toMatch(/bottom-\d/);
  });

  it('gives up its main role while a Space claims the full height, and clears it when the Space leaves', async () => {
    const view = renderAt('/s/agents/', true);
    const area = (await screen.findByText('space content')).closest('main')!;
    expect(area.className).not.toMatch(/(^|\s)pb-/);
    expect(area).toHaveAttribute('role', 'none');
    expect(area).toHaveAttribute('data-full-height');
    view.unmount();
    expect(fullHeightNow()).toBe(false);
  });

  it('keeps the same main element when the claim is made, so the Space is not remounted', async () => {
    mounts.count = 0;
    renderAt('/s/agents/', true);
    await screen.findByText('space content');
    expect(mounts.count).toBe(1);
  });
});

describe('the Help button in the top bar of the Space frame', () => {
  it('shows once, in the bar, before the Space area, and not as a floating button', async () => {
    renderAt('/s/library/');
    await screen.findByText('space content');
    const buttons = screen.getAllByRole('button', { name: 'HELP_PANEL.LAUNCHER' });
    expect(buttons).toHaveLength(1);
    expect(screen.getByTestId('shell-top-bar')).toContainElement(buttons[0]);
    expect(buttons[0].className).not.toMatch(/\bfixed\b/);
  });
});

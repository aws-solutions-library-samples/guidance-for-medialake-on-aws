/**
 * The profile button: a pill at the right end of the top bar, and its menu keeps the six items the sidebar's
 * profile menu had and adds tenant switching. The agent-dock toggle shows only inside Console.
 */
import { act, render, screen } from '@testing-library/react';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
const h = vi.hoisted(() => ({
  signOut: vi.fn().mockResolvedValue(undefined),
  openTours: vi.fn(),
  toggleDock: vi.fn(),
  switchTenant: vi.fn(),
  toggleColorMode: vi.fn(),
  tenants: undefined as undefined | { tenantId: string; name: string; available?: boolean }[],
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock('@/features/auth', () => ({ useAuth: () => ({ signOut: h.signOut }) }));
vi.mock('@/features/me', () => ({
  useProfile: () => ({ data: { displayName: 'Ada Lovelace', email: 'ada@example.com' } }),
}));
vi.mock('@/features/onboarding', () => ({
  useOnboardingActions: () => ({ openTours: h.openTours }),
}));
vi.mock('@/features/chat/dock/useAgentDockToggle', () => ({
  useAgentDockToggle: () => ({ shown: true, toggle: h.toggleDock }),
}));
vi.mock('@/features/config/api/configHooks', () => ({
  useMyTenants: () => ({ data: h.tenants }),
  useActiveTenant: () => ({ data: { tenantId: 't1', name: 'One' } }),
}));
vi.mock('@/features/config/hooks/useTenantSwitch', () => ({
  useTenantSwitch: () => ({ switchTenant: h.switchTenant, isPending: false }),
}));
vi.mock('@/stores/themeStore', () => ({
  useColorMode: () => 'dark',
  useThemeActions: () => ({ toggleColorMode: h.toggleColorMode }),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: h.toast };
});

import { ProfileButton } from '../components/ProfileButton';

function renderAt(path: string) {
  const root = createRootRoute({ component: ProfileButton });
  const any = createRoute({ getParentRoute: () => root, path: '$', component: () => null });
  const router = createRouter({
    routeTree: root.addChildren([any]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

// The trigger's name starts with "User menu" and carries the visible user name after it.
const USER_MENU = /^common:ACCESSIBILITY\.USER_MENU/;

async function openMenu() {
  await act(async () => (await screen.findByLabelText(USER_MENU)).click());
}

const item = (id: string) => screen.queryByRole('menuitem', { name: new RegExp(id) });

beforeEach(() => {
  Object.values(h).forEach((v) => typeof v === 'function' && 'mockClear' in v && v.mockClear());
  h.tenants = undefined;
  h.switchTenant.mockResolvedValue({ name: 'Two' });
});

describe('the profile button', () => {
  it('sits in the flow of the top bar, not floating over the page', async () => {
    renderAt('/me');
    const holder = await screen.findByTestId('profile-button');
    expect(holder.className).not.toMatch(/\bfixed\b/);
    expect(holder.className).not.toMatch(/bottom-|left-/);
  });

  it('is one pill: the initials, the user name and a small arrow, as in the mock-up', async () => {
    renderAt('/me');
    const trigger = await screen.findByLabelText(USER_MENU);
    // The visible name is part of the button's name (WCAG 2.5.3, label in name).
    expect(trigger).toHaveAttribute('aria-label', 'common:ACCESSIBILITY.USER_MENU, Ada Lovelace');
    expect(trigger.className).toMatch(/rounded-full/);
    expect(trigger).toHaveTextContent('AL');
    const name = screen.getByTestId('profile-name');
    expect(name.textContent).toBe('Ada Lovelace');
    expect(trigger).toContainElement(name);
    expect(trigger.querySelector('[data-testid="profile-arrow"]')).not.toBeNull();
  });

  it('shows the picture only below 1280px: the name and the arrow show from xl up', async () => {
    renderAt('/me');
    const name = await screen.findByTestId('profile-name');
    expect(name.className).toMatch(/(^|\s)hidden(\s|$)/);
    expect(name.className).toMatch(/(^|\s)xl:block(\s|$)/);
    expect(name.className).not.toMatch(/(^|\s)(sm|md|lg):block(\s|$)/);
    const arrow = screen.getByTestId('profile-arrow');
    expect(arrow.getAttribute('class')).toMatch(/(^|\s)hidden(\s|$)/);
    expect(arrow.getAttribute('class')).toMatch(/(^|\s)xl:block(\s|$)/);
    expect(arrow.getAttribute('class')).not.toMatch(/(^|\s)(sm|md|lg):block(\s|$)/);
  });

  it('keeps the tour anchor on the trigger', async () => {
    renderAt('/me');
    const trigger = await screen.findByLabelText(USER_MENU);
    expect(trigger).toHaveAttribute('data-onboarding', 'user-menu');
  });
});

describe('its menu', () => {
  it('keeps the profile page, colour mode, help guide, help tours and log out', async () => {
    renderAt('/assets');
    await openMenu();
    expect(item('common:NAVIGATION.PROFILE')).not.toBeNull();
    expect(item('common:NAVIGATION.SWITCH_TO_LIGHT_MODE')).not.toBeNull();
    expect(item('onboarding:MENU.GUIDE_AND_SETUP')).not.toBeNull();
    expect(item('onboarding:MENU.TOURS')).not.toBeNull();
    expect(item('common:NAVIGATION.LOG_OUT')).not.toBeNull();
  });

  it('shows the agent-dock toggle inside Console', async () => {
    renderAt('/assets');
    await openMenu();
    expect(item('chat:DOCK.HIDE_ACTION')).not.toBeNull();
  });

  it.each(['/spaces', '/me', '/s/agents/', '/help', '/chat/abc'])(
    'hides the agent-dock toggle outside Console (%s)',
    async (path) => {
      renderAt(path);
      await openMenu();
      expect(item('chat:DOCK.HIDE_ACTION')).toBeNull();
      expect(item('common:NAVIGATION.PROFILE')).not.toBeNull();
    }
  );

  it('opens the profile page, and the help guide', async () => {
    const router = renderAt('/spaces');
    await openMenu();
    await act(async () => item('common:NAVIGATION.PROFILE')!.click());
    expect(router.state.location.pathname).toBe('/me');
    await openMenu();
    await act(async () => item('onboarding:MENU.GUIDE_AND_SETUP')!.click());
    expect(router.state.location.pathname).toBe('/help');
  });

  it('logs out, then goes to the sign-in page', async () => {
    const router = renderAt('/spaces');
    await openMenu();
    await act(async () => item('common:NAVIGATION.LOG_OUT')!.click());
    expect(h.signOut).toHaveBeenCalledOnce();
    await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
    expect(router.state.location.pathname).toBe('/login');
  });

  it('toggles colour mode and opens the tours', async () => {
    renderAt('/spaces');
    await openMenu();
    await act(async () => item('common:NAVIGATION.SWITCH_TO_LIGHT_MODE')!.click());
    expect(h.toggleColorMode).toHaveBeenCalledOnce();
    await openMenu();
    await act(async () => item('onboarding:MENU.TOURS')!.click());
    expect(h.openTours).toHaveBeenCalledOnce();
  });
});

describe('tenant switching in the menu', () => {
  it('lists the tenants of a user with more than one, and switches to the one picked', async () => {
    h.tenants = [
      { tenantId: 't1', name: 'One' },
      { tenantId: 't2', name: 'Two' },
    ];
    renderAt('/spaces');
    await openMenu();
    expect(item('One')).not.toBeNull();
    await act(async () => item('Two')!.click());
    expect(h.switchTenant).toHaveBeenCalledWith('t2');
    expect(h.toast.success).toHaveBeenCalled();
  });

  it('does not switch to the tenant that is already active', async () => {
    h.tenants = [
      { tenantId: 't1', name: 'One' },
      { tenantId: 't2', name: 'Two' },
    ];
    renderAt('/spaces');
    await openMenu();
    await act(async () => item('One')!.click());
    expect(h.switchTenant).not.toHaveBeenCalled();
  });

  it('shows a failed switch as an error and leaves the user where they are', async () => {
    h.tenants = [
      { tenantId: 't1', name: 'One' },
      { tenantId: 't2', name: 'Two' },
    ];
    h.switchTenant.mockRejectedValue(new Error('not a member'));
    renderAt('/spaces');
    await openMenu();
    await act(async () => item('Two')!.click());
    expect(h.toast.error).toHaveBeenCalledWith('not a member');
  });

  it.each([[undefined], [[{ tenantId: 't1', name: 'One' }]]])(
    'lists no tenants for a user with %j',
    async (tenants) => {
      h.tenants = tenants;
      renderAt('/spaces');
      await openMenu();
      expect(item('One')).toBeNull();
    }
  );
});

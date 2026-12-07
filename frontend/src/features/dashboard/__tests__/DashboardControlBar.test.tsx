/**
 * DashboardControlBar Tests
 *
 * Covers the control-bar chrome the dashboard UI-fixes ticket called out:
 * - the switcher's chevron is the LAST thing in the trigger, after the tier
 *   badge — it opens the menu (where a new dashboard is created), so the badge
 *   must not sit between the name and the arrow
 * - the reset confirmation's destructive action reads "Reset" (one line) and
 *   the dialog is padded once, by the Dialog primitive, so the body text and
 *   the action row line up with the panel's inner edge
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ActiveDashboard } from '../api/types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) => {
      if (opts?.defaultValue) return opts.defaultValue as string;
      return key;
    },
  }),
}));

vi.mock('@/authorization/hooks/usePermission', () => ({
  usePermission: () => ({ can: () => false, cannot: () => true, hasScope: () => false }),
}));

vi.mock('@/features/auth/store/authStore', () => ({
  useAuthUser: () => ({ id: 'user-1', tenantId: 'tenant-1', email: 't@t.com', groups: [] }),
}));

const dashboard = (overrides: Partial<ActiveDashboard> = {}): ActiveDashboard => ({
  dashboardId: 'dash-1',
  name: 'My Dashboard',
  widgets: [],
  layouts: { lg: [], md: [], sm: [] },
  source: 'platform-default',
  version: 1,
  isDefault: true,
  enforcement: { allowUserCustomization: true },
  governingUpdate: null,
  tenantId: 'tenant-1',
  createdAt: '2026-01-01T00:00:00Z',
  updatedAt: '2026-01-01T00:00:00Z',
  ...overrides,
});

const { mockActiveDashboard, mockIsEditMode } = vi.hoisted(() => ({
  mockActiveDashboard: { current: null as ActiveDashboard | null },
  mockIsEditMode: { current: false },
}));

vi.mock('../api', () => ({
  useActiveDashboard: () => ({ data: mockActiveDashboard.current }),
  useDashboards: () => ({ data: [] }),
  useSetDefaultDashboard: () => ({ mutate: vi.fn(), isPending: false }),
  useCreateDashboard: () => ({ mutate: vi.fn(), isPending: false }),
  useUpdateDashboard: () => ({ mutate: vi.fn(), isPending: false }),
  useDeleteDashboard: () => ({ mutate: vi.fn(), isPending: false }),
  useResetDashboard: () => ({ mutate: vi.fn(), isPending: false }),
  useDismissUpdate: () => ({ mutate: vi.fn(), isPending: false }),
  useTenantStandard: () => ({ data: null }),
  useSaveTenantStandard: () => ({ mutate: vi.fn(), isPending: false }),
  useDeleteTenantStandard: () => ({ mutate: vi.fn(), isPending: false }),
  useWidgetDefinitions: () => ({ data: [] }),
  dashboardQueryKeys: {
    active: () => ['dashboards', 'active'],
    lists: () => ['dashboards', 'list'],
  },
}));

vi.mock('../store/dashboardStore', () => ({
  useDashboardActions: () => ({
    enterEditMode: vi.fn(),
    exitEditMode: vi.fn(),
    toggleWidgetSelector: vi.fn(),
    closeWidgetSelector: vi.fn(),
  }),
  useIsEditMode: () => mockIsEditMode.current,
  useSaveStatus: () => 'idle',
  useIsWidgetSelectorOpen: () => false,
  useDraft: () => null,
  useWidgetFilters: () => ({}),
}));

vi.mock('../hooks/useDashboardLayout', () => ({
  useDashboardLayout: () => ({ availableWidgets: [], addWidget: vi.fn() }),
}));

vi.mock('../hooks/useAutoSaveDashboard', () => ({
  useAutoSaveDashboard: () => ({ retry: vi.fn() }),
}));

import { DashboardControlBar } from '../components/DashboardControlBar';

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  };
}

describe('DashboardControlBar — switcher trigger order', () => {
  beforeEach(() => {
    mockActiveDashboard.current = dashboard();
    mockIsEditMode.current = false;
  });

  it('renders the tier badge inside the trigger, before the chevron', () => {
    const { container } = render(<DashboardControlBar />, { wrapper: createWrapper() });

    const trigger = screen.getByRole('button', { name: /My Dashboard/ });
    const badge = screen.getByText('MANAGEMENT.TIER_PLATFORM_DEFAULT');

    // The badge is part of the trigger, not a sibling beside it.
    expect(trigger).toContainElement(badge);

    const chevron = trigger.querySelector('svg.lucide-chevron-down');
    expect(chevron).not.toBeNull();
    // Document order: name, badge, chevron.
    expect(badge.compareDocumentPosition(chevron!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(container).toBeTruthy();
  });

  it('keeps the badge beside the plain name when customization is enforced', () => {
    mockActiveDashboard.current = dashboard({
      enforcement: { allowUserCustomization: false },
    });

    render(<DashboardControlBar />, { wrapper: createWrapper() });

    // No switcher trigger at all in the enforced tier (zero customization
    // chrome), so there is no chevron to order the badge against.
    expect(screen.queryByRole('button', { name: /My Dashboard/ })).toBeNull();
    expect(screen.getByText('MANAGEMENT.TIER_PLATFORM_DEFAULT')).toBeInTheDocument();
  });

  it('omits the badge for a personal dashboard', () => {
    mockActiveDashboard.current = dashboard({ source: 'user' });

    render(<DashboardControlBar />, { wrapper: createWrapper() });

    expect(screen.queryByText('MANAGEMENT.TIER_PLATFORM_DEFAULT')).toBeNull();
    expect(screen.queryByText('MANAGEMENT.TIER_TENANT_STANDARD')).toBeNull();
  });
});

describe('DashboardControlBar — reset confirmation', () => {
  beforeEach(() => {
    mockActiveDashboard.current = dashboard();
    mockIsEditMode.current = true;
  });

  it('labels the destructive action "Reset", not the full "Reset to standard"', () => {
    render(<DashboardControlBar />, { wrapper: createWrapper() });

    // Open the confirm dialog from the edit toolbar's Reset action.
    fireEvent.click(screen.getByRole('button', { name: 'MANAGEMENT.RESET_TO_STANDARD' }));

    // The dialog title still carries the full phrase; the button is short so it
    // fits on one line next to Cancel.
    expect(screen.getByRole('button', { name: 'MANAGEMENT.RESET' })).toBeInTheDocument();
  });

  it('names the dialog for assistive tech', () => {
    render(<DashboardControlBar />, { wrapper: createWrapper() });
    fireEvent.click(screen.getByRole('button', { name: 'MANAGEMENT.RESET_TO_STANDARD' }));

    // The title is a styled span, not a heading slot, so the dialog needs an
    // explicit accessible name — RAC warns (and screen readers announce an
    // unnamed dialog) without one.
    expect(
      screen.getByRole('dialog', { name: 'MANAGEMENT.RESET_TO_STANDARD' })
    ).toBeInTheDocument();
  });

  it('pads the dialog once so the text and buttons share the panel edge', () => {
    render(<DashboardControlBar />, { wrapper: createWrapper() });
    fireEvent.click(screen.getByRole('button', { name: 'MANAGEMENT.RESET_TO_STANDARD' }));

    const confirmText = screen.getByText('MANAGEMENT.RESET_CONFIRM');
    const actionRow = screen.getByRole('button', { name: 'MANAGEMENT.RESET' }).parentElement!;

    // The Dialog primitive already applies p-6; a second px-6 on these sections
    // double-inset the content so it lined up with nothing.
    expect(confirmText.className).not.toMatch(/\bpx-\d/);
    expect(actionRow.className).not.toMatch(/\bpx-\d/);

    // Both live in the same padding box, so their right edges agree.
    expect(confirmText.parentElement).toBe(actionRow.parentElement);
  });
});

/**
 * Dashboard Management Tests
 *
 * Tests for: enforcement UX (zero customization chrome), update banner
 * renders/Adopt/dismiss, save indicator states.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ActiveDashboard } from '../api/types';
import { UpdateBanner } from '../components/UpdateBanner';
import { SaveIndicator } from '../components/SaveIndicator';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, string>) => {
      if (opts) return `${key}:${JSON.stringify(opts)}`;
      return key;
    },
  }),
}));

vi.mock('@/authorization/hooks/usePermission', () => ({
  usePermission: () => ({ can: () => false, cannot: () => true, hasScope: () => false }),
}));

vi.mock('@/features/auth/store/authStore', () => ({
  useAuthUser: () => ({ id: 'user-1', tenantId: 'tenant-1', email: 'test@test.com', groups: [] }),
}));

const mockResetMutate = vi.fn();
const mockDismissMutate = vi.fn();

vi.mock('../api', () => ({
  useActiveDashboard: () => ({ data: null }),
  useDashboards: () => ({ data: [] }),
  useSetDefaultDashboard: () => ({ mutate: vi.fn(), isPending: false }),
  useCreateDashboard: () => ({ mutate: vi.fn(), isPending: false }),
  useDeleteDashboard: () => ({ mutate: vi.fn(), isPending: false }),
  useResetDashboard: () => ({ mutate: mockResetMutate, isPending: false }),
  useDismissUpdate: () => ({ mutate: mockDismissMutate, isPending: false }),
  useTenantStandard: () => ({ data: null }),
  useSaveTenantStandard: () => ({ mutate: vi.fn(), isPending: false }),
  useDeleteTenantStandard: () => ({ mutate: vi.fn(), isPending: false }),
  useWidgetDefinitions: () => ({ data: [] }),
  dashboardKeys: {
    all: ['dashboards'],
    lists: () => ['dashboards', 'list'],
    detail: (id: string) => ['dashboards', 'detail', id],
  },
  dashboardQueryKeys: {
    active: () => ['dashboards', 'active'],
    lists: () => ['dashboards', 'list'],
  },
}));

const baseDashboard: ActiveDashboard = {
  dashboardId: 'dash-1',
  name: 'My Dashboard',
  description: '',
  widgets: [{ id: 'w1', type: 'favorites', config: {} }],
  layouts: { lg: [], md: [], sm: [] },
  source: 'user',
  version: 1,
  isDefault: true,
  enforcement: { allowUserCustomization: true },
  governingUpdate: null,
  tenantId: 'tenant-1',
  createdAt: '2026-01-01T00:00:00Z',
  updatedAt: '2026-01-01T00:00:00Z',
};

const dashboardWithUpdate: ActiveDashboard = {
  ...baseDashboard,
  governingUpdate: {
    tier: 'tenant-standard',
    currentVersion: 2,
    copiedVersion: 1,
  },
};

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  };
}

describe('UpdateBanner', () => {
  it('renders when governingUpdate is present', () => {
    render(<UpdateBanner activeDashboard={dashboardWithUpdate} />, { wrapper: createWrapper() });
    expect(screen.getByText(/MANAGEMENT.UPDATE_AVAILABLE/)).toBeInTheDocument();
  });

  it('does not render when governingUpdate is null', () => {
    const { container } = render(<UpdateBanner activeDashboard={baseDashboard} />, {
      wrapper: createWrapper(),
    });
    expect(container.innerHTML).toBe('');
  });

  it('Adopt opens confirm dialog', () => {
    render(<UpdateBanner activeDashboard={dashboardWithUpdate} />, { wrapper: createWrapper() });
    fireEvent.click(screen.getByText('MANAGEMENT.ADOPT'));
    expect(screen.getByText('MANAGEMENT.ADOPT_TITLE')).toBeInTheDocument();
  });

  it('Dismiss calls dismiss-update action', () => {
    render(<UpdateBanner activeDashboard={dashboardWithUpdate} />, { wrapper: createWrapper() });
    fireEvent.click(screen.getByLabelText('MANAGEMENT.DISMISS'));
    expect(mockDismissMutate).toHaveBeenCalledWith({ id: 'dash-1' });
  });
});

describe('SaveIndicator', () => {
  it('shows Saved state', () => {
    render(<SaveIndicator status="saved" onRetry={vi.fn()} />);
    expect(screen.getByText('MANAGEMENT.STATUS_SAVED')).toBeInTheDocument();
  });

  it('shows Saving state', () => {
    render(<SaveIndicator status="saving" onRetry={vi.fn()} />);
    expect(screen.getByText('MANAGEMENT.STATUS_SAVING')).toBeInTheDocument();
  });

  it('shows Error with Retry action', () => {
    const retry = vi.fn();
    render(<SaveIndicator status="error" onRetry={retry} />);

    const retryBtn = screen.getByText('MANAGEMENT.STATUS_ERROR_RETRY');
    expect(retryBtn).toBeInTheDocument();

    fireEvent.click(retryBtn);
    expect(retry).toHaveBeenCalled();
  });

  it('shows nothing when idle', () => {
    const { container } = render(<SaveIndicator status="idle" onRetry={vi.fn()} />);
    expect(container.innerHTML).toBe('');
  });
});

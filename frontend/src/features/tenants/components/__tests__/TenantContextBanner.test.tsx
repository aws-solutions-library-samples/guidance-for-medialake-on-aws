/**
 * Unit tests for TenantContextBanner component.
 *
 * Verifies:
 * - Renders nothing when user is not platform admin
 * - Renders nothing when user is not in a switched tenant
 * - Renders banner with tenant name when admin is in switched tenant
 * - "Return to Platform View" button triggers tenant switch back
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

// Mocks

const mockSwitchTenant = vi.fn();
const mockUseTenantSwitch = vi.fn();
vi.mock('@/features/config/hooks/useTenantSwitch', () => ({
  useTenantSwitch: () => mockUseTenantSwitch(),
}));

const mockUseTenantContext = vi.fn();
vi.mock('@/features/tenants/hooks/useTenantContext', () => ({
  useTenantContext: () => mockUseTenantContext(),
}));

const mockUseTenant = vi.fn();
vi.mock('@/features/tenants/api/tenantHooks', () => ({
  useTenant: (...args: unknown[]) => mockUseTenant(...args),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, string>) => {
      const translations: Record<string, string> = {
        'PLATFORM.CONTEXT_BANNER.MANAGING': `Managing: ${params?.tenantName ?? ''}`,
        'PLATFORM.CONTEXT_BANNER.RETURN': 'Return to Platform View',
        'TENANTS.SWITCHING': 'Switching...',
      };
      return translations[key] ?? key;
    },
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: {
    info: vi.fn(),
    warn: vi.fn(),
    error: vi.fn(),
    debug: vi.fn(),
  },
}));

// Stub framer-motion to render children immediately without animation
vi.mock('framer-motion', () => ({
  motion: {
    div: ({
      children,
      // eslint-disable-next-line @typescript-eslint/no-unused-vars
      initial,
      // eslint-disable-next-line @typescript-eslint/no-unused-vars
      animate,
      // eslint-disable-next-line @typescript-eslint/no-unused-vars
      exit,
      // eslint-disable-next-line @typescript-eslint/no-unused-vars
      transition,
      ...domProps
    }: {
      children: React.ReactNode;
      [key: string]: unknown;
    }) => {
      return <div {...domProps}>{children}</div>;
    },
  },
  AnimatePresence: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

// Stub lucide-react icons
vi.mock('lucide-react', () => ({
  ArrowLeft: () => <span data-testid="arrow-left-icon" />,
  Shield: () => <span data-testid="shield-icon" />,
}));

// Stub the Button primitive
vi.mock('@/shared/components/ui/primitives', () => ({
  Button: ({
    children,
    onPress,
    isDisabled,
    ...rest
  }: {
    children: React.ReactNode;
    onPress?: () => void;
    isDisabled?: boolean;
    [key: string]: unknown;
  }) => (
    <button onClick={onPress} disabled={isDisabled} {...rest}>
      {children}
    </button>
  ),
}));

import { TenantContextBanner } from '../TenantContextBanner';

// Default mock values

function setDefaultMocks(overrides?: {
  isPlatformAdmin?: boolean;
  isSwitched?: boolean;
  currentTenantId?: string | null;
  homeTenantId?: string | null;
  isPending?: boolean;
  tenantName?: string;
}) {
  const {
    isPlatformAdmin = false,
    isSwitched = false,
    currentTenantId = 't-current',
    homeTenantId = 't-home',
    isPending = false,
    tenantName = 'Acme Corp',
  } = overrides ?? {};

  mockUseTenantContext.mockReturnValue({
    isPlatformAdmin,
    isSwitched,
    currentTenantId,
    homeTenantId,
  });

  mockSwitchTenant.mockResolvedValue({ tenantId: homeTenantId });
  mockUseTenantSwitch.mockReturnValue({
    switchTenant: mockSwitchTenant,
    isPending,
    isError: false,
    error: null,
  });

  mockUseTenant.mockReturnValue({
    data: currentTenantId ? { name: tenantName } : undefined,
    isLoading: false,
  });
}

// Tests

describe('TenantContextBanner', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders nothing when user is not platform admin', () => {
    setDefaultMocks({ isPlatformAdmin: false, isSwitched: true });
    const { container } = render(<TenantContextBanner />);

    expect(container.querySelector('[role="status"]')).toBeNull();
  });

  it('renders nothing when user is not in a switched tenant', () => {
    setDefaultMocks({ isPlatformAdmin: true, isSwitched: false });
    const { container } = render(<TenantContextBanner />);

    expect(container.querySelector('[role="status"]')).toBeNull();
  });

  it('renders banner with tenant name when admin is in switched tenant', () => {
    setDefaultMocks({
      isPlatformAdmin: true,
      isSwitched: true,
      tenantName: 'Acme Corp',
    });
    render(<TenantContextBanner />);

    expect(screen.getByRole('status')).toBeDefined();
    expect(screen.getByText('Managing: Acme Corp')).toBeDefined();
    expect(screen.getByText('Return to Platform View')).toBeDefined();
  });

  it('"Return to Platform View" button triggers tenant switch back', async () => {
    setDefaultMocks({
      isPlatformAdmin: true,
      isSwitched: true,
      homeTenantId: 't-home',
    });
    render(<TenantContextBanner />);

    const returnButton = screen.getByText('Return to Platform View');
    fireEvent.click(returnButton);

    await waitFor(() => {
      expect(mockSwitchTenant).toHaveBeenCalledWith('t-home');
    });
  });

  it('shows "Switching..." text when switch is pending', () => {
    setDefaultMocks({
      isPlatformAdmin: true,
      isSwitched: true,
      isPending: true,
    });
    render(<TenantContextBanner />);

    expect(screen.getByText('Switching...')).toBeDefined();
  });
});

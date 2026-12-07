/**
 * OnboardingAdminCard — who sees which controls, and what each one writes.
 *
 * Three viewers matter: someone who cannot manage settings (nothing rendered), a
 * tenant admin (tenant switch only), and a platform admin (tenant switch plus the
 * platform-wide switch and the platform-setup reset).
 */

import { render, screen, fireEvent } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { OnboardingAdminCard } from '../OnboardingAdminCard';

let grants: Record<string, boolean> = {};
const updatePolicy = vi.fn();
const updateSystem = vi.fn();
const resetSystem = vi.fn();
let platformEnabled = true;

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/authorization', () => ({
  usePermission: () => ({
    can: (action: string, subject: string) => grants[`${action} ${subject}`] === true,
  }),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  toast: { error: vi.fn(), success: vi.fn() },
}));
vi.mock('../../api/onboardingHooks', () => ({
  useTenantOnboardingPolicy: () => ({ data: { enabled: false }, isLoading: false }),
  useUpdateTenantOnboardingPolicy: () => ({ mutate: updatePolicy, isPending: false }),
  useSystemOnboarding: () => ({
    data: { enabled: platformEnabled, status: 'pending' },
    isLoading: false,
  }),
  useUpdateSystemOnboarding: () => ({ mutate: updateSystem, isPending: false }),
  useResetSystemOnboarding: () => ({ mutate: resetSystem, isPending: false }),
}));

beforeEach(() => {
  grants = {};
  platformEnabled = true;
  vi.clearAllMocks();
});

describe('OnboardingAdminCard', () => {
  it('renders nothing for a viewer who cannot update config (the permission the PUT needs)', () => {
    const { container } = render(<OnboardingAdminCard />);
    expect(container).toBeEmptyDOMElement();
  });

  it('does not show the switch on settings:* alone — the backend write needs config:update', () => {
    grants = { 'manage Setting': true };
    const { container } = render(<OnboardingAdminCard />);
    expect(container).toBeEmptyDOMElement();
  });

  it('shows only the tenant switch to a tenant admin', () => {
    grants = { 'update Config': true };
    render(<OnboardingAdminCard />);
    expect(screen.getByRole('switch', { name: 'ADMIN.TENANT_ENABLE_LABEL' })).not.toBeChecked();
    expect(screen.queryByRole('switch', { name: 'ADMIN.ENABLE_LABEL' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'ADMIN.RESET_ACTION' })).toBeNull();
  });

  it('tenant switch writes the tenant policy, not the platform record', () => {
    grants = { 'update Config': true };
    render(<OnboardingAdminCard />);
    fireEvent.click(screen.getByRole('switch', { name: 'ADMIN.TENANT_ENABLE_LABEL' }));
    expect(updatePolicy).toHaveBeenCalledWith({ enabled: true }, expect.anything());
    expect(updateSystem).not.toHaveBeenCalled();
  });

  it('adds the platform switch and reset for a platform admin', () => {
    grants = { 'update Config': true, 'manage Platform': true };
    render(<OnboardingAdminCard />);
    const platformSwitch = screen.getByRole('switch', { name: 'ADMIN.ENABLE_LABEL' });
    expect(platformSwitch).toBeChecked();
    fireEvent.click(platformSwitch);
    expect(updateSystem).toHaveBeenCalledWith({ enabled: false });
    fireEvent.click(screen.getByRole('button', { name: 'ADMIN.RESET_ACTION' }));
    expect(resetSystem).toHaveBeenCalledTimes(1);
    expect(updatePolicy).not.toHaveBeenCalled();
  });

  it('warns the tenant admin when the platform switch is off', () => {
    grants = { 'update Config': true };
    platformEnabled = false;
    render(<OnboardingAdminCard />);
    expect(screen.getByText('ADMIN.PLATFORM_OFF_NOTE')).toBeInTheDocument();
  });
});

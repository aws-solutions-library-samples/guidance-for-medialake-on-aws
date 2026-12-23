/**
 * The tenant chip's two looks. The default (`<TenantSwitcher />`, no props) is what the console's
 * own top bar draws with the `spaces` flag off (`console/ConsoleTopBar.tsx`): main's chip, a
 * tonal tile with the building icon and no arrow. Only the Spaces shell bar asks for `look="bar"`:
 * the launcher mock-up's "/ <tenant name>" text with a small arrow.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));
vi.mock('../../api/configHooks', () => ({
  useMyTenants: () => ({
    data: [
      { tenantId: 't1', name: 'Northline Broadcasting', role: 'admin', isActive: true },
      { tenantId: 't2', name: 'Harbor News Group', role: 'viewer', isActive: false },
    ],
  }),
  useActiveTenant: () => ({ data: { tenantId: 't1', name: 'Northline Broadcasting' } }),
}));
vi.mock('../../hooks/useTenantSwitch', () => ({
  useTenantSwitch: () => ({ switchTenant: vi.fn(), isPending: false, isError: false, error: null }),
}));

import { TenantSwitcher } from '../TenantSwitcher';

const trigger = () => screen.getByRole('button', { name: 'TENANTS.SWITCH_TENANT' });

describe('the console top bar draws the default tenant chip (no props), as on main', () => {
  it('is the tonal tile with the building icon and no arrow, for 2 tenants', () => {
    render(<TenantSwitcher />);
    const chip = trigger();
    expect(chip).toHaveTextContent('Northline Broadcasting');
    // Button `variant="secondary" size="sm"`: the primary-tinted tile and the small size.
    expect(chip.className).toContain('bg-[var(--color-primary-subtle,var(--color-primary))]');
    expect(chip.className).toContain('px-3 py-1.5 text-sm');
    const icon = chip.querySelector('svg.lucide-building-2');
    expect(icon).not.toBeNull();
    expect(icon!.getAttribute('class')).toMatch(/text-primary/);
    expect(chip.querySelector('svg.lucide-chevron-down')).toBeNull();
  });
});

describe('the Spaces shell bar asks for the mock-up look (look="bar")', () => {
  it('is the tenant name as text with a small arrow, no tile and no building icon', () => {
    render(<TenantSwitcher look="bar" />);
    const chip = trigger();
    expect(chip).toHaveTextContent('Northline Broadcasting');
    expect(chip.className).not.toContain('--color-primary-subtle');
    expect(chip.className).toMatch(/text-text-secondary/);
    expect(chip.querySelector('svg.lucide-chevron-down')).not.toBeNull();
    expect(chip.querySelector('svg.lucide-building-2')).toBeNull();
  });
});

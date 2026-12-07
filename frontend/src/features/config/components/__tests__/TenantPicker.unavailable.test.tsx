/**
 * A suspended or inactive tenant is shown, but cannot be picked.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const switchTenant = vi.fn().mockResolvedValue(undefined);
const tenants = [
  { tenantId: 't-on', name: 'Open News', role: 'editor', isActive: false, available: true },
  { tenantId: 't-off', name: 'Closed News', role: 'admin', isActive: false, available: false },
];
vi.mock('../../api/configHooks', () => ({ useMyTenants: () => ({ data: tenants }) }));
vi.mock('../../hooks/useTenantSwitch', () => ({
  useTenantSwitch: () => ({ switchTenant, isPending: false, isError: false }),
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

import { TenantPicker } from '../TenantPicker';

describe('TenantPicker with an unavailable tenant', () => {
  it('marks it unavailable and does not switch to it', async () => {
    const user = userEvent.setup();
    render(<TenantPicker />);

    const closed = screen.getByRole('option', { name: /Closed News/ });
    expect(closed).toHaveAttribute('aria-disabled', 'true');
    expect(closed).toHaveTextContent('TENANTS.UNAVAILABLE');

    await user.click(closed);
    expect(switchTenant).not.toHaveBeenCalled();

    await user.click(screen.getByRole('option', { name: /Open News/ }));
    expect(switchTenant).toHaveBeenCalledWith('t-on');
  });
});

import type { ReactNode } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const switchTenant = vi.fn().mockRejectedValue(new Error('switch failed'));
const tenants = [{ tenantId: 'tenant-1', name: 'Example News', role: 'admin', isActive: false }];
vi.mock('../../api/configHooks', () => ({ useMyTenants: () => ({ data: tenants }) }));
vi.mock('../../hooks/useTenantSwitch', () => ({
  useTenantSwitch: () => ({ switchTenant, isPending: false, isError: true }),
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({ logger: { error: vi.fn() } }));
vi.mock('@/config/design-system', () => ({
  Avatar: () => null,
  Badge: ({ children }: { children: ReactNode }) => <span>{children}</span>,
  Button: ({ children, onPress }: { children: ReactNode; onPress: () => void }) => (
    <button onClick={onPress}>{children}</button>
  ),
  Spinner: () => null,
  Surface: ({ children }: { children: ReactNode }) => <div>{children}</div>,
}));
vi.mock('@/shared/components/ui/primitives', () => ({
  ListBox: ({
    items,
    onAction,
    children,
  }: {
    items: typeof tenants;
    onAction: (key: string) => void;
    children: (tenant: (typeof tenants)[number]) => ReactNode;
  }) => (
    <div>
      {items.map((tenant) => (
        <button key={tenant.tenantId} onClick={() => onAction(tenant.tenantId)}>
          {children(tenant)}
        </button>
      ))}
    </div>
  ),
  ListBoxItem: ({ children }: { children: ReactNode }) => <span>{children}</span>,
}));

import { TenantPicker } from '../TenantPicker';

describe('TenantPicker', () => {
  it('surfaces a localized switch error and retries the selected tenant', async () => {
    render(<TenantPicker />);
    fireEvent.click(screen.getByRole('button', { name: /Example News/ }));

    expect(screen.getByRole('alert').textContent).toContain('TENANTS.SWITCH_ERROR_RECOVERABLE');
    await act(async () => {}); // the failed switch settles
    fireEvent.click(screen.getByRole('button', { name: 'TENANTS.RETRY' }));
    expect(switchTenant).toHaveBeenCalledTimes(2);
    expect(switchTenant).toHaveBeenLastCalledWith('tenant-1');
  });

  it('a double activation of a row starts one switch', async () => {
    switchTenant.mockClear();
    let finish!: () => void;
    switchTenant.mockReturnValueOnce(new Promise<void>((resolve) => (finish = resolve)));
    render(<TenantPicker />);
    const row = screen.getByRole('button', { name: /Example News/ });
    fireEvent.click(row);
    fireEvent.click(row);
    expect(switchTenant).toHaveBeenCalledTimes(1);
    await act(async () => finish());
  });
});

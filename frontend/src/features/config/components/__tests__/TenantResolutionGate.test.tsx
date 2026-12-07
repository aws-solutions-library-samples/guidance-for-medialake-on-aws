import type { ReactNode } from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const retry = vi.fn();
vi.mock('../../hooks/useTenantResolution', () => ({
  useTenantResolution: () => ({ status: 'error', source: 'memberships', retry }),
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/config/design-system', () => ({
  Button: ({ children, onPress }: { children: ReactNode; onPress: () => void }) => (
    <button onClick={onPress}>{children}</button>
  ),
  Spinner: () => null,
}));
vi.mock('@/shared/components/layout/AppLayout', () => ({ AppLayout: () => null }));
vi.mock('../NoTenantLobby', () => ({ NoTenantLobby: () => null }));
vi.mock('../TenantPicker', () => ({ TenantPicker: () => null }));

import { TenantResolutionGate } from '../TenantResolutionGate';

describe('TenantResolutionGate', () => {
  it('renders a localized recoverable membership error', () => {
    render(<TenantResolutionGate />);

    expect(screen.getByRole('alert').textContent).toContain('TENANTS.MEMBERSHIP_LOAD_ERROR');
    fireEvent.click(screen.getByRole('button', { name: 'TENANTS.RETRY' }));
    expect(retry).toHaveBeenCalledOnce();
  });
});

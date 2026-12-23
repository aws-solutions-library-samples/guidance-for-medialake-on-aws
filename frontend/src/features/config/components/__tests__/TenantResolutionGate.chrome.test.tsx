import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

let status = 'resolved';
vi.mock('../../hooks/useTenantResolution', () => ({
  useTenantResolution: () => ({ status, source: 'memberships', retry: vi.fn() }),
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/config/design-system', () => ({ Button: () => null, Spinner: () => null }));
vi.mock('@/shared/components/layout/AppLayout', () => ({
  AppLayout: () => <div>app layout</div>,
}));
vi.mock('../NoTenantLobby', () => ({ NoTenantLobby: () => <div>lobby</div> }));
vi.mock('../TenantPicker', () => ({ TenantPicker: () => <div>picker</div> }));

import { TenantResolutionGate } from '../TenantResolutionGate';

describe('TenantResolutionGate chrome', () => {
  beforeEach(() => {
    status = 'resolved';
  });

  it('renders the app layout (shell + Console frame) only once the tenant is resolved', () => {
    render(<TenantResolutionGate />);
    expect(screen.getByText('app layout')).toBeTruthy();
  });

  it.each([
    ['picker', 'picker'],
    ['lobby', 'lobby'],
  ])('renders %s without the shell', (s, text) => {
    status = s;
    render(<TenantResolutionGate />);
    expect(screen.getByText(text)).toBeTruthy();
    expect(screen.queryByText('app layout')).toBeNull();
  });

  it.each(['loading', 'auto-binding', 'error'])('renders %s without the shell', (s) => {
    status = s;
    render(<TenantResolutionGate />);
    expect(screen.queryByText('app layout')).toBeNull();
  });
});

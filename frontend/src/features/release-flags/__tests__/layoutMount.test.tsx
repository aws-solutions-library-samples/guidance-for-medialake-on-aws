/**
 * The release flag provider is mounted once, in the `_layout` route, which only renders
 * for a signed-in user (its `beforeLoad` redirects everyone else to /login). The flag
 * request needs a token, so it must not sit above the sign-in screen.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@tanstack/react-router', () => ({
  createFileRoute: () => (options: Record<string, unknown>) => ({ ...options }),
  redirect: vi.fn(),
}));
vi.mock('@/features/config/components/TenantResolutionGate', () => ({
  TenantResolutionGate: () => <p>tenant gate</p>,
}));
vi.mock('@/features/auth/store/authStore', () => ({
  getAuthSession: () => ({ status: 'AUTHENTICATED' }),
}));
vi.mock('@/features/release-flags', () => ({
  ReleaseFlagsProvider: ({ children }: { children: React.ReactNode }) => (
    <div data-testid="release-flags-provider">{children}</div>
  ),
}));
vi.mock('@/features/release-flags/LatchedReleaseFlags', () => ({
  LatchedReleaseFlags: ({ children }: { children: React.ReactNode }) => (
    <div data-testid="latched-release-flags">{children}</div>
  ),
}));

import { Route } from '@/routes/_layout';

const LayoutComponent = (Route as unknown as { component: () => React.ReactElement }).component;

describe('_layout route', () => {
  it('renders the tenant gate inside the release flag provider', () => {
    render(<LayoutComponent />);

    const provider = screen.getByTestId('release-flags-provider');
    expect(provider).toContainElement(screen.getByText('tenant gate'));
  });

  it('puts the latch between the provider and the tenant gate', () => {
    render(<LayoutComponent />);

    const provider = screen.getByTestId('release-flags-provider');
    const latch = screen.getByTestId('latched-release-flags');
    expect(provider).toContainElement(latch);
    expect(latch).toContainElement(screen.getByText('tenant gate'));
  });
});

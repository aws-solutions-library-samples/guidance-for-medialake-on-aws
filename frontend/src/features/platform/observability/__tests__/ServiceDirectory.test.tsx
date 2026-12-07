/**
 * ServiceDirectory — the navigable grid of domains on the observability overview.
 *
 * The behaviours that matter: worst-first ordering so the cards needing attention
 * lead, exclusion of the synthetic `platform` rollup row (it is not a service), and
 * loading/error/empty as distinct states. The band-to-rank mapping is the load-
 * bearing bit — a regression there buries a red service under the healthy ones.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { HealthSubjectSummary } from '../types';

const mockT = (key: string, opts?: Record<string, unknown>) =>
  opts && 'count' in opts ? `${key}:${opts.count}` : key;

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, params }: { children: React.ReactNode; params?: { domain?: string } }) => (
    <a data-domain={params?.domain}>{children}</a>
  ),
}));

vi.mock('@/config/surface', () => ({ surfaceClasses: () => '' }));

const useCurrentHealth = vi.fn();
vi.mock('../api', () => ({ useCurrentHealth: () => useCurrentHealth() }));

import { ServiceDirectory } from '../components/ServiceDirectory';

function subject(id: string, band: string, extra: Partial<HealthSubjectSummary> = {}) {
  return { id, band, issues: [], pendingFailures: 0, ...extra } as HealthSubjectSummary;
}

describe('ServiceDirectory', () => {
  it('orders services worst-first and excludes the platform rollup row', () => {
    useCurrentHealth.mockReturnValue({
      isLoading: false,
      isError: false,
      data: {
        subjects: [
          subject('platform', 'error'),
          subject('assets', 'healthy'),
          subject('search', 'error'),
          subject('audit', 'degraded'),
        ],
      },
    });

    render(<ServiceDirectory window="24h" />);

    const links = [...document.querySelectorAll('a[data-domain]')].map((a) =>
      a.getAttribute('data-domain')
    );
    // platform excluded; error before degraded before healthy.
    expect(links).toEqual(['search', 'audit', 'assets']);
  });

  it('renders a spinner while loading', () => {
    useCurrentHealth.mockReturnValue({ isLoading: true, isError: false, data: undefined });
    const { container } = render(<ServiceDirectory window="24h" />);
    // No service links while loading.
    expect(container.querySelectorAll('a[data-domain]')).toHaveLength(0);
  });

  it('shows an error state', () => {
    useCurrentHealth.mockReturnValue({ isLoading: false, isError: true, data: undefined });
    render(<ServiceDirectory window="24h" />);
    expect(screen.getByText('PLATFORM_OBSERVABILITY.SERVICE.DIRECTORY_FAILED')).toBeInTheDocument();
  });

  it('shows pending-failure count when present', () => {
    useCurrentHealth.mockReturnValue({
      isLoading: false,
      isError: false,
      data: { subjects: [subject('assets', 'degraded', { pendingFailures: 3 })] },
    });
    render(<ServiceDirectory window="24h" />);
    expect(screen.getByText('PLATFORM_OBSERVABILITY.SERVICE.CARD_PENDING:3')).toBeInTheDocument();
  });
});

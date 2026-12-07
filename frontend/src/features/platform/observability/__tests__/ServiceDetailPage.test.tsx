/**
 * ServiceDetailPage — tab gating of the two expensive reads.
 *
 * Both gates exist for cost, not tidiness, and both are easy to undo by accident:
 *
 * - The per-service detail read fans a domain's functions out across CloudWatch.
 * - The markers read walks CloudFormation stack-event history, an account-wide
 *   throttled API measured stalling seconds per stack, and only the Functions and
 *   Queues charts draw markers.
 *
 * Landing on Overview — the default tab — must therefore issue neither. These tests
 * assert on the `enabled` flag each hook is called with, because that is the
 * mechanism, and a regression here is invisible in any rendered output.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

const mockT = (key: string) => key;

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
  Link: ({ children }: { children: React.ReactNode }) => <a>{children}</a>,
}));

type DetailResult = { isLoading: boolean; isError: boolean; data: undefined };

const useServiceDetail = vi.fn<(domain: string, window: string) => DetailResult>();
const useTimelineMarkers =
  vi.fn<(window: string, options?: { enabled?: boolean }) => { data: undefined }>();

useServiceDetail.mockReturnValue({ isLoading: false, isError: false, data: undefined });
useTimelineMarkers.mockReturnValue({ data: undefined });

vi.mock('../api', () => ({
  useServiceDetail: (domain: string, w: string) => useServiceDetail(domain, w),
  useTimelineMarkers: (w: string, options?: { enabled?: boolean }) =>
    useTimelineMarkers(w, options),
}));

// The Overview tab's content is covered by its own tests; stub it so this file is
// only about which reads each tab triggers.
vi.mock('../components/DomainDetailPanel', () => ({
  DomainDetailPanel: () => <div data-testid="overview" />,
}));
vi.mock('../components/ServiceFunctionsPanel', () => ({
  ServiceFunctionsPanel: () => <div data-testid="functions" />,
}));
vi.mock('../components/ServiceQueuesPanel', () => ({
  ServiceQueuesPanel: () => <div data-testid="queues" />,
}));
vi.mock('../components/WindowSelector', () => ({ WindowSelector: () => <div /> }));

import { ServiceDetailPage } from '../components/ServiceDetailPage';

describe('ServiceDetailPage read gating', () => {
  it('issues neither expensive read while Overview is selected', () => {
    useServiceDetail.mockClear();
    useTimelineMarkers.mockClear();
    render(
      <ServiceDetailPage domain="assets" span="24h" baseWindow="24h" onSpanChange={vi.fn()} />
    );

    expect(screen.getByTestId('overview')).toBeInTheDocument();
    // An empty domain disables the detail query.
    expect(useServiceDetail).toHaveBeenCalledWith('', expect.any(String));
    // Markers are explicitly disabled rather than merely unused.
    expect(useTimelineMarkers).toHaveBeenCalledWith(expect.any(String), { enabled: false });
  });

  it('enables both reads once a tab that needs them is opened', async () => {
    useServiceDetail.mockClear();
    useTimelineMarkers.mockClear();
    const user = userEvent.setup();
    render(
      <ServiceDetailPage domain="assets" span="24h" baseWindow="24h" onSpanChange={vi.fn()} />
    );

    await user.click(screen.getByRole('tab', { name: /TAB_FUNCTIONS/ }));

    expect(useServiceDetail).toHaveBeenLastCalledWith('assets', expect.any(String));
    expect(useTimelineMarkers).toHaveBeenLastCalledWith(expect.any(String), { enabled: true });
  });

  it('defaults to the shared observability window rather than a local literal', () => {
    useServiceDetail.mockClear();
    render(
      <ServiceDetailPage domain="assets" span="24h" baseWindow="24h" onSpanChange={vi.fn()} />
    );
    // Whatever DEFAULT_OBSERVABILITY_WINDOW is, both reads must agree on it.
    const [, detailWindow] = useServiceDetail.mock.calls[0];
    const [markerWindow] = useTimelineMarkers.mock.calls[0];
    expect(detailWindow).toBe(markerWindow);
  });
});

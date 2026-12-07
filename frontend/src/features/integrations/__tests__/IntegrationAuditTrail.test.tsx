/**
 * IntegrationAuditTrail — pagination behaviour.
 *
 * The audit endpoint is cursor-paginated (default page size 50). The hook used to
 * read `data.items` from one request and drop the cursor, so the component rendered
 * the first page as if it were the entire trail. On an audit surface that is
 * actively misleading: a truncated list reads as "nothing else happened".
 *
 * These tests pin that more pages are reachable and that the control disappears
 * once the trail is exhausted.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/utils/logger');

const mockFetchNextPage = vi.fn();
const auditState: {
  pages: { items: unknown[] }[];
  hasNextPage: boolean;
  isFetchingNextPage: boolean;
  isLoading: boolean;
  error: unknown;
} = {
  pages: [],
  hasNextPage: false,
  isFetchingNextPage: false,
  isLoading: false,
  error: null,
};

vi.mock('../api', () => ({
  useIntegrationAudit: () => ({
    data: { pages: auditState.pages },
    isLoading: auditState.isLoading,
    error: auditState.error,
    hasNextPage: auditState.hasNextPage,
    isFetchingNextPage: auditState.isFetchingNextPage,
    fetchNextPage: mockFetchNextPage,
  }),
}));

import { IntegrationAuditTrail } from '../components/IntegrationAuditTrail';

function row(action: string, extra: Record<string, unknown> = {}) {
  return {
    auditId: `a-${action}-${Math.random()}`,
    action,
    performedBy: 'u-1',
    result: 'success',
    timestamp: '2026-08-16T12:00:00Z',
    ...extra,
  };
}

describe('IntegrationAuditTrail', () => {
  beforeEach(() => {
    mockFetchNextPage.mockClear();
    auditState.pages = [];
    auditState.hasNextPage = false;
    auditState.isFetchingNextPage = false;
    auditState.isLoading = false;
    auditState.error = null;
  });

  it('renders rows from every loaded page, not just the first', () => {
    auditState.pages = [
      { items: [row('CREDENTIAL_ROTATED')] },
      { items: [row('CREDENTIAL_ACCESSED')] },
    ];

    render(<IntegrationAuditTrail integrationId="int-1" />);

    expect(screen.getByText('AUDIT.ACTIONS.CREDENTIAL_ROTATED')).toBeInTheDocument();
    expect(screen.getByText('AUDIT.ACTIONS.CREDENTIAL_ACCESSED')).toBeInTheDocument();
  });

  it('offers a way to reach the rest of the trail when more exists', async () => {
    const user = userEvent.setup();
    auditState.pages = [{ items: [row('CREDENTIAL_ACCESSED')] }];
    auditState.hasNextPage = true;

    render(<IntegrationAuditTrail integrationId="int-1" />);

    const loadMore = screen.getByRole('button', { name: 'AUDIT.LOAD_MORE' });
    await user.click(loadMore);

    expect(mockFetchNextPage).toHaveBeenCalledTimes(1);
  });

  it('hides the control once the trail is exhausted', () => {
    auditState.pages = [{ items: [row('INTEGRATION_CREATED')] }];
    auditState.hasNextPage = false;

    render(<IntegrationAuditTrail integrationId="int-1" />);

    expect(screen.queryByRole('button', { name: 'AUDIT.LOAD_MORE' })).not.toBeInTheDocument();
  });

  it('does not offer more when the server says the trail is complete', () => {
    // Boundary: hasMore=false while a stale cursor is still echoed. Trusting the
    // cursor alone would re-request the same page forever and never hide the control.
    auditState.pages = [{ items: [row('CREDENTIAL_ACCESSED')] }];
    auditState.hasNextPage = false;

    render(<IntegrationAuditTrail integrationId="int-1" />);

    expect(screen.queryByRole('button', { name: 'AUDIT.LOAD_MORE' })).not.toBeInTheDocument();
  });

  it('flags a cleartext reveal distinctly', () => {
    auditState.pages = [{ items: [row('CREDENTIAL_ACCESSED', { metadata: { cleartext: true } })] }];

    render(<IntegrationAuditTrail integrationId="int-1" />);

    expect(screen.getByText('AUDIT.CLEARTEXT')).toBeInTheDocument();
  });

  it('does not flag a normal access as cleartext', () => {
    auditState.pages = [{ items: [row('CREDENTIAL_ACCESSED')] }];

    render(<IntegrationAuditTrail integrationId="int-1" />);

    expect(screen.queryByText('AUDIT.CLEARTEXT')).not.toBeInTheDocument();
  });

  it('shows an empty state rather than a bare list when nothing is recorded', () => {
    auditState.pages = [{ items: [] }];

    render(<IntegrationAuditTrail integrationId="int-1" />);

    expect(screen.getByText('AUDIT.EMPTY')).toBeInTheDocument();
  });

  it('surfaces a load failure instead of an empty trail', () => {
    auditState.error = new Error('boom');

    render(<IntegrationAuditTrail integrationId="int-1" />);

    expect(screen.getByText('ERRORS.AUDIT_LOAD_FAILED')).toBeInTheDocument();
    expect(screen.queryByText('AUDIT.EMPTY')).not.toBeInTheDocument();
  });
});

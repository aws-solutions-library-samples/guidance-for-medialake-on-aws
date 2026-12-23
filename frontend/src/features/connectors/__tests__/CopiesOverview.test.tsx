/**
 * The shared copies overview: it reads the `copies` block of the worker's stats answer and
 * the connector's own fields, and it knows no connector type (the fixtures use made-up
 * ones).
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  stats: undefined as unknown,
  statsState: { isLoading: false, isError: false },
  refetch: vi.fn(),
  lastId: undefined as string | undefined,
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('../api/stats', () => ({
  useConnectorStats: (id: string | undefined) => {
    mocks.lastId = id;
    return { data: mocks.stats, refetch: mocks.refetch, ...mocks.statsState };
  },
}));

import { CopiesOverview } from '../components/CopiesOverview';

const connector = {
  connectorId: 'landing-1',
  status: 'active' as const,
  landingBucket: { name: 'landing-bucket-1', region: 'eu-west-1' },
  sourceStorage: { provider: 'made-up', bucket: 'their-bucket', account: 'their-account' },
};

const copies = {
  copied: 1200,
  waiting: 4,
  failed: 1,
  bytesCopied: 5 * 1024 * 1024,
  lastEventAt: new Date(Date.now() - 120_000).toISOString(),
  lastFullCheckAt: new Date(Date.now() - 3 * 3600_000).toISOString(),
};

afterEach(() => {
  cleanup();
  mocks.stats = undefined;
  mocks.statsState = { isLoading: false, isError: false };
  mocks.refetch.mockClear();
  mocks.lastId = undefined;
});

describe('CopiesOverview', () => {
  it('shows copied, waiting, failed and bytes copied from the copies block', () => {
    mocks.stats = { copies, files: { tracked: 99 } };
    render(<CopiesOverview connector={connector} />);

    expect(screen.getByTestId('copies-copied')).toHaveTextContent('1,200');
    expect(screen.getByTestId('copies-waiting')).toHaveTextContent('4');
    expect(screen.getByTestId('copies-failed')).toHaveTextContent('1');
    expect(screen.getByTestId('copies-bytes')).toHaveTextContent('5');
    // The type's own block is not read here.
    expect(screen.queryByText('99')).toBeNull();
  });

  it('shows the last event and last full check both as relative and as exact times', () => {
    mocks.stats = { copies };
    render(<CopiesOverview connector={connector} />);

    const event = screen.getByTestId('copies-last-event');
    expect(event).toHaveTextContent(new Date(copies.lastEventAt).toLocaleString());
    expect(event.querySelector('[title]')?.getAttribute('title')).toBe(
      new Date(copies.lastEventAt).toLocaleString()
    );
    expect(event.textContent).toMatch(/^.+\(.+\)$/);
    expect(screen.getByTestId('copies-last-full-check')).toHaveTextContent(
      new Date(copies.lastFullCheckAt).toLocaleString()
    );
  });

  it('shows the landing bucket with its region, and the source with its place', () => {
    mocks.stats = { copies };
    render(<CopiesOverview connector={connector} />);

    expect(screen.getByTestId('copies-bucket')).toHaveTextContent('landing-bucket-1');
    expect(screen.getByTestId('copies-region')).toHaveTextContent('eu-west-1');
    expect(screen.getByTestId('copies-source')).toHaveTextContent(
      'made-up · their-bucket · their-account'
    );
  });

  it('leaves out what the connector or the worker does not give', () => {
    mocks.stats = { copies: { copied: 0, waiting: 0, failed: 0 } };
    render(
      <CopiesOverview
        connector={{ ...connector, landingBucket: { name: 'b' }, sourceStorage: null }}
      />
    );

    expect(screen.queryByTestId('copies-bytes')).toBeNull();
    expect(screen.queryByTestId('copies-region')).toBeNull();
    expect(screen.queryByTestId('copies-source')).toBeNull();
    // Nothing has happened yet: the time rows say so instead of showing a date.
    expect(screen.getByTestId('copies-last-event')).toHaveTextContent('CONNECTORS.COPIES.NEVER');
    expect(screen.getByTestId('copies-last-full-check')).toHaveTextContent(
      'CONNECTORS.COPIES.NEVER'
    );
  });

  it('shows a failed count as an error only above zero', () => {
    mocks.stats = { copies: { ...copies, failed: 0 } };
    render(<CopiesOverview connector={connector} />);
    expect(screen.getByTestId('copies-failed').querySelector('.text-status-error-text')).toBeNull();
    cleanup();

    mocks.stats = { copies };
    render(<CopiesOverview connector={connector} />);
    expect(
      screen.getByTestId('copies-failed').querySelector('.text-status-error-text')
    ).not.toBeNull();
  });

  it('says so when the answer has no copies block, and offers a retry', () => {
    mocks.stats = { files: { tracked: 1 } };
    render(<CopiesOverview connector={connector} />);

    expect(screen.getByTestId('copies-unavailable')).toHaveTextContent(
      'CONNECTORS.COPIES.UNREADABLE'
    );
    expect(screen.queryByTestId('copies-copied')).toBeNull();
    // The connector's own fields still show.
    expect(screen.getByTestId('copies-bucket')).toHaveTextContent('landing-bucket-1');
    fireEvent.click(screen.getByRole('button'));
    expect(mocks.refetch).toHaveBeenCalled();
  });

  it('says so when the worker did not answer', () => {
    mocks.statsState = { isLoading: false, isError: true };
    render(<CopiesOverview connector={connector} />);

    expect(screen.getByTestId('copies-unavailable')).toHaveTextContent(
      'CONNECTORS.COPIES.LOAD_FAILED'
    );
  });

  it('reads the stats of an active connector and not of one waiting for setup', () => {
    mocks.stats = { copies };
    render(<CopiesOverview connector={connector} />);
    expect(mocks.lastId).toBe('landing-1');
    cleanup();

    render(<CopiesOverview connector={{ ...connector, status: 'awaiting_setup' }} />);
    expect(mocks.lastId).toBeUndefined();
    expect(screen.getByTestId('copies-not-started')).toBeInTheDocument();
    expect(screen.queryByTestId('copies-copied')).toBeNull();
    expect(screen.queryByTestId('copies-unavailable')).toBeNull();
    expect(screen.getByTestId('copies-bucket')).toHaveTextContent('landing-bucket-1');
  });
});

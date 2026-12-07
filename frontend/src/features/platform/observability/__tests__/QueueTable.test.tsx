/**
 * QueueTable — a queue and its dead-letter queue share a row, grouped by service.
 *
 * Pinned: pairing (DLQ depth lands in its main queue's row; Lambda failure
 * destinations stand alone), the triage behaviours (a section with waiting work,
 * failures or an unreadable depth starts open and sorts first; a quiet one starts
 * closed but stays reachable; filtering opens what it matched), and that waiting
 * and failed are reported separately.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { ManagedQueue } from '../types';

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

// Link renders a plain anchor carrying its target, so tests can assert where it goes.
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    children,
    to,
    search,
    ...rest
  }: {
    children: React.ReactNode;
    to: string;
    search?: { search?: string };
  } & Record<string, unknown>) => (
    <a href={`${to}?search=${search?.search ?? ''}`} {...rest}>
      {children}
    </a>
  ),
}));

import { QueueTable } from '../components/QueueTable';

function queue(overrides: Partial<ManagedQueue> & { name: string }): ManagedQueue {
  return {
    arn: `arn:aws:sqs:us-east-1:1:${overrides.name}`,
    domain: 'assets',
    role: 'main',
    dlqKind: '',
    replayTarget: '',
    depth: 0,
    inFlight: 0,
    oldestMessageAgeSeconds: 0,
    ...overrides,
  };
}

const dlqOf = (main: string, overrides: Partial<ManagedQueue> = {}) =>
  queue({ name: `${main}-dlq`, role: 'dlq', dlqKind: 'redrive', replayTarget: main, ...overrides });

const QUEUES: ManagedQueue[] = [
  queue({ name: 'ex2-dev-assets-index', domain: 'assets' }),
  dlqOf('ex2-dev-assets-index', { domain: 'assets' }),
  queue({ name: 'ex2-dev-audit-ingest', domain: 'audit' }),
  dlqOf('ex2-dev-audit-ingest', { domain: 'audit', depth: 5 }),
];

const rows = () => screen.getAllByRole('row').filter((row) => within(row).queryByRole('rowheader'));

describe('QueueTable pairing', () => {
  it('puts a dead-letter queue in its main queue’s row, not a row of its own', () => {
    render(
      <QueueTable
        queues={[queue({ name: 'ex2-dev-a', depth: 3 }), dlqOf('ex2-dev-a', { depth: 7 })]}
        showDomain={false}
      />
    );
    const body = rows();
    expect(body).toHaveLength(1);
    const cells = within(body[0])
      .getAllByRole('cell')
      .map((cell) => cell.textContent);
    // Waiting, in flight, oldest, dead-letter.
    expect(cells[0]).toBe('3');
    expect(cells[3]).toContain('7');
  });

  it('gives a Lambda failure destination its own row with only the dead-letter column', () => {
    render(
      <QueueTable
        queues={[
          queue({ name: 'ex2-dev-a' }),
          queue({ name: 'ex2-dev-worker-dlq', role: 'dlq', dlqKind: 'lambda-failure', depth: 2 }),
        ]}
        showDomain={false}
      />
    );
    const failureRow = rows().find((row) => row.textContent?.includes('worker-dlq'));
    expect(failureRow).toBeDefined();
    expect(within(failureRow!).getByText('PLATFORM_OBSERVABILITY.QUEUES.FAILURE_DESTINATION'));
    // Source-queue columns are marked not-applicable, not "0" or "unavailable".
    expect(
      within(failureRow!).getAllByText('PLATFORM_OBSERVABILITY.QUEUES.NO_SOURCE')
    ).toHaveLength(3);
  });

  it('marks a queue with no dead-letter queue as such', () => {
    render(<QueueTable queues={[queue({ name: 'ex2-dev-a' })]} showDomain={false} />);
    expect(screen.getByText('PLATFORM_OBSERVABILITY.QUEUES.NO_DLQ')).toBeInTheDocument();
  });

  it('trims the shared deployment prefix but keeps the full name on hover', () => {
    render(<QueueTable queues={QUEUES} showDomain={false} />);
    const label = screen.getByText('assets-index');
    expect(label).toHaveAttribute('title', 'ex2-dev-assets-index');
  });

  it('search matches the dead-letter half of a pair', async () => {
    const user = userEvent.setup();
    render(<QueueTable queues={QUEUES} showDomain={false} />);
    await user.type(screen.getByRole('textbox'), 'ingest-dlq');
    expect(rows()).toHaveLength(1);
    expect(screen.getByText('audit-ingest')).toBeInTheDocument();
  });

  it('sorts failures first by default', () => {
    render(<QueueTable queues={QUEUES} showDomain={false} />);
    expect(rows()[0].textContent).toContain('audit-ingest');
  });
});

describe('QueueTable grouping', () => {
  it('renders one section per domain, with the friendly name', () => {
    render(<QueueTable queues={QUEUES} />);
    expect(screen.getByRole('button', { name: /Assets/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Audit/ })).toBeInTheDocument();
  });

  it('opens sections with failures and closes quiet ones', () => {
    render(<QueueTable queues={QUEUES} />);
    expect(screen.getByText('audit-ingest')).toBeInTheDocument();
    expect(screen.queryByText('assets-index')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Assets/ })).toHaveAttribute(
      'aria-expanded',
      'false'
    );
  });

  it('reports failed and waiting separately in the rollup', () => {
    render(
      <QueueTable
        queues={[
          queue({ name: 'ex2-dev-a', depth: 4 }),
          dlqOf('ex2-dev-a', { depth: 2 }),
          queue({ name: 'ex2-dev-b', domain: 'audit' }),
        ]}
      />
    );
    const header = screen.getByRole('button', { name: /Assets/ });
    expect(header.textContent).toContain('GROUP_FAILED:2');
    expect(header.textContent).toContain('GROUP_WAITING:4');
  });

  it('puts the section needing attention first', () => {
    render(<QueueTable queues={QUEUES} />);
    const sections = screen
      .getAllByRole('button')
      .map((button) => button.textContent ?? '')
      .filter((text) => text.includes('GROUP_COUNT'));
    expect(sections).toHaveLength(2);
    expect(sections[0]).toContain('Audit');
  });

  it('counts a paired queue once in the section size', () => {
    render(<QueueTable queues={QUEUES} />);
    expect(screen.getByRole('button', { name: /Assets/ }).textContent).toContain('GROUP_COUNT:1');
  });

  it('a quiet section opens on demand', async () => {
    const user = userEvent.setup();
    render(<QueueTable queues={QUEUES} />);
    await user.click(screen.getByRole('button', { name: /Assets/ }));
    expect(screen.getByText('assets-index')).toBeInTheDocument();
  });

  it('treats an unreadable depth as "must look", not as quiet', () => {
    render(
      <QueueTable
        queues={[
          queue({ name: 'ex2-dev-broken', domain: 'schema', depth: null }),
          queue({ name: 'ex2-dev-fine', domain: 'audit' }),
        ]}
      />
    );
    expect(screen.getByText('broken')).toBeInTheDocument();
    expect(
      screen.getByText('PLATFORM_OBSERVABILITY.QUEUES.GROUP_UNKNOWN_DEPTH')
    ).toBeInTheDocument();
  });

  it('the non-empty filter is a pressed-state toggle', async () => {
    const user = userEvent.setup();
    render(<QueueTable queues={QUEUES} />);
    const toggle = screen.getByRole('button', {
      name: 'PLATFORM_OBSERVABILITY.QUEUES.SHOW_NON_EMPTY',
    });
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    await user.click(toggle);
    expect(toggle).toHaveAttribute('aria-pressed', 'true');
    // Only the audit pair has anything in it.
    expect(screen.queryByRole('button', { name: /Assets/ })).not.toBeInTheDocument();
  });
});

describe('QueueTable recommendations', () => {
  const pipe = 'x2-dev-pipe-Default-Image-Pipeline-aec883affd6b';
  const PIPELINE: ManagedQueue[] = [
    queue({ name: `${pipe}-trigger`, domain: 'pipelines', depth: 0 }),
    queue({
      name: `${pipe}-trigger-dlq`,
      domain: 'pipelines',
      role: 'dlq',
      dlqKind: 'redrive',
      replayTarget: `${pipe}-trigger`,
      depth: 2,
    }),
    // Live payloads point a step DLQ's replay target at itself.
    queue({
      name: `${pipe}-step-dlq`,
      domain: 'pipelines',
      role: 'dlq',
      dlqKind: 'redrive',
      replayTarget: `${pipe}-step-dlq`,
      depth: 3,
    }),
  ];

  it('shows a runtime pipeline as one row named after the pipeline, summing both DLQs', () => {
    render(<QueueTable queues={PIPELINE} showDomain={false} />);
    const body = rows();
    expect(body).toHaveLength(1);
    expect(within(body[0]).getByText('Default-Image-Pipeline')).toHaveAttribute(
      'title',
      `${pipe}-trigger`
    );
    expect(within(body[0]).getByText('PLATFORM_OBSERVABILITY.QUEUES.PIPELINE')).toBeTruthy();
    // Not mistaken for a Lambda failure destination.
    expect(screen.queryByText('PLATFORM_OBSERVABILITY.QUEUES.FAILURE_DESTINATION')).toBeNull();
    const cells = within(body[0]).getAllByRole('cell');
    expect(cells[3].textContent).toContain('5');
  });

  it('keeps an orphaned step DLQ visible when its trigger queue is gone', () => {
    render(<QueueTable queues={[PIPELINE[2]]} showDomain={false} />);
    expect(rows()).toHaveLength(1);
  });

  it('blanks Oldest on an empty queue but shows it while work is waiting', () => {
    render(
      <QueueTable
        queues={[
          queue({ name: 'ex2-dev-empty', depth: 0, oldestMessageAgeSeconds: 0 }),
          queue({ name: 'ex2-dev-busy', depth: 4, oldestMessageAgeSeconds: 90 }),
        ]}
        showDomain={false}
      />
    );
    const byName = (name: string) => rows().find((row) => row.textContent?.includes(name))!;
    const emptyOldest = within(byName('empty')).getAllByRole('cell')[2];
    expect(emptyOldest.textContent).toContain('PLATFORM_OBSERVABILITY.QUEUES.NOTHING_WAITING');
    expect(within(byName('busy')).getAllByRole('cell')[2].textContent).not.toContain(
      'NOTHING_WAITING'
    );
  });

  it('links a non-empty dead-letter count to the inbox filtered to that row', () => {
    render(<QueueTable queues={PIPELINE} showDomain={false} />);
    const link = screen.getByRole('link');
    expect(link).toHaveAttribute('href', `/platform/observability/dlq?search=${pipe}`);
  });

  it('does not link an empty dead-letter count', () => {
    render(
      <QueueTable
        queues={[queue({ name: 'ex2-dev-a' }), dlqOf('ex2-dev-a', { depth: 0 })]}
        showDomain={false}
      />
    );
    expect(screen.queryByRole('link')).toBeNull();
  });
});

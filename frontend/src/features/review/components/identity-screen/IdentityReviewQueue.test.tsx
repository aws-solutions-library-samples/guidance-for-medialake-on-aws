/**
 * Tests for IdentityReviewQueue — the review list of the identity screen.
 *
 * Tabs carry the server's counts and report a pick; one filter picks a family or a kind;
 * each row is one review (kind, sides, score, retry, who holds it); "By person" files the
 * rows under people with a marked second appearance and groups that close; a failed read
 * does not look like an empty queue; without a scroll observer a button loads more.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { IdentityQueueCounts } from '../../api';
import type { IdentityProposalPayload, Review } from '../../types/review';
import { groupByPerson } from '../../utils/identity-screen';
import { IdentityReviewQueue, type IdentityReviewQueueProps } from './IdentityReviewQueue';

vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: () => true }),
}));

vi.mock('@/features/entities/api', () => ({
  useEntity: () => ({ data: undefined }),
}));

vi.mock('@/features/auth', () => ({
  useAuthUser: () => ({ id: 'me-1' }),
}));

vi.mock('@/shared/hooks/useUserLabels', () => ({
  useUserLabels: () => ({
    resolveUser: (id: string) => ({ 'u-2': 'Sam Lee', 'me-1': 'Quinn Reviewer' })[id] ?? id,
  }),
}));

vi.mock('@/shared/utils', () => ({
  getInitials: (name: string) =>
    name
      .split(' ')
      .map((part) => part[0])
      .join(''),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, values?: Record<string, unknown>) =>
      values ? `${key}(${Object.values(values).join(',')})` : key,
    i18n: { language: 'en' },
  }),
}));

vi.mock('@/shared/components/ui/primitives', async () => {
  const React = await import('react');
  const SegmentContext = React.createContext<{ value?: string; onChange?: (v: string) => void }>(
    {}
  );
  return {
    /* eslint-disable @typescript-eslint/no-explicit-any */
    Button: ({ children, onPress, isDisabled, ...rest }: any) => (
      <button
        disabled={isDisabled}
        onClick={onPress}
        aria-pressed={rest['aria-pressed']}
        aria-current={rest['aria-current']}
        aria-expanded={rest['aria-expanded']}
        aria-label={rest['aria-label']}
      >
        {children}
      </button>
    ),
    Badge: ({ children }: any) => <span data-testid="badge">{children}</span>,
    Input: ({ onChange, value, ...rest }: any) => (
      <input
        aria-label={rest['aria-label']}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
    ),
    SegmentedGroup: ({ children, value, onChange, ...rest }: any) => (
      <SegmentContext.Provider value={{ value, onChange }}>
        <div role="radiogroup" aria-label={rest['aria-label']}>
          {children}
        </div>
      </SegmentContext.Provider>
    ),
    Segment: ({ children, value }: any) => {
      const group = React.useContext(SegmentContext);
      return (
        <button
          role="radio"
          aria-checked={group.value === value}
          onClick={() => group.onChange?.(value)}
        >
          {children}
        </button>
      );
    },
    Select: ({ items, selectedKey, onSelectionChange, ...rest }: any) => (
      <label>
        {rest['aria-label']}
        <select value={selectedKey} onChange={(event) => onSelectionChange(event.target.value)}>
          {items.map((item: any) => (
            <option key={item.id} value={item.id}>
              {item.label}
            </option>
          ))}
        </select>
      </label>
    ),
    SelectItem: () => null,
    Skeleton: () => <div data-testid="skeleton" />,
    Surface: ({ children }: any) => <div>{children}</div>,
    Switch: ({ children, isSelected, onChange }: any) => (
      <label>
        <input
          type="checkbox"
          checked={isSelected}
          onChange={(event) => onChange(event.target.checked)}
        />
        {children}
      </label>
    ),
    /* eslint-enable @typescript-eslint/no-explicit-any */
  };
});

const COUNTS: IdentityQueueCounts = {
  mine: { voice: 1, face: 1, name: 1, evidence: 0 },
  unassigned: { voice: 3, face: 2, name: 1, evidence: 1 },
  open: { voice: 4, face: 3, name: 2, evidence: 2 },
  done: { voice: 5, face: 0, name: 0, evidence: 0 },
};

function ask(
  id: string,
  kind: IdentityProposalPayload['proposalKind'],
  subjects: IdentityProposalPayload['subjects'],
  extra: Partial<Review> = {},
  payload: Partial<IdentityProposalPayload> = {}
): Review {
  return {
    reviewId: id,
    mode: 'single',
    status: 'pending',
    purpose: 'identity.proposal',
    assignees: [],
    createdAt: new Date(Date.now() - 2 * 3_600_000).toISOString(),
    identityProposal: {
      proposalId: id,
      proposalKind: kind,
      subjects,
      evidence: [],
      allowedDecisions: ['dismiss'],
      score: 66.7,
      ...payload,
    },
    ...extra,
  } as Review;
}

const ADA = { role: 'a', entityId: 'p-ada', name: 'Ada Lovelace' };
const OMAR = { role: 'b', entityId: 'p-omar', name: 'Omar Haddad' };
const ITEMS: Review[] = [
  ask('r-1', 'name.variant', [ADA, OMAR], { assignees: ['me-1'] }),
  ask(
    'r-2',
    'face.match',
    [
      { role: 'a', clusterId: 'fc_154' },
      { role: 'b', entityId: 'p-grace', name: 'Grace Hopper' },
    ],
    { assignees: ['u-2'] },
    { applyError: 'ENTITY_MERGED', score: 90 }
  ),
  ask(
    'r-3',
    'voice.same_voice',
    [
      { role: 'a', clusterId: 'vs_1' },
      { role: 'b', clusterId: 'vs_2' },
    ],
    {},
    { score: null }
  ),
];

function renderQueue(overrides: Partial<IdentityReviewQueueProps> = {}) {
  const props: IdentityReviewQueueProps = {
    items: ITEMS,
    selectedId: 'r-1',
    onSelect: vi.fn(),
    tab: 'open',
    onTabChange: vi.fn(),
    counts: COUNTS,
    group: null,
    kind: null,
    onFilterChange: vi.fn(),
    search: '',
    onSearchChange: vi.fn(),
    groups: null,
    onGroupedChange: vi.fn(),
    isLoading: false,
    isError: false,
    hasNextPage: false,
    isFetchingNextPage: false,
    onLoadMore: vi.fn(),
    ...overrides,
  };
  render(<IdentityReviewQueue {...props} />);
  return props;
}

describe('IdentityReviewQueue', () => {
  it('shows each tab with its count, and the open total in the heading', () => {
    renderQueue();
    expect(screen.getByRole('heading')).toHaveTextContent('IDENTITY_SCREEN.QUEUE_OPEN(11)');
    const tabs = within(screen.getByRole('radiogroup')).getAllByRole('radio');
    expect(tabs.map((tab) => tab.textContent)).toEqual([
      'IDENTITY_SCREEN.TAB.MINE3',
      'IDENTITY_SCREEN.TAB.UNASSIGNED7',
      'IDENTITY_SCREEN.TAB.OPEN11',
      // Done is history, not a queue to work down: no count.
      'IDENTITY_SCREEN.TAB.DONE',
    ]);
    expect(tabs[2]).toHaveAttribute('aria-checked', 'true');
  });

  it('reports a picked tab', async () => {
    const props = renderQueue();
    await userEvent.click(screen.getByRole('radio', { name: /UNASSIGNED/ }));
    expect(props.onTabChange).toHaveBeenCalledWith('unassigned');
  });

  it('offers every family with its count and its kinds under it in one filter', async () => {
    const props = renderQueue();
    const select = screen.getByRole('combobox');
    const options = within(select)
      .getAllByRole('option')
      .map((option) => option.textContent);
    expect(options[0]).toBe('IDENTITY_SCREEN.FILTER_ALL (11)');
    expect(options).toContain('IDENTITY_SCREEN.GROUP.VOICE (4)');
    expect(options).toContain('IDENTITY_QUEUE.KIND.FACE_MATCH');
    await userEvent.selectOptions(select, 'kind:face.match');
    expect(props.onFilterChange).toHaveBeenLastCalledWith('face', 'face.match');
    await userEvent.selectOptions(select, 'group:name');
    expect(props.onFilterChange).toHaveBeenLastCalledWith('name', null);
    await userEvent.selectOptions(select, '__all');
    expect(props.onFilterChange).toHaveBeenLastCalledWith(null, null);
  });

  it('shows one review per row: kind, sides, score, age, retry and who holds it', () => {
    renderQueue();
    const rows = screen.getAllByRole('listitem');
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent('IDENTITY_QUEUE.KIND.NAME_VARIANT');
    expect(rows[0]).toHaveTextContent('Ada Lovelace ↔ Omar Haddad');
    expect(rows[0]).toHaveTextContent('66.7');
    expect(rows[0]).toHaveTextContent('2h');
    // Your own review: the label says "You", the chip shows your own initials.
    expect(
      within(rows[0] as HTMLElement).getByRole('img', {
        name: 'IDENTITY_SCREEN.ASSIGNED_TO(IDENTITY_SCREEN.YOU)',
      })
    ).toHaveTextContent(/^QR$/);
    expect(within(rows[0] as HTMLElement).getByRole('button')).toHaveAttribute(
      'aria-current',
      'true'
    );

    expect(rows[1]).toHaveTextContent('IDENTITY_QUEUE.FACE_CLUSTER_LABEL(154) ↔ Grace Hopper');
    expect(within(rows[1] as HTMLElement).getByTestId('badge')).toHaveTextContent(
      'IDENTITY_SCREEN.RETRY'
    );
    expect(
      within(rows[1] as HTMLElement).getByRole('img', {
        name: 'IDENTITY_SCREEN.ASSIGNED_TO(Sam Lee)',
      })
    ).toBeInTheDocument();
    // No score is a dash, not a zero.
    expect(rows[2]).toHaveTextContent('—');
  });

  it('shows a closed review with its status in the done tab', () => {
    renderQueue({
      tab: 'done',
      items: [ask('r-9', 'name.variant', [ADA, OMAR], { status: 'rejected' })],
    });
    expect(screen.getByTestId('badge')).toHaveTextContent('STATUS.REJECTED');
  });

  it('reports a picked row', async () => {
    const props = renderQueue();
    await userEvent.click(screen.getByText('Ada Lovelace'));
    expect(props.onSelect).toHaveBeenCalledWith('r-1');
  });

  it('switches to grouping by person', async () => {
    const props = renderQueue();
    await userEvent.click(screen.getByRole('checkbox'));
    expect(props.onGroupedChange).toHaveBeenCalledWith(true);
  });

  it('files rows under people, marks a second appearance, and closes a group', async () => {
    const items = [
      ...ITEMS,
      ask('r-4', 'voice.name_conflict', [
        { role: 'a', clusterId: 'vs_3' },
        { ...ADA, role: 'b' },
      ]),
    ];
    renderQueue({ items, groups: groupByPerson(items) });
    const groupButtons = screen.getAllByRole('button', { expanded: true });
    // Busiest first; a tie keeps the order people first appear in the list.
    expect(groupButtons.map((b) => b.textContent)).toEqual([
      'Ada Lovelace2',
      'Omar Haddad1',
      'Grace Hopper1',
      'IDENTITY_SCREEN.UNNAMED_GROUP1',
    ]);
    // Under Ada, a row names the other side.
    expect(
      screen.getAllByText('IDENTITY_SCREEN.WITH', { exact: false })[0]?.parentElement
    ).toHaveTextContent('Omar Haddad');
    // Under Omar, the same review is marked as filed under Ada, and is not the current row.
    const also = screen.getByText('IDENTITY_SCREEN.ALSO_UNDER', { exact: false });
    expect(also).toHaveTextContent('Ada Lovelace');
    expect(also.closest('button')).not.toHaveAttribute('aria-current');

    await userEvent.click(screen.getByRole('button', { name: /Grace Hopper1/ }));
    expect(screen.getByRole('button', { name: /Grace Hopper1/ })).toHaveAttribute(
      'aria-expanded',
      'false'
    );
    // Grace's one row is hidden; Ada's two, Omar's one and the unnamed one remain.
    expect(screen.getAllByRole('listitem')).toHaveLength(4);
    expect(screen.queryByText('Grace Hopper', { selector: 'li *' })).not.toBeInTheDocument();
  });

  it('opens a search field that reports what is typed', async () => {
    const props = renderQueue();
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY_SCREEN.SEARCH' }));
    await userEvent.type(screen.getByRole('textbox', { name: 'IDENTITY_SCREEN.SEARCH' }), 'A');
    expect(props.onSearchChange).toHaveBeenLastCalledWith('A');
  });

  it('loads the next page when the end of the list scrolls into view', () => {
    type Fire = (entries: Array<{ isIntersecting: boolean }>) => void;
    let fire: Fire | null = null;
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        constructor(callback: Fire) {
          fire = callback;
        }
        observe() {}
        disconnect() {}
      }
    );
    try {
      const props = renderQueue({ hasNextPage: true });
      expect(screen.queryByRole('button', { name: 'PAGE.LOAD_MORE' })).not.toBeInTheDocument();
      (fire as Fire | null)?.([{ isIntersecting: true }]);
      expect(props.onLoadMore).toHaveBeenCalledTimes(1);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('says how many of the tab are shown, and loads more with a button when it cannot watch the scroll', async () => {
    vi.stubGlobal('IntersectionObserver', undefined);
    try {
      const props = renderQueue({ hasNextPage: true });
      expect(screen.getByText('IDENTITY_SCREEN.SHOWN(3,11)')).toBeInTheDocument();
      await userEvent.click(screen.getByRole('button', { name: 'PAGE.LOAD_MORE' }));
      expect(props.onLoadMore).toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('shows no total once a kind narrows below what the counts know', () => {
    renderQueue({ kind: 'face.match', group: 'face' });
    expect(screen.queryByText(/IDENTITY_SCREEN.SHOWN/)).not.toBeInTheDocument();
  });

  it('does not show a failed read as an empty queue', () => {
    renderQueue({ items: [], isError: true });
    expect(screen.getByRole('alert')).toHaveTextContent('PAGE.LOAD_FAILED');
  });

  it('says so when no review matches', () => {
    renderQueue({ items: [] });
    expect(screen.getByRole('status')).toHaveTextContent('IDENTITY_QUEUE.EMPTY');
  });
});

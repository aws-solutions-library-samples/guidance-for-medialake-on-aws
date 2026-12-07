/**
 * The relationship region: the sentence, and the threshold that keeps it.
 *
 * Two properties matter most here and neither is about the grid's own features
 * (those are `DataGrid`'s tests):
 *
 * 1. **The sentence survives both shapes.** "Crewed By to Mika Sandoval" is the
 *    readable form of an edge, and the switch to a grid must not trade it away.
 * 2. **The switch happens at the threshold, not before.** A grid at four rows is
 *    worse than a list at four rows.
 *
 * Plus the grammar: an INCOMING edge names its source and reads "from". Getting
 * that backwards reverses the meaning of every row, silently.
 */

import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseEntityNameMap = vi.fn();

vi.mock('../../api/relationshipPages', () => ({
  useEntityNameMap: (enabled: boolean) => mockUseEntityNameMap(enabled),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

/**
 * The router's `Link`, with `params` INTERPOLATED into `to`.
 *
 * The region renders outside a router here, so the real `Link` throws on
 * `useRouterState`. Interpolating rather than echoing `to` is what lets an assertion
 * distinguish `/metadata/entities/entity-target` from the raw `$entityId` pattern, which
 * goes nowhere — the counterpart cell's whole point is the destination.
 */
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    to,
    params,
    children,
    ...rest
  }: {
    to: string;
    params?: Record<string, string>;
    children: React.ReactNode;
  }) => (
    <a
      href={Object.entries(params ?? {}).reduce(
        (path, [key, value]) => path.replace(`$${key}`, String(value)),
        to
      )}
      {...rest}
    >
      {children}
    </a>
  ),
}));

import { RelationshipsRegion } from '../RelationshipsRegion';
import { GRID_THRESHOLD, toRelationshipRows } from '../relationship-region-model';
import type { EntityRelationship, RelationshipTypeOption } from '../../api';

const SUBJECT = 'entity-subject';

function edge(overrides: Partial<EntityRelationship> = {}): EntityRelationship {
  return {
    relationshipId: `rel-${Math.random().toString(36).slice(2, 8)}`,
    relationshipType: 'crewedBy',
    sourceId: SUBJECT,
    targetId: 'entity-crew-1',
    sourceType: 'entity',
    targetType: 'entity',
    direction: 'outgoing',
    ...overrides,
  };
}

const TYPES = new Map<string, RelationshipTypeOption>([
  ['crewedBy', { id: 'crewedBy', displayName: 'Crewed By' } as RelationshipTypeOption],
]);

const NAMES = new Map([
  ['entity-crew-1', { name: 'Mika Sandoval' }],
  [SUBJECT, { name: 'Act I — Descent' }],
]);

function renderRegion(
  relationships: EntityRelationship[],
  props: Partial<Parameters<typeof RelationshipsRegion>[0]> = {}
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <RelationshipsRegion
        relationships={relationships}
        typesById={TYPES}
        canLink
        isLoading={false}
        truncated={false}
        hasAssetRow={false}
        isUnlinkPending={false}
        onUnlink={vi.fn()}
        onLink={vi.fn()}
        {...props}
      />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  /*
    The mock HONOURS `enabled`, because a mock that ignored it is what hid a bug from
    this file: the region gated the name map on grid mode, the short list got an empty
    map, and every counterpart in it rendered as a raw id on a deployed page. This test
    stayed green throughout — it was handed names the region never actually received.
    Returning an empty map when disabled makes the gate observable here.
  */
  mockUseEntityNameMap.mockImplementation((enabled: boolean) => ({
    names: enabled ? NAMES : new Map(),
    isLoading: false,
    truncated: false,
  }));
});

describe('RelationshipsRegion', () => {
  it('renders the spelled-out list at or below the threshold', () => {
    renderRegion([edge(), edge(), edge()]);
    expect(screen.getByTestId('relationship-list')).toBeInTheDocument();
    expect(screen.queryByTestId('relationship-grid')).not.toBeInTheDocument();
    expect(screen.getAllByText('Crewed By')).toHaveLength(3);
    expect(screen.getAllByText('RELATIONSHIPS.TO:Mika Sandoval')).toHaveLength(3);
  });

  it('stays a list at exactly the threshold', () => {
    renderRegion(Array.from({ length: GRID_THRESHOLD }, () => edge()));
    expect(screen.getByTestId('relationship-list')).toBeInTheDocument();
    expect(screen.queryByTestId('relationship-grid')).not.toBeInTheDocument();
  });

  it('becomes a grid one edge past the threshold, KEEPING the sentence', () => {
    renderRegion(Array.from({ length: GRID_THRESHOLD + 1 }, () => edge()));
    expect(screen.getByTestId('relationship-grid')).toBeInTheDocument();
    expect(screen.queryByTestId('relationship-list')).not.toBeInTheDocument();
    // The whole point of the switch: capability gained, readability kept.
    expect(screen.getAllByText('Crewed By').length).toBeGreaterThan(0);
    expect(screen.getAllByText('RELATIONSHIPS.TO:Mika Sandoval').length).toBeGreaterThan(0);
  });

  /**
   * The grid's counterpart column is a way OUT of the table.
   *
   * It used to be inert text, which made the table a dead end: a reader looking at an
   * interview's twelve edges could see that a person participates and had no way to reach
   * them. The row already carries `counterpartId`, so nothing new is fetched.
   */
  it('links the counterpart cell to the entity page in the grid', () => {
    renderRegion(Array.from({ length: GRID_THRESHOLD + 1 }, () => edge()));
    const links = screen
      .getAllByRole('link')
      .filter((link) => link.getAttribute('href')?.startsWith('/metadata/entities/'));
    expect(links.length).toBeGreaterThan(0);
    // Interpolated, not the raw `$entityId` pattern — a link to the pattern goes nowhere.
    expect(links[0]).toHaveAttribute('href', '/metadata/entities/entity-crew-1');
    expect(links[0]).toHaveTextContent('Mika Sandoval');
  });

  it('sends an ASSET counterpart to the asset route instead', () => {
    renderRegion(
      Array.from({ length: GRID_THRESHOLD + 1 }, () =>
        edge({ targetId: 'ast-9', targetType: 'asset' })
      )
    );
    const links = screen
      .getAllByRole('link')
      .filter((link) => link.getAttribute('href')?.startsWith('/assets/'));
    expect(links.length).toBeGreaterThan(0);
    expect(links[0]).toHaveAttribute('href', '/assets/ast-9');
  });

  it('resolves names for the LIST too, not just the grid', () => {
    /*
      The regression, at the level where it was visible. A relationship carries only
      `sourceId` / `targetId`, so the list has nothing to name counterparts from either —
      gating the map on grid mode left the common case printing ids.
    */
    renderRegion([edge()]);
    expect(mockUseEntityNameMap).toHaveBeenCalledWith(true);
    expect(screen.getByText('RELATIONSHIPS.TO:Mika Sandoval')).toBeInTheDocument();
    // The id must not appear anywhere in the rendered list.
    expect(screen.queryByText(/entity-/)).not.toBeInTheDocument();
  });

  it('reads no name map for an entity with no edges at all', () => {
    renderRegion([]);
    expect(mockUseEntityNameMap).toHaveBeenCalledWith(false);
  });

  it('keeps Add Relationship available in both shapes', () => {
    renderRegion([edge()]);
    expect(screen.getByText('RELATIONSHIPS.ADD')).toBeInTheDocument();

    renderRegion(Array.from({ length: GRID_THRESHOLD + 1 }, () => edge()));
    expect(screen.getAllByText('RELATIONSHIPS.ADD').length).toBeGreaterThan(0);
  });

  it('hides Add Relationship without permission', () => {
    renderRegion([edge()], { canLink: false });
    expect(screen.queryByText('RELATIONSHIPS.ADD')).not.toBeInTheDocument();
  });

  it('says so when the cursor walk was capped', () => {
    renderRegion([edge()], { truncated: true });
    expect(screen.getByTestId('relationship-truncated')).toBeInTheDocument();
  });

  it('retitles itself when asset edges are shown separately', () => {
    renderRegion([edge()], { hasAssetRow: true });
    expect(screen.getByText('RELATIONSHIPS.RELATED_ENTITIES')).toBeInTheDocument();

    renderRegion([edge()], { hasAssetRow: false });
    expect(screen.getAllByText('RELATIONSHIPS.TITLE').length).toBeGreaterThan(0);
  });

  it('renders the empty state with nothing to show', () => {
    renderRegion([]);
    expect(screen.getByText('RELATIONSHIPS.EMPTY')).toBeInTheDocument();
  });
});

describe('toRelationshipRows', () => {
  it('names the TARGET and reads "to" for an outgoing edge', () => {
    const [row] = toRelationshipRows([edge()], TYPES, NAMES, true);
    expect(row.direction).toBe('to');
    expect(row.counterpartName).toBe('Mika Sandoval');
    expect(row.canUnlink).toBe(true);
  });

  it('names the SOURCE and reads "from" for an incoming edge', () => {
    const incoming = edge({
      direction: 'incoming',
      sourceId: 'entity-crew-1',
      targetId: SUBJECT,
    });
    const [row] = toRelationshipRows([incoming], TYPES, NAMES, true);
    expect(row.direction).toBe('from');
    expect(row.counterpartName).toBe('Mika Sandoval');
    // An incoming edge is owned by the other end.
    expect(row.canUnlink).toBe(false);
  });

  it('falls back to the counterpart id when the name is unknown', () => {
    const [row] = toRelationshipRows([edge({ targetId: 'entity-ghost' })], TYPES, new Map(), true);
    expect(row.counterpartName).toBe('entity-ghost');
  });

  it('never offers unlink without the permission', () => {
    const [row] = toRelationshipRows([edge()], TYPES, NAMES, false);
    expect(row.canUnlink).toBe(false);
  });
});

describe('linked entity status', () => {
  const display = (status: string | null | undefined, name?: string) => ({ name, status });

  it('reads the status of the far end: target for outgoing, source for incoming', () => {
    const outgoing = edge({ targetDisplay: display('trashed'), sourceDisplay: display('gone') });
    const incoming = edge({
      direction: 'incoming',
      sourceId: 'entity-crew-1',
      targetId: SUBJECT,
      sourceDisplay: display('gone'),
      targetDisplay: display('trashed'),
    });
    const [a, b] = toRelationshipRows([outgoing, incoming], TYPES, NAMES, true);
    expect(a.counterpartStatus).toBe('trashed');
    expect(b.counterpartStatus).toBe('gone');
  });

  it('treats a missing display, a missing status or an unknown one as active', () => {
    const rows = toRelationshipRows(
      [
        edge(),
        edge({ targetDisplay: display(undefined) }),
        edge({ targetDisplay: display(null) }),
        edge({ targetDisplay: display('archived') }),
      ],
      TYPES,
      NAMES,
      true
    );
    expect(rows.map((r) => r.counterpartStatus)).toEqual(['active', 'active', 'active', 'active']);
  });

  it('prefers the name the API sent, then the name map, then the id', () => {
    const [named, mapped, bare] = toRelationshipRows(
      [
        edge({ targetDisplay: display('active', 'Mika S.') }),
        edge({ targetDisplay: display('active', '  ') }),
        edge({ targetId: 'entity-ghost' }),
      ],
      TYPES,
      NAMES,
      true
    );
    expect(named.counterpartName).toBe('Mika S.');
    expect(mapped.counterpartName).toBe('Mika Sandoval');
    expect(bare.counterpartName).toBe('entity-ghost');
  });

  it('never marks an asset counterpart, whatever the display says', () => {
    const [row] = toRelationshipRows(
      [edge({ targetType: 'asset', targetDisplay: display('gone') })],
      TYPES,
      NAMES,
      true
    );
    expect(row.counterpartStatus).toBe('active');
  });

  it('shows "In trash" beside a trashed counterpart that still links', () => {
    renderRegion([edge({ relationshipId: 'r-t', targetDisplay: display('trashed') })]);
    expect(screen.getByTestId('linked-status-badge')).toHaveTextContent('RELATIONSHIPS.IN_TRASH');
    expect(screen.getByTestId('linked-status-badge')).toHaveAttribute('data-status', 'trashed');
  });

  it('shows a gone counterpart without a link to it, in the list and the grid', () => {
    renderRegion([edge({ relationshipId: 'r-g', targetDisplay: display('gone') })]);
    expect(screen.getByTestId('linked-status-badge')).toHaveTextContent('RELATIONSHIPS.GONE');

    const many = Array.from({ length: GRID_THRESHOLD + 1 }, (_, i) =>
      edge({
        relationshipId: `g-${i}`,
        targetId: `entity-${i}`,
        targetDisplay: i === 0 ? display('gone', 'Old Name') : undefined,
      })
    );
    renderRegion(many);
    const gone = screen.getByTestId('relationship-counterpart-g-0');
    expect(gone.tagName).toBe('SPAN');
    expect(gone).toHaveAttribute('data-status', 'gone');
    expect(gone).toHaveTextContent('Old Name');
  });

  it('shows nothing extra for active links', () => {
    renderRegion([edge({ targetDisplay: display('active') }), edge()]);
    expect(screen.queryByTestId('linked-status-badge')).toBeNull();
  });
});

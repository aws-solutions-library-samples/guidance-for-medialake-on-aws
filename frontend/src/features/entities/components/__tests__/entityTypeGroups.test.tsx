import { type ComponentProps } from 'react';
import { render, screen, within } from '@testing-library/react';
import type { PressEvent } from 'react-aria';
import type { CardSelectionController } from '@/shared/components/cards/grid/useRangeSelection';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Entity } from '../../types';

const mocks = vi.hoisted(() => ({
  query: vi.fn(),
  inView: true,
}));

vi.mock('@/shared/components/cards/context/CardConfigContext', () => ({
  useCardConfig: () => ({ size: 'medium' }),
}));

vi.mock('@/shared/components/cards/grid/useGridColumns', () => ({
  useGridColumns: () => ({ columnCount: 3, columnWidth: 240, containerWidth: 800 }),
}));

vi.mock('../../api', () => ({
  ENTITY_GROUP_PAGE_SIZE: 25,
  useInfiniteEntitiesByType: (options: unknown) => mocks.query(options),
}));

vi.mock('../../view-renderer/useInView', () => ({
  IN_VIEW_ROOT_MARGIN: '200px',
  useInView: () => ({ ref: vi.fn(), inView: mocks.inView }),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

import { EntityTypeGroups, type EntityTypeGroupDefinition } from '../EntityTypeGroups';
import {
  duplicateNameEntityIds,
  groupEntitiesByType,
  normalizeEntityName,
} from '../../model/entityGroups';

function entity(id: string, entityTypeId: string, name = id): Entity {
  return {
    id,
    entityTypeId,
    name,
    metadata: {},
    status: 'active',
    assetCount: 0,
    relationshipCount: 0,
    createdAt: '2026-01-01T00:00:00Z',
    createdBy: 'user-1',
    updatedAt: '2026-01-01T00:00:00Z',
    updatedBy: 'user-1',
  } as Entity;
}

const LABELS: Record<string, string> = { person: 'Person', location: 'Location', story: 'Story' };
const labelFor = (slug: string) => LABELS[slug] ?? slug;
let entitiesByType = new Map<string, Entity[]>();
let queryOverrides = new Map<string, Record<string, unknown>>();

function definitions(entities: Entity[]): EntityTypeGroupDefinition[] {
  const slugs = [...new Set(entities.map((item) => item.entityTypeId))];
  return slugs.map((slug) => ({
    slug,
    label: labelFor(slug),
    count: entities.filter((item) => item.entityTypeId === slug).length,
  }));
}

function groupedProps(
  entities: Entity[],
  extra: Partial<ComponentProps<typeof EntityTypeGroups>> = {}
): ComponentProps<typeof EntityTypeGroups> {
  entitiesByType = new Map(
    [...new Set(entities.map((item) => item.entityTypeId))].map((slug) => [
      slug,
      entities.filter((item) => item.entityTypeId === slug),
    ])
  );
  return {
    tenantId: 'tenant-1',
    groups: definitions(entities),
    renderCard: (item) => <div data-testid={`card-${item.id}`}>{item.name}</div>,
    ...extra,
  };
}

beforeEach(() => {
  mocks.inView = true;
  queryOverrides = new Map();
  mocks.query.mockImplementation((options: { type: string; enabled: boolean }) => {
    const override = queryOverrides.get(options.type) ?? {};
    return {
      data: options.enabled
        ? { pages: [{ entities: entitiesByType.get(options.type) ?? [], nextCursor: null }] }
        : undefined,
      isLoading: false,
      isError: false,
      hasNextPage: false,
      isFetchingNextPage: false,
      refetch: vi.fn(),
      fetchNextPage: vi.fn(),
      ...override,
    };
  });
});

afterEach(() => vi.unstubAllGlobals());

describe('groupEntitiesByType', () => {
  it('orders groups alphabetically by label, and keeps the caller order within each', () => {
    const groups = groupEntitiesByType(
      [
        entity('e-1', 'story'),
        entity('e-2', 'person'),
        entity('e-3', 'location'),
        entity('e-4', 'person'),
      ],
      labelFor
    );

    expect(groups.map((g) => g.label)).toEqual(['Location', 'Person', 'Story']);
    expect(groups[1].entities.map((e) => e.id)).toEqual(['e-2', 'e-4']);
  });

  it('breaks label ties by slug so the order is deterministic', () => {
    const groups = groupEntitiesByType(
      [entity('e-1', 'zed'), entity('e-2', 'abc')],
      () => 'Same Label'
    );
    expect(groups.map((g) => g.slug)).toEqual(['abc', 'zed']);
  });

  it('yields no groups for no entities', () => {
    expect(groupEntitiesByType([], labelFor)).toEqual([]);
  });
});

describe('duplicateNameEntityIds', () => {
  it('normalizes Unicode width, surrounding space, and case within one type', () => {
    expect(normalizeEntityName('  Ａda  ')).toBe('ada');
    const ids = duplicateNameEntityIds([
      entity('e-1', 'person', 'Ａda'),
      entity('e-2', 'person', ' ada '),
      entity('e-3', 'location', 'Ada'),
    ]);
    expect([...ids].sort()).toEqual(['e-1', 'e-2']);
  });

  it('excludes merged records and blank canonical names', () => {
    const merged = { ...entity('e-2', 'person', 'Ada'), lifecycleState: 'merged' as const };
    expect(
      duplicateNameEntityIds([entity('e-1', 'person', 'Ada'), merged, entity('e-3', 'person', ' ')])
    ).toEqual(new Set());
  });
});

describe('EntityTypeGroups', () => {
  it('renders catalog-ordered sections with facet totals and independently loaded cards', () => {
    const people = [entity('e-1', 'person'), entity('e-2', 'person')];
    const location = entity('e-3', 'location');
    const props = groupedProps([...people, location], {
      groups: [
        { slug: 'location', label: 'Location', count: 9 },
        { slug: 'person', label: 'Person', count: 20 },
      ],
    });
    render(<EntityTypeGroups {...props} />);

    const toggles = screen.getAllByTestId(/^entity-group-toggle-/);
    expect(toggles.map((toggle) => toggle.textContent)).toEqual([
      expect.stringContaining('Location'),
      expect.stringContaining('Person'),
    ]);
    expect(screen.getByTestId('entity-group-toggle-location')).toHaveTextContent('9');
    expect(screen.getByTestId('entity-group-toggle-person')).toHaveTextContent('20');
    expect(
      within(screen.getByRole('list', { name: 'Person' })).getByTestId('card-e-1')
    ).toBeInTheDocument();
  });

  it('collapses a section so cards and paging leave the tree, then reuses its rows', async () => {
    const props = groupedProps([entity('e-1', 'person'), entity('e-3', 'location')]);
    render(<EntityTypeGroups {...props} />);
    const toggle = screen.getByTestId('entity-group-toggle-person');

    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('card-e-1')).not.toBeInTheDocument();
    expect(screen.getByTestId('card-e-3')).toBeInTheDocument();
    expect(mocks.query).toHaveBeenLastCalledWith(expect.objectContaining({ type: 'location' }));

    await userEvent.click(toggle);
    expect(screen.getByTestId('card-e-1')).toBeInTheDocument();
  });

  it('budgets 25 for each of the first two groups, or 50 for the sole group', () => {
    const multi = groupedProps([
      entity('person-1', 'person'),
      entity('location-1', 'location'),
      entity('story-1', 'story'),
    ]);
    const rendered = render(<EntityTypeGroups {...multi} />);
    expect(mocks.query).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'person', initialPageSize: 25 })
    );
    expect(mocks.query).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'location', initialPageSize: 25 })
    );

    rendered.unmount();
    mocks.query.mockClear();
    const sole = groupedProps([entity('person-1', 'person')]);
    render(<EntityTypeGroups {...sole} />);
    expect(mocks.query).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'person', initialPageSize: 50 })
    );
  });

  it('renders appended query pages without an explicit disclosure step', () => {
    const first = Array.from({ length: 25 }, (_, index) => entity(`e-${index + 1}`, 'person'));
    const props = groupedProps(first, {
      groups: [{ slug: 'person', label: 'Person', count: 26 }],
    });
    const rendered = render(<EntityTypeGroups {...props} />);
    expect(screen.getAllByTestId(/^card-e-/)).toHaveLength(25);

    queryOverrides.set('person', {
      data: {
        pages: [
          { entities: first, nextCursor: 'next' },
          { entities: [entity('e-26', 'person')], nextCursor: null },
        ],
      },
    });
    rendered.rerender(<EntityTypeGroups {...props} />);
    expect(screen.getAllByTestId(/^card-e-/)).toHaveLength(26);
    expect(screen.queryByTestId('entity-group-show-more-person')).not.toBeInTheDocument();
  });

  it('defers later groups until their section approaches the app viewport', () => {
    mocks.inView = false;
    const props = groupedProps([
      entity('person-1', 'person'),
      entity('location-1', 'location'),
      entity('story-1', 'story'),
    ]);
    const rendered = render(<EntityTypeGroups {...props} />);

    expect(mocks.query).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'person', enabled: true })
    );
    expect(mocks.query).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'location', enabled: true })
    );
    expect(mocks.query).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'story', enabled: false })
    );

    mocks.inView = true;
    rendered.rerender(<EntityTypeGroups {...props} />);
    expect(mocks.query).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: 'story', enabled: true })
    );
  });

  it('shows only the fetching group loader', () => {
    queryOverrides.set('person', { isFetchingNextPage: true, hasNextPage: true });
    const props = groupedProps([entity('e-1', 'person'), entity('e-2', 'location')]);
    render(<EntityTypeGroups {...props} />);
    expect(screen.getByTestId('entity-group-next-loader-person')).toBeInTheDocument();
    expect(screen.queryByTestId('entity-group-next-loader-location')).not.toBeInTheDocument();
  });

  it('renders no loader when every group is idle', () => {
    const props = groupedProps([entity('e-1', 'person')]);
    render(<EntityTypeGroups {...props} />);
    expect(screen.queryByTestId(/entity-group-.*loader/)).not.toBeInTheDocument();
  });

  it('renders an author-controlled label as text, never as markup', () => {
    const hostile = '<img src=x onerror="window.__pwned=true">People';
    const props = groupedProps([entity('e-1', 'person')], {
      groups: [{ slug: 'person', label: hostile, count: 1 }],
    });
    const { container } = render(<EntityTypeGroups {...props} />);
    expect(screen.getByText(hostile, { exact: false })).toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
  });
});

describe('grouped range-selection universe', () => {
  it('orders only rendered cards from expanded groups', async () => {
    const handlePress = vi.fn(() => true);
    const selectionController: CardSelectionController<Entity> = { handlePress };
    const people = Array.from({ length: 26 }, (_, index) =>
      entity(`person-${index + 1}`, 'person')
    );
    const location = entity('location-1', 'location');
    const props = groupedProps([...people, location], {
      selectionController,
      renderCard: (item, onPress) => (
        <button
          type="button"
          data-testid={`select-${item.id}`}
          onClick={() => onPress({ shiftKey: true, metaKey: false, ctrlKey: false } as PressEvent)}
        >
          {item.name}
        </button>
      ),
    });

    render(<EntityTypeGroups {...props} />);
    await userEvent.click(screen.getByTestId('entity-group-toggle-location'));
    await userEvent.click(screen.getByTestId('select-person-26'));

    expect(handlePress).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'person-26' }),
      expect.objectContaining({ shiftKey: true }),
      people.map((item) => item.id)
    );
  });
});

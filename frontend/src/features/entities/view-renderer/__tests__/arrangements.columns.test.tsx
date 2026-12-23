/**
 * Column presets, the third zone and wider spans, RENDERED: the grid each region draws, the
 * zone each section lands in, the rail arrangement's content grid, and the collapse of a
 * column nothing visible is left in.
 *
 * `layoutColumns.test.ts` pins the pure model; this pins what the model becomes in the DOM.
 */

import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();
vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<typeof import('@/shared/api')>('@/shared/api');
  return {
    ...actual,
    api: { get: (...args: unknown[]) => mockGet(...args), post: vi.fn(), patch: vi.fn() },
  };
});
vi.mock('../../components/LegacyEntityDetail', () => ({
  LegacyEntityDetail: () => <div data-testid="legacy-fallback" />,
}));

import { EntityViewRoute } from '../EntityViewRoute';
import {
  ENTITY_ID,
  ENTITY_PAYLOAD,
  body,
  envelope,
  installDriveableObserver,
  intersect,
  resolved,
  summary,
} from './viewFixtures';
import type { ViewDefinitionBody, ViewSectionDefinition } from '../types';

function route(definition: ViewDefinitionBody) {
  mockGet.mockImplementation((url: string) => {
    if (url.startsWith('entity-views/resolve')) {
      return Promise.resolve(envelope(resolved(definition)));
    }
    if (url.endsWith('/context-summary')) return Promise.resolve(summary());
    return Promise.resolve(ENTITY_PAYLOAD);
  });
}

function renderRoute() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  return render(
    <QueryClientProvider client={client}>
      <EntityViewRoute entityId={ENTITY_ID} />
    </QueryClientProvider>
  );
}

const awaitRenderer = () =>
  waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());

/** Deferred sections mount when they scroll in; the harness reveals them all. */
async function revealAll() {
  await waitFor(() => {
    for (const node of document.querySelectorAll('[data-testid^="view-section-skeleton-"]')) {
      intersect(node as Element);
    }
    expect(document.querySelector('[data-testid^="view-section-skeleton-"]')).toBeNull();
  });
}

const help = (id: string, placement: Record<string, unknown>): ViewSectionDefinition => ({
  id,
  component: 'help-block',
  label: id,
  helpText: { body: id },
  placement: placement as ViewSectionDefinition['placement'],
});

beforeEach(() => {
  vi.clearAllMocks();
  installDriveableObserver();
});

async function draw(definition: ViewDefinitionBody) {
  route(definition);
  renderRoute();
  await awaitRenderer();
  await revealAll();
}

const grids = () => Array.from(document.querySelectorAll('[data-testid="view-zone-grid"]'));
const inside = (zone: string, section: string) =>
  expect(document.querySelector(`[data-testid="view-zone-${zone}"]`)).toContainElement(
    screen.getByTestId(`view-section-${section}`)
  );

describe('stacked: the presets', () => {
  const three = (columns: ViewDefinitionBody['columns'], extra: Partial<ViewDefinitionBody> = {}) =>
    body({
      arrangement: 'stacked',
      columns,
      sections: [help('s1', { zone: 'a' }), help('s2', { zone: 'b' }), help('s3', { zone: 'c' })],
      ...extra,
    });

  it('draws three equal columns for `three`', async () => {
    await draw(three('three'));
    expect(grids()).toHaveLength(1);
    expect(grids()[0]).toHaveClass('@min-[1024px]:grid-cols-3');
    inside('a', 's1');
    inside('b', 's2');
    inside('c', 's3');
  });

  it('draws 2:1 and 1:2 templates for the wide presets', async () => {
    await draw(three('wide-left'));
    expect(grids()[0]).toHaveClass('@min-[1024px]:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]');
  });

  it('draws 1:2 for wide-right', async () => {
    await draw(three('wide-right'));
    expect(grids()[0]).toHaveClass('@min-[1024px]:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]');
  });

  it('puts zone c in zone b under two columns, in authored order', async () => {
    await draw(three('two'));
    inside('b', 's2');
    inside('b', 's3');
    expect(document.querySelector('[data-testid="view-zone-c"]')).toBeNull();
  });

  it('draws one full-width container under `one`', async () => {
    await draw(three('one'));
    expect(grids()).toHaveLength(0);
    const full = document.querySelector('[data-testid="view-zone-full"]');
    for (const id of ['s1', 's2', 's3']) {
      expect(full).toContainElement(screen.getByTestId(`view-section-${id}`));
    }
  });

  it('defaults to two columns when the body states no preset', async () => {
    await draw(three(undefined));
    expect(grids()[0]).toHaveClass('@min-[1024px]:grid-cols-2');
    expect(grids()[0]).not.toHaveClass('@min-[1024px]:grid-cols-3');
  });

  it('lets a group carry its own preset, independent of the page', async () => {
    await draw(
      body({
        arrangement: 'stacked',
        columns: 'one',
        groups: [
          { id: 'g1', label: 'One', columns: 'three' },
          { id: 'g2', label: 'Two' },
        ],
        sections: [
          help('a1', { group: 'g1', zone: 'a' }),
          help('a2', { group: 'g1', zone: 'c' }),
          help('b1', { group: 'g2', zone: 'a' }),
          help('b2', { group: 'g2', zone: 'b' }),
        ],
      })
    );
    const first = screen
      .getByTestId('view-group-g1')
      .querySelector('[data-testid="view-zone-grid"]');
    const second = screen
      .getByTestId('view-group-g2')
      .querySelector('[data-testid="view-zone-grid"]');
    expect(first).toHaveAttribute('data-columns', 'three');
    expect(second).toHaveAttribute('data-columns', 'two');
  });
});

describe('stacked: spans', () => {
  it('draws a span-2 section at its start column with the free zone beside it', async () => {
    await draw(
      body({
        arrangement: 'stacked',
        columns: 'three',
        sections: [
          help('wide', { zone: 'b', span: 2 }),
          help('free', { zone: 'a' }),
          help('below', { zone: 'b' }),
        ],
      })
    );
    const spanning = document.querySelector('[data-testid="view-zone-span-section"]');
    expect(spanning).toHaveClass('@min-[1024px]:col-span-2', '@min-[1024px]:col-start-2');
    expect(spanning).toContainElement(screen.getByTestId('view-section-wide'));
    inside('a', 'free');
    expect(grids()).toHaveLength(2);
    // The spanned zone's next section starts a new row below.
    expect(grids()[1]).toContainElement(screen.getByTestId('view-section-below'));
  });

  it('puts a free column on the left first in the DOM, for reading order', async () => {
    await draw(
      body({
        arrangement: 'stacked',
        columns: 'three',
        sections: [help('wide', { zone: 'b', span: 2 }), help('free', { zone: 'a' })],
      })
    );
    const row = grids()[0];
    const order = Array.from(row.querySelectorAll('[data-testid^="view-section-"]')).map((node) =>
      node.getAttribute('data-testid')
    );
    expect(order).toEqual(['view-section-free', 'view-section-wide']);
  });

  it('lets the spanning section take the whole row when its free column is empty', async () => {
    await draw(
      body({
        arrangement: 'stacked',
        columns: 'three',
        sections: [help('wide', { zone: 'a', span: 2 })],
      })
    );
    expect(grids()[0]).toHaveAttribute('data-zone-collapsed', 'true');
    expect(grids()[0]).not.toHaveClass('@min-[1024px]:grid-cols-3');
  });

  it('draws span 3 under three columns as a full-width row', async () => {
    await draw(
      body({
        arrangement: 'stacked',
        columns: 'three',
        sections: [help('all', { span: 3 })],
      })
    );
    expect(document.querySelector('[data-testid="view-zone-full"]')).toContainElement(
      screen.getByTestId('view-section-all')
    );
  });
});

describe('collapse', () => {
  it('reflows three columns to two when one has no sections', async () => {
    await draw(
      body({
        arrangement: 'stacked',
        columns: 'three',
        sections: [help('s1', { zone: 'a' }), help('s3', { zone: 'c' })],
      })
    );
    expect(grids()[0]).toHaveClass('@min-[1024px]:grid-cols-2');
    expect(grids()[0]).not.toHaveClass('@min-[1024px]:grid-cols-3');
  });

  it('reflows when a column holds only sections that hid themselves when empty', async () => {
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith('entity-views/resolve')) {
        return Promise.resolve(
          envelope(
            resolved(
              body({
                arrangement: 'stacked',
                columns: 'three',
                sections: [
                  help('s1', { zone: 'a' }),
                  help('s2', { zone: 'b' }),
                  {
                    id: 's3',
                    component: 'asset-gallery',
                    label: 's3',
                    hideWhenEmpty: true,
                    placement: { zone: 'c' },
                  },
                ],
              })
            )
          )
        );
      }
      if (url.endsWith('/context-summary')) return Promise.resolve(summary());
      if (url.includes('/sections/')) {
        return Promise.resolve({
          data: { items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 4 } },
          meta: { summary: { total: 0 } },
        });
      }
      return Promise.resolve(ENTITY_PAYLOAD);
    });
    renderRoute();
    await awaitRenderer();
    await revealAll();
    await waitFor(() =>
      expect(document.querySelector('[data-testid="view-zone-c"]')).toHaveAttribute('hidden')
    );
    expect(grids()[0]).toHaveClass('@min-[1024px]:grid-cols-2');
    expect(grids()[0]).toHaveAttribute('data-zone-collapsed', 'false');
  });
});

describe('rail: the content region has the same zone grid', () => {
  it('draws a page-level grid when a section states a zone', async () => {
    await draw(
      body({
        arrangement: 'rail',
        sections: [help('s1', { zone: 'a' }), help('s2', { zone: 'b' })],
      })
    );
    expect(grids()).toHaveLength(1);
    inside('a', 's1');
    inside('b', 's2');
    // The grid measures the region, not the page that includes the rail.
    expect(screen.getByTestId('view-zone-region')).toHaveClass('@container');
  });

  it('keeps one plain column for a rail design that states no zone, span or preset', async () => {
    await draw(
      body({ arrangement: 'rail', sections: [help('s1', {}), help('s2', {}), help('s3', {})] })
    );
    expect(grids()).toHaveLength(0);
    expect(screen.queryByTestId('view-zone-region')).toBeNull();
    expect(screen.queryByTestId('view-zone-full')).toBeNull();
  });

  it('draws three columns in a rail design that sets the preset', async () => {
    await draw(
      body({
        arrangement: 'rail',
        columns: 'three',
        sections: [help('s1', {}), help('s2', { zone: 'b' }), help('s3', { zone: 'c' })],
      })
    );
    expect(grids()[0]).toHaveClass('@min-[1024px]:grid-cols-3');
  });

  it('applies a group preset in rail', async () => {
    await draw(
      body({
        arrangement: 'rail',
        groups: [
          { id: 'g1', label: 'One', columns: 'wide-left' },
          { id: 'g2', label: 'Two' },
        ],
        sections: [
          help('a1', { group: 'g1', zone: 'a' }),
          help('a2', { group: 'g1', zone: 'b' }),
          help('b1', { group: 'g2' }),
          help('b2', { group: 'g2' }),
        ],
      })
    );
    const first = screen
      .getByTestId('view-group-g1')
      .querySelector('[data-testid="view-zone-grid"]');
    expect(first).toHaveAttribute('data-columns', 'wide-left');
    expect(
      screen.getByTestId('view-group-g2').querySelector('[data-testid="view-zone-grid"]')
    ).toBeNull();
  });
});

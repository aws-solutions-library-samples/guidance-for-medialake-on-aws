/**
 * The four action-slot PLACEMENTS as rendered.
 *
 * `actionSlots.test.ts` owns the algebra and the payload shapes; `header.test.tsx` owns the
 * header cluster. What only this file can prove is that the other three placements reach
 * their containers, that each sends the payload its placement owes, and — the load-bearing
 * half — that **nothing is drawn where nothing was offered**.
 *
 * ## Every positive row has a negative twin
 *
 * A container that renders unconditionally looks identical to one gated correctly, right up
 * until an unpermitted reader opens the page. So each placement is asserted twice: once with
 * a slot offered, once with the SAME definition and an empty `actionSlots`. The second is the
 * row that would catch a gate that got dropped in a refactor.
 *
 * ## Column-level, not control-level
 *
 * On a table, "empty slots render nothing" has to mean the COLUMN and its header, not an
 * empty cell in every row: a permanently blank trailing column is chrome that says an action
 * exists. So the negative rows assert the `<th>` count, which is the only assertion that can
 * tell an absent column from an absent button inside a present one.
 */

import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();
const mockPost = vi.fn();

vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (url: string) => mockGet(url),
      post: (url: string, payload: unknown) => mockPost(url, payload),
    },
  };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key, language: 'en' } }));

vi.mock('@tanstack/react-router', () => ({
  Link: ({
    to,
    params,
    search,
    children,
    ...rest
  }: {
    to: string;
    params?: Record<string, string>;
    search?: Record<string, unknown>;
    children: React.ReactNode;
  }) => {
    const query = new URLSearchParams(
      Object.entries(search ?? {})
        .filter(([, value]) => value !== undefined && value !== null)
        .map(([key, value]) => [key, String(value)])
    ).toString();
    const path = to.replace('$entityId', params?.entityId ?? '');
    return (
      <a href={query ? `${path}?${query}` : path} {...rest}>
        {children}
      </a>
    );
  },
}));

vi.mock('../../components/LegacyEntityDetail', () => ({
  LegacyEntityDetail: ({ entityId }: { entityId: string }) => (
    <div data-testid="legacy-fallback">{entityId}</div>
  ),
}));

import { EntityViewRoute } from '../EntityViewRoute';
import {
  ENTITY_ID,
  actionSlot,
  body,
  entityTypes,
  envelope,
  installDriveableObserver,
  resolved,
  summaryDoc,
} from './viewFixtures';
import type { ContextSummary, ContextSummaryActionSlot } from '../../api';
import type { ViewDefinitionBody, ViewSectionDefinition } from '../types';

// Fixtures

const ASSET_SECTION_ID = 'linked-assets';
const REL_SECTION_ID = 'cast';
const CAST_TYPE = 'performedIn';

function assetRow(index: number) {
  return {
    relationshipId: `rel-a${index}`,
    assetId: `ast-${index}`,
    relationshipType: 'hasPhoto',
    display: { title: `Asset ${index}`, thumbnail: null, assetType: 'image', tombstone: false },
    predicates: {},
    metadata: {},
    createdAt: '2026-01-02T00:00:00Z',
  };
}

function relRow(index: number) {
  return {
    relationshipId: `rel-r${index}`,
    relationshipType: CAST_TYPE,
    direction: 'incoming',
    counterpart: {
      entityId: `ent-c${index}`,
      title: `Person ${index}`,
      subtitle: null,
      thumbnail: null,
      entityTypeId: 'person',
      tombstone: false,
    },
    metadata: {},
    createdAt: '2026-01-02T00:00:00Z',
    createdBy: 'user-1',
  };
}

const ASSET_TABLE: ViewSectionDefinition = {
  id: ASSET_SECTION_ID,
  component: 'asset-table',
  label: 'Assets',
};

const ASSET_GALLERY: ViewSectionDefinition = {
  id: ASSET_SECTION_ID,
  component: 'asset-gallery',
  label: 'Assets',
};

/**
 * `relationshipProfile` is a TOP-LEVEL section key, not a member of `bindings` — the shape
 * `relationshipSections.test.tsx`'s `castTable` uses. Nesting it under `bindings` leaves the
 * section UNBOUND, which renders `RelationshipUnbound` and no rows at all.
 */
const REL_TABLE: ViewSectionDefinition = {
  id: REL_SECTION_ID,
  component: 'relationship-table',
  label: 'Cast',
  relationshipProfile: { relationshipType: CAST_TYPE },
};

interface RouteOptions {
  sections: ViewSectionDefinition[];
  slots?: ContextSummaryActionSlot[];
  assetRows?: Array<ReturnType<typeof assetRow>>;
  relRows?: Array<ReturnType<typeof relRow>>;
}

function route({ sections, slots, assetRows, relRows }: RouteOptions) {
  const definition: ViewDefinitionBody = body({
    entityTypeId: 'location',
    sections,
    // Deliberately EMPTY while the summary offers slots: if a renderer still read the
    // definition's own action list, every positive row here would go red.
    actions: [],
  });

  mockGet.mockImplementation((url: string) => {
    if (url.startsWith('entity-views/resolve')) {
      return Promise.resolve(envelope(resolved(definition)));
    }
    if (url.endsWith('/context-summary')) {
      return Promise.resolve(
        envelope(
          summaryDoc({
            entityType: 'location',
            ...(slots === undefined ? {} : { actionSlots: slots }),
          }) as Partial<ContextSummary>
        )
      );
    }
    if (url === 'entities/types') {
      return Promise.resolve(entityTypes([{ id: 'location', displayName: 'Location' }]));
    }
    if (url === 'entities/relationship-types') {
      return Promise.resolve(
        envelope({
          items: [
            {
              id: CAST_TYPE,
              displayName: CAST_TYPE,
              reverseLabel: '',
              // The page entity is a `location`, so it is the TARGET endpoint and the
              // section resolves to `incoming`. Without endpoints the direction is never
              // DECIDED and the table stays pending forever.
              sourceTypes: ['person'],
              targetTypes: ['location'],
              cardinality: 'many_to_many',
              allowCircular: false,
              origin: 'system',
            },
          ],
          pagination: { nextCursor: null, hasMore: false, pageSize: 1 },
        })
      );
    }
    if (url.includes('/sections/assets')) {
      const items = assetRows ?? [assetRow(1), assetRow(2)];
      return Promise.resolve({
        ...envelope({ items, pagination: { nextCursor: null, hasMore: false, pageSize: 25 } }),
        meta: { summary: { total: items.length } },
      });
    }
    if (url.includes('/sections/relationships')) {
      const items = relRows ?? [relRow(1), relRow(2)];
      return Promise.resolve({
        ...envelope({ items, pagination: { nextCursor: null, hasMore: false, pageSize: 25 } }),
        meta: { summary: { total: items.length } },
      });
    }
    if (url.startsWith('schemas/capabilities')) {
      return Promise.resolve(envelope({ resolvableTypes: {}, metadataNamespaces: {} }));
    }
    return Promise.resolve(
      envelope({ entityId: ENTITY_ID, entityTypeId: 'location', name: 'Studio 7' })
    );
  });
}

/**
 * The client the last `renderRoute()` mounted.
 *
 * Exposed so a row can force a REFETCH mid-test, which is the only way to drive a transition
 * in what the server offers — the summary's answer changing under a mounted page is the
 * republish / workflow-deletion case, and no amount of re-rendering reaches it.
 */
let queryClient: QueryClient;

function renderRoute() {
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <EntityViewRoute entityId={ENTITY_ID} />
    </QueryClientProvider>
  );
}

const awaitRenderer = () =>
  waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());

/** Settle every read, so an ABSENCE assertion has a moment after which it would have arrived. */
async function settle(turns = 3): Promise<void> {
  for (let turn = 0; turn < turns; turn += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

/**
 * The checkbox INPUT, by accessible name — the repo's convention
 * (`primitives/__tests__/Checkbox.test.tsx`, `QueueCriteriaBuilder.test.tsx`).
 *
 * Not `getByTestId`: RAC's `Checkbox` puts DOM props like `data-testid` on the wrapping
 * `<label>` and the real `<input type=checkbox>` in a visually-hidden span, and clicking the
 * label does NOT fire `onChange` in jsdom. A test id is still fine for a PRESENCE assertion —
 * it is the interaction and the name that have to go through the role.
 *
 * The name here is the asset's TITLE, a real value from the fixture, so this does not fall
 * foul of the rule against asserting a name that comes from the `t` key-echo mock.
 */
function checkbox(name: string) {
  return screen.findByRole('checkbox', { name });
}

function launchPayload(): Record<string, unknown> {
  const [, payload] = mockPost.mock.calls[0] as [string, { input: Record<string, unknown> }];
  return payload.input;
}

beforeEach(() => {
  vi.clearAllMocks();
  installDriveableObserver();
  mockPost.mockResolvedValue(envelope({ execution_id: 'manual-7', queued: true }));
});

// section placement — the section frame's heading cluster

describe('the section placement', () => {
  const SECTION_SLOT = actionSlot({
    slotId: 'section:0',
    placement: 'section',
    sectionId: ASSET_SECTION_ID,
    workflowId: 'wf-sec',
    label: 'Refresh proxies',
  });

  it('renders a toolbar in the OWNING section\u2019s heading cluster', async () => {
    route({ sections: [ASSET_TABLE], slots: [SECTION_SLOT] });
    renderRoute();
    await awaitRenderer();

    expect(
      await screen.findByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}`)
    ).toBeInTheDocument();
  });

  /**
   * Placement is per-SECTION, so a sibling must not inherit it. This is the row that catches
   * a `slotsForSection` that matched on placement only.
   */
  it('does not render in a sibling section', async () => {
    route({ sections: [ASSET_TABLE, REL_TABLE], slots: [SECTION_SLOT] });
    renderRoute();
    await awaitRenderer();
    await settle();

    expect(
      screen.getByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}`)
    ).toBeInTheDocument();
    expect(
      screen.queryByTestId(`section-action-run-workflow-${REL_SECTION_ID}`)
    ).not.toBeInTheDocument();
  });

  it('renders NOTHING when the server offered no section slot', async () => {
    route({ sections: [ASSET_TABLE], slots: [] });
    renderRoute();
    await awaitRenderer();
    await settle();

    expect(
      screen.queryByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}`)
    ).not.toBeInTheDocument();
  });

  /**
   * Works on ANY component, which is why the toolbar lives in the section FRAME rather than
   * in each family's chrome. A `relationship-table` is not an asset component and offers no
   * selection, yet it takes a section action perfectly well.
   */
  it('works on a non-asset component too', async () => {
    route({
      sections: [REL_TABLE],
      slots: [actionSlot({ slotId: 'section:0', placement: 'section', sectionId: REL_SECTION_ID })],
    });
    renderRoute();
    await awaitRenderer();

    expect(
      await screen.findByTestId(`section-action-run-workflow-${REL_SECTION_ID}`)
    ).toBeInTheDocument();
  });

  it('launches with the section payload: entity + sectionId, no target, no assetIds', async () => {
    route({ sections: [ASSET_TABLE], slots: [SECTION_SLOT] });
    renderRoute();
    await awaitRenderer();

    await userEvent.click(
      await screen.findByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}`)
    );
    await userEvent.click(
      await screen.findByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}-item-section:0`)
    );

    expect(mockPost.mock.calls[0]?.[0]).toBe('pipelines/wf-sec/executions');
    expect(launchPayload()).toEqual({
      source: 'entity-view',
      slotId: 'section:0',
      placement: 'section',
      entity: { entityId: ENTITY_ID, entityTypeId: 'location' },
      view: { scope: 'tenant', version: 3 },
      sectionId: ASSET_SECTION_ID,
    });
  });
});

// row placement — the per-row overflow, in the two TABLE components only

describe('the row placement', () => {
  const rowSlot = (sectionId: string) =>
    actionSlot({
      slotId: 'row:0',
      placement: 'row',
      sectionId,
      workflowId: 'wf-row',
      label: 'Re-transcode',
    });

  it('renders one overflow per row of an asset table', async () => {
    route({ sections: [ASSET_TABLE], slots: [rowSlot(ASSET_SECTION_ID)] });
    renderRoute();
    await awaitRenderer();

    expect(await screen.findByTestId('asset-row-actions-rel-a1')).toBeInTheDocument();
    expect(screen.getByTestId('asset-row-actions-rel-a2')).toBeInTheDocument();
  });

  it('renders one overflow per row of a relationship table', async () => {
    route({ sections: [REL_TABLE], slots: [rowSlot(REL_SECTION_ID)] });
    renderRoute();
    await awaitRenderer();

    expect(await screen.findByTestId('relationship-row-actions-rel-r1')).toBeInTheDocument();
    expect(screen.getByTestId('relationship-row-actions-rel-r2')).toBeInTheDocument();
  });

  /**
   * The COLUMN, header included — not an empty cell. A permanently blank trailing column is
   * chrome that says an action exists.
   */
  it('adds no column at all when no row slot is offered', async () => {
    route({ sections: [ASSET_TABLE], slots: [] });
    renderRoute();
    await awaitRenderer();

    const table = await screen.findByTestId(`asset-table-${ASSET_SECTION_ID}`);
    const withoutSlot = within(table).getAllByRole('columnheader').length;
    expect(screen.queryByTestId('asset-row-actions-rel-a1')).not.toBeInTheDocument();

    // And the same table WITH a slot has exactly one more — so the count above is a real
    // measurement, not a number that happens to match.
    route({ sections: [ASSET_TABLE], slots: [rowSlot(ASSET_SECTION_ID)] });
    const { unmount } = renderRoute();
    await waitFor(() =>
      expect(screen.getAllByTestId(`asset-table-${ASSET_SECTION_ID}`).length).toBeGreaterThan(1)
    );
    const tables = screen.getAllByTestId(`asset-table-${ASSET_SECTION_ID}`);
    const withSlot = within(tables[tables.length - 1]).getAllByRole('columnheader').length;
    expect(withSlot).toBe(withoutSlot + 1);
    unmount();
  });

  it('launches with the row payload: entity + target ref, no assetIds', async () => {
    route({ sections: [ASSET_TABLE], slots: [rowSlot(ASSET_SECTION_ID)] });
    renderRoute();
    await awaitRenderer();

    await userEvent.click(await screen.findByTestId('asset-row-actions-rel-a2'));
    await userEvent.click(await screen.findByTestId('asset-row-actions-rel-a2-item-row:0'));

    expect(launchPayload()).toEqual({
      source: 'entity-view',
      slotId: 'row:0',
      placement: 'row',
      // The PAGE entity, and the ROW as the target. Both, which is the AC's clause.
      entity: { entityId: ENTITY_ID, entityTypeId: 'location' },
      view: { scope: 'tenant', version: 3 },
      sectionId: ASSET_SECTION_ID,
      target: {
        kind: 'asset',
        id: 'ast-2',
        relationshipId: 'rel-a2',
        relationshipType: 'hasPhoto',
      },
    });
  });

  /** A relationship row's target is an ENTITY, not an asset — the `kind` earns its keep. */
  it('sends kind: entity from a relationship row', async () => {
    route({ sections: [REL_TABLE], slots: [rowSlot(REL_SECTION_ID)] });
    renderRoute();
    await awaitRenderer();

    await userEvent.click(await screen.findByTestId('relationship-row-actions-rel-r1'));
    await userEvent.click(await screen.findByTestId('relationship-row-actions-rel-r1-item-row:0'));

    expect(launchPayload().target).toEqual({
      kind: 'entity',
      id: 'ent-c1',
      relationshipId: 'rel-r1',
      relationshipType: CAST_TYPE,
    });
  });

  /**
   * `asset-gallery` is NOT `offers_rows`, so a row slot on it is refused at publish
   * (ENTITYVIEW-039). A stored body predating that rule still reaches the renderer, and it
   * must draw nothing rather than half an affordance.
   */
  it('draws nothing on a gallery, which offers no rows', async () => {
    route({ sections: [ASSET_GALLERY], slots: [rowSlot(ASSET_SECTION_ID)] });
    renderRoute();
    await awaitRenderer();
    await settle();

    expect(await screen.findByTestId(`asset-gallery-${ASSET_SECTION_ID}`)).toBeInTheDocument();
    expect(screen.queryByTestId('asset-row-actions-rel-a1')).not.toBeInTheDocument();
  });
});

// selection placement — asset sections only, checkbox + toolbar

describe('the selection placement', () => {
  const SELECTION_SLOT = actionSlot({
    slotId: 'selection:0',
    placement: 'selection',
    sectionId: ASSET_SECTION_ID,
    workflowId: 'wf-sel',
    label: 'Archive selected',
  });

  it('renders a checkbox per row of an asset TABLE', async () => {
    route({ sections: [ASSET_TABLE], slots: [SELECTION_SLOT] });
    renderRoute();
    await awaitRenderer();

    expect(await screen.findByTestId('asset-row-select-rel-a1')).toBeInTheDocument();
    expect(screen.getByTestId('asset-row-select-rel-a2')).toBeInTheDocument();
  });

  it('renders a checkbox per tile of an asset GALLERY', async () => {
    route({ sections: [ASSET_GALLERY], slots: [SELECTION_SLOT] });
    renderRoute();
    await awaitRenderer();

    expect(await screen.findByTestId('asset-tile-select-rel-a1')).toBeInTheDocument();
    expect(screen.getByTestId('asset-tile-select-rel-a2')).toBeInTheDocument();
  });

  it('renders no checkbox and no toolbar when no selection slot is offered', async () => {
    route({ sections: [ASSET_TABLE], slots: [] });
    renderRoute();
    await awaitRenderer();
    await settle();

    expect(screen.queryByTestId('asset-row-select-rel-a1')).not.toBeInTheDocument();
    expect(
      screen.queryByTestId(`asset-selection-toolbar-${ASSET_SECTION_ID}`)
    ).not.toBeInTheDocument();
  });

  /**
   * The toolbar needs BOTH an offer AND a selection. An empty selection has nothing to act on
   * and the contract refuses an empty `assetIds`, so a pressable toolbar with nothing ticked
   * would be an affordance that can only fail.
   */
  it('shows the toolbar only once something is ticked', async () => {
    route({ sections: [ASSET_TABLE], slots: [SELECTION_SLOT] });
    renderRoute();
    await awaitRenderer();

    expect(
      screen.queryByTestId(`asset-selection-toolbar-${ASSET_SECTION_ID}`)
    ).not.toBeInTheDocument();

    await userEvent.click(await checkbox('Asset 1 (hasPhoto)'));

    expect(
      await screen.findByTestId(`asset-selection-toolbar-${ASSET_SECTION_ID}`)
    ).toBeInTheDocument();
  });

  it('hides the toolbar again when the last selection is cleared', async () => {
    route({ sections: [ASSET_TABLE], slots: [SELECTION_SLOT] });
    renderRoute();
    await awaitRenderer();

    const box = await checkbox('Asset 1 (hasPhoto)');
    await userEvent.click(box);
    expect(
      await screen.findByTestId(`asset-selection-toolbar-${ASSET_SECTION_ID}`)
    ).toBeInTheDocument();

    await userEvent.click(box);
    await waitFor(() =>
      expect(
        screen.queryByTestId(`asset-selection-toolbar-${ASSET_SECTION_ID}`)
      ).not.toBeInTheDocument()
    );
  });

  it('launches with the selection payload: entity + asset ids, no target', async () => {
    route({ sections: [ASSET_TABLE], slots: [SELECTION_SLOT] });
    renderRoute();
    await awaitRenderer();

    await userEvent.click(await checkbox('Asset 2 (hasPhoto)'));
    await userEvent.click(await checkbox('Asset 1 (hasPhoto)'));
    await userEvent.click(
      await screen.findByTestId(`asset-selection-run-workflow-${ASSET_SECTION_ID}`)
    );
    await userEvent.click(
      await screen.findByTestId(`asset-selection-run-workflow-${ASSET_SECTION_ID}-item-selection:0`)
    );

    expect(launchPayload()).toEqual({
      source: 'entity-view',
      slotId: 'selection:0',
      placement: 'selection',
      entity: { entityId: ENTITY_ID, entityTypeId: 'location' },
      view: { scope: 'tenant', version: 3 },
      sectionId: ASSET_SECTION_ID,
      // Tick order, not row order — what the reader did, in the order they did it.
      assetIds: ['ast-2', 'ast-1'],
    });
  });

  /**
   * The accessible name is the ASSET'S TITLE, not "select row 2". A reader tabbing the column
   * hears what they are selecting; a positional name tells them nothing and goes stale the
   * moment the section is filtered.
   *
   * Asserted through the `t` mock's key echo, which is how this repo's i18n mock behaves — the
   * title is a real value, so it comes through verbatim.
   */
  it('names each checkbox after its asset', async () => {
    route({ sections: [ASSET_TABLE], slots: [SELECTION_SLOT] });
    renderRoute();
    await awaitRenderer();

    // Queried BY NAME, which is the assertion: `getByRole('checkbox', {name})` resolving at
    // all proves the accessible name. A positional name ("select row 2") would tell a reader
    // nothing and would go stale the moment the section is filtered.
    expect(await checkbox('Asset 1 (hasPhoto)')).toBeInTheDocument();
    expect(await checkbox('Asset 2 (hasPhoto)')).toBeInTheDocument();
  });

  /**
   * The same asset linked TWICE under different relationship types.
   *
   * The section renders one row per EDGE (`relationshipId` is the row key), so a name of just
   * the asset's title would give two checkboxes the same accessible name — indistinguishable
   * to a screen reader, and ambiguous to `getByRole('checkbox', {name})`.
   *
   * They still tick together, and that is correct: selection is keyed on `assetId` and the
   * payload carries asset ids, so a workflow acting on an asset does not care which edge was
   * clicked. The name makes the duplication legible instead of hiding it.
   */
  it('disambiguates two rows that link the same asset', async () => {
    const twice = [
      { ...assetRow(1), relationshipType: 'hasPhoto' },
      { ...assetRow(1), relationshipId: 'rel-a9', relationshipType: 'hasPortrait' },
    ];
    route({ sections: [ASSET_TABLE], slots: [SELECTION_SLOT], assetRows: twice });
    renderRoute();
    await awaitRenderer();

    const first = await checkbox('Asset 1 (hasPhoto)');
    const second = await checkbox('Asset 1 (hasPortrait)');
    expect(first).not.toBe(second);

    // One selection, both boxes: ticking either selects the ASSET.
    await userEvent.click(first);
    await waitFor(() => expect(second).toBeChecked());
    expect(
      await screen.findByTestId(`asset-selection-toolbar-${ASSET_SECTION_ID}`)
    ).toBeInTheDocument();

    await userEvent.click(screen.getByTestId(`asset-selection-run-workflow-${ASSET_SECTION_ID}`));
    await userEvent.click(
      await screen.findByTestId(`asset-selection-run-workflow-${ASSET_SECTION_ID}-item-selection:0`)
    );

    // ONE id, not two — the contract's `uniqueItems` says the same thing.
    expect(launchPayload().assetIds).toEqual(['ast-1']);
  });
});

// The launch outcome — one region for the page, whatever fired

describe('the launch status region', () => {
  it('confirms a SECTION launch even though the menu that fired it has closed', async () => {
    route({
      sections: [ASSET_TABLE],
      slots: [
        actionSlot({
          slotId: 'section:0',
          placement: 'section',
          sectionId: ASSET_SECTION_ID,
          label: 'Refresh',
        }),
      ],
    });
    renderRoute();
    await awaitRenderer();

    await userEvent.click(
      await screen.findByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}`)
    );
    await userEvent.click(
      await screen.findByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}-item-section:0`)
    );

    // The menu is gone; the confirmation is not. This is why the outcome belongs to the page.
    expect(await screen.findByTestId('workflow-launch-confirmed')).toBeInTheDocument();
    expect(screen.getByTestId('workflow-launch-link')).toHaveAttribute(
      'href',
      '/workflows/executions?executionId=manual-7'
    );
  });

  /**
   * A response with no execution id still CONFIRMS — the launch happened — and links to the
   * surface rather than to a specific run. Saying so beats a link to a run that has no id.
   */
  it('confirms without a deep link when the response carried no execution id', async () => {
    route({
      sections: [ASSET_TABLE],
      slots: [
        actionSlot({
          slotId: 'section:0',
          placement: 'section',
          sectionId: ASSET_SECTION_ID,
        }),
      ],
    });
    mockPost.mockResolvedValue(envelope({ queued: true }));
    renderRoute();
    await awaitRenderer();

    await userEvent.click(
      await screen.findByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}`)
    );
    await userEvent.click(
      await screen.findByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}-item-section:0`)
    );

    expect(await screen.findByTestId('workflow-launch-confirmed')).toBeInTheDocument();
    expect(screen.queryByTestId('workflow-launch-link')).not.toBeInTheDocument();
    expect(screen.getByTestId('workflow-launch-link-generic')).toHaveAttribute(
      'href',
      '/workflows/executions'
    );
  });

  /**
   * MINOR 14's gap: the region's OR arm.
   *
   * `EntityViewRoute` gates the region on `hasAnySlot(summary) || outcome !== idle`. The
   * second arm exists for exactly this transition — a republish or a workflow deletion
   * refetches the summary, `actionSlots` empties, and the region would UNMOUNT while it was
   * still saying something. Untested, that arm could be deleted as redundant.
   */
  it('keeps the confirmation when a refetch empties the offered set', async () => {
    route({
      sections: [ASSET_TABLE],
      slots: [
        actionSlot({ slotId: 'section:0', placement: 'section', sectionId: ASSET_SECTION_ID }),
      ],
    });
    renderRoute();
    await awaitRenderer();

    await userEvent.click(
      await screen.findByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}`)
    );
    await userEvent.click(
      await screen.findByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}-item-section:0`)
    );
    await screen.findByTestId('workflow-launch-confirmed');

    // The workflow is deleted (or the view republished): the summary now offers nothing.
    route({ sections: [ASSET_TABLE], slots: [] });
    await act(async () => {
      await queryClient.invalidateQueries();
    });

    // The toolbar is gone; the confirmation is not.
    await waitFor(() =>
      expect(
        screen.queryByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}`)
      ).not.toBeInTheDocument()
    );
    expect(screen.getByTestId('workflow-launch-confirmed')).toBeInTheDocument();
  });

  it('can be dismissed', async () => {
    route({
      sections: [ASSET_TABLE],
      slots: [
        actionSlot({ slotId: 'section:0', placement: 'section', sectionId: ASSET_SECTION_ID }),
      ],
    });
    renderRoute();
    await awaitRenderer();

    await userEvent.click(
      await screen.findByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}`)
    );
    await userEvent.click(
      await screen.findByTestId(`section-action-run-workflow-${ASSET_SECTION_ID}-item-section:0`)
    );
    await screen.findByTestId('workflow-launch-confirmed');

    await userEvent.click(screen.getByTestId('workflow-launch-dismiss'));

    await waitFor(() =>
      expect(screen.queryByTestId('workflow-launch-confirmed')).not.toBeInTheDocument()
    );
  });
});

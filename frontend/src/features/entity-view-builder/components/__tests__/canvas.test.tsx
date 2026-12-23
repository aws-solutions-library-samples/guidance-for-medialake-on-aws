/**
 * The canvas, rendered.
 *
 * Harness shaped like `view-renderer/__tests__/EntityViewRoute.test.tsx`: a real
 * QueryClient, the real registry, the real layout algebra, and only the HTTP layer and
 * i18n stubbed. The mocked `t` returns the KEY, so assertions name keys rather than
 * English — which is also how they stay true in both locales.
 *
 * The load-bearing row here is the FIRST one: the canvas must issue zero requests. The
 * whole WYSIWYG decision rests on `entityId: ''` gating every section data hook, and if
 * that ever stops being true the builder starts fetching a page's worth of data per
 * keystroke against an entity that does not exist.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const mockGet = vi.fn();
const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));
vi.mock('@/utils/logger', () => ({ logger: mockLogger }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));
vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));

import type { ViewDefinitionBody } from '@/features/entities/view-renderer';
import { CompositionCanvas } from '../CompositionCanvas';
import { NO_FINDINGS, readFindings } from '../../model/findings';

const GROUPED: ViewDefinitionBody = {
  schemaVersion: '1',
  entityTypeId: 'person',
  header: { titleBinding: 'name' },
  groups: [
    { id: 'overview', label: 'Overview' },
    { id: 'cast', label: 'Cast' },
  ],
  sections: [
    { id: 'rail-1', component: 'metadata-table', placement: { rail: true } },
    { id: 'bio', component: 'field-group', placement: { group: 'overview' } },
    { id: 'cast-table', component: 'relationship-table', placement: { group: 'cast' } },
    { id: 'hidden-one', component: 'map', placement: { group: 'cast' }, visible: false },
    { id: 'cast-list', component: 'relationship-list', placement: { group: 'cast' } },
  ],
} as ViewDefinitionBody;

function renderCanvas(overrides: Partial<React.ComponentProps<typeof CompositionCanvas>> = {}) {
  const props: React.ComponentProps<typeof CompositionCanvas> = {
    body: GROUPED,
    device: 'desktop',
    selection: { kind: 'view' },
    findings: NO_FINDINGS,
    confirmingDeleteFor: null,
    onSelect: vi.fn(),
    onMove: vi.fn(),
    onDuplicate: vi.fn(),
    onToggleVisible: vi.fn(),
    onArmDelete: vi.fn(),
    onConfirmDelete: vi.fn(),
    ...overrides,
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const result = render(
    <QueryClientProvider client={client}>
      <CompositionCanvas {...props} />
    </QueryClientProvider>
  );
  return { ...result, props };
}

beforeEach(() => {
  mockGet.mockReset();
  mockGet.mockResolvedValue({ data: {} });
});

describe('the canvas issues no ENTITY-scoped requests', () => {
  it('fetches no section data for an entity, because there is no entity', () => {
    // Every section data hook is gated on `entityId !== ''`, and the canvas passes ''.
    // If this breaks, the builder fetches a page of data per render against an entity
    // that does not exist — and the AC's "no fake preview data" would be the next thing
    // to go, because the obvious fix is to invent some.
    renderCanvas();
    const urls = mockGet.mock.calls.map(([url]) => String(url));
    expect(urls.filter((url) => url.includes('/sections/'))).toEqual([]);
    expect(urls.filter((url) => /^entities\/[^/]+\//.test(url))).toEqual([]);
  });

  it('reads only tenant CATALOGS, which are shared and cached app-wide', () => {
    // Named rather than forbidden: a relationship section labels its type from the
    // catalog, an entity chip needs the type list, and the metadata renderers read the
    // capabilities document and the block list (a metadata table's display settings) —
    // none of which depends on an entity. They are the same
    // query keys the rest of the app already warms, so the canvas costs nothing extra.
    // The list is asserted exactly so a per-entity read cannot slip in beside them.
    renderCanvas();
    const urls = new Set(mockGet.mock.calls.map(([url]) => String(url).split('?')[0]));
    expect([...urls].sort()).toEqual([
      'entities/relationship-types',
      'entities/types',
      'schemas/blocks',
      'schemas/capabilities',
    ]);
  });

  it('reads the bound NAMESPACE schema too, and nothing else, when one is bound', async () => {
    /*
      The row above is fixture-shaped: `GROUPED`'s metadata sections carry no bindings, so
      `MetadataCard` never mounts and its namespace read never happens. A real authored view
      has bindings, and the read IS issued — one per distinct bound namespace, keyed by
      namespace rather than by entity.

      Named here rather than left to the exact-set row so the claim stays true of a bound
      definition: still no entity-scoped request, and the additional read is a shared,
      cacheable schema document.
    */
    const bound = {
      ...GROUPED,
      sections: [
        {
          id: 'meta',
          component: 'metadata-table',
          placement: { group: 'overview' },
          bindings: { namespace: 'sch-person' },
        },
      ],
    } as ViewDefinitionBody;
    renderCanvas({ body: bound });

    await waitFor(() => {
      const urls = mockGet.mock.calls.map(([url]) => String(url).split('?')[0]);
      expect(urls).toContain('schemas/blocks/by-namespace/sch-person/config');
    });
    const urls = mockGet.mock.calls.map(([url]) => String(url).split('?')[0]);
    // Still nothing entity-scoped, which is the invariant that matters.
    expect(urls.filter((url) => /^entities\/[^/]+\//.test(url))).toEqual([]);
    expect(urls.filter((url) => url.includes('/sections/'))).toEqual([]);
  });
});

describe('the composition is drawn through the renderer’s own layout', () => {
  it('renders the rail, the bands and the header', () => {
    renderCanvas();
    expect(screen.getByTestId('canvas-header-block')).toBeInTheDocument();
    expect(screen.getByTestId('canvas-section-rail-1')).toBeInTheDocument();
    expect(screen.getByTestId('canvas-band-overview')).toBeInTheDocument();
    expect(screen.getByTestId('canvas-band-cast')).toBeInTheDocument();
  });

  it('places each section in its own band, in definition order', () => {
    renderCanvas();
    const cast = screen.getByTestId('canvas-band-cast');
    expect(within(cast).getByTestId('canvas-section-cast-table')).toBeInTheDocument();
    expect(within(cast).queryByTestId('canvas-section-bio')).toBeNull();
  });

  it('DRAWS a hidden section, in its band, marked as hidden', () => {
    /*
      Unlike a reader's page. Filtering hidden sections off the canvas made one
      unreachable the moment the author selected something else: nothing else in this
      story lists them, so the un-hide control existed only in the render where it was
      still selected. The chip is the marking — the dim alone is style-only, which no
      assistive technology conveys.
    */
    renderCanvas();
    const cast = screen.getByTestId('canvas-band-cast');
    expect(within(cast).getByTestId('canvas-section-hidden-one')).toBeInTheDocument();
    expect(screen.getByTestId('canvas-section-hidden-hidden-one')).toHaveTextContent(
      'VIEW_BUILDER.SECTION.HIDDEN_CHIP'
    );
  });

  it('carries each section’s DEFINITION index, which is what a finding names', () => {
    renderCanvas();
    expect(screen.getByTestId('canvas-section-cast-table')).toHaveAttribute(
      'data-section-index',
      '2'
    );
  });

  it('frames the canvas at the selected device width', () => {
    const { rerender } = renderCanvas();
    expect(screen.getByTestId('builder-page-frame')).toHaveStyle({ maxWidth: '1060px' });

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    rerender(
      <QueryClientProvider client={client}>
        <CompositionCanvas
          body={GROUPED}
          device="phone"
          selection={{ kind: 'view' }}
          findings={NO_FINDINGS}
          confirmingDeleteFor={null}
          onSelect={vi.fn()}
          onMove={vi.fn()}
          onDuplicate={vi.fn()}
          onToggleVisible={vi.fn()}
          onArmDelete={vi.fn()}
          onConfirmDelete={vi.fn()}
        />
      </QueryClientProvider>
    );
    expect(screen.getByTestId('builder-page-frame')).toHaveStyle({ maxWidth: '390px' });
    expect(screen.getByTestId('builder-page-frame')).toHaveAttribute('data-device', 'phone');
  });

  it('offers one UNIQUE drop target per position, and no duplicates', () => {
    /*
      Asserted as an exact set, because the failure this replaces was invisible to a count:
      the trailing gap of one band and the leading gap of the next both resolved to the
      same definition index, and dnd-kit keys its droppable map by id — so one rect of each
      colliding pair was silently dropped and the target at a band boundary was dead. Slots
      now name the section they insert BEFORE, or the lane they append to, which is unique
      per position by construction.
    */
    renderCanvas();
    const ids = screen
      .getAllByTestId(/^canvas-drop-gap:/)
      .map((node) => node.getAttribute('data-testid'));
    expect(new Set(ids).size).toBe(ids.length);
    expect([...ids].sort()).toEqual([
      'canvas-drop-gap:before:bio',
      'canvas-drop-gap:before:cast-list',
      'canvas-drop-gap:before:cast-table',
      'canvas-drop-gap:before:hidden-one',
      'canvas-drop-gap:lane-end:cast',
      'canvas-drop-gap:lane-end:overview',
    ]);
    // The end-of-composition target is the add zone, which is its own element.
    expect(screen.getByTestId('canvas-add-zone')).toBeInTheDocument();
  });

  it('draws a band for a group with no members, so it can be reached again', () => {
    // The first `＋ New group` deliberately creates an empty one. `partitionSections`
    // drops empty bands because a READER must never see an empty heading; an author must,
    // or the group is invisible and undeletable for the rest of the session.
    const body = {
      ...GROUPED,
      groups: [...GROUPED.groups!, { id: 'assets', label: 'Assets' }],
    } as ViewDefinitionBody;
    renderCanvas({ body });
    expect(screen.getByTestId('canvas-band-assets')).toBeInTheDocument();
    expect(screen.getByTestId('canvas-drop-gap:lane-end:assets')).toBeInTheDocument();
  });

  it('names an emptied band rather than labelling it with nothing', () => {
    // The document keeps whatever the author typed, including "". An empty `aria-label`
    // names nothing, so the canvas draws a placeholder heading for it.
    const body = {
      ...GROUPED,
      groups: [{ id: 'overview', label: '' }, ...GROUPED.groups!.slice(1)],
    } as ViewDefinitionBody;
    renderCanvas({ body });
    expect(screen.getByTestId('canvas-band-chip-overview')).toHaveTextContent(
      'VIEW_BUILDER.CANVAS.UNTITLED_GROUP'
    );
  });
});

describe('section chrome', () => {
  it('selects a section by pressing its chip', async () => {
    const user = userEvent.setup();
    const { props } = renderCanvas();
    await user.click(screen.getByTestId('canvas-section-chip-cast-table'));
    expect(props.onSelect).toHaveBeenCalledWith({ kind: 'section', sectionId: 'cast-table' });
  });

  it('keeps the controls FOCUSABLE whether or not the section is selected', () => {
    /*
      Faded, not `display:none`. A hidden toolbar has no focusable children, so
      `:focus-within` can never fire on it and a keyboard user could never reach the
      move / duplicate / hide / delete controls at all — which is what the first version
      did, while its own doc claimed the opposite.

      `role="group"`, not `role="toolbar"`: a toolbar promises arrow-key navigation and a
      single tab stop, and neither is implemented here.
    */
    renderCanvas({ selection: { kind: 'view' } });
    const controls = screen.getByTestId('canvas-section-controls-cast-table');
    expect(controls).toHaveAttribute('role', 'group');
    expect(controls).toHaveClass('flex');
    expect(controls).toHaveClass('opacity-0');
    expect(controls).toHaveClass('focus-within:opacity-100');
    // Reachable is the point: the button is in the tree and enabled, not merely styled.
    expect(screen.getByTestId('canvas-section-delete-cast-table')).toBeEnabled();
  });

  it('shows the controls when the section is selected', () => {
    renderCanvas({ selection: { kind: 'section', sectionId: 'cast-table' } });
    expect(screen.getByTestId('canvas-section-controls-cast-table')).toHaveClass('opacity-100');
  });

  it('offers a drag GRIP on each section, so a drag has a source to start from', () => {
    // Without this the reorder branch of `handleDragEnd` was unreachable: nothing on the
    // canvas was registered as a draggable, while the library tip told authors to drag
    // sections to reorder them.
    renderCanvas({ selection: { kind: 'section', sectionId: 'cast-table' } });
    expect(screen.getByTestId('canvas-section-grip-cast-table')).toBeInTheDocument();
  });

  it('moves a section with the keyboard controls, not only by dragging', async () => {
    // The drag has a keyboard equivalent. These are ordinary buttons, which is
    // also the only reorder path jsdom can exercise at all.
    const user = userEvent.setup();
    const { props } = renderCanvas({ selection: { kind: 'section', sectionId: 'cast-list' } });
    await user.click(screen.getByTestId('canvas-section-move-up-cast-list'));
    expect(props.onMove).toHaveBeenCalledWith('cast-list', -1);

    const { props: second } = renderCanvas({
      selection: { kind: 'section', sectionId: 'cast-table' },
    });
    await user.click(screen.getAllByTestId('canvas-section-move-down-cast-table')[1]);
    expect(second.onMove).toHaveBeenCalledWith('cast-table', 1);
  });

  it('disables the move that would leave the band', () => {
    // `bio` is the only VISIBLE member of Overview, so neither move applies to it — and
    // enabling them would move it into another band, which is a regrouping the gesture
    // does not promise.
    renderCanvas({ selection: { kind: 'section', sectionId: 'bio' } });
    expect(screen.getByTestId('canvas-section-move-up-bio')).toBeDisabled();
    expect(screen.getByTestId('canvas-section-move-down-bio')).toBeDisabled();
  });

  it('disables only the end of the band a section actually sits at', () => {
    renderCanvas({ selection: { kind: 'section', sectionId: 'cast-table' } });
    // First of two visible members in Cast: up is unavailable, down is not.
    expect(screen.getByTestId('canvas-section-move-up-cast-table')).toBeDisabled();
    expect(screen.getByTestId('canvas-section-move-down-cast-table')).toBeEnabled();
  });

  it('deletes in TWO steps, in place, with no modal', async () => {
    const user = userEvent.setup();
    const { props } = renderCanvas({ selection: { kind: 'section', sectionId: 'cast-table' } });

    await user.click(screen.getByTestId('canvas-section-delete-cast-table'));
    expect(props.onArmDelete).toHaveBeenCalledWith('cast-table');
    // The first press does not delete: nothing is removed until the confirm.
    expect(props.onConfirmDelete).not.toHaveBeenCalled();
    // And no dialog was opened — composition uses no modals.
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('the armed state offers the confirm chip and a cancel', async () => {
    const user = userEvent.setup();
    const { props } = renderCanvas({
      selection: { kind: 'section', sectionId: 'cast-table' },
      confirmingDeleteFor: 'cast-table',
    });
    const confirm = screen.getByTestId('canvas-section-confirm-delete-cast-table');
    expect(confirm).toHaveTextContent('VIEW_BUILDER.SECTION.DELETE_CONFIRM');
    await user.click(confirm);
    expect(props.onConfirmDelete).toHaveBeenCalledWith('cast-table');

    await user.click(screen.getByTestId('canvas-section-cancel-delete-cast-table'));
    expect(props.onArmDelete).toHaveBeenCalledWith(null);
  });

  it('Escape disarms the confirm', async () => {
    const user = userEvent.setup();
    const { props } = renderCanvas({
      selection: { kind: 'section', sectionId: 'cast-table' },
      confirmingDeleteFor: 'cast-table',
    });
    // Focus inside the armed toolbar, then Escape: the disarm is a keyboard path, not a
    // second click on a cancel button.
    screen.getByTestId('canvas-section-confirm-delete-cast-table').focus();
    await user.keyboard('{Escape}');
    expect(props.onArmDelete).toHaveBeenCalledWith(null);
  });

  it('duplicates and toggles visibility', async () => {
    const user = userEvent.setup();
    const { props } = renderCanvas({ selection: { kind: 'section', sectionId: 'cast-table' } });
    await user.click(screen.getByTestId('canvas-section-duplicate-cast-table'));
    expect(props.onDuplicate).toHaveBeenCalledWith('cast-table');
    await user.click(screen.getByTestId('canvas-section-visibility-cast-table'));
    expect(props.onToggleVisible).toHaveBeenCalledWith('cast-table');
  });
});

describe('the header is not a section', () => {
  it('offers select-to-configure ONLY — no duplicate, hide or delete', () => {
    // DESIGN calls the mock's full header chrome a mock artifact. This is where that
    // decision is enforced rather than described.
    renderCanvas({ selection: { kind: 'header' } });
    const header = screen.getByTestId('canvas-header-block');
    expect(within(header).getByTestId('canvas-header-chip')).toBeInTheDocument();
    expect(within(header).queryByTestId(/duplicate/)).toBeNull();
    expect(within(header).queryByTestId(/visibility/)).toBeNull();
    expect(within(header).queryByTestId(/delete/)).toBeNull();
  });

  it('is selectable, and reports its own findings', async () => {
    const user = userEvent.setup();
    const { props } = renderCanvas({
      findings: readFindings({
        errors: [{ code: 'ENTITYVIEW-026', field: 'header.titleBinding', rule: 'r', message: 'm' }],
      }),
    });
    await user.click(screen.getByTestId('canvas-header-chip'));
    expect(props.onSelect).toHaveBeenCalledWith({ kind: 'header' });
    expect(screen.getByTestId('canvas-header-error')).toBeInTheDocument();
  });
});

describe('findings anchor to the offending section', () => {
  it('marks the section the server named, and only that one', () => {
    const findings = readFindings({
      errors: [
        {
          code: 'ENTITYVIEW-012',
          field: 'sections.2.relationshipProfile',
          rule: 'inert-configuration',
          message: 'inert',
        },
      ],
    });
    renderCanvas({ findings });
    // Index 2 is `cast-table` in the definition.
    expect(screen.getByTestId('canvas-section-error-cast-table')).toBeInTheDocument();
    expect(screen.queryByTestId('canvas-section-error-bio')).toBeNull();
  });

  it('leaves a view-level finding off every section', () => {
    const findings = readFindings({
      errors: [{ code: 'ENTITYVIEW-025', field: 'sections', rule: 'r', message: 'm' }],
    });
    renderCanvas({ findings });
    expect(screen.queryByTestId(/^canvas-section-error-/)).toBeNull();
  });
});

describe('a hidden section stays reachable and says so', () => {
  const HIDDEN_ONLY = {
    ...GROUPED,
    sections: [{ id: 'only', component: 'help-block', visible: false }],
    groups: undefined,
  } as ViewDefinitionBody;

  it('is drawn, chipped and un-hideable without being selected first', () => {
    renderCanvas({ body: HIDDEN_ONLY, selection: { kind: 'view' } });
    expect(screen.getByTestId('canvas-section-only')).toBeInTheDocument();
    expect(screen.getByTestId('canvas-section-hidden-only')).toHaveTextContent(
      'VIEW_BUILDER.SECTION.HIDDEN_CHIP'
    );
    // The un-hide control, not merely styled into existence: this is the affordance that
    // used to be reachable only in the render where the section was still selected.
    expect(screen.getByTestId('canvas-section-visibility-only')).toBeEnabled();
  });

  it('offers the show label, not the hide label', async () => {
    const user = userEvent.setup();
    const { props } = renderCanvas({ body: HIDDEN_ONLY, selection: { kind: 'view' } });
    const toggle = screen.getByTestId('canvas-section-visibility-only');
    expect(toggle).toHaveAttribute('aria-label', expect.stringContaining('SECTION.SHOW'));
    await user.click(toggle);
    expect(props.onToggleVisible).toHaveBeenCalledWith('only');
  });
});

describe('the canvas draws a region as the columns its preset has', () => {
  const REGION = (columns?: string, arrangement: 'stacked' | 'rail' = 'stacked') =>
    ({
      schemaVersion: '1',
      entityTypeId: 'person',
      arrangement,
      groups: [{ id: 'g', label: 'Group', ...(columns ? { columns } : {}) }],
      sections: [
        { id: 'a1', component: 'field-group', placement: { group: 'g', zone: 'a' } },
        { id: 'b1', component: 'field-group', placement: { group: 'g', zone: 'b' } },
        { id: 'c1', component: 'field-group', placement: { group: 'g', zone: 'c' } },
        { id: 'a2', component: 'field-group', placement: { group: 'g', zone: 'a' } },
      ],
    }) as unknown as ViewDefinitionBody;

  it('draws three columns under `three`, each section in its own', () => {
    renderCanvas({ body: REGION('three') });
    expect(screen.getByTestId('canvas-lane-g')).toHaveAttribute('data-columns', 'three');
    for (const [zone, ids] of [
      ['a', ['a1', 'a2']],
      ['b', ['b1']],
      ['c', ['c1']],
    ] as const) {
      const column = screen.getByTestId(`canvas-column-g-${zone}`);
      for (const id of ids) {
        expect(within(column).getByTestId(`canvas-section-${id}`)).toBeInTheDocument();
      }
    }
  });

  it('offers a drop target at the end of every column, empty ones included', () => {
    renderCanvas({ body: REGION('three') });
    for (const zone of ['a', 'b', 'c']) {
      expect(screen.getByTestId(`canvas-drop-gap:zone-end:${zone}:g`)).toBeInTheDocument();
    }
    expect(screen.queryByTestId('canvas-drop-gap:lane-end:g')).toBeNull();
  });

  it('draws a section whose zone the preset lacks in the last column it has', () => {
    renderCanvas({ body: REGION('two') });
    const b = screen.getByTestId('canvas-column-g-b');
    expect(within(b).getByTestId('canvas-section-c1')).toBeInTheDocument();
    expect(screen.queryByTestId('canvas-column-g-c')).toBeNull();
  });

  it('keeps the plain list, with its lane-end target, for one column', () => {
    renderCanvas({ body: REGION('one') });
    expect(screen.getByTestId('canvas-lane-g')).toHaveAttribute('data-columns', 'one');
    expect(screen.queryByTestId('canvas-column-g-a')).toBeNull();
    expect(screen.getByTestId('canvas-drop-gap:lane-end:g')).toBeInTheDocument();
  });

  it('keeps a rail design with no zones as the plain list it always was', () => {
    const plain = {
      schemaVersion: '1',
      entityTypeId: 'person',
      arrangement: 'rail',
      sections: [{ id: 'x', component: 'field-group' }],
    } as unknown as ViewDefinitionBody;
    renderCanvas({ body: plain });
    expect(screen.getByTestId('canvas-lane-page')).toHaveAttribute('data-columns', 'one');
  });

  it('moves a section up and down within its own column', async () => {
    const user = userEvent.setup();
    const { props } = renderCanvas({
      body: REGION('three'),
      selection: { kind: 'section', sectionId: 'a2' },
    });
    const column = screen.getByTestId('canvas-column-g-a');
    expect(within(column).getByTestId('canvas-section-move-up-a2')).toBeEnabled();
    expect(within(column).getByTestId('canvas-section-move-down-a2')).toBeDisabled();
    await user.click(within(column).getByTestId('canvas-section-move-up-a2'));
    expect(props.onMove).toHaveBeenCalledWith('a2', -1);
  });
});

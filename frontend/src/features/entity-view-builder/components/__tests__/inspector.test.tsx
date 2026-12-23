/**
 * The inspector, rendered.
 *
 * Harness shaped like `canvas.test.tsx`: a real QueryClient, the real primitives, only the
 * HTTP layer and i18n stubbed, and a `t` that returns the KEY so assertions name keys and
 * stay true in both locales.
 *
 * The rows that matter are the ones the pure model cannot reach:
 *
 * - a picker offers ONLY what the component reads and the type actually has;
 * - the three empty states of a field list stay three different things on screen;
 * - a control with no consumer is ABSENT, not disabled — that is the difference between
 *   this pane and a settings dialog full of grey boxes;
 * - the provenance tag appears for a fallback and disappears when the author overrides;
 * - the catalogue reads are gated, so opening the inspector does not widen the page-open
 *   read set the editor pins.
 */

import { useState } from 'react';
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
// The actions group picks a workflow from the tenant's pipelines rather than
// taking a typed id; the list is what the picker offers. Hoisted because
// `vi.mock` factories run before module-level `const`s.
const mockUsePipelines = vi.hoisted(() =>
  vi.fn(() => ({
    data: [
      { pipelineId: 'wf', name: 'Review workflow' },
      { pipelineId: 'wf-two', name: 'Second workflow' },
    ],
    isLoading: false,
  }))
);
vi.mock('@/features/pipelines/api', () => ({
  usePipelines: (filters?: unknown) => (mockUsePipelines as (f?: unknown) => unknown)(filters),
}));

import type { ViewDefinitionBody } from '@/features/entities/view-renderer';
import { InspectorPane, type InspectorPaneProps } from '../InspectorPane';
import { setRelationshipProfile, setSectionBinding } from '../../model/composition';
import type { Selection } from '../../store';

const BODY: ViewDefinitionBody = {
  schemaVersion: '1',
  entityTypeId: 'person',
  groups: [{ id: 'overview', label: 'Overview' }],
  sections: [
    { id: 'meta', component: 'metadata-table', placement: { group: 'overview' } },
    { id: 'facts', component: 'field-group', placement: { group: 'overview' } },
    { id: 'when', component: 'timeline', placement: { group: 'overview' } },
    { id: 'where', component: 'map', placement: { group: 'overview' } },
    { id: 'credits', component: 'relationship-table', placement: { group: 'overview' } },
    { id: 'cast', component: 'relationship-list', placement: { group: 'overview' } },
    { id: 'gallery', component: 'asset-gallery', placement: { group: 'overview' } },
    // The only component that admits BOTH `row` (039) and `selection` (017).
    { id: 'assetTable', component: 'asset-table', placement: { group: 'overview' } },
    { id: 'help', component: 'help-block', placement: { group: 'overview' } },
    { id: 'graph', component: 'graph-launcher', placement: { group: 'overview' } },
  ],
} as ViewDefinitionBody;

const CAPABILITIES = {
  resolvableTypes: {
    person: {
      keys: {
        fullName: { type: 'string' },
        born: { type: 'date' },
        homeTown: { type: 'geoPoint' },
      },
    },
    title: { keys: { name: { type: 'string' } } },
  },
};

const ENTITY_TYPES = [
  {
    id: 'person',
    displayName: 'Person',
    pluralDisplayName: 'People',
    icon: 'x',
    origin: 'system',
    sourceSchemaId: 'sch-person',
    presentation: { titleField: 'fullName', subtitleField: 'born' },
  },
];

const RELATIONSHIP_TYPES = [
  {
    id: 'performedIn',
    displayName: 'Performed in',
    reverseLabel: 'Cast',
    sourceTypes: ['person'],
    targetTypes: ['title'],
    cardinality: 'many_to_many',
    allowCircular: false,
    origin: 'system',
  },
];

const NAMESPACES = [{ namespace: 'sch-person', displayName: 'Person schema' }];

function renderInspector(selection: Selection, overrides: Partial<InspectorPaneProps> = {}) {
  const props: InspectorPaneProps = {
    body: BODY,
    entityTypeId: 'person',
    selection,
    findings: { blocking: [], warnings: [], fieldSetResolved: true, atSectionIds: [] },
    onSetLabel: vi.fn(),
    onToggleVisible: vi.fn(),
    onSetRail: vi.fn(),
    onSetGroup: vi.fn(),
    onSetZone: vi.fn(),
    onSetSpan: vi.fn(),
    onSetGroupColumns: vi.fn(),
    onSetPageColumns: vi.fn(),
    onCreateGroup: vi.fn(),
    onDeleteGroup: vi.fn(),
    onRenameGroup: vi.fn(),
    onSetBinding: vi.fn(),
    onSetProfile: vi.fn(),
    onSetStyle: vi.fn(),
    onSetInlineEditing: vi.fn(),
    onSetEmptyFlag: vi.fn(),
    onSetSectionDefault: vi.fn(),
    onSetLinking: vi.fn(),
    onSetHelpText: vi.fn(),
    onSetHeaderBinding: vi.fn(),
    onSetHeaderList: vi.fn(),
    onSetHeaderAspect: vi.fn(),
    onSetHeaderMediaSize: vi.fn(),
    onSetHeaderFlag: vi.fn(),
    onSetArrangement: vi.fn(),
    onSetGraph: vi.fn(),
    onAddAction: vi.fn(),
    onSetAction: vi.fn(),
    onRemoveAction: vi.fn(),
    ...overrides,
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const result = render(
    <QueryClientProvider client={client}>
      <InspectorPane {...props} />
    </QueryClientProvider>
  );
  return { ...result, props };
}

const sectionOf = (id: string): Selection => ({ kind: 'section', sectionId: id });

/**
 * The pane wired to the REAL setters, holding the body in state.
 *
 * Every other test here passes a frozen body and a mock, which is right for "does this
 * control write the correct patch". It is blind to a whole class of defect, because the
 * document never changes: a control fed a value that cannot change cannot be observed to
 * remount on it, to go uncontrolled when it clears, or to lose focus mid-word. Those are
 * properties of the LOOP — model, then re-render, then the next keystroke — so the loop has
 * to be closed to see them.
 */
function StatefulInspector({
  selection,
  initial,
}: {
  selection: Selection;
  initial: ViewDefinitionBody;
}) {
  const [body, setBody] = useState(initial);
  return (
    <InspectorPane
      body={body}
      entityTypeId="person"
      selection={selection}
      findings={{ blocking: [], warnings: [], fieldSetResolved: true, atSectionIds: [] }}
      onSetLabel={vi.fn()}
      onToggleVisible={vi.fn()}
      onSetRail={vi.fn()}
      onSetGroup={vi.fn()}
      onSetZone={vi.fn()}
      onSetSpan={vi.fn()}
      onSetGroupColumns={vi.fn()}
      onSetPageColumns={vi.fn()}
      onCreateGroup={vi.fn()}
      onDeleteGroup={vi.fn()}
      onRenameGroup={vi.fn()}
      onSetBinding={(sectionId, key, value) =>
        setBody((current) => setSectionBinding(current, sectionId, key, value))
      }
      onSetProfile={(sectionId, patch) =>
        setBody((current) => setRelationshipProfile(current, sectionId, patch))
      }
      onSetStyle={vi.fn()}
      onSetInlineEditing={vi.fn()}
      onSetEmptyFlag={vi.fn()}
      onSetSectionDefault={vi.fn()}
      onSetLinking={vi.fn()}
      onSetHelpText={vi.fn()}
      onSetHeaderBinding={vi.fn()}
      onSetHeaderList={vi.fn()}
      onSetHeaderAspect={vi.fn()}
      onSetHeaderMediaSize={vi.fn()}
      onSetHeaderFlag={vi.fn()}
      onSetArrangement={vi.fn()}
      onSetGraph={vi.fn()}
      onAddAction={vi.fn()}
      onSetAction={vi.fn()}
      onRemoveAction={vi.fn()}
    />
  );
}

function renderStateful(selection: Selection, initial: ViewDefinitionBody) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <StatefulInspector selection={selection} initial={initial} />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  mockGet.mockReset();
  mockGet.mockImplementation((url: string) => {
    const path = String(url).split('?')[0];
    if (path === 'schemas/capabilities') return Promise.resolve({ data: CAPABILITIES });
    if (path === 'entities/types') return Promise.resolve({ data: { items: ENTITY_TYPES } });
    if (path === 'entities/relationship-types')
      return Promise.resolve({ data: { items: RELATIONSHIP_TYPES } });
    if (path === 'schemas/blocks') return Promise.resolve({ data: { items: NAMESPACES } });
    return Promise.resolve({ data: {} });
  });
});

describe('the tabs exist only where there are two questions to answer', () => {
  it('offers Settings and Style for a section', async () => {
    renderInspector(sectionOf('gallery'));
    expect(await screen.findByTestId('inspector-tabs')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-tab-settings')).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('inspector-tab-style')).toHaveAttribute('aria-selected', 'false');
  });

  it('offers NO tabs for the view, the header or a group', () => {
    // Tabs over one panel would be chrome pretending to be navigation.
    renderInspector({ kind: 'view' });
    expect(screen.queryByTestId('inspector-tabs')).toBeNull();
    renderInspector({ kind: 'header' });
    expect(screen.queryByTestId('inspector-tabs')).toBeNull();
    renderInspector({ kind: 'group', groupId: 'overview' });
    expect(screen.queryByTestId('inspector-tabs')).toBeNull();
  });

  it('switches to the Style tab and back', async () => {
    const user = userEvent.setup();
    renderInspector(sectionOf('gallery'));
    await user.click(screen.getByTestId('inspector-tab-style'));
    expect(screen.getByTestId('inspector-style-aspect')).toBeInTheDocument();
    // The Settings-tab groups are gone, not merely hidden.
    expect(screen.queryByTestId('inspector-label')).toBeNull();
    await user.click(screen.getByTestId('inspector-tab-settings'));
    expect(screen.getByTestId('inspector-label')).toBeInTheDocument();
  });
});

describe('bindings offer only what the component reads', () => {
  it('a metadata table gets a NAMESPACE and no field list', async () => {
    renderInspector(sectionOf('meta'));
    expect(await screen.findByTestId('inspector-binding-namespace')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-binding-fields')).toBeNull();
    expect(screen.queryByTestId('inspector-binding-asset-type')).toBeNull();
  });

  it('a field group gets BOTH a namespace and a field list', async () => {
    renderInspector(sectionOf('facts'));
    expect(await screen.findByTestId('inspector-binding-namespace')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-binding-fields')).toBeInTheDocument();
  });

  it('an asset section gets the asset type and no field list', async () => {
    renderInspector(sectionOf('gallery'));
    expect(await screen.findByTestId('inspector-binding-asset-type')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-binding-fields')).toBeNull();
    // And no namespace control of any kind — neither the picker nor its unavailable state,
    // which is what a component that does not declare the binding must show for it.
    expect(screen.queryByTestId('inspector-binding-namespace')).toBeNull();
    expect(screen.queryByTestId('inspector-namespace-unknown')).toBeNull();
  });

  it('a help block gets NO bindings group at all', () => {
    /*
      It declares none, so there is nothing to offer — and a "Content bindings" heading over an
      empty space would imply otherwise. Asserted on the GROUP, not on the controls: a group
      that renders with no children passes a control-absence check while still putting a
      promise on screen.
    */
    renderInspector(sectionOf('help'));
    expect(screen.queryByTestId('inspector-bindings-group')).toBeNull();
    expect(screen.queryByTestId('inspector-binding-namespace')).toBeNull();
    expect(screen.queryByTestId('inspector-binding-fields')).toBeNull();
  });

  it('a graph launcher gets no bindings group either', () => {
    renderInspector(sectionOf('graph'));
    expect(screen.queryByTestId('inspector-bindings-group')).toBeNull();
  });

  it('narrows a timeline’s fields to the types it can render', async () => {
    /*
      ENTITYVIEW-022 is "needs at least one bound field of type date/datetime/timerange".
      Offering only those fields makes the rule unreachable through the picker — and the
      hint names the narrowing rather than leaving the shorter list unexplained.
    */
    const user = userEvent.setup();
    renderInspector(sectionOf('when'));
    const add = await screen.findByTestId('inspector-binding-fields-add');
    expect(screen.getByTestId('inspector-binding-fields-narrowed')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.FIELDS_NARROWED'
    );

    // The OFFERED list, not just the hint: `born` is a date, `fullName` is a string, and a
    // timeline bound only to strings is exactly what ENTITYVIEW-022 refuses.
    await user.click(within(add).getByRole('button'));
    expect(await screen.findByRole('option', { name: 'born' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'fullName' })).toBeNull();
  });

  it('states the 200-field cap without claiming this type is capped', async () => {
    renderInspector(sectionOf('facts'));
    expect(await screen.findByTestId('inspector-field-cap')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.FIELD_CAP:200'
    );
  });

  it('a relationship section gets a direction, and says the page DERIVES it when unset', async () => {
    renderInspector(sectionOf('credits'));
    expect(await screen.findByTestId('inspector-binding-direction')).toBeInTheDocument();
    // Unbound is not unconfigured: the renderer derives direction from the endpoints.
    expect(screen.getByTestId('inspector-direction-derived')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.DIRECTION_DERIVED'
    );
  });
});

describe('a field list has THREE empty states, and they stay three things', () => {
  it('says the fields are UNKNOWN when the capabilities read fails', async () => {
    /*
      The distinction the whole `fieldOptionsFor` contract exists for. An empty picker reads
      as "this type has no fields you may bind", which is how an author comes to delete a
      correct binding — so a failed read says so instead.
    */
    mockGet.mockImplementation((url: string) => {
      const path = String(url).split('?')[0];
      if (path === 'schemas/capabilities') return Promise.reject(new Error('nope'));
      if (path === 'entities/types') return Promise.resolve({ data: { items: ENTITY_TYPES } });
      if (path === 'entities/relationship-types')
        return Promise.resolve({ data: { items: RELATIONSHIP_TYPES } });
      return Promise.resolve({ data: { items: [] } });
    });
    renderInspector(sectionOf('facts'));
    expect(await screen.findByTestId('inspector-binding-fields-unknown')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.FIELDS_UNKNOWN'
    );
    // And no cap footnote: there is no list to bound.
    expect(screen.queryByTestId('inspector-field-cap')).toBeNull();
  });

  it('says NOTHING BOUND when the list is empty but the type resolved', async () => {
    renderInspector(sectionOf('facts'));
    expect(await screen.findByTestId('inspector-binding-fields-empty')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.NO_ROWS'
    );
  });

  it('lists the bound fields as removable, ordered rows', async () => {
    const bound = {
      ...BODY,
      sections: BODY.sections!.map((section) =>
        section.id === 'facts'
          ? { ...section, bindings: { fields: ['fullName', 'born'] } }
          : section
      ),
    } as ViewDefinitionBody;
    const { props } = renderInspector(sectionOf('facts'), { body: bound });
    expect(await screen.findByTestId('inspector-binding-fields-row-fullName')).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByTestId('inspector-binding-fields-remove-born'));
    expect(props.onSetBinding).toHaveBeenCalledWith('facts', 'fields', ['fullName']);

    // Order is content — the composite subtitle and the badge row both render in it.
    await user.click(screen.getByTestId('inspector-binding-fields-down-fullName'));
    expect(props.onSetBinding).toHaveBeenCalledWith('facts', 'fields', ['born', 'fullName']);
  });
});

describe('the relationship profile', () => {
  it('is absent for a component that does not read one', () => {
    /*
      ENTITYVIEW-012 refuses an inert `relationshipProfile`, so offering the form on a field
      group would invite a blocking finding. The refusal lives in the group itself — the pane
      deliberately does not gate it a second time, because one rule with two enforcement
      points is one rule that can disagree with itself.

      (It used to say "a timeline" here. A timeline now READS a
      profile — one lane per counterpart — so it is asserted present below instead.)
    */
    renderInspector(sectionOf('facts'));
    expect(screen.queryByTestId('inspector-profile-relationship')).toBeNull();
    expect(screen.queryByTestId('inspector-profile-unbound')).toBeNull();
    // Nor on a metadata table, an asset section or a help block.
    renderInspector(sectionOf('meta'));
    expect(screen.queryByTestId('inspector-profile-unbound')).toBeNull();
    renderInspector(sectionOf('gallery'));
    expect(screen.queryByTestId('inspector-profile-unbound')).toBeNull();
    renderInspector(sectionOf('help'));
    expect(screen.queryByTestId('inspector-profile-unbound')).toBeNull();
  });

  it.each([
    ['where', 'map', 'VIEW_BUILDER.INSPECTOR.PROFILE_MAP_NOTE'],
    ['when', 'timeline', 'VIEW_BUILDER.INSPECTOR.PROFILE_TIMELINE_NOTE'],
  ])(
    'is offered on the %s %s as its SECOND source, "Related entities", with only the controls it reads',
    async (id, _component, note) => {
      const bound = withProfileOn(id, { relationshipType: 'performedIn' });
      renderInspector(sectionOf(id), { body: bound });
      // Wait for the catalogue: until it answers the group says so rather than offering
      // a relationship select.
      await screen.findByTestId('inspector-profile-relationship');
      const group = screen.getByTestId('inspector-profile-group');
      expect(group).toHaveTextContent('VIEW_BUILDER.INSPECTOR.PROFILE_GROUP_RELATED');
      expect(within(group).getByTestId('inspector-profile-relationship')).toBeInTheDocument();
      expect(within(group).getByTestId('inspector-profile-source-note')).toHaveTextContent(note);
      // Read by a map/timeline: the edge fields (colour + dates), sort, page size.
      expect(within(group).getByTestId('inspector-profile-edge-fields')).toBeInTheDocument();
      expect(within(group).getByTestId('inspector-profile-edge-category-note')).toBeInTheDocument();
      expect(within(group).getByTestId('inspector-profile-sort-field')).toBeInTheDocument();
      expect(within(group).getByTestId('inspector-profile-page-size')).toBeInTheDocument();
      // NOT read: it draws no list, so these would be controls nothing reads.
      expect(within(group).queryByTestId('inspector-profile-renderer')).toBeNull();
      expect(within(group).queryByTestId('inspector-profile-target-fields')).toBeNull();
      expect(within(group).queryByTestId('inspector-profile-preview-size')).toBeNull();
    }
  );

  it('names a map’s own field list "Own fields", beside the related source', async () => {
    const map = renderInspector(sectionOf('where'));
    expect(await screen.findByTestId('inspector-binding-fields')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.OWN_FIELDS_FIELD'
    );
    expect(screen.getByTestId('inspector-binding-own-fields-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.OWN_FIELDS_MAP_HINT'
    );
    map.unmount();
    // A field group has one source, so it keeps the plain label and no second-source note.
    renderInspector(sectionOf('facts'));
    expect(await screen.findByTestId('inspector-binding-fields')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.FIELDS_FIELD'
    );
    expect(screen.queryByTestId('inspector-binding-own-fields-note')).toBeNull();
  });

  it('offers the catalogue, and waits before it claims there is nothing', async () => {
    renderInspector(sectionOf('credits'));
    expect(await screen.findByTestId('inspector-profile-relationship')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-profile-unbound')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.PROFILE_UNBOUND'
    );
  });

  it('offers only the renderers that DRAW differently', async () => {
    const bound = withProfile({ relationshipType: 'performedIn' });
    const user = userEvent.setup();
    renderInspector(sectionOf('credits'), { body: bound });
    await user.click(await screen.findByTestId('inspector-profile-renderer'));
    /*
      `table`, `timeline` and `sequence-strip` all degrade to `list` in the renderer, so
      offering them would put three options on screen that quietly do the same thing as a
      fourth.
    */
    expect(await screen.findByText('VIEW_BUILDER.RENDERER.LIST')).toBeInTheDocument();
    expect(screen.getByText('VIEW_BUILDER.RENDERER.CARDS')).toBeInTheDocument();
    expect(screen.queryByText('VIEW_BUILDER.RENDERER.TABLE')).toBeNull();
  });

  it('keeps a STORED degrading renderer visible, and explains it', async () => {
    // Opening the inspector must not silently rewrite a stored value; the note is how the
    // author learns why the section looks like a list.
    const bound = withProfile({ relationshipType: 'performedIn', renderer: 'table' });
    renderInspector(sectionOf('credits'), { body: bound });
    expect(await screen.findByTestId('inspector-profile-renderer-degrades')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.RENDERER_DEGRADES:table'
    );
  });

  it('caps the preview size at the page size, so the blocking rule is unreachable', async () => {
    // ENTITYVIEW-018: previewSize ≤ pageSize, blocking. The input cannot produce it.
    const bound = withProfile({ relationshipType: 'performedIn', pageSize: 10 });
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'), { body: bound });
    // The `Input` primitive puts a `data-testid` on the RAC TextField WRAPPER (a div), so
    // the control itself has to be reached through it — typing at the wrapper does nothing.
    const field = await screen.findByTestId('inspector-profile-preview-size');
    // PASTED, not typed: the input is controlled off the document, and a `type` would deliver
    // one digit per keystroke — never a value above the page size to clamp.
    await user.click(field);
    await user.paste('99');
    expect(props.onSetProfile).toHaveBeenCalledWith('credits', { previewSize: 10 });
  });

  it('offers the two sort fields the server accepts, and nothing else', async () => {
    const bound = withProfile({ relationshipType: 'performedIn' });
    const user = userEvent.setup();
    renderInspector(sectionOf('credits'), { body: bound });
    await user.click(await screen.findByTestId('inspector-profile-sort-field'));
    expect(await screen.findByText('VIEW_BUILDER.INSPECTOR.SORT_CREATEDAT')).toBeInTheDocument();
    expect(screen.getByText('VIEW_BUILDER.INSPECTOR.SORT_TITLE')).toBeInTheDocument();
  });

  it('offers edge fields as free rows, and says why there is no picker', async () => {
    // On the LIST: a table's columns are one list of their own (see the columns editor).
    const bound = withProfileOn('cast', { relationshipType: 'performedIn' });
    renderInspector(sectionOf('cast'), { body: bound });
    expect(await screen.findByTestId('inspector-profile-edge-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.EDGE_FIELDS_HINT'
    );
    expect(screen.getByTestId('inspector-profile-edge-add')).toBeInTheDocument();
  });

  it('picks edge fields from the contract when the catalog lists them', async () => {
    /*
      The relationship-type catalog carries each contract's field summary, so the rows are a
      picker over the fields its links carry: no name the link does not carry can be typed,
      and a stored name it does not carry is named as unresolved rather than shown as fine.
    */
    mockGet.mockImplementation((url: string) => {
      const path = String(url).split('?')[0];
      if (path === 'schemas/capabilities') return Promise.resolve({ data: CAPABILITIES });
      if (path === 'entities/types') return Promise.resolve({ data: { items: ENTITY_TYPES } });
      if (path === 'entities/relationship-types')
        return Promise.resolve({
          data: {
            items: [
              {
                ...RELATIONSHIP_TYPES[0],
                edgeFields: [
                  {
                    name: 'role',
                    displayName: 'Role',
                    type: 'string',
                    allowedValues: null,
                    required: false,
                    editable: true,
                    systemDefined: false,
                  },
                  {
                    name: 'billing',
                    displayName: 'Billing',
                    type: 'string',
                    allowedValues: ['lead', 'supporting'],
                    required: false,
                    editable: true,
                    systemDefined: false,
                  },
                ],
              },
            ],
          },
        });
      return Promise.resolve({ data: {} });
    });
    const bound = withProfileOn('cast', {
      relationshipType: 'performedIn',
      edgeFields: ['role', 'nickname'],
    });
    renderInspector(sectionOf('cast'), { body: bound });

    expect(await screen.findByTestId('inspector-profile-edge-fields-row-role')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-profile-edge-fields-unresolved')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.ROWS_UNRESOLVED'
    );
    // No free-text rows and no "type the names" note once the contract says what it carries.
    expect(screen.queryByTestId('inspector-profile-edge-field-0')).toBeNull();
    expect(screen.queryByTestId('inspector-profile-edge-note')).toBeNull();
  });

  it('offers hierarchy cards the TYPE only', async () => {
    const hierarchy = {
      ...BODY,
      sections: [
        {
          id: 'chain',
          component: 'hierarchy-cards',
          relationshipProfile: { relationshipType: 'performedIn' },
        },
      ],
    } as ViewDefinitionBody;
    renderInspector(sectionOf('chain'), { body: hierarchy });
    expect(await screen.findByTestId('inspector-profile-hierarchy-note')).toBeInTheDocument();
    // It draws the whole ancestor chain, so paging and sort do not apply to it.
    expect(screen.queryByTestId('inspector-profile-page-size')).toBeNull();
    expect(screen.queryByTestId('inspector-profile-sort-field')).toBeNull();
  });
});

describe('style presets are offered only where something reads them', () => {
  it('an asset section gets an aspect', async () => {
    const user = userEvent.setup();
    renderInspector(sectionOf('gallery'));
    await user.click(screen.getByTestId('inspector-tab-style'));
    expect(screen.getByTestId('inspector-style-aspect')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-style-density')).toBeNull();
  });

  it('a relationship list on the CARDS renderer gets density and NOT aspect', async () => {
    /*
      The two presets have different consumers: `assetAspectClass` is asset-only, and
      `densityOf` is read by the two card-driven relationship renderers. Offering aspect here
      would author a key nothing reads on this component.
    */
    const cards = withRenderer('cast', 'cards');
    const user = userEvent.setup();
    renderInspector(sectionOf('cast'), { body: cards });
    await user.click(screen.getByTestId('inspector-tab-style'));
    expect(screen.getByTestId('inspector-style-density')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-style-aspect')).toBeNull();
  });

  it('a relationship list on the DEFAULT renderer gets no density, and is told why', async () => {
    /*
      `RelationshipListSection` reads `densityOf` in its CARDS branch only, and the default
      (absent) renderer is the list — so on the most common configuration in the feature the
      preset is validated and inert. Gating on the component alone put a live-looking select
      on screen that did nothing, which is the exact failure `densityOf` was added to fix.
    */
    const user = userEvent.setup();
    renderInspector(sectionOf('cast'));
    await user.click(screen.getByTestId('inspector-tab-style'));
    expect(screen.queryByTestId('inspector-style-density')).toBeNull();
    // And it is reachable, so the hint says how rather than just saying no.
    expect(screen.getByTestId('inspector-style-density-needs-cards')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.DENSITY_NEEDS_CARDS'
    );
  });

  it('hierarchy cards ALWAYS get density — they have no renderer to switch', async () => {
    const hierarchy = {
      ...BODY,
      sections: [{ id: 'chain', component: 'hierarchy-cards' }],
    } as ViewDefinitionBody;
    const user = userEvent.setup();
    renderInspector(sectionOf('chain'), { body: hierarchy });
    await user.click(screen.getByTestId('inspector-tab-style'));
    expect(screen.getByTestId('inspector-style-density')).toBeInTheDocument();
  });

  it('writes and CLEARS the density, because absent is a different document', async () => {
    // Absent means the registry's `compact` answers; an authored `compact` is a claim someone
    // chose it. A RAC select cannot return to no selection, so the clear is its own control.
    const cards = withRenderer('cast', 'cards');
    const user = userEvent.setup();
    const first = renderInspector(sectionOf('cast'), { body: cards });
    await user.click(screen.getByTestId('inspector-tab-style'));
    await user.click(within(screen.getByTestId('inspector-style-density')).getByRole('button'));
    await user.click(
      await screen.findByRole('option', { name: 'VIEW_BUILDER.INSPECTOR.DENSITY_COMFORTABLE' })
    );
    expect(first.props.onSetStyle).toHaveBeenCalledWith('cast', { density: 'comfortable' });

    first.unmount();
    const styled = {
      ...cards,
      sections: cards.sections!.map((section) =>
        section.id === 'cast' ? { ...section, style: { density: 'comfortable' as const } } : section
      ),
    } as ViewDefinitionBody;
    const second = renderInspector(sectionOf('cast'), { body: styled });
    await user.click(screen.getByTestId('inspector-tab-style'));
    await user.click(screen.getByTestId('inspector-style-density-clear'));
    expect(second.props.onSetStyle).toHaveBeenCalledWith('cast', { density: null });
  });

  it('offers no clear for an UNSET preset — there is nothing to clear', async () => {
    const user = userEvent.setup();
    renderInspector(sectionOf('gallery'));
    await user.click(screen.getByTestId('inspector-tab-style'));
    expect(screen.getByTestId('inspector-style-aspect')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-style-aspect-clear')).toBeNull();
  });

  it('writes the aspect preset from the closed enum', async () => {
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('gallery'));
    await user.click(screen.getByTestId('inspector-tab-style'));
    await user.click(within(screen.getByTestId('inspector-style-aspect')).getByRole('button'));
    await user.click(await screen.findByRole('option', { name: '4:5' }));
    expect(props.onSetStyle).toHaveBeenCalledWith('gallery', { aspect: '4:5' });
  });

  it('a timeline gets NO presets, and is told so rather than shown grey boxes', async () => {
    const user = userEvent.setup();
    renderInspector(sectionOf('when'));
    await user.click(screen.getByTestId('inspector-tab-style'));
    expect(screen.getByTestId('inspector-style-none')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.STYLE_NONE'
    );
  });

  it('never offers a VARIANT control', async () => {
    /*
      `style.variant` is a free-form string the schema claims is "validated against the
      registry at the semantic stage" — there is no such validation and no such registry, and
      nothing renders it. A text box with no vocabulary, no validation and no effect is the
      dead affordance this feature keeps removing. Filed, not shipped.
    */
    const user = userEvent.setup();
    renderInspector(sectionOf('gallery'));
    await user.click(screen.getByTestId('inspector-tab-style'));
    expect(screen.queryByTestId('inspector-style-variant')).toBeNull();
  });

  it('points at Layout for span rather than authoring `style.span`', async () => {
    const user = userEvent.setup();
    renderInspector(sectionOf('gallery'));
    await user.click(screen.getByTestId('inspector-tab-style'));
    expect(screen.getByTestId('inspector-style-span-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.SPAN_IN_LAYOUT'
    );
  });

  it('tags an unset preset as the platform default', async () => {
    const user = userEvent.setup();
    renderInspector(sectionOf('gallery'));
    await user.click(screen.getByTestId('inspector-tab-style'));
    expect(screen.getByTestId('inspector-style-aspect-provenance')).toHaveAttribute(
      'data-provenance',
      'registry'
    );
  });
});

describe('editing is offered only to the components that read it', () => {
  it('a metadata table gets the toggle, with the two-key rule stated', async () => {
    renderInspector(sectionOf('meta'));
    expect(await screen.findByTestId('inspector-inline-editing')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-inline-editing-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.INLINE_EDITING_HINT'
    );
  });

  it('a gallery does NOT', () => {
    // `inlineEditing: true` on a gallery validates clean and does nothing — no rule catches
    // it — so the toggle must not exist there.
    renderInspector(sectionOf('gallery'));
    expect(screen.queryByTestId('inspector-inline-editing')).toBeNull();
  });
});

describe('actions', () => {
  it('adds, edits and removes a workflow row at HEADER scope', async () => {
    const user = userEvent.setup();
    const { props, unmount } = renderInspector({ kind: 'header' });
    await user.click(screen.getByTestId('inspector-action-add'));
    expect(props.onAddAction).toHaveBeenCalledWith('header');
    unmount();

    const withAction = {
      ...BODY,
      actions: [{ placement: 'header', actionType: 'workflow-trigger', workflowId: 'wf' }],
    } as ViewDefinitionBody;
    const second = renderInspector({ kind: 'header' }, { body: withAction });
    const workflow = await screen.findByTestId('inspector-action-workflow-0');
    // Picked by NAME from the pipelines list — no raw id is typed — and the id
    // is what lands on the slot.
    const trigger = within(workflow).getByRole('button');
    expect(trigger).toHaveTextContent('Review workflow');
    await user.click(trigger);
    await user.click(screen.getByRole('option', { name: 'Second workflow' }));
    expect(second.props.onSetAction).toHaveBeenCalledWith(0, { workflowId: 'wf-two' });
    await user.click(screen.getByTestId('inspector-action-remove-0'));
    expect(second.props.onRemoveAction).toHaveBeenCalledWith(0);
  });

  it('keeps an unlisted workflow id selectable rather than blanking the action', async () => {
    const withGhost = {
      ...BODY,
      actions: [{ placement: 'header', actionType: 'workflow-trigger', workflowId: 'wf-gone' }],
    } as ViewDefinitionBody;
    renderInspector({ kind: 'header' }, { body: withGhost });
    const workflow = await screen.findByTestId('inspector-action-workflow-0');
    expect(within(workflow).getByRole('button')).toHaveTextContent('wf-gone');
  });

  it('asks the pipelines list for its maximum page, not the 20-row default', async () => {
    const withAction = {
      ...BODY,
      actions: [{ placement: 'header', actionType: 'workflow-trigger', workflowId: 'wf' }],
    } as ViewDefinitionBody;
    renderInspector({ kind: 'header' }, { body: withAction });
    await screen.findByTestId('inspector-action-workflow-0');
    expect(mockUsePipelines).toHaveBeenCalledWith({ pageSize: 100 });
  });

  /**
   * INVERTS this row's claim, because the claim changed.
   *
   * It used to assert that section scope offers no "Add action" at all — correct while
   * nothing drew a `section`, `row` or `selection` slot. All three now render, so the
   * suppression became a product that hid three shipped placements from every author.
   */
  it('invites a section AND a row action on a relationship table', async () => {
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'));

    await user.click(await screen.findByTestId('inspector-action-add-section'));
    expect(props.onAddAction).toHaveBeenCalledWith('section', 'credits');

    await user.click(screen.getByTestId('inspector-action-add-row'));
    expect(props.onAddAction).toHaveBeenCalledWith('row', 'credits');

    // NOT an asset component, so `selection` would be refused by ENTITYVIEW-017 — it must
    // not be offerable here.
    expect(screen.queryByTestId('inspector-action-add-selection')).toBeNull();
    // The page-level placement belongs to header scope only.
    expect(screen.queryByTestId('inspector-action-add')).toBeNull();
  });

  /**
   * The two containment rules cannot be authored IN from this surface. A refusal an author
   * never sees beats one they have to decode from a findings panel.
   */
  it('offers selection on a gallery but NOT row, because a gallery has no rows', async () => {
    renderInspector(sectionOf('gallery'));

    expect(await screen.findByTestId('inspector-action-add-section')).toBeInTheDocument();
    // `asset-gallery` is an asset component (017 satisfied) and is NOT `offers_rows`
    // (039 would refuse a row slot).
    expect(screen.getByTestId('inspector-action-add-selection')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-action-add-row')).toBeNull();
  });

  it('offers all three on an asset TABLE, which admits both rules', async () => {
    renderInspector(sectionOf('assetTable'));

    expect(await screen.findByTestId('inspector-action-add-section')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-action-add-row')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-action-add-selection')).toBeInTheDocument();
  });

  it('offers only section on a component with neither rows nor selection', async () => {
    renderInspector(sectionOf('meta'));

    expect(await screen.findByTestId('inspector-action-add-section')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-action-add-row')).toBeNull();
    expect(screen.queryByTestId('inspector-action-add-selection')).toBeNull();
  });

  /**
   * The inert hint is now for the ONE placement nothing draws.
   *
   * Until all four placements shipped it fired for every non-header slot, which meant the product told an
   * author that `section`, `row` and `selection` never appear on a page at the moment all
   * three did.
   */
  it('says a SECTION slot is live, and a relationship-contextual slot is not', async () => {
    const live = {
      ...BODY,
      actions: [
        {
          placement: 'section',
          actionType: 'workflow-trigger',
          workflowId: 'wf',
          sectionId: 'gallery',
        },
      ],
    } as ViewDefinitionBody;
    const first = renderInspector(sectionOf('gallery'), { body: live });
    await screen.findByTestId('inspector-action-0');
    expect(screen.queryByTestId('inspector-action-inert-0')).toBeNull();
    first.unmount();

    const reserved = {
      ...BODY,
      actions: [
        {
          placement: 'relationship-contextual',
          actionType: 'workflow-trigger',
          workflowId: 'wf',
          sectionId: 'gallery',
        },
      ],
    } as ViewDefinitionBody;
    renderInspector(sectionOf('gallery'), { body: reserved });
    expect(await screen.findByTestId('inspector-action-inert-0')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.ACTION_INERT:relationship-contextual'
    );
  });

  it('still lets an existing slot be removed', async () => {
    const withAction = {
      ...BODY,
      actions: [
        {
          placement: 'selection',
          actionType: 'workflow-trigger',
          workflowId: 'wf',
          sectionId: 'gallery',
        },
      ],
    } as ViewDefinitionBody;
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('gallery'), { body: withAction });
    await user.click(await screen.findByTestId('inspector-action-remove-0'));
    expect(props.onRemoveAction).toHaveBeenCalledWith(0);
  });

  it('offers a label and NO icon, visibility or confirmation control', async () => {
    /*
      The v1 authoring scope, enforced. There is no `icon` in the contract or the renderer,
      and `visibilityRules` / `confirmation` are RESERVED-not-evaluated — a confirmation
      toggle would store a promise no reader keeps.
    */
    const withAction = {
      ...BODY,
      actions: [{ placement: 'header', actionType: 'workflow-trigger', workflowId: 'wf' }],
    } as ViewDefinitionBody;
    renderInspector({ kind: 'header' }, { body: withAction });
    expect(await screen.findByTestId('inspector-action-label-0')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-action-icon-0')).toBeNull();
    expect(screen.queryByTestId('inspector-action-confirm-0')).toBeNull();
    expect(screen.queryByTestId('inspector-action-visibility-0')).toBeNull();
  });

  it('shows NO graph row on a section that is not the launcher', async () => {
    // The section-scope graph launch is the `graph-launcher` component. A row on a gallery
    // would claim this section launches something.
    renderInspector(sectionOf('gallery'));
    expect(screen.queryByTestId('inspector-action-graph-row')).toBeNull();
  });

  it('shows the graph row on a launcher section, and it cannot be removed', async () => {
    // The section-scope graph launch is not an action slot at all — it is this component plus
    // `graph.launchPoints.launcherSection`. So the row is a readout, and there is nothing to
    // remove because there is no slot.
    renderInspector(sectionOf('graph'));
    const row = await screen.findByTestId('inspector-action-graph-row');
    expect(row).toHaveAttribute('data-graph-placed', 'false');
    expect(screen.getByTestId('inspector-action-graph-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.GRAPH_ROW_OFF'
    );
  });
});

describe('the header scope', () => {
  it('tags an unbound title with the PRESENTATION field it falls back to', async () => {
    renderInspector({ kind: 'header' });
    const tag = await screen.findByTestId('inspector-header-title-provenance');
    expect(tag).toHaveAttribute('data-provenance', 'presentation');
    expect(tag).toHaveTextContent('VIEW_BUILDER.INSPECTOR.FROM_PRESENTATION_FIELD:fullName');
  });

  it('drops the tag once the author binds — overriding replaces it', async () => {
    const bound = { ...BODY, header: { titleBinding: 'stageName' } } as ViewDefinitionBody;
    renderInspector({ kind: 'header' }, { body: bound });
    await screen.findByTestId('inspector-header-title');
    expect(screen.queryByTestId('inspector-header-title-provenance')).toBeNull();
  });

  it('offers badge bindings as removable rows', async () => {
    const bound = {
      ...BODY,
      header: { badgeBindings: ['born'] },
    } as ViewDefinitionBody;
    const user = userEvent.setup();
    const { props } = renderInspector({ kind: 'header' }, { body: bound });
    await user.click(await screen.findByTestId('inspector-header-badges-remove-born'));
    expect(props.onSetHeaderList).toHaveBeenCalledWith('badgeBindings', []);
  });

  it('says the identity image always renders, so key art is not an on switch', async () => {
    renderInspector({ kind: 'header' });
    expect(await screen.findByTestId('inspector-header-key-art-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.KEY_ART_HINT'
    );
  });
});

describe('the view scope', () => {
  it('offers the arrangement with a LOSSLESS migration note', async () => {
    renderInspector({ kind: 'view' });
    expect(await screen.findByTestId('inspector-arrangement')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-arrangement-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.ARRANGEMENT_NOTE_RAIL'
    );
  });

  it('reads out the jump bar rather than offering a control for it', async () => {
    // The jump bar is a consequence of the bands, not a setting. An author who wants chips
    // adds a group.
    renderInspector({ kind: 'view' });
    expect(await screen.findByTestId('inspector-jump-bar-readout')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.JUMP_BAR_CHIPS'
    );
  });

  it('hides the graph detail until the graph is enabled', async () => {
    renderInspector({ kind: 'view' });
    expect(await screen.findByTestId('inspector-graph-enabled')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-graph-depths')).toBeNull();
    expect(screen.getByTestId('inspector-graph-off-note')).toBeInTheDocument();
  });

  it('offers launch points, depths and a registry-populated allow list when enabled', async () => {
    const enabled = {
      ...BODY,
      graph: { enabled: true, launchPoints: { headerAction: true, launcherSection: true } },
    } as ViewDefinitionBody;
    renderInspector({ kind: 'view' }, { body: enabled });
    expect(await screen.findByTestId('inspector-graph-header-action')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-graph-depth-3')).toBeInTheDocument();
    // Registry-populated: a free-text list would let a typo filter the graph to nothing.
    expect(await screen.findByTestId('inspector-graph-allow-performedIn')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-graph-launch-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.LAUNCH_REQUIRED'
    );
  });

  it('REFUSES to turn the last launch point off, and says so instead of snapping back', async () => {
    /*
      `setGraph` synthesises a launch point straight back to hold ENTITYVIEW-015, so a switch
      that appeared to turn the last one off would flip back under the author's finger with no
      explanation. Disabled plus a reason is the honest form of the same rule.
    */
    const enabled = {
      ...BODY,
      graph: { enabled: true, launchPoints: { headerAction: true } },
    } as ViewDefinitionBody;
    renderInspector({ kind: 'view' }, { body: enabled });
    // The `Switch` primitive puts `data-testid` on the RAC `<label>` wrapper, which is not a
    // form control — so `toBeDisabled` cannot see it and `data-disabled` is the real handle.
    const header = await screen.findByTestId('inspector-graph-header-action');
    expect(header).toHaveAttribute('data-disabled', 'true');
    expect(screen.getByTestId('inspector-graph-launcher-section')).not.toHaveAttribute(
      'data-disabled'
    );
    expect(screen.getByTestId('inspector-graph-launch-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.LAUNCH_LAST'
    );
  });

  it('draws the allowed depths as real toggles, not identical ghost buttons', async () => {
    /*
      The first version used the ghost `Button` with `aria-pressed`, which draws the pressed
      and unpressed states IDENTICALLY — so the allowed subset was legible to a screen reader
      and invisible to everyone else. And the row is a labelled `group`, because five
      unlabelled digits do not say what they are five of.
    */
    const enabled = {
      ...BODY,
      graph: { enabled: true, launchPoints: { headerAction: true }, allowedDepths: [1, 2] },
    } as ViewDefinitionBody;
    const user = userEvent.setup();
    const { props } = renderInspector({ kind: 'view' }, { body: enabled });
    const row = await screen.findByTestId('inspector-graph-depths');
    expect(row).toHaveAttribute('role', 'group');
    expect(row).toHaveAttribute('aria-labelledby');
    expect(screen.getByTestId('inspector-graph-depth-2')).toHaveAttribute('data-selected', 'true');
    expect(screen.getByTestId('inspector-graph-depth-4')).not.toHaveAttribute('data-selected');

    await user.click(screen.getByTestId('inspector-graph-depth-4'));
    expect(props.onSetGraph).toHaveBeenCalledWith({ allowedDepths: [1, 2, 4] });
  });

  it('writes and clears the DEFAULT depth', async () => {
    const enabled = {
      ...BODY,
      graph: { enabled: true, launchPoints: { headerAction: true }, defaultDepth: 2 },
    } as ViewDefinitionBody;
    const user = userEvent.setup();
    const { props } = renderInspector({ kind: 'view' }, { body: enabled });
    await user.click(screen.getByTestId('inspector-graph-default-depth-clear'));
    expect(props.onSetGraph).toHaveBeenCalledWith({ defaultDepth: null });
  });

  it('writes the arrangement, and offers NO clear for it', async () => {
    // Every view has an arrangement — absent resolves to `rail` — so there is no cleared
    // state to offer, only the other choice.
    const user = userEvent.setup();
    const { props } = renderInspector({ kind: 'view' });
    await user.click(within(screen.getByTestId('inspector-arrangement')).getByRole('button'));
    await user.click(
      await screen.findByRole('option', { name: 'VIEW_BUILDER.ARRANGEMENT.STACKED' })
    );
    expect(props.onSetArrangement).toHaveBeenCalledWith('stacked');
    expect(screen.queryByTestId('inspector-arrangement-clear')).toBeNull();
  });

  it('reports the launcher-section rule the FORM cannot fix', async () => {
    // Turning the launch point on with no visible `graph-launcher` section is a blocking
    // finding that needs a section on the canvas, so the pane reports it instead of
    // pretending it can resolve it.
    const enabled = {
      ...BODY,
      sections: BODY.sections!.filter((section) => section.component !== 'graph-launcher'),
      graph: { enabled: true, launchPoints: { launcherSection: true } },
    } as ViewDefinitionBody;
    renderInspector({ kind: 'view' }, { body: enabled });
    expect(await screen.findByTestId('inspector-graph-launcher-missing')).toBeInTheDocument();
  });
});

describe('the catalogue reads are gated', () => {
  it('reads NO namespace list for a section that has no namespace binding', async () => {
    renderInspector(sectionOf('gallery'));
    await screen.findByTestId('inspector-binding-asset-type');
    const paths = mockGet.mock.calls.map(([url]) => String(url).split('?')[0]);
    expect(paths).not.toContain('schemas/blocks');
  });

  it('reads the namespace list for a metadata section', async () => {
    renderInspector(sectionOf('meta'));
    await waitFor(() => {
      const paths = mockGet.mock.calls.map(([url]) => String(url).split('?')[0]);
      expect(paths).toContain('schemas/blocks');
    });
  });

  it('reads NOTHING for a section that binds nothing', async () => {
    /*
      Every one of the four catalogues is gated, and this is the section that proves it. The
      first version left the type and relationship-type reads ungated on the theory that "the
      canvas reads them" — it does not: the canvas renders the registry components
      with `entityId: ''`, which is exactly how it reads nothing. So opening the inspector on
      a help block took the page-open read set from one request to three.
    */
    renderInspector(sectionOf('help'));
    expect(await screen.findByTestId('inspector-help-body-field')).toBeInTheDocument();
    const paths = mockGet.mock.calls.map(([url]) => String(url).split('?')[0]);
    expect(paths).not.toContain('schemas/capabilities');
    expect(paths).not.toContain('schemas/blocks');
    expect(paths).not.toContain('entities/types');
    expect(paths).not.toContain('entities/relationship-types');
  });

  it('reads the ENTITY TYPES only for the header, which is the only Block reader', async () => {
    renderInspector({ kind: 'header' });
    await waitFor(() => {
      const paths = mockGet.mock.calls.map(([url]) => String(url).split('?')[0]);
      expect(paths).toContain('entities/types');
    });
    // The header has no relationship control of any kind.
    const paths = mockGet.mock.calls.map(([url]) => String(url).split('?')[0]);
    expect(paths).not.toContain('entities/relationship-types');
  });

  it('reads the RELATIONSHIP TYPES for a profile section and for the view scope', async () => {
    const first = renderInspector(sectionOf('credits'));
    await waitFor(() => {
      const paths = mockGet.mock.calls.map(([url]) => String(url).split('?')[0]);
      expect(paths).toContain('entities/relationship-types');
    });
    first.unmount();

    mockGet.mockClear();
    renderInspector({ kind: 'view' });
    await waitFor(() => {
      const paths = mockGet.mock.calls.map(([url]) => String(url).split('?')[0]);
      expect(paths).toContain('entities/relationship-types');
    });
  });
});

describe('every optional select can be returned to unset', () => {
  /*
    A RAC `Select` runs with `disallowEmptySelection` and its wrapper filters `null`, so the
    listbox can never deliver "no selection". For a required, closed choice that is correct.
    For an OPTIONAL contract key it is a one-way door: absent is what makes the registry
    default answer, and an author who bound one and changed their mind had no way back. Each
    of these is a key the contract marks optional.
  */
  it('clears the relationship type, which clears the whole profile', async () => {
    const bound = withProfile({ relationshipType: 'performedIn' });
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'), { body: bound });
    await user.click(await screen.findByTestId('inspector-profile-relationship-clear'));
    expect(props.onSetProfile).toHaveBeenCalledWith('credits', { relationshipType: null });
  });

  it('clears the renderer and the sort field', async () => {
    const bound = withProfile({
      relationshipType: 'performedIn',
      renderer: 'cards',
      sort: { field: 'title', direction: 'asc' },
    });
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'), { body: bound });
    await user.click(await screen.findByTestId('inspector-profile-renderer-clear'));
    expect(props.onSetProfile).toHaveBeenCalledWith('credits', { renderer: null });
    await user.click(screen.getByTestId('inspector-profile-sort-field-clear'));
    expect(props.onSetProfile).toHaveBeenCalledWith('credits', { sort: null });
  });

  it('offers NO clear for the sort direction, which has a contract default', async () => {
    const bound = withProfile({
      relationshipType: 'performedIn',
      sort: { field: 'title', direction: 'asc' },
    });
    renderInspector(sectionOf('credits'), { body: bound });
    expect(await screen.findByTestId('inspector-profile-sort-direction')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-profile-sort-direction-clear')).toBeNull();
  });

  it('clears the namespace, the asset type and the direction', async () => {
    const user = userEvent.setup();
    const bound = {
      ...BODY,
      sections: BODY.sections!.map((section) =>
        section.id === 'meta'
          ? { ...section, bindings: { namespace: 'sch-person' } }
          : section.id === 'gallery'
            ? { ...section, bindings: { assetType: 'video' } }
            : section.id === 'cast'
              ? { ...section, bindings: { direction: 'incoming' } }
              : section
      ),
    } as ViewDefinitionBody;

    const meta = renderInspector(sectionOf('meta'), { body: bound });
    await user.click(await screen.findByTestId('inspector-binding-namespace-clear'));
    expect(meta.props.onSetBinding).toHaveBeenCalledWith('meta', 'namespace', null);
    meta.unmount();

    const gallery = renderInspector(sectionOf('gallery'), { body: bound });
    await user.click(await screen.findByTestId('inspector-binding-asset-type-clear'));
    expect(gallery.props.onSetBinding).toHaveBeenCalledWith('gallery', 'assetType', null);
    gallery.unmount();

    const cast = renderInspector(sectionOf('cast'), { body: bound });
    await user.click(await screen.findByTestId('inspector-binding-direction-clear'));
    expect(cast.props.onSetBinding).toHaveBeenCalledWith('cast', 'direction', null);
  });

  it('clears a header identity binding', async () => {
    const bound = { ...BODY, header: { titleBinding: 'fullName' } } as ViewDefinitionBody;
    const user = userEvent.setup();
    const { props } = renderInspector({ kind: 'header' }, { body: bound });
    await user.click(await screen.findByTestId('inspector-header-title-clear'));
    expect(props.onSetHeaderBinding).toHaveBeenCalledWith('titleBinding', null);
  });
});

describe('the selects WRITE what they offer', () => {
  it('writes a namespace binding', async () => {
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('meta'));
    const field = await screen.findByTestId('inspector-binding-namespace');
    await user.click(within(field).getByRole('button'));
    await user.click(await screen.findByRole('option', { name: 'Person schema' }));
    expect(props.onSetBinding).toHaveBeenCalledWith('meta', 'namespace', 'sch-person');
  });

  it('writes a relationship type from the catalogue', async () => {
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'));
    const field = await screen.findByTestId('inspector-profile-relationship');
    await user.click(within(field).getByRole('button'));
    await user.click(await screen.findByRole('option', { name: 'Performed in' }));
    expect(props.onSetProfile).toHaveBeenCalledWith('credits', {
      relationshipType: 'performedIn',
    });
  });

  it('writes a renderer, and a sort field that carries the default direction', async () => {
    const bound = withProfile({ relationshipType: 'performedIn' });
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'), { body: bound });
    const renderer = await screen.findByTestId('inspector-profile-renderer');
    await user.click(within(renderer).getByRole('button'));
    await user.click(await screen.findByRole('option', { name: 'VIEW_BUILDER.RENDERER.CARDS' }));
    expect(props.onSetProfile).toHaveBeenCalledWith('credits', { renderer: 'cards' });

    const sort = screen.getByTestId('inspector-profile-sort-field');
    await user.click(within(sort).getByRole('button'));
    await user.click(
      await screen.findByRole('option', { name: 'VIEW_BUILDER.INSPECTOR.SORT_TITLE' })
    );
    expect(props.onSetProfile).toHaveBeenCalledWith('credits', {
      sort: { field: 'title', direction: 'asc' },
    });
  });

  it('writes a direction override', async () => {
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('cast'));
    const field = await screen.findByTestId('inspector-binding-direction');
    await user.click(within(field).getByRole('button'));
    await user.click(
      await screen.findByRole('option', { name: 'VIEW_BUILDER.INSPECTOR.DIRECTION_INCOMING' })
    );
    expect(props.onSetBinding).toHaveBeenCalledWith('cast', 'direction', 'incoming');
  });

  it('writes a header identity binding, with its declared type shown in the option', async () => {
    const user = userEvent.setup();
    const { props } = renderInspector({ kind: 'header' });
    const field = await screen.findByTestId('inspector-header-title');
    await user.click(within(field).getByRole('button'));
    // The type is beside the name so an author is not guessing what a field holds.
    await user.click(await screen.findByRole('option', { name: 'fullName · string' }));
    expect(props.onSetHeaderBinding).toHaveBeenCalledWith('titleBinding', 'fullName');
  });
});

describe('the asset type offers only what the section can OPEN on', () => {
  it('offers the four chip types and NOT the five inert wire members', async () => {
    /*
      The wire enum has nine members; `initialAssetTypeChip` resolves a pinned type through the
      five fixed chips and falls back to `all` — with a logged warning — for anything else. So
      `caption`, `project`, `model`, `archive` and `other` validate clean and do nothing.
    */
    const user = userEvent.setup();
    renderInspector(sectionOf('gallery'));
    const field = await screen.findByTestId('inspector-binding-asset-type');
    await user.click(within(field).getByRole('button'));
    expect(await screen.findByRole('option', { name: 'video' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'document' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'caption' })).toBeNull();
    expect(screen.queryByRole('option', { name: 'archive' })).toBeNull();
  });

  it('keeps a STORED inert type visible and explains what actually happens', async () => {
    const bound = {
      ...BODY,
      sections: BODY.sections!.map((section) =>
        section.id === 'gallery' ? { ...section, bindings: { assetType: 'archive' } } : section
      ),
    } as ViewDefinitionBody;
    renderInspector(sectionOf('gallery'), { body: bound });
    expect(await screen.findByTestId('inspector-asset-type-inert')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.ASSET_TYPE_INERT:archive'
    );
  });

  it('reads out the saved-filter chips it cannot yet author', async () => {
    // `savedFilterChips` renders them and ENTITYVIEW-023 validates each predicate field, but
    // the predicate FIELD vocabulary is exposed by no API — so a builder here would be a
    // free-text form that ships chips matching nothing. Filed; said out loud meanwhile.
    const bound = {
      ...BODY,
      sections: BODY.sections!.map((section) =>
        section.id === 'gallery'
          ? { ...section, savedFilters: [{ label: 'Recent', predicate: { field: 'createdAt' } }] }
          : section
      ),
    } as ViewDefinitionBody;
    renderInspector(sectionOf('gallery'), { body: bound });
    expect(await screen.findByTestId('inspector-saved-filters-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.SAVED_FILTERS_PRESENT:1'
    );
  });
});

describe('the help block is authorable, which is the whole point of a help block', () => {
  it('offers a title and a body, and says the body is what makes it exist', async () => {
    /*
      Every other component reads its content from bindings over the entity's fields. A help
      block has none — its text is authored, which is why the schema carries `helpText` and
      fences it to this component. Without this group `HelpBlockSection`'s unbound state told
      the reader to "write it in the view builder", pointing at a form that did not exist.
    */
    renderInspector(sectionOf('help'));
    const field = await screen.findByTestId('inspector-help-body-field');
    expect(screen.getByTestId('inspector-help-title')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-help-body-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.HELP_UNBOUND'
    );

    const user = userEvent.setup();
    await user.click(field);
    await user.paste('Read this first.');
    const { props } = renderInspector(sectionOf('help'));
    expect(props).toBeDefined();
  });

  it('writes the body through the setter', async () => {
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('help'));
    const field = await screen.findByTestId('inspector-help-body-field');
    // This testid is on a wrapper <div> this file owns, not on the Input primitive,
    // so the textbox really is a descendant here.
    await user.click(within(field).getByRole('textbox'));
    await user.paste('Read this first.');
    expect(props.onSetHelpText).toHaveBeenCalledWith('help', { body: 'Read this first.' });
  });

  it('says the text is ESCAPED once there is text to escape', async () => {
    const bound = {
      ...BODY,
      sections: BODY.sections!.map((section) =>
        section.id === 'help' ? { ...section, helpText: { body: 'Careful.' } } : section
      ),
    } as ViewDefinitionBody;
    renderInspector(sectionOf('help'), { body: bound });
    expect(await screen.findByTestId('inspector-help-body-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.HELP_ESCAPED'
    );
  });

  it('is absent on every other component', () => {
    // The contract's `if/then` forbids `helpText` anywhere else, so a form for it elsewhere
    // would author a structurally invalid section.
    renderInspector(sectionOf('meta'));
    expect(screen.queryByTestId('inspector-help-body-field')).toBeNull();
  });
});

describe('the controls survive a real edit loop', () => {
  it('lets a multi-character edge-field name be TYPED', async () => {
    /*
      The rows were keyed `${index}-${field}`, so every character changed the key: React
      unmounted the input and mounted a fresh one, the row lost focus, and the next keystroke
      went nowhere — no name longer than one character could be entered. A row's identity is
      its slot in the list, which is what the index is.

      This needs the stateful harness. Against a frozen body the value never changes, so the
      key never changes and the defect is invisible — which is exactly why the first version
      of this test passed with the bug in place.
    */
    const bound = withProfileOn('cast', { relationshipType: 'performedIn', edgeFields: ['ro'] });
    const user = userEvent.setup();
    renderStateful(sectionOf('cast'), bound);
    const field = await screen.findByTestId('inspector-profile-edge-field-0');
    const input = field;
    await user.click(input);
    await user.type(input, 'le');
    expect(screen.getByTestId('inspector-profile-edge-field-0')).toHaveValue('role');
  });

  it('CLEARS a bound select back to empty, rather than going uncontrolled', async () => {
    /*
      `selectedKey={value ?? undefined}` looks harmless and is not: in react-stately
      `undefined` means UNCONTROLLED, so a select whose value is cleared in the document falls
      back to the internal selection it kept from the user's own click and keeps displaying it.
      The clear appears to do nothing.

      Bind through the listbox first, so the internal state really holds a value — then clear.
    */
    const user = userEvent.setup();
    renderStateful(sectionOf('meta'), BODY);
    await screen.findByTestId('inspector-binding-namespace');
    /*
      The TRIGGER, not the wrapper. RAC renders a hidden native `<select>` alongside it for
      form participation, and every option's text lives in the DOM permanently — so asserting
      over the whole subtree finds the label whether or not anything is selected.
    */
    const trigger = () =>
      within(screen.getByTestId('inspector-binding-namespace')).getAllByRole('button')[0];

    await user.click(trigger());
    await user.click(await screen.findByRole('option', { name: 'Person schema' }));
    expect(trigger()).toHaveTextContent('Person schema');

    await user.click(screen.getByTestId('inspector-binding-namespace-clear'));
    expect(trigger()).not.toHaveTextContent('Person schema');
    // And the clear control goes with the value, because there is nothing left to clear.
    expect(screen.queryByTestId('inspector-binding-namespace-clear')).toBeNull();
  });
});

describe('the preview cap holds when pageSize is ABSENT', () => {
  it('caps at the contract default of 25, not at the contract maximum of 100', async () => {
    /*
      The server substitutes 25 for an absent `pageSize` — that substitution is why the rule
      stays armed on hand-authored profiles. The fixture for the original cap test set
      `pageSize: 10`, which hid this: with no page size the input capped at 100 and an author
      could reach the blocking finding in two keystrokes.
    */
    const bound = withProfile({ relationshipType: 'performedIn' });
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'), { body: bound });
    const field = await screen.findByTestId('inspector-profile-preview-size');
    await user.click(field);
    await user.paste('99');
    expect(props.onSetProfile).toHaveBeenCalledWith('credits', { previewSize: 25 });
  });

  it('names the RENDERER default in the size hint, not the list default for everything', async () => {
    // The design sets these per renderer — table 6 · cards 6 · list 8 · map-linked 6 — and
    // `previewKindOfListRenderer` maps every non-list renderer onto the cards number.
    const bound = withProfile({ relationshipType: 'performedIn', renderer: 'cards' });
    renderInspector(sectionOf('credits'), { body: bound });
    expect(await screen.findByTestId('inspector-profile-size-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.PREVIEW_SIZE_HINT:6,25'
    );
  });
});

describe('a field list keeps its three empty states three different things', () => {
  it('says the type ENUMERATES NOTHING, which is not the same as not knowing', async () => {
    /*
      `fieldOptionsFor` returns `null` for "not knowable" and `[]` for "resolved and empty",
      mirroring the server's absent-vs-empty `FieldSet` rule. Collapsing them is how an author
      comes to delete a correct binding — so the rendered pane has to keep them apart too, and
      the original suite only ever exercised the `null` arm.
    */
    mockGet.mockImplementation((url: string) => {
      const path = String(url).split('?')[0];
      if (path === 'schemas/capabilities')
        return Promise.resolve({ data: { resolvableTypes: { person: { keys: {} } } } });
      if (path === 'entities/types') return Promise.resolve({ data: { items: ENTITY_TYPES } });
      if (path === 'entities/relationship-types')
        return Promise.resolve({ data: { items: RELATIONSHIP_TYPES } });
      return Promise.resolve({ data: { items: [] } });
    });
    renderInspector(sectionOf('facts'));
    expect(await screen.findByTestId('inspector-binding-fields-none')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.FIELDS_NONE'
    );
    expect(screen.queryByTestId('inspector-binding-fields-unknown')).toBeNull();
    expect(screen.queryByTestId('inspector-binding-fields-add')).toBeNull();
  });

  it('keeps the LABEL in a picker that has no control to label', async () => {
    // A bare "no fields resolve" under the identity group could be the title, the thumbnail or
    // either badge list.
    mockGet.mockImplementation((url: string) => {
      const path = String(url).split('?')[0];
      if (path === 'schemas/capabilities')
        return Promise.resolve({ data: { resolvableTypes: { person: { keys: {} } } } });
      if (path === 'entities/types') return Promise.resolve({ data: { items: ENTITY_TYPES } });
      return Promise.resolve({ data: { items: [] } });
    });
    renderInspector({ kind: 'header' });
    expect(await screen.findByTestId('inspector-header-title-empty')).toBeInTheDocument();
    expect(screen.getByText('VIEW_BUILDER.INSPECTOR.TITLE_BINDING_FIELD')).toBeInTheDocument();
  });

  it('says the vocabulary is EXHAUSTED when every field is already a row', async () => {
    const bound = {
      ...BODY,
      header: { badgeBindings: ['fullName', 'born', 'homeTown'] },
    } as ViewDefinitionBody;
    renderInspector({ kind: 'header' }, { body: bound });
    expect(await screen.findByTestId('inspector-header-badges-exhausted')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.ROWS_EXHAUSTED'
    );
  });
});

describe('a bound field the type does not resolve stays visible', () => {
  /*
    The drift case, found by DEPLOYING. The shipped `person` view binds its title to
    `fullName`, and the capabilities projection for `person` enumerates nine keys that do not
    include it. Built from `options` alone the select had no matching item, so it rendered
    EMPTY — with a clear button beside it. An author reads that as "nothing is bound", and the
    only affordance offered deletes a binding the page is really using.

    Which is the exact failure `FieldPicker`'s own docstring warns about, arrived at from a
    direction the docstring did not consider: not an empty list, but a value outside a
    non-empty one.
  */
  // `stageName` is not in this suite's capabilities fixture; `fullName` is.
  const drifted = { ...BODY, header: { titleBinding: 'stageName' } } as ViewDefinitionBody;

  it('shows the value, and says the type does not resolve it', async () => {
    renderInspector({ kind: 'header' }, { body: drifted });
    const field = await screen.findByTestId('inspector-header-title');
    // Visible in the trigger, not silently blank.
    expect(within(field).getAllByRole('button')[0]).toHaveTextContent('stageName');
    expect(screen.getByTestId('inspector-header-title-unresolved')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.FIELD_UNRESOLVED:stageName'
    );
  });

  it('offers it as an option, so opening the picker does not lose it', async () => {
    const user = userEvent.setup();
    renderInspector({ kind: 'header' }, { body: drifted });
    const field = await screen.findByTestId('inspector-header-title');
    await user.click(within(field).getAllByRole('button')[0]);
    expect(await screen.findByRole('option', { name: 'stageName' })).toBeInTheDocument();
    // Beside the fields the type DOES resolve, which keep their declared type.
    expect(screen.getByRole('option', { name: 'fullName · string' })).toBeInTheDocument();
  });

  it('says nothing when the bound field DOES resolve', async () => {
    const bound = { ...BODY, header: { titleBinding: 'fullName' } } as ViewDefinitionBody;
    renderInspector({ kind: 'header' }, { body: bound });
    const field = await screen.findByTestId('inspector-header-title');
    expect(within(field).getAllByRole('button')[0]).toHaveTextContent('fullName');
    expect(screen.queryByTestId('inspector-header-title-unresolved')).toBeNull();
  });

  it('flags an unresolved ROW, which shows its name but not its status', async () => {
    const rows = {
      ...BODY,
      header: { badgeBindings: ['born', 'stageName'] },
    } as ViewDefinitionBody;
    renderInspector({ kind: 'header' }, { body: rows });
    expect(await screen.findByTestId('inspector-header-badges-unresolved')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.ROWS_UNRESOLVED:stageName'
    );
    // The resolved one is not named.
    expect(screen.getByTestId('inspector-header-badges-unresolved')).not.toHaveTextContent('born');
  });
});

describe('the tab resets with the selection', () => {
  it('does not keep Style selected when the selection moves', async () => {
    /*
      Holding the tab in a bare `useState` kept "Style" selected while the selection moved, so
      the pane opened on a panel reading "no style presets" for a section whose Settings the
      author had just clicked to reach. Keyed on the section id, the reset is DERIVED.
    */
    const user = userEvent.setup();
    const { rerender } = renderInspector(sectionOf('gallery'));
    await user.click(screen.getByTestId('inspector-tab-style'));
    expect(screen.getByTestId('inspector-tab-style')).toHaveAttribute('aria-selected', 'true');

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    rerender(
      <QueryClientProvider client={client}>
        <InspectorPane
          {...({
            body: BODY,
            entityTypeId: 'person',
            selection: sectionOf('meta'),
            findings: { blocking: [], warnings: [], fieldSetResolved: true, atSectionIds: [] },
            onSetLabel: vi.fn(),
            onToggleVisible: vi.fn(),
            onSetRail: vi.fn(),
            onSetGroup: vi.fn(),
            onSetZone: vi.fn(),
            onSetSpan: vi.fn(),
            onSetGroupColumns: vi.fn(),
            onSetPageColumns: vi.fn(),
            onCreateGroup: vi.fn(),
            onDeleteGroup: vi.fn(),
            onRenameGroup: vi.fn(),
            onSetBinding: vi.fn(),
            onSetProfile: vi.fn(),
            onSetStyle: vi.fn(),
            onSetInlineEditing: vi.fn(),
            onSetEmptyFlag: vi.fn(),
            onSetSectionDefault: vi.fn(),
            onSetLinking: vi.fn(),
            onSetHelpText: vi.fn(),
            onSetHeaderBinding: vi.fn(),
            onSetHeaderList: vi.fn(),
            onSetHeaderAspect: vi.fn(),
            onSetHeaderMediaSize: vi.fn(),
            onSetHeaderFlag: vi.fn(),
            onSetArrangement: vi.fn(),
            onSetGraph: vi.fn(),
            onAddAction: vi.fn(),
            onSetAction: vi.fn(),
            onRemoveAction: vi.fn(),
          } satisfies InspectorPaneProps)}
        />
      </QueryClientProvider>
    );
    expect(screen.getByTestId('inspector-tab-settings')).toHaveAttribute('aria-selected', 'true');
  });
});

/** `BODY` with a relationship profile on `credits`. */
function withProfile(profile: Record<string, unknown>): ViewDefinitionBody {
  return withProfileOn('credits', profile);
}

/** `BODY` with a relationship profile on the section `id`. */
function withProfileOn(id: string, profile: Record<string, unknown>): ViewDefinitionBody {
  return {
    ...BODY,
    sections: BODY.sections!.map((section) =>
      section.id === id ? { ...section, relationshipProfile: profile } : section
    ),
  } as ViewDefinitionBody;
}

/** `BODY` with the given section replaced by `patch` merged over it. */
function withSectionPatch(id: string, patch: Record<string, unknown>): ViewDefinitionBody {
  return {
    ...BODY,
    sections: BODY.sections!.map((section) =>
      section.id === id ? { ...section, ...patch } : section
    ),
  } as ViewDefinitionBody;
}

describe('the map size preset and the linking toggle', () => {
  it('offers the map — and only the map — a closed size preset with localized names', async () => {
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('where'));
    await user.click(screen.getByTestId('inspector-tab-style'));
    const field = await screen.findByTestId('inspector-style-size');
    // Unset → the default is named rather than shown as a selection.
    expect(screen.getByTestId('inspector-style-size-default')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.SIZE_DEFAULT:VIEW_BUILDER.INSPECTOR.SIZE_STANDARD'
    );
    await user.click(within(field).getByRole('button'));
    expect(
      await screen.findByRole('option', { name: 'VIEW_BUILDER.INSPECTOR.SIZE_HERO' })
    ).toBeInTheDocument();
    await user.click(screen.getByRole('option', { name: 'VIEW_BUILDER.INSPECTOR.SIZE_COMPACT' }));
    expect(props.onSetStyle).toHaveBeenCalledWith('where', { size: 'compact' });
  });

  it('does not offer the size preset to a timeline, which does not read it', async () => {
    const user = userEvent.setup();
    renderInspector(sectionOf('when'));
    await user.click(screen.getByTestId('inspector-tab-style'));
    // ENTITYVIEW-012 on anything but a map: the control would author inert configuration.
    expect(screen.queryByTestId('inspector-style-size')).toBeNull();
    expect(screen.getByTestId('inspector-style-none')).toBeInTheDocument();
  });

  it('offers the linking toggle on a linkable section WITH a profile, and writes the opt-out', async () => {
    const user = userEvent.setup();
    const body = withSectionPatch('where', {
      relationshipProfile: { relationshipType: 'performedIn' },
    });
    const { props } = renderInspector(sectionOf('where'), {
      body: {
        ...body,
        sections: body.sections!.map((section) =>
          section.id === 'cast'
            ? { ...section, relationshipProfile: { relationshipType: 'performedIn' } }
            : section
        ),
      } as ViewDefinitionBody,
    });
    const toggle = await screen.findByTestId('inspector-linking');
    // Defaulted IN CODE: an absent key is linked.
    expect(within(toggle).getByRole('switch')).toBeChecked();
    // One peer (the cast list) on the same relationship.
    expect(screen.getByTestId('inspector-linking-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.LINKING_PEERS:1'
    );
    await user.click(within(toggle).getByRole('switch'));
    expect(props.onSetLinking).toHaveBeenCalledWith('where', false);
  });

  it('reflects an authored opt-out, and says when there is nothing to link with', async () => {
    renderInspector(sectionOf('where'), {
      body: withSectionPatch('where', {
        relationshipProfile: { relationshipType: 'performedIn' },
        linking: false,
      }),
    });
    const toggle = await screen.findByTestId('inspector-linking');
    expect(within(toggle).getByRole('switch')).not.toBeChecked();
    expect(screen.getByTestId('inspector-linking-note')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.LINKING_NO_PEERS'
    );
  });

  it('offers no linking toggle where nothing reads it', () => {
    // A map with no relationship is never on the bus; a sequence strip or a hierarchy card
    // reads a profile but is not wired to the bus either.
    renderInspector(sectionOf('where'));
    expect(screen.queryByTestId('inspector-linking')).toBeNull();
    renderInspector(sectionOf('facts'));
    expect(screen.queryByTestId('inspector-linking')).toBeNull();
  });
});

/** `BODY` with a bound profile carrying an explicit renderer on any section. */
function withRenderer(sectionId: string, renderer: string): ViewDefinitionBody {
  return {
    ...BODY,
    sections: BODY.sections!.map((section) =>
      section.id === sectionId
        ? { ...section, relationshipProfile: { relationshipType: 'performedIn', renderer } }
        : section
    ),
  } as ViewDefinitionBody;
}

describe('the second hop (relationshipProfile.via, narrative-location §7.2)', () => {
  it('offers a second hop on a bound list, and choosing one starts it reading outward', async () => {
    const bound = withProfile({ relationshipType: 'performedIn' });
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'), { body: bound });
    expect(await screen.findByTestId('inspector-profile-via-unset')).toBeInTheDocument();
    const field = screen.getByTestId('inspector-profile-via-relationship');
    await user.click(within(field).getByRole('button'));
    await user.click(await screen.findByRole('option', { name: 'Performed in' }));
    expect(props.onSetProfile).toHaveBeenCalledWith('credits', {
      via: { relationshipType: 'performedIn', direction: 'outgoing' },
    });
  });

  it('writes the explicit direction, keeping the type, and clearing removes the hop', async () => {
    const bound = withProfile({
      relationshipType: 'performedIn',
      via: { relationshipType: 'performedIn', direction: 'outgoing' },
    });
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'), { body: bound });
    expect(await screen.findByTestId('inspector-profile-via-note')).toBeInTheDocument();
    const direction = screen.getByTestId('inspector-profile-via-direction');
    await user.click(within(direction).getByRole('button'));
    await user.click(
      await screen.findByRole('option', { name: 'VIEW_BUILDER.INSPECTOR.VIA_DIRECTION_INCOMING' })
    );
    expect(props.onSetProfile).toHaveBeenCalledWith('credits', {
      via: { relationshipType: 'performedIn', direction: 'incoming' },
    });

    await user.click(screen.getByTestId('inspector-profile-via-relationship-clear'));
    expect(props.onSetProfile).toHaveBeenCalledWith('credits', { via: null });
  });
});

describe('empty-handling controls', () => {
  /** Pick one option of a SelectField by its visible label. */
  async function choose(testId: string, optionLabel: string) {
    const user = userEvent.setup();
    const field = await screen.findByTestId(testId);
    await user.click(within(field).getByRole('button'));
    await user.click(await screen.findByRole('option', { name: optionLabel }));
  }

  it('offers both choices on a table and writes the picked value, with null for the page default', async () => {
    const onSetEmptyFlag = vi.fn();
    renderInspector(sectionOf('credits'), { onSetEmptyFlag });
    expect(await screen.findByTestId('inspector-hide-empty-fields')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-hide-when-empty')).toBeInTheDocument();

    await choose('inspector-hide-empty-fields', 'VIEW_BUILDER.INSPECTOR.EMPTY_OFF');
    expect(onSetEmptyFlag).toHaveBeenLastCalledWith('credits', 'hideEmptyFields', false);
    await choose('inspector-hide-when-empty', 'VIEW_BUILDER.INSPECTOR.EMPTY_ON');
    expect(onSetEmptyFlag).toHaveBeenLastCalledWith('credits', 'hideWhenEmpty', true);
  });

  it('offers only hide-when-empty on a gallery, and neither on a map', async () => {
    renderInspector(sectionOf('gallery'));
    expect(await screen.findByTestId('inspector-hide-when-empty')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-hide-empty-fields')).toBeNull();
  });

  it('offers neither on a component that cannot honour them', () => {
    renderInspector(sectionOf('where'));
    expect(screen.queryByTestId('inspector-empty-group')).toBeNull();
  });

  it('offers a field picker on a metadata table only', async () => {
    renderInspector(sectionOf('meta'));
    expect(await screen.findByTestId('inspector-binding-shown-fields')).toBeInTheDocument();
  });

  it('writes the page defaults from switches that show the effective state', async () => {
    const user = userEvent.setup();
    const onSetSectionDefault = vi.fn();
    renderInspector({ kind: 'view' }, { onSetSectionDefault });
    const hideFields = await screen.findByTestId('inspector-default-hide-empty-fields');
    const hideSection = screen.getByTestId('inspector-default-hide-when-empty');
    // Built-ins: fields hidden, sections kept.
    expect(within(hideFields).getByRole('switch')).toBeChecked();
    expect(within(hideSection).getByRole('switch')).not.toBeChecked();

    await user.click(within(hideFields).getByRole('switch'));
    expect(onSetSectionDefault).toHaveBeenLastCalledWith('hideEmptyFields', false);
    await user.click(within(hideSection).getByRole('switch'));
    expect(onSetSectionDefault).toHaveBeenLastCalledWith('hideWhenEmpty', true);
  });
});

describe('the facts-strip and segment-bar widgets', () => {
  const withExtra = (sections: Record<string, unknown>[]): ViewDefinitionBody =>
    ({ ...BODY, sections: [...(BODY.sections ?? []), ...sections] }) as ViewDefinitionBody;

  it('offers the tiles renderer on a bound relationship list', async () => {
    const user = userEvent.setup();
    renderInspector(sectionOf('credits'), {
      body: withProfile({ relationshipType: 'performedIn' }),
    });
    await user.click(await screen.findByTestId('inspector-profile-renderer'));
    expect(await screen.findByText('VIEW_BUILDER.RENDERER.TILES')).toBeInTheDocument();
  });

  it('gives a facts strip a namespace, its fields and the six-fact note, and no segment fields', async () => {
    renderInspector(sectionOf('quick-facts'), {
      body: withExtra([{ id: 'quick-facts', component: 'facts-strip' }]),
    });
    expect(await screen.findByTestId('inspector-binding-namespace')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-binding-fields')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-facts-cap')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.FACTS_CAP'
    );
    expect(screen.queryByTestId('inspector-binding-startField')).toBeNull();
    expect(screen.queryByTestId('inspector-profile-relationship')).toBeNull();
  });

  it('gives a segment bar a relationship, direction and range fields, and no renderer', async () => {
    renderInspector(sectionOf('bar'), {
      body: withExtra([
        {
          id: 'bar',
          component: 'segment-bar',
          relationshipProfile: { relationshipType: 'performedIn' },
        },
      ]),
    });
    expect(await screen.findByTestId('inspector-profile-relationship')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-binding-direction')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-binding-startField')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-binding-endField')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-segment-fields-note')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-profile-segments-note')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-profile-page-size')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-profile-preview-size')).toBeInTheDocument();
    // A segment bar draws no list: a renderer or target fields would be dead controls.
    expect(screen.queryByTestId('inspector-profile-renderer')).toBeNull();
    expect(screen.queryByTestId('inspector-profile-target-fields')).toBeNull();
    expect(screen.queryByTestId('inspector-binding-fields')).toBeNull();
  });

  it('writes the range fields as bindings, and clearing one restores the default', async () => {
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('bar'), {
      body: withExtra([
        {
          id: 'bar',
          component: 'segment-bar',
          relationshipProfile: { relationshipType: 'performedIn' },
          bindings: { endField: 'finish' },
        },
      ]),
    });
    const start = await screen.findByTestId('inspector-binding-startField');
    await user.type(start, 'a');
    expect(props.onSetBinding).toHaveBeenCalledWith('bar', 'startField', 'a');
    const end = screen.getByTestId('inspector-binding-endField');
    await user.clear(end);
    expect(props.onSetBinding).toHaveBeenCalledWith('bar', 'endField', null);
  });
});

describe('column presets and widths', () => {
  const STACKED = (columns?: string): ViewDefinitionBody =>
    ({
      schemaVersion: '1',
      entityTypeId: 'person',
      arrangement: 'stacked',
      groups: [{ id: 'g', label: 'Group', ...(columns ? { columns } : {}) }],
      sections: [
        { id: 's', component: 'field-group', placement: { group: 'g', zone: 'b', span: 2 } },
      ],
    }) as unknown as ViewDefinitionBody;

  it('offers the five presets in the group inspector, marking the effective one', async () => {
    renderInspector({ kind: 'group', groupId: 'g' }, { body: STACKED('three') });
    const picker = await screen.findByTestId('inspector-group-columns');
    for (const preset of ['one', 'two', 'three', 'wide-left', 'wide-right']) {
      expect(within(picker).getByTestId(`inspector-group-columns-${preset}`)).toBeInTheDocument();
    }
    expect(within(picker).getByTestId('inspector-group-columns-three')).toHaveAttribute(
      'aria-pressed',
      'true'
    );
    expect(picker.querySelectorAll('[data-schematic]')).toHaveLength(5);
  });

  it('shows two as the effective preset of a group that states none', async () => {
    renderInspector({ kind: 'group', groupId: 'g' }, { body: STACKED() });
    const two = await screen.findByTestId('inspector-group-columns-two');
    expect(two).toHaveAttribute('aria-pressed', 'true');
  });

  it('writes the chosen preset', async () => {
    const user = userEvent.setup();
    const onSetGroupColumns = vi.fn();
    renderInspector({ kind: 'group', groupId: 'g' }, { body: STACKED(), onSetGroupColumns });
    await user.click(await screen.findByTestId('inspector-group-columns-wide-left'));
    expect(onSetGroupColumns).toHaveBeenCalledWith('g', 'wide-left');
  });

  it('offers the page preset in the view settings of a groupless view only', async () => {
    const groupless = { ...STACKED(), groups: undefined } as unknown as ViewDefinitionBody;
    const onSetPageColumns = vi.fn();
    const user = userEvent.setup();
    renderInspector({ kind: 'view' }, { body: groupless, onSetPageColumns });
    await user.click(await screen.findByTestId('inspector-page-columns-three'));
    expect(onSetPageColumns).toHaveBeenCalledWith('three');
  });

  it('does not offer it when the view has groups (each group has its own)', async () => {
    renderInspector({ kind: 'view' }, { body: STACKED() });
    await screen.findByTestId('inspector-arrangement');
    expect(screen.queryByTestId('inspector-page-columns')).toBeNull();
  });

  it('offers only the columns the preset has, for Column and for Width', async () => {
    const user = userEvent.setup();
    renderInspector(sectionOf('s'), { body: STACKED('two') });
    const zone = await screen.findByTestId('inspector-zone');
    await user.click(zone);
    const options = (await screen.findAllByRole('option')).map((option) => option.textContent);
    expect(options).toEqual(['VIEW_BUILDER.INSPECTOR.ZONE_A', 'VIEW_BUILDER.INSPECTOR.ZONE_B']);
  });

  it('offers zone C and three widths under three columns, and writes them', async () => {
    const user = userEvent.setup();
    const onSetZone = vi.fn();
    renderInspector(sectionOf('s'), { body: STACKED('three'), onSetZone });
    const zone = await screen.findByTestId('inspector-zone');
    await user.click(zone);
    await user.click(await screen.findByRole('option', { name: 'VIEW_BUILDER.INSPECTOR.ZONE_C' }));
    expect(onSetZone).toHaveBeenCalledWith('s', 'c');
  });

  it('offers widths one to three under three columns, and writes the pick', async () => {
    const user = userEvent.setup();
    const onSetSpan = vi.fn();
    renderInspector(sectionOf('s'), { body: STACKED('three'), onSetSpan });
    await user.click(await screen.findByTestId('inspector-span'));
    const options = await screen.findAllByRole('option');
    expect(options.map((option) => option.textContent)).toEqual([
      'VIEW_BUILDER.INSPECTOR.SPAN_1',
      'VIEW_BUILDER.INSPECTOR.SPAN_2',
      'VIEW_BUILDER.INSPECTOR.SPAN_3',
    ]);
    await user.click(options[2]);
    expect(onSetSpan).toHaveBeenCalledWith('s', 3);
  });

  it('offers only two widths under wide-left', async () => {
    const user = userEvent.setup();
    renderInspector(sectionOf('s'), { body: STACKED('wide-left') });
    await user.click(await screen.findByTestId('inspector-span'));
    expect(await screen.findAllByRole('option')).toHaveLength(2);
  });

  it('shows no Column or Width choice for a single-column region', async () => {
    renderInspector(sectionOf('s'), { body: STACKED('one') });
    await screen.findByTestId('inspector-rail');
    expect(screen.queryByTestId('inspector-zone')).toBeNull();
    expect(screen.queryByTestId('inspector-span')).toBeNull();
  });

  it('shows the zone a section is DRAWN in, not one its preset lacks', async () => {
    const body = STACKED('two');
    (body.sections![0].placement as { zone: string }).zone = 'c';
    renderInspector(sectionOf('s'), { body });
    const zone = await screen.findByTestId('inspector-zone');
    expect(zone).toHaveTextContent('ZONE_B');
  });
});

describe('the columns of a relationship table', () => {
  /** The catalog with `performedIn` listing the fields its links carry. */
  function listEdgeFields() {
    mockGet.mockImplementation((url: string) => {
      const path = String(url).split('?')[0];
      if (path === 'schemas/capabilities') return Promise.resolve({ data: CAPABILITIES });
      if (path === 'entities/types') return Promise.resolve({ data: { items: ENTITY_TYPES } });
      if (path === 'entities/relationship-types')
        return Promise.resolve({
          data: {
            items: [
              {
                ...RELATIONSHIP_TYPES[0],
                edgeFields: [
                  { name: 'role', displayName: 'Role', type: 'string', allowedValues: null },
                  { name: 'note', displayName: 'Note', type: 'string', allowedValues: null },
                ],
              },
            ],
          },
        });
      return Promise.resolve({ data: {} });
    });
  }

  it('replaces the two field pickers with one list of columns', async () => {
    const bound = withProfile({ relationshipType: 'performedIn' });
    renderInspector(sectionOf('credits'), { body: bound });

    expect(await screen.findByTestId('inspector-table-columns')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-table-columns-empty')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-profile-target-fields')).toBeNull();
    expect(screen.queryByTestId('inspector-profile-edge-fields')).toBeNull();
  });

  it('is not offered on a component that draws no table', async () => {
    const bound = withProfileOn('cast', { relationshipType: 'performedIn' });
    renderInspector(sectionOf('cast'), { body: bound });

    await screen.findByTestId('inspector-profile-renderer');
    expect(screen.queryByTestId('inspector-table-columns')).toBeNull();
  });

  it('starts from the edge fields a table drew before it had columns', async () => {
    const bound = withProfile({ relationshipType: 'performedIn', edgeFields: ['role', 'note'] });
    renderInspector(sectionOf('credits'), { body: bound });

    expect(await screen.findByTestId('inspector-table-column-0')).toHaveAttribute(
      'data-column-source',
      'edge'
    );
    expect(screen.getByTestId('inspector-table-column-fields-0-row-role')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-table-column-fields-1-row-note')).toBeInTheDocument();
  });

  it('adds a finished column from one pick, and moves the list off edgeFields', async () => {
    listEdgeFields();
    const bound = withProfile({ relationshipType: 'performedIn', edgeFields: ['role'] });
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'), { body: bound });

    await user.click(
      within(await screen.findByTestId('inspector-table-column-add')).getByRole('button')
    );
    await user.click(
      await screen.findByRole('option', { name: 'VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_ADD_TYPE' })
    );

    expect(props.onSetProfile).toHaveBeenCalledWith('credits', {
      tableColumns: [{ source: 'edge', fields: ['role'] }, { source: 'type' }],
      edgeFields: null,
    });
  });

  it('offers each field of the linked item and of the link by name', async () => {
    listEdgeFields();
    const bound = withProfile({ relationshipType: 'performedIn' });
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'), { body: bound });

    await user.click(
      within(await screen.findByTestId('inspector-table-column-add')).getByRole('button')
    );
    // `performedIn` reaches `title` from a person page, and `title` declares `name`.
    expect(
      await screen.findByRole('option', {
        name: 'VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_ADD_TARGET:name',
      })
    ).toBeInTheDocument();
    await user.click(
      screen.getByRole('option', { name: 'VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_ADD_EDGE:note' })
    );

    expect(props.onSetProfile).toHaveBeenCalledWith('credits', {
      tableColumns: [{ source: 'edge', fields: ['note'] }],
      edgeFields: null,
    });
  });

  it('does not offer a second type or linked column', async () => {
    const bound = withProfile({
      relationshipType: 'performedIn',
      tableColumns: [{ source: 'type' }, { source: 'linked' }],
    });
    const user = userEvent.setup();
    renderInspector(sectionOf('credits'), { body: bound });

    await user.click(
      within(await screen.findByTestId('inspector-table-column-add')).getByRole('button')
    );
    await screen.findByRole('option', {
      name: 'VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_ADD_TARGET:name',
    });
    expect(
      screen.queryByRole('option', { name: 'VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_ADD_TYPE' })
    ).toBeNull();
    expect(
      screen.queryByRole('option', { name: 'VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_ADD_LINKED' })
    ).toBeNull();
  });

  it('reorders and removes columns', async () => {
    const columns = [
      { source: 'type' },
      { source: 'target', fields: ['name'], label: 'Title' },
      { source: 'linked' },
    ];
    const bound = withProfile({ relationshipType: 'performedIn', tableColumns: columns });
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'), { body: bound });

    await user.click(await screen.findByTestId('inspector-table-column-down-0'));
    expect(props.onSetProfile).toHaveBeenLastCalledWith('credits', {
      tableColumns: [columns[1], columns[0], columns[2]],
      edgeFields: null,
    });
    await user.click(screen.getByTestId('inspector-table-column-remove-2'));
    expect(props.onSetProfile).toHaveBeenLastCalledWith('credits', {
      tableColumns: [columns[0], columns[1]],
      edgeFields: null,
    });
    expect(screen.getByTestId('inspector-table-column-up-0')).toBeDisabled();
  });

  it('clears the key when the last column is removed', async () => {
    const bound = withProfile({
      relationshipType: 'performedIn',
      tableColumns: [{ source: 'type' }],
    });
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'), { body: bound });

    await user.click(await screen.findByTestId('inspector-table-column-remove-0'));

    expect(props.onSetProfile).toHaveBeenLastCalledWith('credits', {
      tableColumns: null,
      edgeFields: null,
    });
  });

  it('lets a header be TYPED, and keeps the row mounted while it is', async () => {
    const bound = withProfile({
      relationshipType: 'performedIn',
      tableColumns: [{ source: 'type' }],
    });
    const user = userEvent.setup();
    renderStateful(sectionOf('credits'), bound);

    const input = await screen.findByTestId('inspector-table-column-label-0');
    await user.click(input);
    await user.type(input, 'Kind');

    expect(screen.getByTestId('inspector-table-column-label-0')).toHaveValue('Kind');
  });

  it('adds a length only once a start and an end are both chosen', async () => {
    const bound = withProfile({ relationshipType: 'performedIn' });
    renderInspector(sectionOf('credits'), { body: bound });

    expect(await screen.findByTestId('inspector-table-column-length-add')).toBeDisabled();
  });

  it('takes a typed link field when the catalog lists none', async () => {
    const bound = withProfile({ relationshipType: 'performedIn' });
    const user = userEvent.setup();
    const { props } = renderInspector(sectionOf('credits'), { body: bound });

    const input = await screen.findByTestId('inspector-table-column-edge-name-input');
    expect(screen.getByTestId('inspector-table-column-edge-name-add')).toBeDisabled();
    await user.click(input);
    await user.type(input, 'role');
    await user.click(screen.getByTestId('inspector-table-column-edge-name-add'));

    expect(props.onSetProfile).toHaveBeenLastCalledWith('credits', {
      tableColumns: [{ source: 'edge', fields: ['role'] }],
      edgeFields: null,
    });
  });

  it('does not say saving flags an alternative the linked types here lack', async () => {
    // `performedIn` reaches `title`, which has `name` and no `startsAt`. The list is tried
    // in order, so the spare name is an alternative for another type, not a mistake.
    const bound = withProfile({
      relationshipType: 'performedIn',
      tableColumns: [{ source: 'target', fields: ['name', 'startsAt'] }],
    });
    renderInspector(sectionOf('credits'), { body: bound });

    expect(
      await screen.findByTestId('inspector-table-column-fields-0-unresolved')
    ).toHaveTextContent('VIEW_BUILDER.INSPECTOR.TABLE_COLUMN_FIELDS_UNRESOLVED');
  });

  it('draws a column-list advisory beside its column, in warning tokens', async () => {
    const bound = withProfile({
      relationshipType: 'performedIn',
      tableColumns: [
        { source: 'target', fields: ['name'] },
        { source: 'target', fields: ['startTmie'] },
        { source: 'length', fields: ['startsAt'], endFields: ['endTmie'] },
      ],
    });
    const warn = (field: string) => ({
      code: 'ENTITYVIEW-050',
      field: `sections.${bound.sections!.findIndex((s) => s.id === 'credits')}.${field}`,
      rule: 'target-field-exists-partial',
      message:
        'no installed type declares any of names; scene is not installed and was not checked',
      severity: 'warning' as const,
      anchor: {
        kind: 'section' as const,
        sectionIndex: bound.sections!.findIndex((s) => s.id === 'credits'),
        path: '',
      },
    });
    const warnings = [
      warn('relationshipProfile.tableColumns.1.fields'),
      warn('relationshipProfile.tableColumns.2.endFields'),
    ];
    const { props } = renderInspector(sectionOf('credits'), {
      body: bound,
      findings: { blocking: [], warnings, fieldSetResolved: true, atSectionIds: [] },
    });

    const second = await screen.findByTestId('inspector-table-column-findings-1');
    expect(second).toHaveTextContent('scene is not installed and was not checked');
    expect(second.querySelector('li')).toHaveAttribute('data-severity', 'warning');
    expect(second.querySelector('li')?.className).toContain('status-warning');
    // The length column shows it under the END list only; the first column has none.
    expect(screen.getByTestId('inspector-table-column-end-findings-2')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-table-column-findings-2')).not.toBeInTheDocument();
    expect(screen.queryByTestId('inspector-table-column-findings-0')).not.toBeInTheDocument();
    // An advisory only reads; it writes nothing and disables nothing.
    expect(props.onSetProfile).not.toHaveBeenCalled();
    expect(screen.getByTestId('inspector-table-column-up-1')).toBeEnabled();
  });
});

/**
 * The preview surface, rendered.
 *
 * These rows are about the two claims the pure model cannot make.
 *
 * **The data is REAL.** The preview bans fabricated rows, so the proof is the request set: with
 * the preview closed the page issues the one pinned read, and with it open on a
 * real sample the section endpoints fire for THAT entity id. A preview that renders
 * plausible-looking blocks without reading anything is exactly the thing the AC forbids,
 * and it is indistinguishable from a real one by looking at it.
 *
 * **The composition is the READER's.** Not a copy of it — the same `ViewComposition` the
 * entity page renders, handed the draft instead of the resolved body. The test for that is
 * that the preview's tree carries the arrangement the definition asks for, drawn by the
 * component the reader uses.
 *
 * Harness follows `viewBuilderRoute.test.tsx`: a real QueryClient, the real primitives and
 * the real registry, only the HTTP layer and i18n stubbed, and a `t` that returns the KEY
 * so assertions name keys and stay true in both locales.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const mockGet = vi.fn();
const mockPut = vi.fn();
const mockToast = vi.fn();
const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));
const flag = vi.hoisted(() => ({ enabled: true, isResolved: true }));
const permissions = vi.hoisted(() => ({
  canCreate: true,
  canRead: true,
  canUpdate: true,
  canPublish: true,
  canDelete: true,
  canAuthor: true,
}));
vi.mock('@/utils/logger', () => ({ logger: mockLogger }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (url: string) => mockGet(url),
      post: (url: string, body?: unknown) => mockGet(url, body),
      put: (url: string, body?: unknown) => mockPut(url, body),
    },
  };
});
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));
vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));
vi.mock('@/features/config', () => ({ useFeatureFlag: () => flag }));
vi.mock('@/authorization/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/authorization/hooks')>();
  return { ...actual, useEntityViewPermissions: () => permissions };
});
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: (...args: unknown[]) => mockToast(...args) };
});

import { ViewBuilderRoute } from '../ViewBuilderRoute';
import { PreviewSurface } from '../PreviewSurface';
import { resetBuilderStore } from '../../store';
/*
  The renderer's own observer double, reused rather than re-written. `test/setup.ts` installs
  an `IntersectionObserver` that records nothing, so "which element does the preview's
  scrollspy observe against" is not answerable through it — and that question is the whole
  point of the `AppScrollProvider` this surface installs. `DriveableObserver` keeps the same
  never-fires-by-itself behaviour and additionally remembers its `root` and `rootMargin`.
*/
import {
  DriveableObserver,
  installDriveableObserver,
} from '@/features/entities/view-renderer/__tests__/viewFixtures';

/** A relationship section, so the preview has a data-driven block that must READ. */
const DEFINITION = {
  schemaVersion: '1',
  entityTypeId: 'person',
  /*
    `keyArt` + a `thumbnailBinding` make the identity image's change chip ELIGIBLE, which is
    the precondition for the row that asserts the preview disables it with a reason. Without
    them the chip never renders and that row would pass against an absent element.
  */
  header: { titleBinding: 'name', keyArt: true, thumbnailBinding: 'posterImage' },
  /*
    Order matters for the rows below: `ContentRegion` renders through `LazySection`, and only
    the first `EAGER_SECTION_COUNT` (2) mount without an intersection. jsdom never intersects,
    so a section past the second is a placeholder here — correctly, since that is what a
    reader gets below the fold. The graph launcher is therefore second.
  */
  sections: [
    {
      id: 'credits',
      component: 'relationship-table',
      relationshipProfile: { relationshipType: 'performedIn' },
      /*
        The authored direction override, which `decideDirection` honours WITHOUT the
        relationship-type catalog. It is here so the section reaches a decided state and
        renders its designed empty block — the block that carries the link CTA the write
        reporter is asserted through. Left to derivation the section would sit in its
        pending branch forever on this fixture, and the row below would assert nothing.
      */
      bindings: { direction: 'outgoing' },
    },
    { id: 'graph', component: 'graph-launcher' },
    { id: 'bio', component: 'field-group', bindings: { fields: ['name'] } },
  ],
  // Enabled, with a launch point, so the launcher has a real surface behind it — which is
  // what makes the opener test below assert something that can fail.
  graph: { enabled: true, launchPoints: { launcherSection: true } },
};

const DRAFT = {
  entityTypeId: 'person',
  scope: 'tenant',
  status: 'draft',
  schemaVersion: '1',
  revision: 3,
  nextVersion: 4,
  definition: DEFINITION,
};

/** The published body differs VISIBLY, so a mode mix-up cannot pass. */
const ACTIVE = {
  ...DRAFT,
  status: 'active',
  version: 2,
  definition: {
    ...DEFINITION,
    arrangement: 'stacked',
    sections: [{ id: 'published-only', component: 'help-block', helpText: { body: 'Live copy.' } }],
  },
};

const ENTITIES = [
  {
    entityId: 'p-thin',
    entityTypeId: 'person',
    name: 'Thin Person',
    relationshipCount: 0,
    assetCount: 0,
    metadata: {},
    status: 'active',
  },
  {
    entityId: 'p-thick',
    entityTypeId: 'person',
    name: 'Thick Person',
    relationshipCount: 7,
    // Always zero on the wire; the picker must not read it. See `model/preview.ts`.
    assetCount: 0,
    metadata: { 'sch-person': { role: 'lead' } },
    thumbnail: 'https://example.test/a.jpg',
    status: 'active',
  },
];

let entityList: unknown[] = ENTITIES;
let record: unknown = { draft: DRAFT, active: null };

function renderBuilder() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ViewBuilderRoute entityTypeId="person" onExit={vi.fn()} />
    </QueryClientProvider>
  );
}

/** Every path the mock was asked for, query string stripped. */
const paths = () => mockGet.mock.calls.map(([url]) => String(url).split('?')[0]);
/** Every full URL, so a section read's entity id is assertable. */
const urls = () => mockGet.mock.calls.map(([url]) => String(url));

beforeEach(() => {
  resetBuilderStore();
  installDriveableObserver();
  mockGet.mockReset();
  mockPut.mockReset();
  mockToast.mockReset();
  flag.enabled = true;
  flag.isResolved = true;
  permissions.canAuthor = true;
  entityList = ENTITIES;
  record = { draft: DRAFT, active: null };
  mockGet.mockImplementation((url: string) => {
    const path = String(url).split('?')[0];
    if (path.startsWith('entity-views/person')) return Promise.resolve({ data: record });
    if (path === 'entities') return Promise.resolve({ data: { items: entityList } });
    if (path === 'entities/types') {
      return Promise.resolve({
        data: {
          items: [
            {
              id: 'person',
              displayName: 'Person',
              pluralDisplayName: 'People',
              icon: 'user',
              origin: 'system',
              presentation: null,
              // Governed, so the key-art write has a namespace to be addressed by.
              sourceSchemaId: 'sch-person',
            },
          ],
          pagination: { nextCursor: null, hasMore: false, pageSize: 25 },
        },
      });
    }
    if (path.startsWith('schemas/capabilities')) {
      // The grant the key-art WRITE is enforced by. Held, so the chip's own eligibility
      // checks all pass and the only thing left that can disable it is the preview.
      return Promise.resolve({
        data: { resolvableTypes: {}, metadataNamespaces: { 'sch-person': { write: true } } },
      });
    }
    if (path.startsWith('entities/') && path.endsWith('/context-summary')) {
      return Promise.resolve({
        data: {
          entityId: 'p-thick',
          entityType: 'person',
          view: { entityType: 'person', scope: 'tenant', version: 1, rung: 'tenant' },
          counts: { relationships: [], assets: { total: 0, byType: [] } },
          ancestry: [],
          /*
            REAL capabilities, not `{}`. An empty actions map hides every write affordance,
            which made the "write surfaces answer" claim unfalsifiable — there was nothing on
            screen to press. `link` opens the relationship empty state's CTA and `update` is
            the core-plane half of the key-art chip.
          */
          actions: { link: true, update: true },
        },
      });
    }
    if (path.startsWith('entities/') && path.endsWith('/graph')) {
      // A well-formed EMPTY graph. Not `{}` — that shape crashed the modal until
      // `relationshipTypesIn` learned to guard a partial payload, and a fixture that
      // depends on a crash path is a fixture that hides one.
      //
      // `truncation`, spelled as `EntityGraph` declares it. The earlier `truncated: {}` was
      // neither the field name nor the field's shape, so the comment above it was making a
      // claim about well-formedness that the object did not meet.
      return Promise.resolve({
        data: {
          focus: {
            entityId: 'p-thick',
            title: 'Thick Person',
            entityType: 'person',
            present: true,
          },
          depth: 1,
          nodes: [],
          edges: [],
          truncation: {
            nodes: { loaded: 0, total: 0, cap: 200, truncated: false },
            edgePageSize: 50,
          },
        },
      });
    }
    if (path.startsWith('entities/') && path.includes('/sections/')) {
      return Promise.resolve({
        data: { items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 25 } },
        meta: { summary: { total: 0 } },
      });
    }
    if (path.startsWith('entities/')) {
      return Promise.resolve({ data: ENTITIES[1] });
    }
    return Promise.resolve({ data: {} });
  });
});

/** Open the preview and wait for its frame. */
async function openPreview(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByTestId('builder-preview-toggle'));
  return screen.findByTestId('preview-page-frame');
}

describe('the Preview button arrived WITH the surface it opens', () => {
  it('toggles the canvas region between authoring and preview', async () => {
    const user = userEvent.setup();
    renderBuilder();
    // Authoring first: the canvas, not the preview.
    expect(await screen.findByTestId('builder-page-frame')).toBeInTheDocument();
    expect(screen.queryByTestId('preview-page-frame')).toBeNull();

    await openPreview(user);
    expect(screen.queryByTestId('builder-page-frame')).toBeNull();
    expect(screen.getByTestId('builder-preview-toggle')).toHaveAttribute('aria-pressed', 'true');

    // And back — preview is a MODE, so the author returns to where they were.
    await user.click(screen.getByTestId('builder-preview-toggle'));
    expect(await screen.findByTestId('builder-page-frame')).toBeInTheDocument();
  });

  it('keeps the library and the inspector, because the author is still authoring', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    expect(screen.getByTestId('builder-inspector')).toBeInTheDocument();
    expect(screen.getByTestId('builder-library')).toBeInTheDocument();
  });

  it('gives the budget readout its place in the row to the preview selects', async () => {
    // The budget answers a question about the DOCUMENT ("n / 20 sections"), not about the
    // page on screen, so it steps aside rather than sitting beside a preview of a reader's
    // view.
    const user = userEvent.setup();
    renderBuilder();
    expect(await screen.findByTestId('budget-indicator')).toBeInTheDocument();
    await openPreview(user);
    expect(screen.queryByTestId('budget-indicator')).toBeNull();
    expect(screen.getByTestId('preview-controls')).toBeInTheDocument();
  });
});

describe('the data is REAL — which is provable only from the request set', () => {
  it('lists NO entities until the preview is opened', async () => {
    /*
      This page's open read set is pinned at one request. The sample list is not part
      of it, so an author who never presses Preview never lists entities — and the gate has
      to be the query's own `enabled`, because a hook cannot move below a conditional
      return.
    */
    renderBuilder();
    await screen.findByTestId('builder-page-frame');
    expect(paths()).not.toContain('entities');
  });

  it('reads the chosen entity and its SECTIONS once the preview is open', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    // The densest candidate is chosen by default, so the reads name it.
    await waitFor(() => expect(paths()).toContain('entities'));
    await waitFor(() =>
      expect(urls().some((u) => u.includes('entities/p-thick/sections/relationships'))).toBe(true)
    );
    expect(urls().some((u) => u.includes('entities/p-thick/context-summary'))).toBe(true);
  });

  it('names the sample it is previewing, so the picture cannot be anonymous', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    expect(await screen.findByTestId('preview-subject')).toHaveTextContent(
      'VIEW_BUILDER.PREVIEW.SUBJECT:Thick Person'
    );
  });

  it('says the entity is LIVE, because the affordances on it are real', async () => {
    /*
      There is no `asUser` parameter anywhere in this stack, so a preview is the author's own
      grants evaluated the way they always are — no bypass. The honest consequence is
      that a metadata section with `inlineEditing` will offer a pencil that WRITES, and the
      banner says so rather than the surface pretending to be a sandbox.
    */
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    expect(screen.getByTestId('preview-live-note')).toHaveTextContent(
      'VIEW_BUILDER.PREVIEW.LIVE_NOTE'
    );
  });
});

describe('the sample picker offers real entities, densest first', () => {
  it('ranks the dense candidate above the thin one, and says why', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    const select = within(await screen.findByTestId('preview-sample-select')).getAllByRole(
      'button'
    )[0];
    await user.click(select);
    const options = await screen.findAllByRole('option');
    // Densest first — the picker is a route TO a useful sample.
    expect(options[0]).toHaveTextContent('Thick Person');
    // The density is said in WORDS: an option's label IS its accessible name.
    expect(options[0]).toHaveTextContent('VIEW_BUILDER.PREVIEW.SAMPLE_LINKS');
    expect(options[1]).toHaveTextContent('Thin Person');
  });

  it('switches the previewed entity, and the reads follow', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    const select = within(await screen.findByTestId('preview-sample-select')).getAllByRole(
      'button'
    )[0];
    await user.click(select);
    await user.click(await screen.findByRole('option', { name: /Thin Person/ }));
    await waitFor(() => expect(urls().some((u) => u.includes('entities/p-thin'))).toBe(true));
  });

  it('previews the STRUCTURE when the type has no entities at all', async () => {
    /*
      Not an error and not a disabled control. The composition still draws — every section,
      in order, at the height its renderer reserves — and the note says the data is missing
      rather than letting an author read a page of reserved shapes as a broken preview.
    */
    entityList = [];
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    expect(await screen.findByTestId('preview-no-samples')).toHaveTextContent(
      'VIEW_BUILDER.PREVIEW.NO_ENTITIES'
    );
    expect(screen.getByTestId('preview-live-note')).toHaveTextContent(
      'VIEW_BUILDER.PREVIEW.STRUCTURE_ONLY_NOTE'
    );
    // The composition is still there — that is what "previews full structure" means.
    expect(screen.getByTestId('preview-composition')).toBeInTheDocument();
    // And with no entity there is nothing to read for it.
    expect(urls().some((u) => u.includes('/sections/'))).toBe(false);
  });
});

describe('Preview-as draft or published', () => {
  it('offers only DRAFT until something has been published, and says why', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    expect(screen.getByTestId('preview-no-published')).toHaveTextContent(
      'VIEW_BUILDER.PREVIEW.NEVER_PUBLISHED_SHORT'
    );
    expect(screen.getByTestId('preview-banner')).toHaveAttribute('data-preview-as', 'draft');
  });

  it('draws the PUBLISHED body as a comparison, named by version', async () => {
    record = { draft: DRAFT, active: ACTIVE };
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    const asSelect = within(screen.getByTestId('preview-as-select')).getAllByRole('button')[0];
    await user.click(asSelect);
    await user.click(
      await screen.findByRole('option', { name: 'VIEW_BUILDER.PREVIEW.AS_PUBLISHED' })
    );

    const banner = await screen.findByTestId('preview-banner');
    expect(banner).toHaveAttribute('data-preview-as', 'published');
    expect(banner).toHaveTextContent('VIEW_BUILDER.PREVIEW.AS_PUBLISHED_VERSION:2');
    /*
      The published body is a DIFFERENT document — `stacked`, one help block — so the mode is
      provably driving the render rather than only relabelling it. A banner that changed while
      the page did not would be the most expensive confusion this surface could cause.
    */
    expect(screen.getByTestId('preview-composition')).toHaveAttribute(
      'data-arrangement',
      'stacked'
    );
    expect(screen.getByText('Live copy.')).toBeInTheDocument();
  });

  it('previews the WORKING body for draft, including an unsaved edit', async () => {
    // The point of the surface. A preview of the last save would answer a question nobody
    // asked, and would go stale exactly when it was most useful.
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-page-frame');
    // Rename a section on the canvas, without saving.
    await user.click(screen.getByTestId('canvas-section-chip-credits'));
    const label = await screen.findByTestId('inspector-label');
    await user.click(label);
    await user.paste('Unsaved Heading');
    await openPreview(user);
    expect(
      within(screen.getByTestId('preview-composition')).getByText('Unsaved Heading')
    ).toBeInTheDocument();
    expect(mockPut).not.toHaveBeenCalled();
  });
});

describe('the device frame is the CONTAINER the layout measures', () => {
  it('carries the chosen width, and declares itself a container ONCE', async () => {
    /*
      **What this row can and cannot prove.** jsdom implements no container queries and no
      layout at all, so nothing here can assert that a 390px frame stacks the rail. What it
      CAN pin is the two halves that were missing when the layout lied: the frame's width
      actually follows the device toggle, and the page root actually carries
      `PAGE_CONTAINER_CLASS` — with no second container inside it, which would silently
      re-root every threshold below.

      That the thresholds then measure the frame is a browser guarantee, verified by
      measurement on a deployed build (rail `flex-direction: column`, `position: static` at a
      390px frame in a 1728px window) and, going forward, by the M1 critical-path e2e.
    */
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    const frame = screen.getByTestId('preview-page-frame');
    expect(frame).toHaveAttribute('data-device', 'desktop');
    expect(frame).toHaveStyle({ maxWidth: '1060px' });

    await user.click(screen.getByTestId('builder-device-phone'));
    const narrow = screen.getByTestId('preview-page-frame');
    expect(narrow).toHaveAttribute('data-device', 'phone');
    expect(narrow).toHaveStyle({ maxWidth: '390px' });

    const page = screen.getByTestId('preview-composition');
    expect(page).toHaveClass('@container');
    // Exactly one container for the layout: a nested one would make the inner
    // `@min-[1024px]:` rules measure a box the device toggle does not control. The one
    // allowed exception is the person page's biometrics wrapper (IdentityGovernancePanels,
    // person-faces): it measures its own width on purpose, and the panels inside it
    // hold no container query, so it re-roots nothing the layout depends on.
    const nested = [...page.querySelectorAll('.\\@container')].filter(
      (el) => !el.querySelector(':scope > [data-testid="identity-biometrics"]')
    );
    expect(nested).toHaveLength(0);
  });
});

describe('the preview scrolls its OWN container, under no app chrome', () => {
  /*
    Every vertical offset in `anchors.ts` is written for the reader's page, which sits under
    an 80px fixed band. The preview sits under none — the scroller IS the top of the world —
    so the reader's default was wrong in four places at once: the rail pinned 80px low, the
    rail's `100vh - 80px` ceiling exceeded its own scrollport, every jumped-to anchor landed
    80px past its heading, and the scrollspy held the first chip active through the first
    80px of the page.
  */
  it('publishes a ZERO top chrome, which is what all four offsets read', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    const page = screen.getByTestId('preview-composition');
    expect(page.style.getPropertyValue('--ev-top-chrome-h')).toBe('0px');
    // The bar height is unchanged — this is about the chrome above, not the bar itself.
    expect(page.style.getPropertyValue('--ev-jump-bar-h')).toBe('35px');
    // And the rail's `top` reads the property rather than a baked-in 80px.
    expect(screen.getByTestId('entity-view-identity-rail')).toHaveStyle({
      top: 'var(--ev-top-chrome-h)',
    });
  });

  it('caps the rail at THIS scrollport, not at the window', async () => {
    /*
      Found by measuring a deployed build, after the chrome offset was already fixed: the cap
      was `100vh - 0` = 941px inside a 723px scroller. Same defect one level down — the cap
      exists because a sticky box taller than its scrollport pins forever, so the number has
      to be the scrollport's height, and `100vh - chrome` only names that box on the reader's
      page.

      jsdom reports 0 for every layout box, so what is assertable here is that the surface
      publishes a MEASURED px value rather than the viewport expression. The measurement
      itself is a browser fact, verified live.
    */
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    const published = screen
      .getByTestId('preview-composition')
      .style.getPropertyValue('--ev-rail-max-h');
    expect(published).toMatch(/^\d+px$/);
    expect(published).not.toContain('100vh');
  });

  it('roots the renderer OBSERVERS at the preview scroller, not the app scroller', async () => {
    /*
      `useScrollSpy` and `useInView` both root at `useAppScrollElement()`. The builder lives
      inside `AppLayout`, so without the provider this surface installs they would root at a
      `<main>` that does not scroll under the preview — the jump bar's `aria-current` would
      never move and every deferred section would latch against the wrong box. The context
      being PRESENT and wrong is why `getScrollParent()`'s fallback could not save it.
    */
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    const scroller = screen.getByTestId('preview-scroller');
    await waitFor(() => expect(DriveableObserver.instances.length).toBeGreaterThan(0));
    // EVERY one of them, not merely one: a single stray observer on the wrong root is a
    // section that loads at the wrong time, which is exactly the invisible kind of wrong.
    for (const observer of DriveableObserver.instances) {
      expect(observer.options?.root).toBe(scroller);
    }
  });

  it('insets the scrollspy strip by the BAR ONLY, because there is no chrome above it', async () => {
    // A grouped definition, so there are band anchors for a scrollspy to observe at all.
    record = {
      draft: {
        ...DRAFT,
        definition: {
          ...DEFINITION,
          // TWO groups: `shouldRenderJumpBar` needs two bands, and one band gives no bar
          // and therefore no anchors for a scrollspy to observe.
          groups: [
            { id: 'overview', label: 'Overview' },
            { id: 'related', label: 'Related' },
          ],
          sections: DEFINITION.sections.map((section, index) => ({
            ...section,
            placement: { group: index === 0 ? 'overview' : 'related' },
          })),
        },
      },
      active: null,
    };
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);

    const anchor = await screen.findByTestId('entity-view-jump-bar');
    expect(anchor).toBeInTheDocument();
    const spy = DriveableObserver.instances.find((observer) =>
      observer.options?.rootMargin?.endsWith('-65% 0px')
    );
    // 35px of sticky bar and nothing else — the reader's page insets 115px here, and that
    // number is the app chrome this surface does not have.
    expect(spy?.options?.rootMargin).toBe('-35px 0px -65% 0px');
  });
});

describe('the library is INERT while previewing, and says so', () => {
  /*
    It used to be gated on the section budget alone, which left both of its paths broken in
    opposite directions. Clicking a row added a section to a canvas that is not mounted — so
    nothing visibly happened, and in `published` mode the author silently mutated a working
    draft they were not looking at. Dragging one was simply dead: every `useDroppable` lives
    in `CompositionCanvas`.
  */
  it('disables every row and names the reason, pointed at by each row', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-page-frame');
    // Live while authoring — otherwise the row below would pass on an always-dead pane.
    expect(screen.getByTestId('library-item-metadata')).not.toBeDisabled();
    expect(screen.queryByTestId('library-blocked-reason')).toBeNull();

    await openPreview(user);
    const reason = screen.getByTestId('library-blocked-reason');
    expect(reason).toHaveTextContent('VIEW_BUILDER.LIBRARY.PREVIEW_BLOCKED');
    const row = screen.getByTestId('library-item-metadata');
    expect(row).toBeDisabled();
    expect(row).toHaveAttribute('aria-describedby', reason.id);
    // The drag hint is GONE, not merely joined: "drag onto the canvas" is false here.
    expect(screen.queryByText('VIEW_BUILDER.LIBRARY.HINT')).toBeNull();
  });

  it('adds nothing to the definition while the preview is open', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-page-frame');
    const before = screen.getAllByTestId(/^canvas-section-chip-/).length;

    await openPreview(user);
    await user.click(screen.getByTestId('library-item-metadata'));
    // Back to the canvas: the document is what it was, and nothing was saved.
    await user.click(screen.getByTestId('builder-preview-toggle'));
    expect(await screen.findByTestId('builder-page-frame')).toBeInTheDocument();
    expect(screen.getAllByTestId(/^canvas-section-chip-/)).toHaveLength(before);
    expect(mockPut).not.toHaveBeenCalled();
  });
});

describe('the read surfaces open and the write surfaces answer', () => {
  it('OPENS the graph, because it is a read surface and part of what a reader sees', async () => {
    /*
      `graphLaunch.available` is the registry's own pattern for "is there something behind
      this button": the launcher draws its strip either way and omits the CTA when there is
      not. The preview mounts the graph modal — nothing is written by looking at a graph —
      so the CTA is live here.
    */
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);
    const launcher = await screen.findByTestId('graph-launcher-graph');
    expect(launcher).toHaveAttribute('data-graph-available', 'true');
    /*
      Pressing it goes to the GRAPH opener, not to the write reporter — which is the wiring
      this row exists to pin. The modal's own render is the graph modal's surface and has its own
      suite; reproducing its setup here would test that surface instead of this one.
    */
    await user.click(await screen.findByTestId('graph-launcher-cta-graph'));
    expect(mockToast).not.toHaveBeenCalled();
  });

  it('is the one place the graph CTA is live — the authoring canvas has no modal', async () => {
    /*
      `graphLaunch.available` means "is there something behind this button". The canvas
      passes `false` and the launcher draws its strip without a CTA; the preview passes
      `true` because it mounts the modal. That difference is the whole reason the flag
      exists, and it is the difference between a rehearsal and a dead button.

      `available: false` is unreachable from the DEFINITION, incidentally:
      `isGraphLauncherEnabled` requires `enabled` AND `launchPoints.launcherSection`, so a
      strip that draws at all has an enabled graph. The flag is about the SURFACE, not the
      document.
    */
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-page-frame');
    expect(await screen.findByTestId('graph-launcher-graph')).toHaveAttribute(
      'data-graph-available',
      'false'
    );
    expect(screen.queryByTestId('graph-launcher-cta-graph')).toBeNull();

    await openPreview(user);
    expect(await screen.findByTestId('graph-launcher-graph')).toHaveAttribute(
      'data-graph-available',
      'true'
    );
    expect(screen.getByTestId('graph-launcher-cta-graph')).toBeInTheDocument();
  });

  /**
   * The falsifiable half of "the write surfaces ANSWER".
   *
   * The negative row above (pressing the graph CTA toasts nothing) is satisfied by a
   * `reportWriteSurface` that does nothing at all — deleting its body left the suite green.
   * This one presses a write opener, which needs the fixture to actually GRANT something:
   * `actions.link` opens the relationship empty state's CTA, and the section reaches that
   * state because its authored `direction` decides without the catalog.
   */
  it('REPORTS when a write opener is pressed, because no panel is mounted to open', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);

    await user.click(await screen.findByTestId('relationship-empty-cta-credits'));
    expect(mockToast).toHaveBeenCalledWith('VIEW_BUILDER.PREVIEW.WRITE_SURFACE_BLOCKED');
    // And nothing opened — the sentence is the whole response.
    expect(screen.queryByTestId('entity-view-link-dialog')).toBeNull();
  });

  /**
   * Key art is the one write affordance that does NOT report: it is disabled with a reason.
   *
   * A press that toasts is right for a CTA whose panel is elsewhere, but the identity image's
   * chip is drawn in an image the author is looking at, and "disabled with a reason" is the
   * platform's own pattern for an affordance that is eligible but cannot act here. Every
   * other gate on this chip passes in this fixture — `actions.update`, a governed type, the
   * `sch-person` write grant — so the preview is provably the thing disabling it.
   */
  it('disables the key-art chip with a reason instead of opening a picker it never mounts', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await openPreview(user);

    const chip = await screen.findByTestId('entity-view-rail-key-art-change');
    /*
      Waited on the REASON, not on `toBeDisabled()`. The chip is disabled while the type
      catalog is still in flight too — with no `sourceSchemaId` yet there is no namespace to
      address the write to, which is `KEY_ART_NO_FIELD` — so a disabled-only assertion would
      pass on the loading state and prove nothing about the preview.
    */
    await waitFor(() =>
      expect(chip.getAttribute('aria-label')).toContain('VIEW_BUILDER.PREVIEW.KEY_ART_BLOCKED')
    );
    expect(chip).toBeDisabled();
    // The model's own reasons are GONE, which is what makes this the preview's answer: every
    // eligibility gate on the chip passes in this fixture.
    expect(chip.getAttribute('aria-label')).not.toContain('VIEW_RENDERER.KEY_ART_NO_FIELD');
    expect(chip.getAttribute('aria-label')).not.toContain('VIEW_RENDERER.KEY_ART_NO_GRANT');
    // Not a toast either: the reason is already on the control.
    expect(mockToast).not.toHaveBeenCalled();
    expect(screen.queryByTestId('entity-view-asset-picker')).toBeNull();
  });
});

describe('the unavailable preview is the same surface, not a bare frame', () => {
  /*
    Rendered through `PreviewSurface` directly rather than through the builder, because the
    `unavailable` arm is not reachable from the editor's controls: `previewTargetFor` only
    returns it for `published` with no active version, and `PreviewControls` disables that
    option in exactly that case (`no-draft` is unreachable too — a null body refuses the
    editor before a preview exists). It is reachable in production only as a TRANSITION, when
    the record read stops answering after the mode was chosen. So the contract is the props,
    and this pins the props' unavailable arm.

    What it used to do: return a lone frame from above the shell, dropping the banner — so the
    author lost the "which definition / which entity / this is live" line at the moment the
    surface was hardest to read — and dropping the scroll container with it, after both
    entity reads had already fired.
  */
  it('keeps the banner and the scroller when there is no published version to draw', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <PreviewSurface
          body={null}
          previewAs="published"
          unavailable="never-published"
          version={null}
          entityTypeId="person"
          sample={null}
          samplesPending={false}
          device="desktop"
        />
      </QueryClientProvider>
    );

    expect(screen.getByTestId('preview-unavailable')).toHaveTextContent(
      'VIEW_BUILDER.PREVIEW.NEVER_PUBLISHED'
    );
    // The shell, in full: the banner still says which mode is on screen, and the scroller
    // is still the scroller.
    expect(screen.getByTestId('preview-banner')).toHaveAttribute('data-preview-as', 'published');
    expect(screen.getByTestId('preview-scroller')).toBeInTheDocument();
    expect(screen.getByTestId('preview-page-frame')).toBeInTheDocument();
    // And nothing was drawn, which is the point of the arm.
    expect(screen.queryByTestId('preview-composition')).toBeNull();
  });
});

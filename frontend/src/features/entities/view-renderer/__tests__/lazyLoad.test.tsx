/**
 * Lazy load, skeletons, and jump-to-unloaded.
 *
 * **`test/setup.ts` installs an `IntersectionObserver` whose `observe()` is a no-op
 * that never invokes the callback**, so `inView` can never flip under jsdom. Every
 * row here therefore installs the local driveable observer from `viewFixtures` and
 * fires the callback by hand — which is also what makes "loads on approach" an
 * assertion rather than a hope.
 *
 * The two behaviours worth the most here:
 *
 * - the first two sections are NOT observer-gated, because an IO callback cannot
 *   fire before first paint and gating the above-fold sections on it would guarantee
 *   a skeleton flash *in the LCP element* — the LCP target;
 * - a chip jump to an unloaded section scrolls IMMEDIATELY and mounts the target
 *   without any observer involvement.
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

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

vi.mock('../../components/LegacyEntityDetail', () => ({
  LegacyEntityDetail: () => <div data-testid="legacy-fallback" />,
}));

import { EntityViewRoute } from '../EntityViewRoute';
import { groupAnchorId } from '../anchors';
import { EAGER_SECTION_COUNT } from '../LazySection';
import { IN_VIEW_ROOT_MARGIN } from '../useInView';
import {
  DriveableObserver,
  ENTITY_ID,
  ENTITY_PAYLOAD,
  body,
  envelope,
  installDriveableObserver,
  intersect,
  observersFor,
  resolved,
  setReducedMotion,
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

/** A flat ungrouped flow of n sections, all `metadata-table` unless overridden. */
function flow(sections: ViewSectionDefinition[]): ViewDefinitionBody {
  return body({ sections });
}

let scrollIntoView: ReturnType<typeof vi.fn> | null = null;

function spyOnScrollIntoView() {
  scrollIntoView = vi.fn();
  (Element.prototype as unknown as Record<string, unknown>).scrollIntoView = scrollIntoView;
  return scrollIntoView;
}

beforeEach(() => {
  vi.clearAllMocks();
  installDriveableObserver();
  setReducedMotion(false);
});

afterEach(() => {
  if (scrollIntoView) {
    delete (Element.prototype as unknown as Record<string, unknown>).scrollIntoView;
    scrollIntoView = null;
  }
});

describe('the eager window', () => {
  it('renders the first two sections without waiting for the observer', async () => {
    expect(EAGER_SECTION_COUNT).toBe(2);
    route(
      flow([
        { id: 's1', component: 'metadata-table', label: 'One' },
        { id: 's2', component: 'help-block', label: 'Two' },
        { id: 's3', component: 'timeline', label: 'Three' },
        { id: 's4', component: 'map', label: 'Four' },
      ])
    );
    renderRoute();
    await awaitRenderer();

    expect(screen.getByTestId('view-section-s1')).toBeInTheDocument();
    expect(screen.getByTestId('view-section-s2')).toBeInTheDocument();
    expect(screen.queryByTestId('view-section-s3')).not.toBeInTheDocument();
    expect(screen.getByTestId('view-section-skeleton-s3')).toBeInTheDocument();
    expect(screen.getByTestId('view-section-skeleton-s4')).toBeInTheDocument();
  });

  it('does not attach an observer to an eager section', async () => {
    route(
      flow([
        { id: 's1', component: 'metadata-table' },
        { id: 's2', component: 'help-block' },
        { id: 's3', component: 'timeline' },
      ])
    );
    renderRoute();
    await awaitRenderer();

    expect(observersFor(screen.getByTestId('view-section-s1'))).toHaveLength(0);
    expect(observersFor(screen.getByTestId('view-section-skeleton-s3')).length).toBeGreaterThan(0);
  });

  /** The repo's established preload margin, reused rather than reinvented. */
  it('observes with the 200px approach margin', async () => {
    route(
      flow([
        { id: 's1', component: 'metadata-table' },
        { id: 's2', component: 'help-block' },
        { id: 's3', component: 'timeline' },
      ])
    );
    renderRoute();
    await awaitRenderer();

    expect(IN_VIEW_ROOT_MARGIN).toBe('200px');
    const [observer] = observersFor(screen.getByTestId('view-section-skeleton-s3'));
    expect(observer.options?.rootMargin).toBe('200px');
  });
});

describe('mounting on approach', () => {
  it('mounts a deferred section when its observer fires', async () => {
    route(
      flow([
        { id: 's1', component: 'metadata-table' },
        { id: 's2', component: 'help-block' },
        { id: 's3', component: 'timeline', label: 'Three' },
      ])
    );
    renderRoute();
    await awaitRenderer();

    intersect(screen.getByTestId('view-section-skeleton-s3'));

    await waitFor(() => expect(screen.getByTestId('view-section-s3')).toBeInTheDocument());
    expect(screen.queryByTestId('view-section-skeleton-s3')).not.toBeInTheDocument();
  });

  it('latches: the observer is disconnected once the section has mounted', async () => {
    route(
      flow([
        { id: 's1', component: 'metadata-table' },
        { id: 's2', component: 'help-block' },
        { id: 's3', component: 'timeline' },
      ])
    );
    renderRoute();
    await awaitRenderer();

    const skeleton = screen.getByTestId('view-section-skeleton-s3');
    const [observer] = observersFor(skeleton);
    intersect(skeleton);
    await waitFor(() => expect(screen.getByTestId('view-section-s3')).toBeInTheDocument());
    expect(observer.targets.size).toBe(0);
  });
});

/*
  A relationship table's per-row height is 39 (`py-1.5` around a two-line provenance
  cell, plus `border-b`) and its chrome addend is 70 (count line + `<thead>` + footer).
  `sectionSkeletons.test.ts` is where those two numbers are composed from the class
  literals; here they are just the values the placeholder is expected to publish.
*/
const TABLE_ROW_PX = 39;
const TABLE_CHROME_PX = 70;

describe('skeleton heights come from the per-renderer table', () => {
  it('sizes a deferred table section at previewSize × the row height plus its chrome', async () => {
    route(
      flow([
        { id: 's1', component: 'metadata-table' },
        { id: 's2', component: 'help-block' },
        {
          id: 'rows',
          component: 'relationship-table',
          relationshipProfile: { relationshipType: 'appearsIn' },
        },
      ])
    );
    renderRoute();
    await awaitRenderer();
    // Renderer default previewSize for a table is 6.
    expect(screen.getByTestId('view-section-skeleton-rows')).toHaveAttribute(
      'data-skeleton-height',
      String(6 * TABLE_ROW_PX + TABLE_CHROME_PX)
    );
  });

  it('previewSize from the definition changes the reserved height', async () => {
    route(
      flow([
        { id: 's1', component: 'metadata-table' },
        { id: 's2', component: 'help-block' },
        {
          id: 'rows',
          component: 'relationship-table',
          relationshipProfile: { relationshipType: 'appearsIn', previewSize: 3 },
        },
      ])
    );
    renderRoute();
    await awaitRenderer();
    expect(screen.getByTestId('view-section-skeleton-rows')).toHaveAttribute(
      'data-skeleton-height',
      String(3 * TABLE_ROW_PX + TABLE_CHROME_PX)
    );
    // The chrome addend is not silently zero here: the reserved height is bigger
    // than the rows alone, which is the whole point of the addend.
    expect(3 * TABLE_ROW_PX + TABLE_CHROME_PX).toBeGreaterThan(3 * TABLE_ROW_PX);
  });

  it('uses the static height for a static component', async () => {
    route(
      flow([
        { id: 's1', component: 'metadata-table' },
        { id: 's2', component: 'help-block' },
        { id: 'themap', component: 'map' },
      ])
    );
    renderRoute();
    await awaitRenderer();
    expect(screen.getByTestId('view-section-skeleton-themap')).toHaveAttribute(
      'data-skeleton-height',
      '300'
    );
  });
});

describe('arrival is SILENT', () => {
  /**
   * EXPERIENCE → Live-region policy: "lazy-loaded section arrival is silent — scroll
   * position carries context". So no `aria-live`, no `role="status"`, no
   * announcement — before OR after the mount.
   */
  it('emits no live region and no status role', async () => {
    route(
      flow([
        { id: 's1', component: 'metadata-table' },
        { id: 's2', component: 'help-block' },
        { id: 's3', component: 'timeline' },
      ])
    );
    renderRoute();
    await awaitRenderer();

    const liveRegions = () =>
      document.querySelectorAll('[aria-live], [role="status"], [role="alert"], [role="log"]');
    expect(liveRegions()).toHaveLength(0);

    intersect(screen.getByTestId('view-section-skeleton-s3'));
    await waitFor(() => expect(screen.getByTestId('view-section-s3')).toBeInTheDocument());
    expect(liveRegions()).toHaveLength(0);
  });

  it('hides the pulsing placeholder from assistive tech', async () => {
    route(
      flow([
        { id: 's1', component: 'metadata-table' },
        { id: 's2', component: 'help-block' },
        { id: 's3', component: 'timeline' },
      ])
    );
    renderRoute();
    await awaitRenderer();

    const skeleton = screen.getByTestId('view-section-skeleton-s3');
    const pulse = skeleton.firstElementChild;
    expect(pulse).toHaveAttribute('aria-hidden', 'true');
    expect(pulse).toHaveClass('animate-pulse');
  });
});

describe('jump to an unloaded section', () => {
  /** Three groups so the third group's members are past the eager window. */
  const DEEP = body({
    groups: [
      { id: 'g1', label: 'One' },
      { id: 'g2', label: 'Two' },
      { id: 'g3', label: 'Three' },
    ],
    sections: [
      { id: 'a1', component: 'metadata-table', label: 'A1', placement: { group: 'g1' } },
      { id: 'a2', component: 'help-block', label: 'A2', placement: { group: 'g1' } },
      { id: 'b1', component: 'timeline', label: 'B1', placement: { group: 'g2' } },
      { id: 'b2', component: 'map', label: 'B2', placement: { group: 'g2' } },
      { id: 'c1', component: 'asset-gallery', label: 'C1', placement: { group: 'g3' } },
      { id: 'c2', component: 'graph-launcher', label: 'C2', placement: { group: 'g3' } },
    ],
  });

  it('scrolls immediately AND mounts the target group without any observer', async () => {
    const scroll = spyOnScrollIntoView();
    route(DEEP);
    renderRoute();
    await awaitRenderer();

    // Precondition: group 3 is entirely deferred.
    expect(screen.getByTestId('view-section-skeleton-c1')).toBeInTheDocument();
    expect(screen.getByTestId('view-section-skeleton-c2')).toBeInTheDocument();
    const observersBefore = DriveableObserver.instances.length;

    await userEvent.click(screen.getByTestId('jump-chip-g3'));

    // The scroll happened in the same handler, against the pre-mount DOM.
    expect(scroll).toHaveBeenCalledTimes(1);
    // And the group's sections mounted with no intersection ever fired.
    await waitFor(() => expect(screen.getByTestId('view-section-c1')).toBeInTheDocument());
    expect(screen.getByTestId('view-section-c2')).toBeInTheDocument();
    expect(DriveableObserver.instances.length).toBeLessThanOrEqual(observersBefore + 1);
  });

  it('leaves the other groups deferred — reveal is scoped to the target', async () => {
    spyOnScrollIntoView();
    route(DEEP);
    renderRoute();
    await awaitRenderer();

    await userEvent.click(screen.getByTestId('jump-chip-g3'));
    await waitFor(() => expect(screen.getByTestId('view-section-c1')).toBeInTheDocument());
    // Group 2 was never asked for.
    expect(screen.getByTestId('view-section-skeleton-b2')).toBeInTheDocument();
  });

  /** A solo group placed AFTER the eager window, so its member is a skeleton. */
  const DEFERRED_SOLO = body({
    groups: [
      { id: 'g1', label: 'One' },
      { id: 'solo', label: 'Solo group' },
    ],
    sections: [
      { id: 'a1', component: 'metadata-table', placement: { group: 'g1' } },
      { id: 'a2', component: 'help-block', placement: { group: 'g1' } },
      { id: 'lonely', component: 'timeline', label: 'Lonely', placement: { group: 'solo' } },
    ],
  });

  /**
   * A single-section group's anchor lives on its section heading, which does not
   * exist while the section is a skeleton — so the skeleton carries the id in the
   * meantime, or a jump would have nothing to scroll to.
   *
   * The `document.activeElement` assertion is the load-bearing one, and it is why
   * this row exists in this shape: the id migration on its own is not enough.
   * Focusing the skeleton synchronously in the click handler focuses a node that
   * the very same commit REPLACES, so focus falls to `<body>` and the activation
   * announces nothing. See also `moves focus onto the element that survives …`.
   */
  it('keeps a deferred single-section group addressable via its skeleton, and focuses it after arrival', async () => {
    const scroll = spyOnScrollIntoView();
    route(DEFERRED_SOLO);
    renderRoute();
    await awaitRenderer();

    // The skeleton answers to the group's anchor id.
    const skeleton = screen.getByTestId('view-section-skeleton-lonely');
    expect(skeleton).toHaveAttribute('id', groupAnchorId('solo'));
    expect(skeleton).toHaveAttribute('tabindex', '-1');
    // And it has a name, because the collapsed band label is not there to carry one.
    expect(skeleton).toHaveTextContent('Solo group');

    await userEvent.click(screen.getByTestId('jump-chip-solo'));
    expect(scroll).toHaveBeenCalledTimes(1);

    // On arrival the id has moved to the section's own heading — one element holds
    // it at any time, so the anchor never goes missing.
    await waitFor(() => expect(screen.getByTestId('view-section-lonely')).toBeInTheDocument());
    const heading = document.getElementById(groupAnchorId('solo'));
    expect(heading?.tagName).toBe('H2');
    // Rule: "activation anchor-scrolls AND moves focus to the group header".
    expect(document.activeElement).toBe(heading);
  });

  /**
   * The regression row for the focus half, stated as narrowly as possible so it
   * cannot pass for the wrong reason: after activating a DEFERRED solo group the
   * focused node must be in the document and must be the mounted heading — not
   * `<body>`, and not the skeleton that has just been unmounted.
   */
  it('moves focus onto the element that survives the reveal, never onto the discarded skeleton', async () => {
    spyOnScrollIntoView();
    route(DEFERRED_SOLO);
    renderRoute();
    await awaitRenderer();

    const skeleton = screen.getByTestId('view-section-skeleton-lonely');
    await userEvent.click(screen.getByTestId('jump-chip-solo'));
    await waitFor(() => expect(screen.getByTestId('view-section-lonely')).toBeInTheDocument());

    expect(document.activeElement).not.toBe(document.body);
    expect(document.activeElement).not.toBe(skeleton);
    expect(skeleton.isConnected).toBe(false);
    expect(document.body.contains(document.activeElement)).toBe(true);
    expect(document.activeElement?.tagName).toBe('H2');
    expect(document.activeElement).toHaveAttribute('id', groupAnchorId('solo'));
  });

  /**
   * "Scrollspy re-syncs on settle": the observer is re-established over the newly
   * resolved anchors after a deferred single-section group mounts, so the chip keeps
   * tracking after the layout changes.
   */
  it('re-observes the anchors after a deferred section settles', async () => {
    route(DEFERRED_SOLO);
    renderRoute();
    await awaitRenderer();

    const skeleton = screen.getByTestId('view-section-skeleton-lonely');
    expect(observersFor(skeleton).length).toBeGreaterThan(0);

    intersect(skeleton);
    await waitFor(() => expect(screen.getByTestId('view-section-lonely')).toBeInTheDocument());

    // The heading that replaced the skeleton is being watched by a live spy.
    const heading = document.getElementById(groupAnchorId('solo'));
    expect(heading).not.toBeNull();
    await waitFor(() => expect(observersFor(heading as HTMLElement).length).toBeGreaterThan(0));

    // And it drives the active chip, proving the re-sync is functional.
    intersect(heading as HTMLElement, true, 5);
    await waitFor(() =>
      expect(screen.getByTestId('jump-chip-solo')).toHaveAttribute('aria-current', 'true')
    );
  });
});

/**
 * The scrollspy is re-established by bumping a `revision`, and every rebuild
 * re-delivers the observer's initial entries — which can move `aria-current` while
 * the reader has not scrolled. So the revision must key on the only anchor that can
 * MOVE (a single-section group's, skeleton → `<h2>`), not on every deferred arrival.
 *
 * Measured through `DriveableObserver.instances`, which only grows when a new
 * observer is CONSTRUCTED: a mounted section builds none of its own (its `useInView`
 * is latched), so any growth after an arrival is a spy rebuild.
 */
describe('the scrollspy is rebuilt only for a MOVING anchor', () => {
  it('does not re-observe when a deferred section that hosts no group anchor arrives', async () => {
    route(
      body({
        groups: [
          { id: 'g1', label: 'One' },
          { id: 'g2', label: 'Two' },
        ],
        sections: [
          { id: 'a1', component: 'metadata-table', placement: { group: 'g1' } },
          { id: 'a2', component: 'help-block', placement: { group: 'g1' } },
          // Two members, so the band element carries the anchor and never moves.
          { id: 'b1', component: 'timeline', placement: { group: 'g2' } },
          { id: 'b2', component: 'map', placement: { group: 'g2' } },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();

    const before = DriveableObserver.instances.length;
    intersect(screen.getByTestId('view-section-skeleton-b1'));
    await waitFor(() => expect(screen.getByTestId('view-section-b1')).toBeInTheDocument());
    intersect(screen.getByTestId('view-section-skeleton-b2'));
    await waitFor(() => expect(screen.getByTestId('view-section-b2')).toBeInTheDocument());

    expect(DriveableObserver.instances.length).toBe(before);
  });

  it('re-observes exactly once when a single-section group arrives', async () => {
    route(
      body({
        groups: [
          { id: 'g1', label: 'One' },
          { id: 'solo', label: 'Solo group' },
        ],
        sections: [
          { id: 'a1', component: 'metadata-table', placement: { group: 'g1' } },
          { id: 'a2', component: 'help-block', placement: { group: 'g1' } },
          { id: 'lonely', component: 'timeline', label: 'Lonely', placement: { group: 'solo' } },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();

    const before = DriveableObserver.instances.length;
    intersect(screen.getByTestId('view-section-skeleton-lonely'));
    await waitFor(() => expect(screen.getByTestId('view-section-lonely')).toBeInTheDocument());

    expect(DriveableObserver.instances.length).toBe(before + 1);
  });
});

describe('rail sections are never deferred', () => {
  /** "Identity rail/header + jump bar render first" — the rail is above the fold. */
  it('renders every rail section eagerly, however many there are', async () => {
    route(
      body({
        sections: [
          { id: 'r1', component: 'metadata-table', label: 'R1', placement: { rail: true } },
          { id: 'r2', component: 'field-group', label: 'R2', placement: { rail: true } },
          { id: 'r3', component: 'help-block', label: 'R3', placement: { rail: true } },
          { id: 'c1', component: 'timeline', label: 'C1' },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();

    for (const id of ['r1', 'r2', 'r3']) {
      expect(screen.getByTestId(`view-section-${id}`)).toBeInTheDocument();
    }
    // And the rail does not consume the content region's eager window.
    expect(screen.getByTestId('view-section-c1')).toBeInTheDocument();
  });
});

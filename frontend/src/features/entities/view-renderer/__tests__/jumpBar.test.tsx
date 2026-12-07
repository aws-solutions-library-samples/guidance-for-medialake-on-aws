/**
 * The jump bar, its counts, and the one focus rule.
 *
 * The clause most likely to rot is the last one in this file: **scrollspy only
 * updates `aria-current`, it NEVER moves focus.** A refactor that "helpfully"
 * focuses the active band would rip the caret out of whatever the reader is reading
 * on every scroll, and nothing else in the suite would notice — so that row asserts
 * `document.activeElement` is unchanged across a spy update.
 *
 * jsdom does not implement `scrollIntoView`, which is exactly why production calls
 * it optionally. Suites that assert its arguments install a spy; one row
 * deliberately leaves it absent to prove the focus move survives without it.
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
import {
  JUMP_BAR_BOX,
  JUMP_BAR_HEIGHT_PX,
  TOP_CHROME_HEIGHT_PX,
  TOP_CHROME_HEIGHT_VAR,
  groupAnchorId,
} from '../anchors';
import {
  ENTITY_ID,
  ENTITY_PAYLOAD,
  body,
  envelope,
  installDriveableObserver,
  intersect,
  intersectMany,
  resolved,
  setReducedMotion,
  summary,
} from './viewFixtures';
import type { ContextSummary } from '../../api';
import type { ViewDefinitionBody } from '../types';

function route(definition: ViewDefinitionBody, counts?: Partial<ContextSummary['counts']>) {
  mockGet.mockImplementation((url: string) => {
    if (url.startsWith('entity-views/resolve')) {
      return Promise.resolve(envelope(resolved(definition)));
    }
    if (url.endsWith('/context-summary')) return Promise.resolve(summary(counts));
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

/** Two two-member groups: bands exist, and the bar renders. */
const TWO_GROUPS = body({
  groups: [
    { id: 'appearances', label: 'Appearances & credits', chipLabel: 'Appearances' },
    { id: 'related', label: 'Related entities', chipLabel: 'Related' },
  ],
  sections: [
    {
      id: 'a1',
      component: 'relationship-table',
      label: 'Credits',
      placement: { group: 'appearances' },
      relationshipProfile: { relationshipType: 'appearsIn' },
    },
    {
      id: 'a2',
      component: 'help-block',
      label: 'About credits',
      placement: { group: 'appearances' },
    },
    {
      id: 'r1',
      component: 'relationship-list',
      label: 'Locations',
      placement: { group: 'related' },
      relationshipProfile: { relationshipType: 'locatedAt', renderer: 'cards' },
    },
    { id: 'r2', component: 'graph-launcher', label: 'Graph', placement: { group: 'related' } },
  ],
});

let scrollIntoView: ReturnType<typeof vi.fn> | null = null;

/** jsdom has no `scrollIntoView`; install a spy when the arguments are the subject. */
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

describe('the bar renders iff ≥2 groups have visible members', () => {
  it('renders no bar on a groupless view', async () => {
    route(body({ sections: [{ id: 's1', component: 'metadata-table' }] }));
    renderRoute();
    await awaitRenderer();
    expect(screen.queryByTestId('entity-view-jump-bar')).not.toBeInTheDocument();
  });

  it('renders no bar for a single group', async () => {
    route(
      body({
        groups: [{ id: 'only', label: 'Only' }],
        sections: [
          { id: 's1', component: 'metadata-table', placement: { group: 'only' } },
          { id: 's2', component: 'help-block', placement: { group: 'only' } },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();
    expect(screen.queryByTestId('entity-view-jump-bar')).not.toBeInTheDocument();
  });

  it('renders the bar for two groups, one chip each, in band order', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    const bar = screen.getByTestId('entity-view-jump-bar');
    expect(bar.tagName).toBe('NAV');
    // DESIGN mandates the toolbar role; RAC's Toolbar supplies it plus arrow-key
    // roving focus over the plain <button> chips.
    expect(bar.querySelector('[role="toolbar"]')).not.toBeNull();
    // Scoped to the bar. A page-wide `getAllByRole('button')` also collects the
    // page-header row's back chevron and actions cluster, which are
    // siblings above the bar — so the chip ORDER claim has to be made inside the
    // element that owns the chips.
    const chips = Array.from(bar.querySelectorAll('button'));
    expect(chips.map((chip) => chip.getAttribute('data-testid'))).toEqual([
      'jump-chip-appearances',
      'jump-chip-related',
    ]);
  });

  /**
   * Named for what the body can actually check. The previous name asserted "and
   * needs no top-bar offset" — a load-bearing layout claim that jsdom cannot
   * evaluate and that nothing in the body tested. It was also wrong: `<main>`
   * scrolls, but its padding box starts at y=0, inside `TopBar`'s fixed 9…79px
   * band, so a sticky box at `top: 0` pins behind the chrome. The offset IS
   * assertable as a value, which is why it is an inline style.
   */
  it('is sticky at the top-chrome offset and horizontally scrollable', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();
    const bar = screen.getByTestId('entity-view-jump-bar');
    expect(bar).toHaveClass('sticky');
    expect(bar).not.toHaveClass('top-0');
    /*
      The VARIABLE, not the literal. The view builder gave the renderer a second host — the view
      builder's preview, which scrolls its own container under no app chrome and publishes 0
      for this property — so a baked-in 80px pinned that surface's bar 80px too low. The
      property's value on a reader's page is declared on the renderer root from this same
      constant, and asserted there.
    */
    expect(bar.style.top).toBe(`var(${TOP_CHROME_HEIGHT_VAR})`);
    expect(
      screen.getByTestId('entity-view-renderer').style.getPropertyValue(TOP_CHROME_HEIGHT_VAR)
    ).toBe(`${TOP_CHROME_HEIGHT_PX}px`);
    expect(TOP_CHROME_HEIGHT_PX).toBe(80);
    expect(bar.querySelector('[role="toolbar"]')).toHaveClass('overflow-x-auto');
  });

  /**
   * DESIGN wants a contiguous chip row, so the bar overrides the primitive's `gap-2`.
   *
   * This used to assert an inline `style={{ gap: '0px' }}`, because `primitives/Toolbar`
   * composed with bare `clsx`: a `gap-0` in `className` reached the element ALONGSIDE
   * `gap-2` and lost on Tailwind's scale ordering, so the class looked applied and did
   * nothing, and only an inline style could outrank both. The primitive composes with
   * `cn` (tailwind-merge) now, so the class is the override.
   *
   * Both halves are asserted: `gap-0` present AND `gap-2` gone. "The override is in the
   * class list" is satisfied by a list that also still contains the default — which is
   * precisely the state that shipped and looked fine.
   */
  it('closes the chip gutter with a class that now actually replaces the default', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();
    const toolbar = screen.getByTestId('entity-view-jump-bar').querySelector('[role="toolbar"]');
    expect(toolbar).toHaveClass('gap-0');
    expect(toolbar).not.toHaveClass('gap-2');
    // And no inline workaround left behind claiming to do the job.
    expect((toolbar as HTMLElement).style.gap).toBe('');
  });
});

/**
 * The bar's height is a BOX, not a number.
 *
 * `bar.style.height === '35px'` compared the constant against itself — a tautology
 * that could not see the chip overflowing the box it was declared to fit. The
 * decomposition is what actually has to hold, so it is asserted as arithmetic AND
 * as the classes that realise each term. Two things the old derivation got wrong:
 * `text-[11.5px]` sets font-size only (the line box was whatever leading was
 * inherited, ~17px at 1.5 but unpinned), and the active chip's 2px bottom border
 * lives inside its border-box, so it has to come out of the padding rather than be
 * stacked on top of it.
 */
describe('the bar box', () => {
  it('decomposes into terms that sum to the declared height', () => {
    const { chipPaddingTop, labelLineHeight, chipPaddingBottom, chipActiveBorder, hairline } =
      JUMP_BAR_BOX;
    // The chip's own border-box, which must equal the nav's content box.
    expect(chipPaddingTop + labelLineHeight + chipPaddingBottom + chipActiveBorder).toBe(
      JUMP_BAR_HEIGHT_PX - hairline
    );
    expect(JUMP_BAR_HEIGHT_PX).toBe(35);
  });

  it('realises every term as a class on the chip, with the leading PINNED', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    const chip = screen.getByTestId('jump-chip-appearances');
    // pt-2 = 8, pb-[7px] = 7 (the design system's 9px, less the 2px the border takes),
    // border-b-2 = 2, leading-[17px] = the line box, stated rather than inherited.
    expect(chip).toHaveClass('pt-2');
    expect(chip).toHaveClass(`pb-[${JUMP_BAR_BOX.chipPaddingBottom}px]`);
    expect(chip).toHaveClass('border-b-2');
    expect(chip).toHaveClass(`leading-[${JUMP_BAR_BOX.labelLineHeight}px]`);
    // Present on every chip, so activating one cannot change the row's height.
    expect(screen.getByTestId('jump-chip-related')).toHaveClass('border-b-2');
  });
});

describe('chip labels', () => {
  it('renders chipLabel in preference to the group label', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();
    expect(screen.getByTestId('jump-chip-related')).toHaveTextContent('Related');
    expect(screen.getByTestId('jump-chip-related')).not.toHaveTextContent('Related entities');
  });

  it('falls back to the group label when no chipLabel is authored', async () => {
    route(
      body({
        groups: [
          { id: 'g1', label: 'First group' },
          { id: 'g2', label: 'Second group' },
        ],
        sections: [
          { id: 's1', component: 'metadata-table', placement: { group: 'g1' } },
          { id: 's2', component: 'help-block', placement: { group: 'g2' } },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();
    expect(screen.getByTestId('jump-chip-g1')).toHaveTextContent('First group');
  });

  /** `label` is required by the schema, but an empty string satisfies `type: string`. */
  it('falls back to the group id when neither label is usable', async () => {
    route(
      body({
        groups: [
          { id: 'bare-id', label: '' },
          { id: 'g2', label: 'Second' },
        ],
        sections: [
          { id: 's1', component: 'metadata-table', placement: { group: 'bare-id' } },
          { id: 's2', component: 'help-block', placement: { group: 'g2' } },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();
    expect(screen.getByTestId('jump-chip-bare-id')).toHaveTextContent('bare-id');
  });
});

describe('count badges (the primary-count rule)', () => {
  /** the design system's worked example: Person's Related chip = 4 + 3 + 2 = 9. */
  it('sums member primary counts — the Person "Related = 9" example', async () => {
    route(
      body({
        groups: [
          { id: 'appearances', label: 'Appearances', chipLabel: 'Appearances' },
          { id: 'related', label: 'Related entities', chipLabel: 'Related' },
        ],
        sections: [
          {
            id: 'a1',
            component: 'relationship-table',
            placement: { group: 'appearances' },
            relationshipProfile: { relationshipType: 'appearsIn' },
          },
          {
            id: 'loc',
            component: 'relationship-list',
            placement: { group: 'related' },
            relationshipProfile: { relationshipType: 'locatedAt', renderer: 'cards' },
          },
          {
            id: 'evt',
            component: 'relationship-list',
            placement: { group: 'related' },
            relationshipProfile: { relationshipType: 'eventAt', renderer: 'cards' },
          },
          {
            id: 'org',
            component: 'relationship-list',
            placement: { group: 'related' },
            relationshipProfile: { relationshipType: 'memberOf', renderer: 'cards' },
          },
          // Countless: contributes nothing to the 9.
          { id: 'graph', component: 'graph-launcher', placement: { group: 'related' } },
        ],
      }),
      {
        relationships: [
          { relationshipType: 'appearsIn', direction: 'outgoing', count: 9 },
          { relationshipType: 'locatedAt', direction: 'outgoing', count: 4 },
          { relationshipType: 'eventAt', direction: 'outgoing', count: 3 },
          { relationshipType: 'memberOf', direction: 'outgoing', count: 2 },
        ],
      }
    );
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('jump-chip-count-related')).toHaveTextContent('9')
    );
    expect(screen.getByTestId('jump-chip-count-appearances')).toHaveTextContent('9');
  });

  /** "Events 0 renders the same honesty: a gap, not a hidden section." */
  it('renders a real zero as 0, never suppressing it', async () => {
    route(
      body({
        groups: [
          { id: 'events', label: 'Events' },
          { id: 'other', label: 'Other' },
        ],
        sections: [
          {
            id: 'evt',
            component: 'relationship-list',
            placement: { group: 'events' },
            relationshipProfile: { relationshipType: 'eventAt' },
          },
          { id: 'o1', component: 'help-block', placement: { group: 'other' } },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('jump-chip-count-events')).toHaveTextContent('0')
    );
  });

  it('renders NO badge for a group whose members are all countless', async () => {
    route(
      body({
        groups: [
          { id: 'about', label: 'About' },
          { id: 'events', label: 'Events' },
        ],
        sections: [
          { id: 'meta', component: 'metadata-table', placement: { group: 'about' } },
          { id: 'help', component: 'help-block', placement: { group: 'about' } },
          {
            id: 'evt',
            component: 'relationship-list',
            placement: { group: 'events' },
            relationshipProfile: { relationshipType: 'eventAt' },
          },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('jump-chip-count-events')).toBeInTheDocument());
    expect(screen.queryByTestId('jump-chip-count-about')).not.toBeInTheDocument();
  });

  it('carries the pluralized count in the accessible name while the badge shows the bare number', async () => {
    route(TWO_GROUPS, {
      relationships: [{ relationshipType: 'appearsIn', direction: 'outgoing', count: 5 }],
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('jump-chip-count-appearances')).toHaveTextContent('5')
    );
    const chip = screen.getByTestId('jump-chip-appearances');
    expect(chip.getAttribute('aria-label')).toBe('VIEW_RENDERER.JUMP_CHIP_LABEL:Appearances,5');
    // The badge itself is decorative — the name already says it.
    expect(screen.getByTestId('jump-chip-count-appearances')).toHaveAttribute(
      'aria-hidden',
      'true'
    );
  });
});

describe('aria-current', () => {
  /**
   * Named for what it checks. `useScrollSpy` returns `anchorIds[0]` whenever its
   * active id is null or retired, and nothing has fired an intersection yet — so
   * this row pins the PRE-SCROLL DEFAULT, not the spy. It would pass with the whole
   * observer effect deleted, which is why the value choice is re-pinned on a
   * spy-driven change below.
   */
  it('defaults aria-current to the first chip before the reader has scrolled', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    const first = screen.getByTestId('jump-chip-appearances');
    const second = screen.getByTestId('jump-chip-related');
    expect(first).toHaveAttribute('aria-current', 'true');
    expect(second).not.toHaveAttribute('aria-current');
  });

  /**
   * `'true'`, not `'page'`. The repo uses both values; `'page'` means "this link
   * points at the current page", which is wrong for in-page group navigation. Pinned
   * on a spy-DRIVEN change, so the value survives on the path the spy actually
   * takes rather than only on the derived default.
   */
  it('uses aria-current="true" — not "page" — on a spy-driven change', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    intersect(screen.getByTestId('view-group-band-related'), true, 10);
    const related = screen.getByTestId('jump-chip-related');
    await waitFor(() => expect(related).toHaveAttribute('aria-current'));
    expect(related.getAttribute('aria-current')).toBe('true');
    expect(related.getAttribute('aria-current')).not.toBe('page');
  });

  it('follows the scrollspy to the topmost intersecting band', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    const relatedBand = screen.getByTestId('view-group-band-related');
    intersect(relatedBand, true, 10);

    await waitFor(() =>
      expect(screen.getByTestId('jump-chip-related')).toHaveAttribute('aria-current', 'true')
    );
    expect(screen.getByTestId('jump-chip-appearances')).not.toHaveAttribute('aria-current');
  });

  /**
   * A real `IntersectionObserver` delivers a BATCH: a scroll that crosses two band
   * anchors inside one frame is the normal case. `intersect()` carries one entry per
   * callback, so the "pick the topmost" reduce ran over an array of one and its
   * comparison decided nothing — inverting `<` to `>` in `useScrollSpy` left all 54
   * rendering tests green. These two rows are the ones that fail on that inversion.
   *
   * Both expect `related`, which is NOT the pre-scroll default, so neither can pass
   * by accident.
   */
  it('picks the smaller boundingClientRect.top out of one batched callback', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    intersectMany([
      [screen.getByTestId('view-group-band-appearances'), 300],
      [screen.getByTestId('view-group-band-related'), 40],
    ]);

    await waitFor(() =>
      expect(screen.getByTestId('jump-chip-related')).toHaveAttribute('aria-current', 'true')
    );
    expect(screen.getByTestId('jump-chip-appearances')).not.toHaveAttribute('aria-current');
  });

  it('gives the same answer when the batch arrives in the opposite order', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    intersectMany([
      [screen.getByTestId('view-group-band-related'), 40],
      [screen.getByTestId('view-group-band-appearances'), 300],
    ]);

    await waitFor(() =>
      expect(screen.getByTestId('jump-chip-related')).toHaveAttribute('aria-current', 'true')
    );
    expect(screen.getByTestId('jump-chip-appearances')).not.toHaveAttribute('aria-current');
  });

  /**
   * After the initial delivery a real observer reports only the targets whose state
   * changed. An anchor entering the strip BELOW one that is still in it must not take
   * the chip: on a page whose strip grows while it loads, that left the bar on a lower
   * group at scroll 0 on some runs and not others.
   */
  it('keeps the topmost band when a lower one enters while it is still intersecting', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    const appearancesBand = screen.getByTestId('view-group-band-appearances');
    const relatedBand = screen.getByTestId('view-group-band-related');
    intersect(appearancesBand, true, 220);
    intersect(relatedBand, true, 600);

    expect(screen.getByTestId('jump-chip-appearances')).toHaveAttribute('aria-current', 'true');
    expect(screen.getByTestId('jump-chip-related')).not.toHaveAttribute('aria-current');

    // The upper band leaving hands the chip to the one still in the strip.
    intersect(appearancesBand, false, 220);
    await waitFor(() =>
      expect(screen.getByTestId('jump-chip-related')).toHaveAttribute('aria-current', 'true')
    );
  });

  /** Two widely-spaced bands can leave the strip empty; blanking would flicker. */
  it('keeps the last active band when nothing is intersecting', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    const relatedBand = screen.getByTestId('view-group-band-related');
    intersect(relatedBand, true, 10);
    await waitFor(() =>
      expect(screen.getByTestId('jump-chip-related')).toHaveAttribute('aria-current', 'true')
    );

    intersect(relatedBand, false, 10);
    expect(screen.getByTestId('jump-chip-related')).toHaveAttribute('aria-current', 'true');
  });
});

describe('activation: anchor-scroll AND move focus (the one focus rule)', () => {
  it('scrolls smoothly and moves focus to the group header', async () => {
    const scroll = spyOnScrollIntoView();
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    await userEvent.click(screen.getByTestId('jump-chip-related'));

    const band = screen.getByTestId('view-group-band-related');
    expect(scroll).toHaveBeenCalledWith({ block: 'start', behavior: 'smooth' });
    expect(document.activeElement).toBe(band);
  });

  /** A single-section group's target is the section's own heading. */
  it('focuses the section heading for a single-section group', async () => {
    spyOnScrollIntoView();
    route(
      body({
        groups: [
          { id: 'solo', label: 'Solo' },
          { id: 'pair', label: 'Pair' },
        ],
        sections: [
          { id: 'p1', component: 'metadata-table', label: 'One', placement: { group: 'pair' } },
          { id: 'p2', component: 'help-block', label: 'Two', placement: { group: 'pair' } },
          { id: 's1', component: 'timeline', label: 'Only one', placement: { group: 'solo' } },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();

    await userEvent.click(screen.getByTestId('jump-chip-solo'));
    const heading = document.getElementById(groupAnchorId('solo'));
    expect(heading?.tagName).toBe('H2');
    expect(document.activeElement).toBe(heading);
  });

  /**
   * The `VersionDeck` precedent: the scroll is called optionally because jsdom does
   * not implement it, and a missing scroll must not take the focus move down with
   * it. This row runs with `scrollIntoView` genuinely absent.
   */
  it('still moves focus when scrollIntoView does not exist', async () => {
    expect(Element.prototype.scrollIntoView).toBeUndefined();
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    await userEvent.click(screen.getByTestId('jump-chip-related'));
    expect(document.activeElement).toBe(screen.getByTestId('view-group-band-related'));
  });

  it('emits the jump-chip telemetry keyed on the group id, not its label', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    await userEvent.click(screen.getByTestId('jump-chip-related'));
    const emitted = mockLogger.info.mock.calls.find(([message]) =>
      String(message).includes('jump chip')
    );
    expect(emitted?.[1]).toMatchObject({ groupId: 'related' });
  });
});

describe('reduced motion', () => {
  /**
   * `index.css` forces `scroll-behavior: auto` under the media query, but that CSS
   * property has no effect on `scrollIntoView({behavior: 'smooth'})` — a JS
   * argument. Without reading the preference in JS a reduced-motion user still gets
   * a smooth programmatic scroll.
   */
  it('scrolls instantly instead of smoothly', async () => {
    setReducedMotion(true);
    const scroll = spyOnScrollIntoView();
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    await userEvent.click(screen.getByTestId('jump-chip-related'));
    expect(scroll).toHaveBeenCalledWith({ block: 'start', behavior: 'auto' });
  });
});

describe('scrollspy NEVER moves focus (the clause most likely to rot)', () => {
  it('changes aria-current without touching document.activeElement', async () => {
    route(TWO_GROUPS);
    renderRoute();
    await awaitRenderer();

    // Park focus somewhere a spy update must not disturb.
    const parked = screen.getByTestId('jump-chip-appearances');
    parked.focus();
    expect(document.activeElement).toBe(parked);

    intersect(screen.getByTestId('view-group-band-related'), true, 10);
    await waitFor(() =>
      expect(screen.getByTestId('jump-chip-related')).toHaveAttribute('aria-current', 'true')
    );

    // The active chip moved. Focus did not.
    expect(document.activeElement).toBe(parked);
  });
});

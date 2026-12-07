/**
 * `CardRail` — the parts that need a DOM.
 *
 * The scroll arithmetic is proven in `cardRailModel.test.ts`; what is left to check
 * here is everything jsdom CAN answer: what is rendered, what is in the
 * accessibility tree, what is in the tab order, and — via a stubbed `scrollBy` —
 * which direction the rail asked to move and with what `behavior`.
 *
 * Two jsdom gaps are stubbed rather than worked around:
 *
 * - **`scrollBy` does not exist.** Not "returns wrong values" — the method is
 *   absent, so calling it throws. It is stubbed as a spy, which is also how the
 *   direction and `behavior` assertions are made.
 * - **`clientWidth` is always 0.** `pageDelta` correctly refuses to scroll an
 *   unmeasured container, so without a width the rail would never move and every
 *   movement test would pass for the wrong reason.
 *
 * `test/setup.ts` mocks `matchMedia` with `matches: false` always, so reduced motion
 * is OFF unless a test overrides it — which the reduced-motion test does explicitly.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const TRANSLATIONS: Record<string, string> = {
  'CARD_RAIL.CONTROLS_LABEL': '{{label}} controls',
  'CARD_RAIL.PREVIOUS': 'Previous {{label}}',
  'CARD_RAIL.NEXT': 'Next {{label}}',
  'CARD_RAIL.PAUSE': 'Pause {{label}} rotation',
  'CARD_RAIL.PLAY': 'Resume {{label}} rotation',
};

const mockT = (key: string, options?: Record<string, unknown>) => {
  const raw = TRANSLATIONS[key] ?? (options?.defaultValue as string) ?? key;
  return raw.replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));
};

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

import { CardRail } from '../CardRail';
import { DEFAULT_AUTO_ADVANCE_MS } from '../cardRailModel';

const ITEMS = ['alpha', 'beta', 'gamma', 'delta', 'epsilon', 'zeta'];

let scrollBySpy: ReturnType<typeof vi.fn>;

function setReducedMotion(reduced: boolean) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: reduced && query.includes('prefers-reduced-motion'),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
}

beforeEach(() => {
  scrollBySpy = vi.fn();
  // Absent in jsdom — calling it would throw, not merely no-op.
  Object.defineProperty(HTMLElement.prototype, 'scrollBy', {
    configurable: true,
    writable: true,
    value: scrollBySpy,
  });
  // Always 0 in jsdom, which `pageDelta` treats as "unmeasured, do not scroll".
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', {
    configurable: true,
    get: () => 1000,
  });
  setReducedMotion(false);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function renderRail(over: Partial<Parameters<typeof CardRail<string>>[0]> = {}) {
  const props = {
    items: ITEMS,
    keyOf: (item: string) => item,
    renderItem: (item: string) => <a href={`/${item}`}>{item}</a>,
    label: 'Featured packages',
    cardsPerPage: 3,
    ...over,
  };
  render(<CardRail<string> {...props} />);
  return props;
}

describe('rendering', () => {
  it('renders nothing at all for an empty list', () => {
    const { container } = render(
      <CardRail
        items={[]}
        keyOf={(i: string) => i}
        renderItem={(i) => <span>{i}</span>}
        label="X"
      />
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('names the region so a screen reader can jump to it', () => {
    renderRail();
    expect(screen.getByRole('region', { name: 'Featured packages' })).toBeInTheDocument();
  });

  it('clones one page onto each end', () => {
    renderRail();
    const scroller = screen.getByTestId('card-rail-scroller');
    // 6 real + 3 lead + 3 trail
    expect(scroller.querySelectorAll('[data-rail-slot]')).toHaveLength(12);
    expect(scroller.querySelectorAll('[data-rail-slot="lead"]')).toHaveLength(3);
    expect(scroller.querySelectorAll('[data-rail-slot="real"]')).toHaveLength(6);
    expect(scroller.querySelectorAll('[data-rail-slot="trail"]')).toHaveLength(3);
  });

  it('keeps clones out of the accessibility tree AND out of the tab order', () => {
    renderRail();
    const scroller = screen.getByTestId('card-rail-scroller');
    for (const clone of scroller.querySelectorAll(
      '[data-rail-slot]:not([data-rail-slot="real"])'
    )) {
      // Both, not either: `aria-hidden` alone still leaves the card tabbable, and
      // a keyboard user would tab through phantom copies of the first three cards.
      expect(clone).toHaveAttribute('aria-hidden', 'true');
      expect(clone).toHaveAttribute('inert');
    }
  });

  it('announces each real item exactly once despite the clones', () => {
    renderRail();
    const region = screen.getByRole('region', { name: 'Featured packages' });
    // `getByRole` ignores aria-hidden subtrees, so a duplicate would throw here.
    for (const item of ITEMS) {
      expect(within(region).getByRole('link', { name: item })).toBeInTheDocument();
    }
  });

  it('does not clone when there is not a full page to clone', () => {
    renderRail({ items: ['only', 'two'] });
    const scroller = screen.getByTestId('card-rail-scroller');
    expect(scroller.querySelectorAll('[data-rail-slot]')).toHaveLength(2);
    expect(scroller.querySelectorAll('[data-rail-slot="real"]')).toHaveLength(2);
  });
});

describe('arrows', () => {
  it('scrolls forward by most of a viewport', async () => {
    const user = userEvent.setup();
    renderRail();

    await user.click(screen.getByRole('button', { name: 'Next Featured packages' }));
    expect(scrollBySpy).toHaveBeenCalledWith({ left: 880, behavior: 'smooth' });
  });

  it('scrolls backward by the same distance, negated', async () => {
    const user = userEvent.setup();
    renderRail();

    await user.click(screen.getByRole('button', { name: 'Previous Featured packages' }));
    expect(scrollBySpy).toHaveBeenCalledWith({ left: -880, behavior: 'smooth' });
  });

  it('never disables an arrow on a looping rail — there is always somewhere to go', () => {
    renderRail();
    expect(screen.getByRole('button', { name: 'Next Featured packages' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Previous Featured packages' })).toBeEnabled();
  });
});

describe('rotation', () => {
  it('advances on its own', () => {
    vi.useFakeTimers();
    renderRail();

    expect(scrollBySpy).not.toHaveBeenCalled();
    vi.advanceTimersByTime(DEFAULT_AUTO_ADVANCE_MS);
    expect(scrollBySpy).toHaveBeenCalledWith({ left: 880, behavior: 'smooth' });
  });

  it('offers a pause control, before the moving content in the tab order', () => {
    renderRail();
    const pause = screen.getByRole('button', { name: 'Pause Featured packages rotation' });
    const scroller = screen.getByTestId('card-rail-scroller');
    // Motion a user cannot stop is a barrier, and a stop control they reach only
    // after tabbing through the moving thing is barely a control.
    expect(pause.compareDocumentPosition(scroller) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('stops when paused, and stays stopped', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderRail();

    await user.click(screen.getByRole('button', { name: 'Pause Featured packages rotation' }));
    vi.advanceTimersByTime(DEFAULT_AUTO_ADVANCE_MS * 3);
    expect(scrollBySpy).not.toHaveBeenCalled();
    // The control now offers the way back.
    expect(
      screen.getByRole('button', { name: 'Resume Featured packages rotation' })
    ).toBeInTheDocument();
  });

  it('restarts only from the play control', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderRail();

    await user.click(screen.getByRole('button', { name: 'Pause Featured packages rotation' }));
    await user.click(screen.getByRole('button', { name: 'Resume Featured packages rotation' }));
    vi.advanceTimersByTime(DEFAULT_AUTO_ADVANCE_MS);
    expect(scrollBySpy).toHaveBeenCalled();
  });

  it('stops for good once the user navigates by hand', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderRail();

    await user.click(screen.getByRole('button', { name: 'Next Featured packages' }));
    scrollBySpy.mockClear();

    // Taking the rail back from someone who just steered it is hostile.
    vi.advanceTimersByTime(DEFAULT_AUTO_ADVANCE_MS * 3);
    expect(scrollBySpy).not.toHaveBeenCalled();
  });

  it('suspends while hovered and releases again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderRail();
    const scroller = screen.getByTestId('card-rail-scroller');

    await user.hover(scroller);
    vi.advanceTimersByTime(DEFAULT_AUTO_ADVANCE_MS * 2);
    expect(scrollBySpy).not.toHaveBeenCalled();

    // A pointer crossing the rail on its way elsewhere should not permanently
    // change how the page behaves — unlike a deliberate swipe or arrow press.
    await user.unhover(scroller);
    vi.advanceTimersByTime(DEFAULT_AUTO_ADVANCE_MS);
    expect(scrollBySpy).toHaveBeenCalled();
  });

  it('skips ticks while the tab is hidden', () => {
    vi.useFakeTimers();
    renderRail();
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');

    // Skipping the tick rather than clearing the interval is what makes returning
    // to the page find the rail where it was left, not twenty cards along.
    vi.advanceTimersByTime(DEFAULT_AUTO_ADVANCE_MS * 5);
    expect(scrollBySpy).not.toHaveBeenCalled();

    visibility.mockReturnValue('visible');
    vi.advanceTimersByTime(DEFAULT_AUTO_ADVANCE_MS);
    expect(scrollBySpy).toHaveBeenCalledTimes(1);
  });

  it('ships with no timer and no pause control when rotation is off', () => {
    vi.useFakeTimers();
    renderRail({ autoAdvanceMs: null });

    expect(screen.queryByRole('button', { name: /rotation/ })).not.toBeInTheDocument();
    vi.advanceTimersByTime(DEFAULT_AUTO_ADVANCE_MS * 3);
    expect(scrollBySpy).not.toHaveBeenCalled();
  });

  it('claims carousel semantics only when it actually rotates', () => {
    renderRail();
    expect(screen.getByRole('region', { name: 'Featured packages' })).toHaveAttribute(
      'aria-roledescription',
      'carousel'
    );
  });

  it('makes no carousel claim when nothing rotates', () => {
    // A static scroller advertising itself as a carousel promises rotation
    // controls that are not there.
    renderRail({ autoAdvanceMs: null });
    expect(screen.getByRole('region', { name: 'Featured packages' })).not.toHaveAttribute(
      'aria-roledescription'
    );
  });
});

describe('reduced motion', () => {
  it('starts paused', () => {
    vi.useFakeTimers();
    setReducedMotion(true);
    renderRail();

    vi.advanceTimersByTime(DEFAULT_AUTO_ADVANCE_MS * 3);
    expect(scrollBySpy).not.toHaveBeenCalled();
    expect(
      screen.getByRole('button', { name: 'Resume Featured packages rotation' })
    ).toBeInTheDocument();
  });

  it('scrolls instantly when the user does steer', async () => {
    setReducedMotion(true);
    const user = userEvent.setup();
    renderRail();

    await user.click(screen.getByRole('button', { name: 'Next Featured packages' }));
    // CSS cannot reach this: `behavior` is a JS argument, which is the whole
    // reason `usePrefersReducedMotion` exists.
    expect(scrollBySpy).toHaveBeenCalledWith({ left: 880, behavior: 'auto' });
  });

  it('still lets a user opt IN to motion', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    setReducedMotion(true);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderRail();

    // Paused is a starting position, not a lock.
    await user.click(screen.getByRole('button', { name: 'Resume Featured packages rotation' }));
    vi.advanceTimersByTime(DEFAULT_AUTO_ADVANCE_MS);
    expect(scrollBySpy).toHaveBeenCalled();
  });
});

describe('the scroller leaves room for the hover lift', () => {
  /**
   * `overflow-x: auto` forces the other axis from `visible` to `auto`, so this
   * scroller clips vertically. The cards lift 2px on hover (`hover:-translate-y-0.5`
   * from `Surface`'s `raised` variant) and swap in a larger shadow, and with no top
   * padding the card's top edge sat flush against the scrollport — so the lift was
   * sliced off and read as the card being cut rather than rising.
   *
   * jsdom computes no layout, so this asserts the padding CLASS rather than measured
   * geometry. The measurement was done in a real browser: at rest the card sits 8px
   * below the scrollport top, and lifted it sits 6px below it.
   */
  it('pads both edges, not just the bottom', () => {
    renderRail();
    const scroller = screen.getByTestId('card-rail-scroller');
    // Symmetric because the lift is upward but the shadow spreads both ways.
    expect(scroller.className).toContain('py-2');
    expect(scroller.className).not.toContain('pb-2');
  });
});

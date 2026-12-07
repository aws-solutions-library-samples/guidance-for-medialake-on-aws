/**
 * `CardRail` — a horizontally scrolling, auto-rotating, looping row of cards.
 *
 * ## The interaction model
 *
 * Scrolling is **native**. `overflow-x-auto` plus CSS scroll snapping is the whole
 * gesture layer, which is why finger swipe, trackpad swipe, shift-wheel and
 * momentum all work without a line of code and behave exactly as the platform does.
 * The arrow buttons are a second way in for pointer users with no trackpad gesture
 * and for keyboard users, not the primary mechanism — the same reasoning as
 * `JumpBar`, which is this repo's other horizontal scroller.
 *
 * A page is {@link RAIL_PAGE_FRACTION} of the visible width rather than one card,
 * so a desktop press reveals a genuinely new set instead of nudging by one.
 *
 * ## Looping
 *
 * One page of cards is cloned onto each end, and when the rail settles inside a
 * clone run `scrollLeft` jumps by exactly the width of the real run — landing on
 * the original of whatever clone was on screen, so nothing appears to move. The
 * arithmetic is in {@link cardRailModel} and unit-tested there; jsdom has no scroll
 * layout, so it could not be tested through this component.
 *
 * Correction happens on settle, never mid-gesture: moving `scrollLeft` while a
 * flick still has momentum reads as the rail snatching itself out from under you.
 * `scrollend` would be the natural signal but this repo uses it nowhere and Safari
 * only gained it recently, so settling is a debounced `scroll` ({@link RAIL_SETTLE_MS}).
 *
 * Clones carry `aria-hidden` and `inert`, so they are absent from both the
 * accessibility tree and the tab order — otherwise a screen-reader user meets the
 * first three cards twice and a keyboard user tabs through phantom copies. `inert`
 * is a plain boolean prop here: React 19 supports it natively, so the JSX type
 * augmentation older guides call for is not needed.
 *
 * ## Rotation, and stopping it
 *
 * The rail advances itself every {@link DEFAULT_AUTO_ADVANCE_MS}. Motion that a user
 * cannot stop is a barrier — for anyone reading slower than the interval, anyone
 * with a vestibular trigger, and anyone whose pointer is heading for a card that
 * moves — so there is always a visible pause control, it is the first thing in the
 * tab order inside the region, and:
 *
 * - **hover and focus suspend** rotation and release it again, because a pointer
 *   crossing the rail on its way elsewhere should not permanently change behaviour;
 * - **deliberate navigation** (an arrow press, a swipe, a wheel gesture) stops it
 *   for good, because once someone has taken control, moving the rail back under
 *   them is hostile. Only the Play button restarts it;
 * - **`prefers-reduced-motion`** starts the rail paused and makes every programmatic
 *   scroll instant. CSS cannot do this alone: `behavior` is a JS argument, which is
 *   the reason `usePrefersReducedMotion` exists;
 * - a **hidden tab** skips ticks, so returning to the page does not find the rail
 *   twenty cards along.
 *
 * Advancing never moves focus.
 */

import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { ChevronLeft, ChevronRight, Pause, Play } from 'lucide-react';

import { usePrefersReducedMotion, scrollBehaviorFor } from '@/hooks/usePrefersReducedMotion';
import { useI18n } from '@/i18n';
import { cn } from '@/shared/utils/cn';

import { Button, Toolbar } from '../primitives';
import {
  DEFAULT_AUTO_ADVANCE_MS,
  RAIL_SETTLE_MS,
  buildLoopedItems,
  cloneCountForViewport,
  edgeState,
  isClone,
  loopCorrection,
  pageDelta,
  shouldLoop,
  type LoopGeometry,
} from './cardRailModel';

export interface CardRailProps<T> {
  items: readonly T[];
  /** Stable identity per item. Clone keys are derived from it, never reused. */
  keyOf: (item: T) => string;
  renderItem: (item: T) => ReactNode;
  /**
   * Accessible name for the region and the arrow toolbar. Caller-supplied because
   * it names the *content* ("Featured packages"), which only the page knows.
   */
  label: string;
  /**
   * Cards visible at once on a wide viewport. Sets how many are cloned per end and
   * therefore how few items make looping pointless.
   */
  cardsPerPage?: number;
  /** Width utilities for each card slot — the rail owns layout, not sizing. */
  itemClassName?: string;
  /** Rotation interval. `null` ships the rail with no timer and no pause control. */
  autoAdvanceMs?: number | null;
  className?: string;
}

export function CardRail<T>({
  items,
  keyOf,
  renderItem,
  label,
  cardsPerPage = 3,
  itemClassName,
  autoAdvanceMs = DEFAULT_AUTO_ADVANCE_MS,
  className,
}: CardRailProps<T>) {
  const { t } = useI18n('common');
  const prefersReducedMotion = usePrefersReducedMotion();
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const geometryRef = useRef<LoopGeometry | null>(null);
  // Seeded from the prop, then grown to whatever the viewport needs — see
  // `measureCloneCount` and `cloneCountForViewport`.
  const [cloneCount, setCloneCount] = useState(cardsPerPage);
  const settleTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const regionId = useId();

  const looping = shouldLoop(items.length, cloneCount);
  const rotates = autoAdvanceMs !== null && autoAdvanceMs > 0 && items.length > 1;

  // Reduced motion starts the rail still. It is a starting position, not a lock:
  // a user who asks for motion by pressing Play gets it.
  const [isPlaying, setIsPlaying] = useState(rotates && !prefersReducedMotion);
  const [suspended, setSuspended] = useState(false);
  const [stopped, setStopped] = useState(false);
  const [edges, setEdges] = useState({ atStart: true, atEnd: false });

  const slots = buildLoopedItems(items, keyOf, looping ? cloneCount : 0);

  /**
   * Size the clone runs to the viewport.
   *
   * Separate from the loop measurement and run first, because the two are
   * circular: how many clones to render depends on the viewport, and where the runs
   * begin depends on how many clones were rendered. Card pitch is readable from any
   * slot — they are all the same width — so this needs no clones to already exist.
   * Setting the count re-renders; the loop measurement then runs against the settled
   * DOM. Converges in two passes and no-ops after that.
   */
  const measureCloneCount = useCallback(() => {
    const scroller = scrollerRef.current;
    const slot = scroller?.firstElementChild as HTMLElement | null;
    if (!scroller || !slot) return;
    const width = slot.getBoundingClientRect().width;
    if (width <= 0) return;
    const gap = Number.parseFloat(getComputedStyle(scroller).columnGap) || 0;
    const needed = cloneCountForViewport(scroller.clientWidth, width + gap, cardsPerPage);
    setCloneCount((current) => (current === needed ? current : needed));
  }, [cardsPerPage]);

  /** Re-measure the clone runs. Cheap, and layout moves with the viewport. */
  const measure = useCallback(() => {
    const scroller = scrollerRef.current;
    if (!scroller || !looping) {
      geometryRef.current = null;
      return;
    }
    const first = scroller.firstElementChild as HTMLElement | null;
    const firstReal = scroller.querySelector<HTMLElement>('[data-rail-slot="real"]');
    const firstTrail = scroller.querySelector<HTMLElement>('[data-rail-slot="trail"]');
    if (!first || !firstReal || !firstTrail) {
      geometryRef.current = null;
      return;
    }
    // Differences of `offsetLeft` rather than summed widths: the difference is
    // independent of which element is the offset parent and includes the flex gap,
    // which a width sum would silently drop.
    geometryRef.current = {
      leadWidth: firstReal.offsetLeft - first.offsetLeft,
      realWidth: firstTrail.offsetLeft - firstReal.offsetLeft,
    };
  }, [looping]);

  /** Park the rail on the first real card, without animating. */
  const resetToFirstReal = useCallback(() => {
    const scroller = scrollerRef.current;
    if (!scroller) return;
    // Clone count first: the loop measurement is only meaningful once the runs are
    // the size they are going to be.
    measureCloneCount();
    measure();
    const geometry = geometryRef.current;
    if (geometry) scroller.scrollLeft = geometry.leadWidth;
  }, [measure, measureCloneCount]);

  // On mount and whenever the item set changes, start on real content rather than
  // inside the cloned tail.
  useEffect(() => {
    resetToFirstReal();
    // `cloneCount` is a dependency: growing the runs moves `leadWidth`, so the rail
    // has to be re-parked on the first real card afterwards.
  }, [resetToFirstReal, items.length, cloneCount]);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onResize = () => resetToFirstReal();
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, [resetToFirstReal]);

  const scrollByPage = useCallback(
    (direction: 1 | -1) => {
      const scroller = scrollerRef.current;
      if (!scroller) return;
      const delta = pageDelta(scroller.clientWidth);
      if (delta === 0) return;
      scroller.scrollBy({
        left: delta * direction,
        behavior: scrollBehaviorFor(prefersReducedMotion),
      });
    },
    [prefersReducedMotion]
  );

  /** Deliberate navigation: rotation does not come back on its own after this. */
  const takeControl = useCallback(() => setStopped(true), []);

  const onScroll = useCallback(() => {
    if (settleTimer.current) clearTimeout(settleTimer.current);
    settleTimer.current = setTimeout(() => {
      const scroller = scrollerRef.current;
      if (!scroller) return;
      if (looping) {
        const geometry = geometryRef.current;
        const corrected = geometry ? loopCorrection(scroller.scrollLeft, geometry) : null;
        // Instant, always: this is the seam, and animating it would show it.
        if (corrected !== null) scroller.scrollLeft = corrected;
      } else {
        setEdges(edgeState(scroller.scrollLeft, scroller.scrollWidth, scroller.clientWidth));
      }
    }, RAIL_SETTLE_MS);
  }, [looping]);

  useEffect(
    () => () => {
      if (settleTimer.current) clearTimeout(settleTimer.current);
    },
    []
  );

  // The timer. Suspension is evaluated here rather than by tearing the interval
  // down and back up, so hovering does not reset a tick that was nearly due.
  useEffect(() => {
    if (!rotates || !isPlaying || stopped || suspended) return;
    const interval = setInterval(() => {
      // A hidden tab still runs timers. Skipping the tick — rather than clearing
      // the interval — means coming back finds the rail where it was left.
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      scrollByPage(1);
    }, autoAdvanceMs ?? DEFAULT_AUTO_ADVANCE_MS);
    return () => clearInterval(interval);
  }, [rotates, isPlaying, stopped, suspended, autoAdvanceMs, scrollByPage]);

  if (items.length === 0) return null;

  const showArrows = looping || !edges.atStart || !edges.atEnd;
  const rotationRunning = rotates && isPlaying && !stopped;

  return (
    <section
      aria-labelledby={regionId}
      // Honest only because the rail does rotate and does carry controls. On a
      // plain scroller this would promise an operable carousel that is not there.
      aria-roledescription={rotates ? 'carousel' : undefined}
      className={cn('min-w-0', className)}
    >
      <div className="mb-3 flex items-center justify-between gap-3">
        <h2 id={regionId} className="text-text text-sm font-semibold">
          {label}
        </h2>

        {/* Controls precede the scrolling content in DOM order, so the way to stop
            the motion is reachable before the moving thing it governs. */}
        <Toolbar aria-label={t('CARD_RAIL.CONTROLS_LABEL', { label })} className="gap-1">
          {rotates && (
            <Button
              variant="ghost"
              size="md"
              isIconOnly
              aria-label={
                rotationRunning ? t('CARD_RAIL.PAUSE', { label }) : t('CARD_RAIL.PLAY', { label })
              }
              onPress={() => {
                if (rotationRunning) {
                  setIsPlaying(false);
                  setStopped(true);
                } else {
                  setStopped(false);
                  setIsPlaying(true);
                }
              }}
            >
              {rotationRunning ? <Pause size={16} /> : <Play size={16} />}
            </Button>
          )}
          {showArrows && (
            <>
              <Button
                variant="ghost"
                size="md"
                isIconOnly
                aria-label={t('CARD_RAIL.PREVIOUS', { label })}
                isDisabled={!looping && edges.atStart}
                onPress={() => {
                  takeControl();
                  scrollByPage(-1);
                }}
              >
                <ChevronLeft size={16} />
              </Button>
              <Button
                variant="ghost"
                size="md"
                isIconOnly
                aria-label={t('CARD_RAIL.NEXT', { label })}
                isDisabled={!looping && edges.atEnd}
                onPress={() => {
                  takeControl();
                  scrollByPage(1);
                }}
              >
                <ChevronRight size={16} />
              </Button>
            </>
          )}
        </Toolbar>
      </div>

      <div
        ref={scrollerRef}
        data-testid="card-rail-scroller"
        onScroll={onScroll}
        // Hover and focus suspend and release. A pointer crossing the rail on its
        // way somewhere else should not permanently change how the page behaves.
        onMouseEnter={() => setSuspended(true)}
        onMouseLeave={() => setSuspended(false)}
        onFocus={() => setSuspended(true)}
        onBlur={() => setSuspended(false)}
        // A gesture IS taking control, and unlike a scroll event it cannot be
        // confused with the rail's own programmatic scrolling.
        onPointerDown={takeControl}
        onWheel={takeControl}
        // `py-2`, not `pb-2`: `overflow-x: auto` forces the other axis from
        // `visible` to `auto`, so this scroller CLIPS vertically — and the cards
        // lift 2px on hover (`hover:-translate-y-0.5` from `Surface`'s `raised`
        // variant) and swap in a larger shadow. With no top padding the card's top
        // edge sits flush against the scrollport and the lift is sliced off, which
        // reads as the card being cut rather than rising. The room has to be
        // symmetric because the lift is upward but the shadow spreads both ways.
        className="scrollbar-thin flex snap-x snap-mandatory gap-4 overflow-x-auto py-2"
      >
        {slots.map((slot) => {
          const clone = isClone(slot);
          return (
            <div
              key={slot.key}
              data-rail-slot={slot.kind}
              // Out of the accessibility tree AND out of the tab order. Without both,
              // the first cards are announced twice and tabbed through twice.
              aria-hidden={clone || undefined}
              inert={clone}
              className={cn('shrink-0 snap-start', itemClassName)}
            >
              {renderItem(slot.item)}
            </div>
          );
        })}
      </div>
    </section>
  );
}

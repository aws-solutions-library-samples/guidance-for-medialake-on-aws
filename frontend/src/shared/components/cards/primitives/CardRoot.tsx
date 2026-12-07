/**
 * CardRoot — the interactive shell every card family composes.
 *
 * react-aria hook-level interactions (usePress / useHover / useFocusRing)
 * over a surfaceClasses('card', { hover }) shell:
 * - role="article", aria-label = the item's name
 * - a tab stop only when it is actually pressable — see `isFocusable`
 * - onPress forwards the react-aria PressEvent (carries shift/meta/ctrl
 *   modifiers — this is how range selection receives them)
 * - publishes { isHovered, isFocused } through CardInteractionContext
 * - hover lift comes from surfaceClasses itself (hover:-translate-y-0.5);
 *   entry animations must live on the grid CELL wrapper, never here, so
 *   the two transforms can't fight
 *
 * Zero framer-motion — CSS transitions only.
 */

import { useMemo, type KeyboardEvent, type ReactNode } from 'react';
import { usePress, useHover, useFocusRing, mergeProps, type PressEvent } from 'react-aria';
import { clsx } from 'clsx';
import { surfaceClasses } from '@/config/surface';
import { CardInteractionProvider } from './CardInteractionContext';

/** Marks a card's player region; keys pressed inside it never press the card. */
const CARD_PLAYER_ATTRIBUTE = 'data-card-player';

function isFromCardPlayer(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest(`[${CARD_PLAYER_ATTRIBUTE}]`) !== null;
}

export interface CardRootProps {
  /** Accessible name (usually the filename / collection name). */
  'aria-label': string;
  /**
   * Press handler — receives the full PressEvent so callers can read
   * shiftKey/metaKey/ctrlKey for selection semantics.
   */
  onPress?: (e: PressEvent) => void;
  /** Selection ring (driven by the global selectionStore). */
  isSelected?: boolean;
  /** Disables press/hover affordances (skeleton/ghost states). */
  isDisabled?: boolean;
  /**
   * Fill the containing grid/list row. Disable for vertical cards whose shell
   * should end with their rendered content rather than inherit a taller sibling.
   *
   * @default true
   */
  fillHeight?: boolean;
  /**
   * Whether the card is a tab stop. Defaults to `Boolean(onPress)`.
   *
   * The default is the fix for a real defect rather than a preference. This was
   * `tabIndex={0}` whenever not disabled, so a card with NO `onPress` — which
   * `usePress` above already treats as non-interactive — was still a tab stop that
   * took `ring-2 ring-[var(--color-primary)]` and did nothing on Enter. Nested
   * inside a `<Link>`, which is how `CompactEntityCard` is used in the hierarchy and
   * relationship sections, that made every card TWO stops: the anchor that navigates
   * and the card that does not. A six-card grid was twelve stops, half of them dead.
   *
   * Set it explicitly to `true` to make a non-pressable card focusable anyway (a
   * scroll container needs a way in from the keyboard, WCAG 2.1.1), or to `false` to
   * take a pressable card out of the tab order when an ancestor already carries it.
   */
  isFocusable?: boolean;
  className?: string;
  children: ReactNode;
  /** Test hook. */
  'data-testid'?: string;
}

export function CardRoot({
  'aria-label': ariaLabel,
  onPress,
  isSelected = false,
  isDisabled = false,
  fillHeight = true,
  isFocusable,
  className,
  children,
  'data-testid': testId,
}: CardRootProps) {
  // One expression, so the tab stop and the focus ring cannot disagree — a ring on
  // an element that is not reachable is the visual half of the same bug.
  const focusable = (isFocusable ?? Boolean(onPress)) && !isDisabled;
  const { pressProps, isPressed } = usePress({
    onPress,
    isDisabled: isDisabled || !onPress,
    // Without this, mousedown focuses the card (tabIndex 0) and the browser
    // scrolls a partially-visible card into view inside the app scroller —
    // the page visibly "jumps" on click. Keyboard focus is unaffected.
    preventFocusOnPress: true,
  });
  // A card with no onPress is not a press target at all. react-aria's usePress still
  // attaches handlers when disabled, and its click handler calls preventDefault on a
  // disabled press; inside a card that a surface wraps in a <Link> (relationship and
  // hierarchy cards on an entity page) that cancelled the link's navigation, so
  // clicking anywhere on the card did nothing.
  const interactive = Boolean(onPress);
  /*
    A key pressed inside a card's player belongs to the player. Space there is the
    player's play/pause shortcut (as in EmbeddedAssetPlayer), but usePress also read it
    as a press on the card and opened the asset page. The key is NOT stopped: the
    player's shortcuts listen at the document, so stopping it would silence them too.
  */
  const cardPressProps = interactive
    ? {
        ...pressProps,
        onKeyDown: (e: KeyboardEvent<HTMLDivElement>) => {
          if (isFromCardPlayer(e.target)) return;
          pressProps.onKeyDown?.(e);
        },
        onKeyUp: (e: KeyboardEvent<HTMLDivElement>) => {
          if (isFromCardPlayer(e.target)) return;
          pressProps.onKeyUp?.(e);
        },
      }
    : {};
  const { hoverProps, isHovered } = useHover({ isDisabled });
  const { focusProps, isFocusVisible, isFocused } = useFocusRing();

  const interaction = useMemo(
    () => ({ isHovered, isFocused: isFocused || isFocusVisible }),
    [isHovered, isFocused, isFocusVisible]
  );

  return (
    <CardInteractionProvider value={interaction}>
      <div
        {...mergeProps(cardPressProps, hoverProps, focusProps)}
        role="article"
        tabIndex={focusable ? 0 : -1}
        aria-label={ariaLabel}
        data-testid={testId}
        data-hovered={isHovered || undefined}
        data-pressed={isPressed || undefined}
        data-selected={isSelected || undefined}
        className={clsx(
          // `group` lets slot styles key off hover without re-render churn.
          'group relative flex min-w-0 flex-col overflow-hidden outline-none',
          fillHeight && 'h-full',
          surfaceClasses('card', { hover: !isDisabled }),
          onPress && !isDisabled && 'cursor-pointer',
          isPressed && 'scale-[0.99]',
          isSelected && 'ring-2 ring-[var(--card-selected-ring)] ring-offset-0',
          isFocusVisible && focusable && 'ring-2 ring-[var(--color-primary)] ring-offset-2',
          className
        )}
      >
        {children}
      </div>
    </CardInteractionProvider>
  );
}

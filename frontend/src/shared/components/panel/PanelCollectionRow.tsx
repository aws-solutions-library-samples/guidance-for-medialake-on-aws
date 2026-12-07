import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useRef,
  type ComponentPropsWithoutRef,
} from 'react';
import { clsx } from 'clsx';

const INTERACTIVE_DESCENDANT =
  'button, a, input, textarea, select, summary, [role="button"], [role="link"]';
const ROW_SELECTOR = '[data-panel-collection-row]';

function capturePositionRestorer(row: HTMLDivElement): () => void {
  const scroller = row.closest<HTMLElement>('[data-panel-scroll-container]');
  if (!scroller) return () => undefined;
  const top = row.getBoundingClientRect().top;
  return () => {
    requestAnimationFrame(() => {
      if (!row.isConnected) return;
      const delta = row.getBoundingClientRect().top - top;
      if (Math.abs(delta) > 0.5) scroller.scrollTop += delta;
    });
  };
}

export interface PanelCollectionRowProps extends Omit<ComponentPropsWithoutRef<'div'>, 'onClick'> {
  /** Pointer action for the row background. Keyboard access stays on its explicit child control. */
  onAction?: () => void;
  /** A user-selected row. Stronger than the playhead-derived active state. */
  isSelected?: boolean;
  /** A row intersecting current playback time. Never scrolls the containing panel. */
  isActive?: boolean;
  /** Reveal an externally selected row; direct panel actions should leave this false. */
  revealOnSelected?: boolean;
  /** Nested rows can opt out of the collection divider. */
  withDivider?: boolean;
}

/**
 * Shared dense row shell for side-panel collections with nested controls.
 *
 * This is deliberately a non-semantic container: rows can contain buttons and links, so making
 * the wrapper another button would create invalid nested interaction. The explicit child action
 * remains the keyboard path; the wrapper adds a forgiving pointer target without stealing text
 * selection or nested controls.
 */
export const PanelCollectionRow = forwardRef<HTMLDivElement, PanelCollectionRowProps>(
  function PanelCollectionRow(
    {
      onAction,
      isSelected = false,
      isActive = false,
      revealOnSelected = false,
      withDivider = true,
      className,
      children,
      ...props
    },
    forwardedRef
  ) {
    const rowRef = useRef<HTMLDivElement>(null);
    useImperativeHandle(forwardedRef, () => rowRef.current as HTMLDivElement);

    useEffect(() => {
      if (isSelected && revealOnSelected) {
        rowRef.current?.scrollIntoView?.({ block: 'nearest' });
      }
    }, [isSelected, revealOnSelected]);

    return (
      <div
        {...props}
        ref={rowRef}
        aria-current={isSelected ? 'true' : undefined}
        data-selected={isSelected || undefined}
        data-active={isActive || undefined}
        data-panel-collection-row
        onClick={(event) => {
          if (!onAction) return;
          const row = rowRef.current;
          const target = event.target;
          if (!(target instanceof Element) || !row || target.closest(ROW_SELECTOR) !== row) return;
          const restorePosition = capturePositionRestorer(row);
          if (target.closest(INTERACTIVE_DESCENDANT)) {
            restorePosition();
            return;
          }

          const selection = window.getSelection();
          if (
            selection &&
            !selection.isCollapsed &&
            selection.rangeCount > 0 &&
            row.contains(selection.anchorNode) &&
            row.contains(selection.focusNode)
          ) {
            return;
          }
          onAction();
          restorePosition();
        }}
        className={clsx(
          'relative px-1 transition-colors duration-150',
          withDivider && 'border-t border-border/40 first:border-t-0',
          onAction && 'cursor-pointer hover:bg-surface/60',
          isSelected
            ? 'rounded-sm bg-primary/20 ring-1 ring-inset ring-primary'
            : isActive && 'rounded-sm bg-primary/10 ring-1 ring-inset ring-primary/40',
          className
        )}
      >
        {children}
      </div>
    );
  }
);

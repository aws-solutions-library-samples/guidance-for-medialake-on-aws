/**
 * ClampedText — text clamped to N lines, with a More toggle only when it is cut.
 *
 * Whether the text is cut is measured, not guessed: after layout and whenever the
 * box resizes, the clamped element's `scrollHeight` is compared with its
 * `clientHeight`. A summary that fits shows no More, so the toggle never promises
 * text that is not there. The toggle is a real button with `aria-expanded` and
 * `aria-controls`, and the full text stays in the DOM, so a screen reader reads it
 * whole whether or not it is clamped.
 *
 * The 4 px top padding keeps the first line's focus ring visible when the text holds
 * a link .
 */

import { clsx } from 'clsx';
import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { useI18n } from '@/i18n';

export interface ClampedTextProps {
  children: ReactNode;
  /** Lines shown while clamped. Default 2. */
  lines?: number;
  className?: string;
  /** Start expanded. */
  defaultExpanded?: boolean;
}

/** jsdom reports zero for every box: treat "no layout" as "not cut". */
function isCut(el: HTMLElement | null): boolean {
  if (!el) return false;
  return el.scrollHeight > el.clientHeight + 1;
}

export function ClampedText({
  children,
  lines = 2,
  className,
  defaultExpanded = false,
}: ClampedTextProps) {
  const { t } = useI18n('common');
  const textId = useId();
  const textRef = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(defaultExpanded);
  const [cut, setCut] = useState(false);

  // Measure after layout while clamped; an expanded block is by definition not cut,
  // so the toggle keeps whatever the clamped measurement found.
  useLayoutEffect(() => {
    if (!expanded) setCut(isCut(textRef.current));
  }, [children, lines, expanded]);

  useEffect(() => {
    const el = textRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(() => {
      if (!expanded) setCut(isCut(el));
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [expanded]);

  return (
    <div className={clsx('pt-1', className)}>
      <div
        ref={textRef}
        id={textId}
        data-expanded={expanded || undefined}
        // Inline because the line count is a prop: the standard line-clamp recipe.
        style={
          expanded
            ? undefined
            : {
                display: '-webkit-box',
                WebkitBoxOrient: 'vertical',
                WebkitLineClamp: lines,
                overflow: 'hidden',
              }
        }
      >
        {children}
      </div>
      {(cut || expanded) && (
        <button
          type="button"
          aria-expanded={expanded}
          aria-controls={textId}
          onClick={() => setExpanded((v) => !v)}
          className={clsx(
            'mt-0.5 text-xs font-medium text-[var(--color-primary-text)]',
            'rounded outline-none hover:underline',
            'focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]'
          )}
        >
          {expanded ? t('ACTIONS.LESS') : t('ACTIONS.MORE')}
        </button>
      )}
    </div>
  );
}

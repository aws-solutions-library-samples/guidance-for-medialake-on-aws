/**
 * PanelSection — Collapsible, card-style accordion section.
 *
 * A polished, reusable collapsible section used inside side panels. Supports
 * both controlled (`isOpen` + `onToggle`) and uncontrolled (`defaultExpanded`)
 * usage. The chevron rotates via a GPU-only `transform`, and the body reveals
 * with an opacity + max-height transition (matching the existing metadata
 * section pattern).
 *
 * Designed as a superset of the legacy `MetadataSection` API so it can be
 * adopted across the asset-detail panels without behavioural changes.
 */

import { memo, useCallback, useId, useState, type KeyboardEvent, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { ChevronRight } from 'lucide-react';

export interface PanelSectionProps {
  /** Section title */
  title: string;
  /** Optional secondary description shown under the title */
  description?: string;
  /** Section content */
  children: ReactNode;
  /** Optional icon element rendered before the title */
  icon?: ReactNode;
  /** Whether the section starts expanded (uncontrolled mode). Defaults to true. */
  defaultExpanded?: boolean;
  /** Controlled open state. When provided, the component is controlled. */
  isOpen?: boolean;
  /** Toggle callback (required for controlled mode) */
  onToggle?: () => void;
  /** Nesting level for indentation / text sizing (0 = top level) */
  level?: number;
  /** Optional id used for ARIA wiring */
  id?: string;
  /** Additional CSS classes for the outer container */
  className?: string;
}

export const PanelSection = memo(function PanelSection({
  title,
  description,
  children,
  icon,
  defaultExpanded = true,
  isOpen: controlledOpen,
  onToggle,
  level = 0,
  id: providedId,
  className,
}: PanelSectionProps) {
  const [internalOpen, setInternalOpen] = useState(defaultExpanded);
  const isControlled = controlledOpen !== undefined;
  const isExpanded = isControlled ? controlledOpen : internalOpen;

  const generatedId = useId();
  const sectionId = providedId ?? generatedId;
  const headingId = `${sectionId}-heading`;
  const contentId = `${sectionId}-content`;

  const handleToggle = useCallback(() => {
    if (isControlled) {
      onToggle?.();
    } else {
      setInternalOpen((prev) => !prev);
    }
  }, [isControlled, onToggle]);

  const handleKeyDown = useCallback(
    (event: KeyboardEvent<HTMLButtonElement>) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        handleToggle();
      }
    },
    [handleToggle]
  );

  const isNested = level > 0;

  return (
    <div
      className={clsx(
        'rounded-lg mb-3 last:mb-0',
        'bg-[var(--surface-bg)] border border-[var(--surface-border)]',
        isNested && 'ml-4',
        className
      )}
      role="region"
      aria-labelledby={headingId}
    >
      {/* Header */}
      <button
        type="button"
        id={headingId}
        onClick={handleToggle}
        onKeyDown={handleKeyDown}
        aria-expanded={isExpanded}
        aria-controls={contentId}
        className={clsx(
          'w-full flex items-center gap-2 py-3 px-4 text-left',
          'rounded-t-lg',
          !isExpanded && 'rounded-b-lg',
          'hover:bg-surface transition-colors duration-150',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset'
        )}
      >
        <ChevronRight
          className={clsx(
            'w-4 h-4 flex-shrink-0 text-text-secondary',
            'transition-transform duration-200',
            isExpanded && 'rotate-90'
          )}
          aria-hidden="true"
        />
        {icon && (
          <span className="flex-shrink-0 text-text-secondary" aria-hidden="true">
            {icon}
          </span>
        )}
        <span className="flex-1 min-w-0">
          <span
            className={clsx(
              'block truncate',
              isNested
                ? 'text-xs font-medium text-text-secondary'
                : 'text-sm font-semibold text-text'
            )}
          >
            {title}
          </span>
          {description && (
            <span className="block truncate text-xs text-text-secondary/70 mt-0.5">
              {description}
            </span>
          )}
        </span>
      </button>

      {/* Content — reveal via opacity + max-height (GPU-friendly transform on chevron) */}
      <div
        id={contentId}
        role="group"
        aria-hidden={!isExpanded}
        className={clsx(
          'overflow-hidden transition-all duration-200 ease-out',
          isExpanded ? 'max-h-[2000px] opacity-100' : 'max-h-0 opacity-0'
        )}
      >
        <div className="pb-3 px-4">{children}</div>
      </div>
    </div>
  );
});

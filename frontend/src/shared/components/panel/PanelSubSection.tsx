/**
 * PanelSubSection — Nested collapsible section with a left-border rail.
 *
 * Rendered inside a {@link PanelSection} to group related fields one level
 * deeper. Uses a subtle left rail (semantic `border` token, tinted to
 * `primary` when open) to convey nesting, matching the nested-settings look
 * without hardcoded palette colours.
 *
 * Supports controlled (`isOpen` + `onToggle`) and uncontrolled
 * (`defaultExpanded`) usage.
 */

import { memo, useCallback, useId, useState, type KeyboardEvent, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { ChevronRight } from 'lucide-react';

export interface PanelSubSectionProps {
  /** Sub-section title */
  title: string;
  /** Sub-section content */
  children: ReactNode;
  /** Optional icon element rendered before the title */
  icon?: ReactNode;
  /** Whether the sub-section starts expanded (uncontrolled mode). Defaults to true. */
  defaultExpanded?: boolean;
  /** Controlled open state. When provided, the component is controlled. */
  isOpen?: boolean;
  /** Toggle callback (required for controlled mode) */
  onToggle?: () => void;
  /** Optional id used for ARIA wiring */
  id?: string;
  /** Additional CSS classes for the outer container */
  className?: string;
}

export const PanelSubSection = memo(function PanelSubSection({
  title,
  children,
  icon,
  defaultExpanded = true,
  isOpen: controlledOpen,
  onToggle,
  id: providedId,
  className,
}: PanelSubSectionProps) {
  const [internalOpen, setInternalOpen] = useState(defaultExpanded);
  const isControlled = controlledOpen !== undefined;
  const isExpanded = isControlled ? controlledOpen : internalOpen;

  const generatedId = useId();
  const sectionId = providedId ?? generatedId;
  const headingId = `${sectionId}-subheading`;
  const contentId = `${sectionId}-subcontent`;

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

  return (
    <div
      className={clsx(
        'pl-3 border-l-2 transition-colors duration-150',
        isExpanded ? 'border-primary/50' : 'border-border',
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
          'w-full flex items-center gap-2 py-2 text-left rounded',
          'hover:bg-surface transition-colors duration-150',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset'
        )}
      >
        <ChevronRight
          className={clsx(
            'w-3.5 h-3.5 flex-shrink-0 text-text-secondary',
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
        <span
          className={clsx(
            'flex-1 min-w-0 truncate text-xs font-semibold uppercase tracking-wide',
            isExpanded ? 'text-primary' : 'text-text-secondary'
          )}
        >
          {title}
        </span>
      </button>

      {/* Content */}
      <div
        id={contentId}
        role="group"
        aria-hidden={!isExpanded}
        className={clsx(
          'overflow-hidden transition-all duration-200 ease-out',
          isExpanded ? 'max-h-[1500px] opacity-100' : 'max-h-0 opacity-0'
        )}
      >
        <div className="pb-2 pt-1">{children}</div>
      </div>
    </div>
  );
});

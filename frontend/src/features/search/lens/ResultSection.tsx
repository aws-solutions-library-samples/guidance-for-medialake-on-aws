/**
 * ResultSection — a collapsible, counted section on the results page.
 *
 * Under the `all` scope the page is two of these — Entities first, then Assets. The header
 * IS the entity list page's grouped-by-type divider (`GroupDivider`): chevron, label, count
 * pill and a hairline fading rightward — not a lookalike, the component itself, so the two
 * pages cannot drift apart. Grouping is a browse aid; the cards stay the subject.
 *
 * Collapse state is per section and per session (a `useState` in the caller), not in the
 * URL: which section is folded is a reading posture, not a search, and a shared link should
 * open both.
 */
import type { ReactNode } from 'react';
import { clsx } from 'clsx';

import { GroupDivider } from '@/features/entities/components/EntityTypeGroups';

export interface ResultSectionProps {
  id: string;
  title: string;
  /** Shown in the pill beside the title. `undefined` while the count is still loading. */
  count?: number;
  isExpanded: boolean;
  onToggle: () => void;
  children: ReactNode;
  className?: string;
}

export function ResultSection({
  id,
  title,
  count,
  isExpanded,
  onToggle,
  children,
  className,
}: ResultSectionProps) {
  const bodyId = `result-section-${id}-body`;
  const titleId = `result-section-${id}-title`;
  return (
    <section
      className={clsx('space-y-2', className)}
      data-testid={`result-section-${id}`}
      data-expanded={isExpanded}
      aria-labelledby={titleId}
    >
      <GroupDivider
        label={title}
        count={count}
        isCollapsed={!isExpanded}
        onToggle={onToggle}
        controlsId={bodyId}
        headingId={titleId}
        testId={`result-section-${id}-toggle`}
        countTestId={`result-section-${id}-count`}
      />
      {isExpanded && (
        <div id={bodyId} className="motion-safe:animate-fade-in">
          {children}
        </div>
      )}
    </section>
  );
}

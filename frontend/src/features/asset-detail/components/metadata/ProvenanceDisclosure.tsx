/**
 * ProvenanceDisclosure — the standard compact entry point for recorded origin,
 * lineage, and creation details on the asset-detail page.
 *
 * Native details/summary owns keyboard and screen-reader disclosure semantics.
 * Callers own the facts because segment rows and namespace versions expose
 * different contracts; this component only makes their entry point consistent.
 */

import type { ReactNode, SyntheticEvent } from 'react';
import { ChevronRight, ListTree } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';

export interface ProvenanceDisclosureProps {
  children: ReactNode;
  /** Short context shown at the far edge, such as a source count or version. */
  meta?: ReactNode;
  className?: string;
  contentClassName?: string;
  isOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  'data-testid'?: string;
}

export interface ProvenanceBadgeProps {
  children: ReactNode;
  ariaLabel?: string;
  kind: 'version' | 'state' | 'sources';
}

/** Non-truncating context badge for the disclosure summary. */
export function ProvenanceBadge({ children, ariaLabel, kind }: ProvenanceBadgeProps) {
  return (
    <span
      className="inline-flex shrink-0 items-center whitespace-nowrap rounded-full border border-primary/25 bg-surface/80 px-1.5 py-0.5 text-[9px] font-semibold text-text-secondary"
      data-provenance-badge={kind}
    >
      {ariaLabel ? (
        <>
          <span aria-hidden="true">{children}</span>
          <span className="sr-only">{ariaLabel}</span>
        </>
      ) : (
        children
      )}
    </span>
  );
}

export function ProvenanceDisclosure({
  children,
  meta,
  className,
  contentClassName,
  isOpen,
  onOpenChange,
  'data-testid': testId,
}: ProvenanceDisclosureProps) {
  const { t } = useI18n(['assets']);

  const handleToggle = (event: SyntheticEvent<HTMLDetailsElement>) => {
    onOpenChange?.(event.currentTarget.open);
  };

  return (
    <details
      open={isOpen}
      onToggle={handleToggle}
      className={clsx(
        'group overflow-hidden rounded-lg border border-primary/30 border-l-2 border-l-primary/70',
        'bg-primary/5 shadow-sm open:bg-surface/70',
        className
      )}
      data-testid={testId}
    >
      <summary
        className={clsx(
          'flex min-h-9 cursor-pointer list-none items-center gap-2 px-2.5 py-1.5',
          'text-[10px] font-semibold text-text-secondary hover:bg-primary/10 hover:text-text',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary',
          '[&::-webkit-details-marker]:hidden'
        )}
      >
        <ListTree size={13} className="shrink-0 text-primary" aria-hidden="true" />
        <span className="min-w-0 flex-1 break-words">
          {t('DETAIL.SHELL.METADATA.PROVENANCE_VIEW')}
        </span>
        {meta != null && (
          <span className="inline-flex shrink-0 flex-wrap items-center justify-end gap-1 text-[9px] font-normal text-text-tertiary">
            {meta}
          </span>
        )}
        <ChevronRight
          size={13}
          className="shrink-0 text-primary transition-transform duration-200 group-open:rotate-90"
          aria-hidden="true"
        />
      </summary>
      <div
        className={clsx(
          'border-t border-primary/20 px-2.5 py-2 text-[10px] text-text-tertiary',
          contentClassName
        )}
      >
        {children}
      </div>
    </details>
  );
}

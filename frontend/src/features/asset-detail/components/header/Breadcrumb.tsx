/**
 * Breadcrumb Component
 *
 * Clickable breadcrumb navigation with back button and truncation support.
 *
 * @requirements 2.2, 2.3
 */

import { clsx } from 'clsx';
import { ChevronRight, ArrowLeft } from 'lucide-react';
import { useI18n } from '@/i18n';
import { COLLECTIONS_LIST_PATH, collectionDetailPath } from '@/features/collections/paths';
import type { NavigationContext } from '../../types';

export interface BreadcrumbSegment {
  label: string;
  href?: string;
  onClick?: () => void;
}

export interface BreadcrumbProps {
  /** Navigation context for generating segments */
  context?: NavigationContext | null;
  /** Current asset name */
  assetName: string;
  /** Collection name if applicable */
  collectionName?: string;
  /** Back button click handler */
  onBack?: () => void;
  /**
   * In-app navigation for a crumb link. Without it a crumb is a plain anchor, which
   * reloads the whole app; with it a plain click navigates in place, and a modified
   * click (new tab, new window) keeps the browser's own behaviour.
   */
  onNavigate?: (href: string) => void;
  /** Maximum characters before truncation */
  maxLength?: number;
  /** Optional className */
  className?: string;
}

/**
 * Truncate text with ellipsis
 */
function truncateText(text: string, maxLength: number): string {
  if (text.length <= maxLength) return text;
  return `${text.slice(0, maxLength - 3)}...`;
}

/**
 * Generate breadcrumb segments from navigation context
 */
export function generateBreadcrumbSegments(
  context: NavigationContext | null | undefined,
  assetName: string,
  collectionName?: string
): BreadcrumbSegment[] {
  const segments: BreadcrumbSegment[] = [];

  // Root segment based on source
  if (context?.source === 'search') {
    segments.push({ label: 'Search Results', href: '/search' });
  } else if (context?.source === 'collection') {
    segments.push({ label: 'Collections', href: COLLECTIONS_LIST_PATH });
    if (context.sourceName || collectionName) {
      segments.push({
        label: context.sourceName || collectionName || 'Collection',
        href: context.sourceId ? collectionDetailPath(context.sourceId) : undefined,
      });
    }
  } else if (context?.source === 'workflow') {
    segments.push({ label: 'Workflows', href: '/workflows' });
    if (context.sourceName) {
      segments.push({
        label: context.sourceName,
        href: context.sourceId ? `/workflows/${context.sourceId}` : undefined,
      });
    }
  } else {
    segments.push({ label: 'Assets', href: '/assets' });
  }

  // Current asset (no link)
  segments.push({ label: assetName });

  return segments;
}

/**
 * Breadcrumb component
 */
export function Breadcrumb({
  context,
  assetName,
  collectionName,
  onBack,
  onNavigate,
  maxLength = 30,
  className,
}: BreadcrumbProps) {
  const { t } = useI18n(['common']);
  const segments = generateBreadcrumbSegments(context, assetName, collectionName);

  return (
    <nav
      className={clsx('flex min-w-0 items-center gap-2', className)}
      aria-label={t('ACCESSIBILITY.BREADCRUMB')}
    >
      {/* Back button */}
      {onBack && (
        <button
          type="button"
          onClick={onBack}
          className={clsx(
            'p-1.5 rounded-lg transition-colors duration-150 flex-shrink-0',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
            'text-text-secondary hover:text-text hover:bg-surface'
          )}
          aria-label={t('ACCESSIBILITY.GO_BACK')}
          title={t('ACCESSIBILITY.GO_BACK')}
        >
          <ArrowLeft className="w-5 h-5" />
        </button>
      )}

      {/* Breadcrumb segments. `overflow-hidden`: the asset name's `sm:min-w-[4rem]` floor
        can exceed what the header row leaves the list (a chip beside it), and an
        unclipped floor painted the name over its neighbour instead of yielding. */}
      <ol className="flex min-w-0 items-center gap-1 overflow-hidden" role="list">
        {segments.map((segment, index) => {
          const isLast = index === segments.length - 1;
          const truncatedLabel = truncateText(segment.label, maxLength);

          return (
            <li key={index} className={clsx('flex items-center gap-1', isLast && 'min-w-0 flex-1')}>
              {index > 0 && (
                <ChevronRight
                  className="w-4 h-4 text-text-secondary/50 flex-shrink-0"
                  aria-hidden="true"
                />
              )}

              {segment.href && !isLast ? (
                <a
                  href={segment.href}
                  onClick={(e) => {
                    if (segment.onClick) {
                      e.preventDefault();
                      segment.onClick();
                      return;
                    }
                    const plainClick =
                      e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey;
                    if (onNavigate && segment.href && plainClick) {
                      e.preventDefault();
                      onNavigate(segment.href);
                    }
                  }}
                  className={clsx(
                    'text-sm transition-colors duration-150',
                    'text-text-secondary hover:text-text',
                    'hover:underline'
                  )}
                  title={segment.label}
                >
                  {truncatedLabel}
                </a>
              ) : (
                <span
                  className={clsx(
                    'text-sm',
                    // The trailing segment is the asset name — the longest and the
                    // one that has to give way. Without truncation it WRAPPED, and
                    // since the header is a fixed `h-14`, a three-line name grew
                    // past the header box and painted across the Download button:
                    // 64x32px of overlap on a 390px viewport, obscuring both the
                    // name and a real action's hit target.
                    //
                    // The floor matters as much as the truncation: `min-w-0` alone
                    // let the name collapse to ZERO width, which stops the overlap
                    // by making the asset nameless.
                    //
                    // But the floor is only affordable when the row has room for
                    // it. On a phone the header carries back + history + bin +
                    // download + overflow beside the name, and an unconditional
                    // 4rem floor pushed the left section back under the Download
                    // button — 1280px^2 of measured overlap at 390px, the original
                    // defect in a new shape. Below `sm` the name therefore yields
                    // entirely: a missing label the `title` still carries is a much
                    // smaller loss than an ambiguous hit target on a real action.
                    isLast
                      ? 'min-w-0 truncate font-medium text-text sm:min-w-[4rem]'
                      : 'whitespace-nowrap text-text-secondary'
                  )}
                  title={segment.label}
                  aria-current={isLast ? 'page' : undefined}
                >
                  {truncatedLabel}
                </span>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

/**
 * Pagination — Custom component using RAC Button for page navigation.
 *
 * Provides prev/next arrows, page number buttons with ellipsis for large
 * ranges, and theme-aware styling via CSS variables.
 *
 * Focus-visible ring appears only on keyboard navigation (not mouse click).
 */

import { Button as RACButton } from 'react-aria-components';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';

// Types

export interface PaginationProps {
  /** Current active page (1-based) */
  currentPage: number;
  /** Total number of pages */
  totalPages: number;
  /** Called when a page is selected */
  onPageChange: (page: number) => void;
  /** Additional className for the container */
  className?: string;
}

// Class constants

const containerClasses = 'flex items-center gap-1';

const buttonBase = clsx(
  'inline-flex items-center justify-center',
  'min-w-[2rem] h-8 px-2 text-sm font-medium',
  'rounded-lg cursor-pointer',
  'transition-colors duration-200',
  'outline-none',
  'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-2 focus-visible:outline-none',
  'disabled:opacity-50 disabled:cursor-not-allowed'
);

const activeClasses = clsx('bg-[var(--color-primary)] text-text-on-primary');

const inactiveClasses = clsx(
  'bg-[var(--surface-bg)] text-[var(--color-text)]',
  'border border-[var(--surface-border)]',
  'hover:bg-[var(--surface-bg-hover)]'
);

const ellipsisClasses = clsx(
  'inline-flex items-center justify-center',
  'min-w-[2rem] h-8 text-sm',
  'text-[var(--color-text-secondary)]',
  'select-none'
);

// Helpers

/**
 * Compute which page numbers to display, inserting `null` for ellipsis gaps.
 * Always shows first, last, and a window around the current page.
 */
function getPageRange(current: number, total: number): (number | null)[] {
  if (total <= 7) {
    return Array.from({ length: total }, (_, i) => i + 1);
  }

  const pages: (number | null)[] = [];
  const left = Math.max(2, current - 1);
  const right = Math.min(total - 1, current + 1);

  pages.push(1);

  if (left > 2) {
    pages.push(null);
  }

  for (let i = left; i <= right; i++) {
    pages.push(i);
  }

  if (right < total - 1) {
    pages.push(null);
  }

  pages.push(total);

  return pages;
}

// Pagination

export function Pagination({ currentPage, totalPages, onPageChange, className }: PaginationProps) {
  const { t } = useI18n('common');

  if (totalPages <= 1) return null;

  const pages = getPageRange(currentPage, totalPages);

  return (
    <nav aria-label={t('ACCESSIBILITY.PAGINATION')} className={clsx(containerClasses, className)}>
      {/* Previous */}
      <RACButton
        isDisabled={currentPage <= 1}
        onPress={() => onPageChange(currentPage - 1)}
        aria-label={t('ACCESSIBILITY.PREVIOUS_PAGE')}
        className={clsx(buttonBase, inactiveClasses)}
      >
        ‹
      </RACButton>

      {/* Page numbers */}
      {pages.map((page, idx) =>
        page === null ? (
          <span key={`ellipsis-${idx}`} className={ellipsisClasses}>
            …
          </span>
        ) : (
          <RACButton
            key={page}
            onPress={() => onPageChange(page)}
            aria-label={t('ACCESSIBILITY.PAGE_NUMBER', { page })}
            aria-current={page === currentPage ? 'page' : undefined}
            className={clsx(buttonBase, page === currentPage ? activeClasses : inactiveClasses)}
          >
            {page}
          </RACButton>
        )
      )}

      {/* Next */}
      <RACButton
        isDisabled={currentPage >= totalPages}
        onPress={() => onPageChange(currentPage + 1)}
        aria-label={t('ACCESSIBILITY.NEXT_PAGE')}
        className={clsx(buttonBase, inactiveClasses)}
      >
        ›
      </RACButton>
    </nav>
  );
}

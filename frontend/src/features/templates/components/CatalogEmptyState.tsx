/**
 * The catalog's two empty states — hand-rolled, because no EmptyState primitive
 * exists.
 *
 * They are **two states, not one with different copy**, and keeping them distinct
 * is the whole point:
 *
 * * `no-content` — the tenant has nothing published to it. Nothing the user did
 *   caused this and there is no filter to clear, so offering "clear filters"
 *   would be a dead control. The copy must also not imply entries were withheld:
 *   "nothing has been published to your tenant yet" is the honest reading, while
 *   "no templates are available to you" reads as a permission denial.
 * * `zero-results` — the corpus is fine and the filters are too narrow, so the
 *   state's job is to **offer the exit**: clear the query, clear the filters.
 *
 * The two differ in glyph, heading, body and available controls, so they are
 * visibly distinct rather than distinguished by wording alone.
 */
import { FilterX, PackageOpen } from 'lucide-react';

import { useI18n } from '@/i18n';
import { surfaceClasses } from '@/config/surface';
import { Button } from '@/shared/components/ui/primitives';

interface CatalogEmptyStateProps {
  variant: 'no-content' | 'zero-results';
  /** Present only when a free-text query is active. */
  onClearQuery?: () => void;
  /** Present only when at least one facet is selected. */
  onClearFilters?: () => void;
}

export function CatalogEmptyState({
  variant,
  onClearQuery,
  onClearFilters,
}: CatalogEmptyStateProps) {
  const { t } = useI18n('templates');
  const isNoContent = variant === 'no-content';
  const Glyph = isNoContent ? PackageOpen : FilterX;

  return (
    <div
      role="status"
      data-empty-variant={variant}
      className={`${surfaceClasses('raised')} flex flex-col items-center gap-2 px-6 py-10 text-center`}
    >
      <Glyph aria-hidden="true" className="text-text-secondary size-6" />
      <p className="text-text font-medium">
        {t(
          isNoContent
            ? 'templates:CATALOG.EMPTY_NO_CONTENT.TITLE'
            : 'templates:CATALOG.ZERO_RESULTS.TITLE'
        )}
      </p>
      <p className="text-text-secondary max-w-prose text-sm">
        {t(
          isNoContent
            ? 'templates:CATALOG.EMPTY_NO_CONTENT.BODY'
            : 'templates:CATALOG.ZERO_RESULTS.BODY'
        )}
      </p>

      {/* The exit, offered only where there is something to exit from. */}
      {!isNoContent && (onClearQuery || onClearFilters) && (
        <div className="mt-2 flex flex-wrap items-center justify-center gap-2">
          {onClearQuery && (
            <Button variant="secondary" size="sm" onPress={onClearQuery}>
              {t('templates:CATALOG.ZERO_RESULTS.CLEAR_QUERY')}
            </Button>
          )}
          {onClearFilters && (
            <Button variant="secondary" size="sm" onPress={onClearFilters}>
              {t('templates:CATALOG.ZERO_RESULTS.CLEAR_FILTERS')}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

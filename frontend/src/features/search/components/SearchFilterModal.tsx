/**
 * SearchFilterModal — the results filters, moved out of the sidebar column and into the
 * dialog the search-bar filter button opens.
 *
 * WHY THE PANEL LIVES BEHIND A SHARED FLAG
 * The trigger is the sliders button in the global top-bar `SearchInput`; the facet data
 * (buckets, counts, bounds) and the URL patchers only exist on the results route. Those
 * are different component trees, so the open state is a single boolean in the search store
 * (`filtersModalOpen`) rather than local state that could not reach across. This modal is
 * rendered BY THE ROUTE, which is what gives it the real facets and the real
 * `patchSearch` handlers — the same ones the removed column used, unchanged.
 *
 * It is a thin wrapper: the actual controls are `SearchFacetPanel`, so value/range/presence
 * behaviour and the slash-command focus target are identical to what they were in the
 * column. Only the container changed.
 */

import { useI18n } from '@/i18n';
import { Dialog } from '@/config/design-system';
import { SearchFacetPanel, type SearchFacetPanelProps } from './SearchFacetPanel';

export interface SearchFilterModalProps extends SearchFacetPanelProps {
  isOpen: boolean;
  onClose: () => void;
}

export function SearchFilterModal({ isOpen, onClose, ...panelProps }: SearchFilterModalProps) {
  const { t } = useI18n(['search']);

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={t('FILTERS.TITLE')}>
      <h2
        className="mb-4 text-lg font-semibold text-[var(--color-text)]"
        data-onboarding="search-filters"
      >
        {t('FILTERS.TITLE')}
      </h2>
      {/* The panel's own `className` gave it sidebar width and padding; inside the dialog it
          should just fill the body and scroll if the facet set is tall. */}
      <SearchFacetPanel {...panelProps} className="max-h-[60vh] gap-4 overflow-y-auto pr-1" />
    </Dialog>
  );
}

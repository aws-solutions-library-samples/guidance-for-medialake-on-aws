/**
 * SaveSearchButton — name and keep the current search (plan C.8).
 *
 * `POST /me/saved-searches` and `useCreateSavedSearch` both shipped, and the
 * `SAVED.SAVE` i18n key existed, but nothing on the search page could reach any of
 * them: a user could re-run a search from HISTORY (automatic, unnamed, evicted) but
 * could not deliberately keep one.
 *
 * What gets saved is the query, the structured filters AND the resolved profile id.
 * Saving the query alone would re-run something different later: the same words under
 * a different lens with none of the facets, which looks like the search silently
 * changed its mind.
 */

import { memo, useState } from 'react';
import { Bookmark } from 'lucide-react';
import { useCreateSavedSearch } from '@/features/me/api/searchStateHooks';
import { useI18n } from '@/i18n';
import { Button, Dialog, Input } from '@/shared/components/ui/primitives';
import type { FacetPresenceMode } from '../types';

export interface SaveSearchButtonProps {
  /** The query text to save. Empty → nothing to save. */
  query: string;
  /**
   * The RESOLVED profile the results came from, so re-running uses the same lens.
   *
   * `undefined` means "not known yet" (capabilities still loading) and the control
   * stays disabled: a saved search carrying no profile re-resolves to whatever the
   * tenant default is at replay time, which is a different search wearing the same
   * name. That is not a hypothetical — saving before the first response settled
   * persisted a null profile against a live deployment.
   */
  profileId?: string | null;
  facetValues: Record<string, string[]>;
  facetRanges: Record<string, { min?: string; max?: string }>;
  /**
   * Presence filters (`exists` / `missing`), keyed by facet field id.
   *
   * Persisted with the rest so "untagged assets" survives as a saved search. Omitting it
   * would save a search that reopens WIDER than the one the user saved — which is the exact
   * failure already fixed for values and ranges.
   */
  facetPresence?: Record<string, FacetPresenceMode>;
  className?: string;
}

export const SaveSearchButton = memo(function SaveSearchButton({
  query,
  profileId,
  facetValues,
  facetRanges,
  facetPresence,
  className,
}: SaveSearchButtonProps) {
  const { t } = useI18n(['search', 'common']);
  const [isOpen, setIsOpen] = useState(false);
  const [name, setName] = useState('');
  const createSavedSearch = useCreateSavedSearch();

  const trimmedQuery = query.trim();
  // An empty query is a browse, not a search. Saving "everything, unsorted" produces an
  // entry that cannot be distinguished from any other empty one.
  if (!trimmedQuery) return null;

  // Rendered but inert until the lens is known, rather than hidden: the button
  // appearing and then vanishing reads as a glitch, whereas a briefly-disabled
  // control reads as "not ready".
  const lensKnown = Boolean(profileId);

  const open = () => {
    // Seed the name with the query so the common case is one click. Still editable —
    // the point of saving is to name it something you will recognise later.
    setName(trimmedQuery);
    setIsOpen(true);
  };

  const submit = () => {
    const trimmedName = name.trim();
    if (!trimmedName || !profileId) return;
    createSavedSearch.mutate(
      {
        name: trimmedName,
        query: trimmedQuery,
        profileId,
        filters: { values: facetValues, ranges: facetRanges, presence: facetPresence ?? {} },
      },
      { onSuccess: () => setIsOpen(false) }
    );
  };

  return (
    <>
      <Button
        variant="outline"
        size="sm"
        className={className}
        onPress={open}
        isDisabled={!lensKnown}
        data-testid="search-save-trigger"
        data-onboarding="search-save"
      >
        <Bookmark size={14} aria-hidden="true" className="mr-1.5" />
        {t('SAVED.SAVE')}
      </Button>

      <Dialog
        isOpen={isOpen}
        onClose={() => setIsOpen(false)}
        size="sm"
        aria-label={t('SAVED.SAVE')}
      >
        <div className="flex flex-col gap-4 p-1">
          <h2 className="text-lg font-semibold text-[var(--color-text)]">{t('SAVED.SAVE')}</h2>

          <Input
            label={t('SAVED.NAME_LABEL')}
            value={name}
            autoFocus
            onChange={(value) => setName(value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') submit();
            }}
            data-testid="search-save-name"
          />

          {createSavedSearch.isError && (
            <p role="alert" className="text-sm text-danger" data-testid="search-save-error">
              {t('SAVED.SAVE_FAILED')}
            </p>
          )}

          <div className="flex justify-end gap-2">
            <Button variant="ghost" size="sm" onPress={() => setIsOpen(false)}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="primary"
              size="sm"
              onPress={submit}
              isDisabled={!name.trim() || createSavedSearch.isPending}
              data-testid="search-save-confirm"
            >
              {t('common:ACTIONS.SAVE')}
            </Button>
          </div>
        </div>
      </Dialog>
    </>
  );
});

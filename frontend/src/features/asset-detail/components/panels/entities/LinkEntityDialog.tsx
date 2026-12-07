/**
 * LinkEntityDialog — ＋ Link entity with contract-constrained search.
 *
 * Pick a relationship type — limited to types whose `sourceTypes`
 * include `"asset"` (the strict opt-in; anything else 422s server-side
 * anyway). Then search targets via `?relationshipType=` (the server
 * constrains results to the type's allowed target types). Pick →
 * `POST /entities/assets/{id}/relationships`.
 */

import { memo, useMemo, useState } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button, Dialog, toast } from '@/shared/components/ui/primitives';
import { useRelationshipTypes } from '@/features/entities';
import { logger } from '@/utils/logger';
import { useConstrainedEntitySearch, useLinkEntity } from '../../../api/entities';

export interface LinkEntityDialogProps {
  assetId: string;
  isOpen: boolean;
  onClose: () => void;
}

export const LinkEntityDialog = memo(function LinkEntityDialog({
  assetId,
  isOpen,
  onClose,
}: LinkEntityDialogProps) {
  const { t } = useI18n(['assets']);
  const [relationshipType, setRelationshipType] = useState<string | null>(null);
  const [query, setQuery] = useState('');

  const { data: allTypes = [] } = useRelationshipTypes();
  // Strict opt-in: the asset endpoint admits only types that declare
  // "asset" among their allowed sources.
  const assetTypes = useMemo(
    () => allTypes.filter((type) => type.sourceTypes.includes('asset')),
    [allTypes]
  );
  const { data: candidates = [], isLoading: searching } = useConstrainedEntitySearch(
    isOpen ? relationshipType : null,
    query
  );
  const linkMutation = useLinkEntity(assetId);

  const link = (targetEntityId: string) => {
    if (!relationshipType) return;
    linkMutation.mutate(
      { relationshipType, targetEntityId },
      {
        onSuccess: () => {
          toast.success(t('DETAIL.SHELL.ENTITIES.LINKED_TOAST'));
          onClose();
        },
        onError: (error) => {
          logger.error('[LinkEntityDialog] link failed', { error });
          toast.error(t('DETAIL.SHELL.ENTITIES.LINK_FAILED'));
        },
      }
    );
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="md"
      placement="center"
      aria-label={t('DETAIL.SHELL.ENTITIES.LINK_TITLE')}
    >
      <div className="flex flex-col gap-3 p-4" data-testid="link-entity-dialog">
        <h3 className="text-sm font-extrabold text-text">
          {t('DETAIL.SHELL.ENTITIES.LINK_TITLE')}
        </h3>

        <label className="flex flex-col gap-1 text-[10px] font-semibold uppercase tracking-wide text-text-tertiary">
          {t('DETAIL.SHELL.ENTITIES.RELATIONSHIP_TYPE')}
          <select
            value={relationshipType ?? ''}
            onChange={(e) => setRelationshipType(e.target.value || null)}
            className={clsx(
              'rounded-lg border border-border bg-surface px-2.5 py-1.5 text-[12px] normal-case text-text',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
            )}
          >
            <option value="">{t('DETAIL.SHELL.ENTITIES.PICK_TYPE')}</option>
            {assetTypes.map((type) => (
              <option key={type.id} value={type.id}>
                {type.displayName}
              </option>
            ))}
          </select>
        </label>
        {assetTypes.length === 0 && (
          <p className="text-[11px] text-text-tertiary" data-testid="no-asset-types">
            {t('DETAIL.SHELL.ENTITIES.NO_ASSET_TYPES')}
          </p>
        )}

        {relationshipType && (
          <>
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={t('DETAIL.SHELL.ENTITIES.SEARCH_PLACEHOLDER')}
              aria-label={t('DETAIL.SHELL.ENTITIES.SEARCH_PLACEHOLDER')}
              className={clsx(
                'rounded-lg border border-border bg-surface px-2.5 py-1.5 text-[12px] text-text',
                'placeholder:text-text-tertiary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
              )}
            />
            <div className="flex max-h-64 flex-col overflow-y-auto rounded-lg border border-border">
              {searching && (
                <span className="p-2 text-[11px] text-text-tertiary">{t('APP.LOADING')}</span>
              )}
              {!searching && candidates.length === 0 && (
                <span className="p-2 text-[11px] text-text-tertiary">
                  {t('DETAIL.SHELL.ENTITIES.NO_MATCHES')}
                </span>
              )}
              {candidates.map((candidate) => (
                <button
                  key={candidate.entityId}
                  type="button"
                  disabled={linkMutation.isPending}
                  onClick={() => link(candidate.entityId)}
                  className={clsx(
                    'flex items-center gap-2 border-t border-border/40 px-2.5 py-1.5 text-left text-[12px]',
                    'first:border-t-0 hover:bg-surface transition-colors duration-150',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
                  )}
                >
                  <span className="min-w-0 flex-1 truncate text-text">{candidate.name}</span>
                  {candidate.entityType && (
                    <span className="rounded-full border border-border px-1.5 py-0.5 text-[9px] font-bold uppercase text-text-tertiary">
                      {candidate.entityType}
                    </span>
                  )}
                </button>
              ))}
            </div>
          </>
        )}

        <span className="flex justify-end">
          <Button variant="ghost" size="sm" onPress={onClose} className="h-7 px-3 text-[11px]">
            {t('DETAIL.SHELL.METADATA.CANCEL')}
          </Button>
        </span>
      </div>
    </Dialog>
  );
});

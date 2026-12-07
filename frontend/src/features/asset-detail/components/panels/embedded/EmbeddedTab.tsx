/**
 * EmbeddedTab — read-only in-file standards.
 *
 * One summary call paints everything: source chips pick the representation,
 * one card per standard shows human-facing key fields, and the browse controls
 * open the raw registry. Full registries never load into the panel.
 */

import { memo, useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { PanelSectionToolbar } from '@/shared/components/panel';
import { useAssetEmbedded, type EmbeddedRepSummary } from '../../../api/embedded';
import { displayPurpose, humanizePurpose } from '../files/deck-utils';
import { categorizeEmbeddedFields, embeddedFieldLabel, embeddedFieldValue } from './embedded-model';
import { EmbeddedBrowserModal } from './EmbeddedBrowserModal';

export interface EmbeddedTabProps {
  assetId: string;
  /** Prefer the representation currently active in the player when it has metadata. */
  inPlayerRepId?: string | null;
}

function repChipLabel(rep: EmbeddedRepSummary): string {
  return `${humanizePurpose(displayPurpose(rep.purposes))} v${rep.file.version}`;
}

function hasEmbeddedFields(rep: EmbeddedRepSummary): boolean {
  return rep.groups.some((group) => group.count > 0 || Object.keys(group.keyFields).length > 0);
}

export const EmbeddedTab = memo(function EmbeddedTab({ assetId, inPlayerRepId }: EmbeddedTabProps) {
  const { t } = useI18n(['assets']);
  const [selectedRepId, setSelectedRepId] = useState<string | null>(null);
  const [filter, setFilter] = useState('');
  const [browser, setBrowser] = useState<{ repId: string; query: string } | null>(null);

  const { data: reps = [], isLoading, isError } = useAssetEmbedded(assetId);
  const selected = useMemo(() => {
    const userSelected = reps.find((rep) => rep.repId === selectedRepId);
    if (userSelected) return userSelected;

    const inPlayer = reps.find((rep) => rep.repId === inPlayerRepId && hasEmbeddedFields(rep));
    if (inPlayer) return inPlayer;

    const firstWithMetadata = reps.find(hasEmbeddedFields);
    if (firstWithMetadata) return firstWithMetadata;

    return [...reps].sort((left, right) => left.repId.localeCompare(right.repId))[0] ?? null;
  }, [inPlayerRepId, reps, selectedRepId]);
  const categoryLabels = {
    container: t('DETAIL.SHELL.EMBEDDED.CATEGORY_CONTAINER'),
    video: t('DETAIL.SHELL.EMBEDDED.CATEGORY_VIDEO'),
    audio: t('DETAIL.SHELL.EMBEDDED.CATEGORY_AUDIO'),
  };
  const categories = categorizeEmbeddedFields(selected?.groups ?? [], filter, categoryLabels);
  const totalFields = (selected?.groups ?? []).reduce((sum, group) => sum + group.count, 0);

  return (
    <div className="flex flex-col gap-3 pb-2">
      <PanelSectionToolbar
        query={filter}
        onQueryChange={setFilter}
        filterPlaceholder={t('DETAIL.SHELL.EMBEDDED.FILTER_PLACEHOLDER')}
        chipMode="select"
        chips={reps.map((rep) => ({ id: rep.repId, label: repChipLabel(rep) }))}
        activeChip={selected?.repId}
        onChipChange={setSelectedRepId}
        chipGroupLabel={t('DETAIL.SHELL.EMBEDDED.CHIP_GROUP_LABEL')}
      />

      {selected && (
        <p className="text-[10px] text-text-tertiary">
          {t('DETAIL.SHELL.EMBEDDED.SOURCE_NOTE', {
            rep: repChipLabel(selected),
            total: totalFields,
          })}
        </p>
      )}

      {isLoading && <p className="p-2 text-sm text-text-tertiary">{t('APP.LOADING')}</p>}
      {isError && (
        <p className="p-2 text-sm text-danger" data-testid="embedded-error">
          {t('DETAIL.SHELL.EMBEDDED.LOAD_FAILED')}
        </p>
      )}
      {!isLoading && !isError && (reps.length === 0 || totalFields === 0) && (
        <p className="p-2 text-sm text-text-tertiary" data-testid="embedded-empty">
          {t('DETAIL.SHELL.EMBEDDED.NO_BLOCKS')}
        </p>
      )}

      <div className="flex flex-col gap-2">
        {selected &&
          categories.map((category) => (
            <section
              key={category.id}
              className="rounded-xl border border-border bg-surface/60 px-3 py-2.5"
              aria-label={categoryLabels[category.id]}
              data-testid={`embedded-category-${category.id}`}
            >
              <div className="flex items-center gap-2">
                <span className="text-sm font-bold text-text">{categoryLabels[category.id]}</span>
                <span className="ml-auto text-[9px] text-text-tertiary">
                  {t('DETAIL.SHELL.EMBEDDED.VISIBLE_FIELDS', { count: category.items.length })}
                </span>
              </div>
              <dl className="mt-2 grid grid-cols-1 gap-x-4 gap-y-1.5">
                {category.items.map(({ standard, path, value }) => {
                  const displayValue = embeddedFieldValue(path, value);
                  return (
                    <div key={`${standard}:${path}`} className="flex min-w-0 flex-col">
                      <dt
                        className="truncate text-[9px] font-semibold text-text-tertiary"
                        title={`${standard} · ${path}`}
                      >
                        {embeddedFieldLabel(path, t('DETAIL.SHELL.EMBEDDED.FILE_SIZE_LABEL'))}
                      </dt>
                      <dd
                        className="truncate text-[11px] text-text-secondary"
                        title={String(value ?? '')}
                      >
                        {displayValue}
                      </dd>
                    </div>
                  );
                })}
              </dl>
            </section>
          ))}
      </div>

      {selected && totalFields > 0 && (
        <Button
          variant="outline"
          onPress={() => setBrowser({ repId: selected.repId, query: '' })}
          className="w-full justify-center text-xs"
        >
          {t('DETAIL.SHELL.EMBEDDED.BROWSE_ALL', { total: totalFields })}
        </Button>
      )}

      <p className="text-[10px] text-text-tertiary">{t('DETAIL.SHELL.EMBEDDED.READONLY_NOTE')}</p>

      <EmbeddedBrowserModal
        assetId={assetId}
        repId={browser?.repId ?? null}
        isOpen={browser != null}
        onClose={() => setBrowser(null)}
        initialQuery={browser?.query ?? ''}
      />
    </div>
  );
});

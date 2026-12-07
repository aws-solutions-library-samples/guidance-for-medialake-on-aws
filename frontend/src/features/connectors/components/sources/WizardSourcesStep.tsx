/**
 * WizardSourcesStep — the connector wizard's Sources step: preview the store's Sources to
 * confirm they hold the content wanted, before the connector exists (live-source
 * renditions; the user's "watch sources prior to connector creation").
 *
 * Once the Settings step names an integration, the step lists the store's Sources
 * (searchable by label, paged). Selecting one opens a large, autoplaying player as the
 * step's main panel, headed "Preview to confirm this is the right content", and the list
 * narrows to a side column. The step has no Watch control and submits nothing: watching,
 * which creates the source's asset, is done from Add source once the connector exists, as
 * the note under the player says.
 *
 * Rendered only for a type declaring `source_preview` and for a holder of
 * `connectors:create` (the wizard's caller gates it).
 */

import { useState } from 'react';
import { clsx } from 'clsx';
import { Info, Search } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { Button, Input, Spinner } from '@/shared/components/ui/primitives';
import { usePreviewSources, type PreviewSource } from '../../api/preview';
import { TamsSourcePreview } from './TamsSourcePreview';

export interface WizardSourcesStepProps {
  /** The integration the Settings step names; `null` until it names one. */
  integrationId: string | null;
}

export function WizardSourcesStep({ integrationId }: WizardSourcesStepProps) {
  const { t } = useI18n(['settings', 'common']);
  const [query, setQuery] = useState('');
  const label = useDebouncedValue(query);
  const sources = usePreviewSources(integrationId, label);
  const [selected, setSelected] = useState<PreviewSource | null>(null);
  const items = sources.data?.pages.flatMap((page) => page.items) ?? [];

  if (!integrationId) {
    return (
      <div className="space-y-2 py-2" data-testid="wizard-sources-step">
        <p className="text-sm text-text-secondary">{t('CONNECTORS.WIZARD.SOURCES_DESC')}</p>
        <p className="text-sm text-text" data-testid="wizard-sources-needs-integration">
          {t('CONNECTORS.WIZARD.SOURCES_NEEDS_INTEGRATION')}
        </p>
      </div>
    );
  }

  const list = (
    <div className="flex min-w-0 flex-col gap-2">
      <div className="relative">
        <Search
          className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-secondary"
          aria-hidden="true"
        />
        <Input
          value={query}
          onChange={setQuery}
          placeholder={t('CONNECTORS.SOURCES.SEARCH_PLACEHOLDER')}
          aria-label={t('CONNECTORS.SOURCES.SEARCH_LABEL')}
          inputClassName="pl-9"
          className="w-full"
          data-testid="wizard-sources-search"
        />
      </div>
      <div className="max-h-96 overflow-y-auto" data-testid="wizard-sources-list">
        {sources.isLoading ? (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        ) : sources.isError ? (
          <p className="py-4 text-center text-sm text-danger" role="alert">
            {t('CONNECTORS.SOURCES.PREVIEW_FAILED')}
          </p>
        ) : items.length === 0 ? (
          <p className="py-4 text-center text-sm text-text-secondary">
            {t('CONNECTORS.SOURCES.NO_AVAILABLE')}
          </p>
        ) : (
          <ul className="divide-y divide-border/40">
            {items.map((source) => {
              const isSelected = selected?.id === source.id;
              return (
                <li key={source.id}>
                  <button
                    type="button"
                    onClick={() => setSelected(source)}
                    aria-pressed={isSelected}
                    aria-label={t('CONNECTORS.SOURCES.PREVIEW_ARIA', {
                      label: source.label || source.id,
                    })}
                    className={clsx(
                      'flex w-full flex-col items-start gap-0.5 rounded-md px-2 py-2 text-left',
                      'hover:bg-surface-variant focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                      isSelected && 'bg-primary/10 ring-1 ring-primary/40'
                    )}
                    data-testid="wizard-source"
                  >
                    <span className="w-full truncate text-sm font-medium text-text">
                      {source.label || source.id}
                    </span>
                    {source.description && (
                      <span className="w-full truncate text-xs text-text-secondary">
                        {source.description}
                      </span>
                    )}
                    <span className="w-full truncate font-mono text-[11px] text-text-secondary">
                      {source.id}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
        {sources.hasNextPage && (
          <div className="flex justify-center pt-2">
            <Button
              size="sm"
              variant="ghost"
              onPress={() => sources.fetchNextPage()}
              isPending={sources.isFetchingNextPage}
            >
              {t('CONNECTORS.SOURCES.LOAD_MORE')}
            </Button>
          </div>
        )}
      </div>
    </div>
  );

  return (
    <div className="space-y-3 py-2" data-testid="wizard-sources-step">
      <p className="text-sm text-text-secondary">{t('CONNECTORS.WIZARD.SOURCES_DESC')}</p>
      {selected ? (
        <div className="grid gap-4 md:grid-cols-[16rem_minmax(0,1fr)]">
          {list}
          <section className="min-w-0 space-y-2" data-testid="wizard-source-preview">
            <h3 className="text-base font-semibold text-text">
              {t('CONNECTORS.WIZARD.SOURCES_PREVIEW_HEADING')}
            </h3>
            <p className="truncate text-sm text-text-secondary">
              {t('CONNECTORS.SOURCES.PREVIEW_TITLE', { label: selected.label || selected.id })}
            </p>
            <TamsSourcePreview
              integrationId={integrationId}
              sourceRef={selected.id}
              autoPlay
              size="large"
            />
            <p
              className="flex items-start gap-1.5 text-xs text-text-secondary"
              data-testid="wizard-sources-watch-later"
            >
              <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              {t('CONNECTORS.WIZARD.SOURCES_WATCH_LATER')}
            </p>
          </section>
        </div>
      ) : (
        list
      )}
    </div>
  );
}

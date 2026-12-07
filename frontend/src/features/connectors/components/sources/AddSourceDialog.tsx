/**
 * AddSourceDialog — find a source the connector could watch, and watch it.
 *
 * Searches `GET /connectors/{id}/sources/available` as the reader types (debounced
 * `q`), a page at a time (`cursor`, "Load more"). Watching sends the source's own label,
 * which becomes the asset's title. When the connector type declares `sourceParameters`,
 * choosing a source first shows its settings (how it is divided into assets, how much new
 * media is announced for analysis at a time), seeded with the declared defaults, and the
 * watch sends them as `config`; a type that declares none watches in one step.
 *
 * A source this Media Lake deployment created for one of its derived assets
 * (`createdByMediaLake`) is already an asset here: it is shown disabled, as a cut of its
 * origin, with a link to the asset when the asset is in this tenant, and never offered
 * for watching (the connectors API refuses it too).
 *
 * With `integrationId` (a type declaring `source_preview`), a holder of
 * `connectors:create` can also **Preview** each source before watching it: a third view
 * plays it through {@link TamsSourcePreview}, with Back and Watch. Previewing creates
 * nothing.
 */

import { useState } from 'react';
import { Link } from '@tanstack/react-router';
import { ArrowLeft, ExternalLink, Eye, Plus, Search } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { Button, Dialog, Input, Spinner, toast } from '@/shared/components/ui/primitives';
import { ApiError } from '@/shared/api';
import { PermissionGate } from '@/authorization';
import { useAvailableSources, useWatchSource } from '../../api/sources';
import type { AvailableSource, ConnectorSettings } from '../../types';
import { AvailableFrom } from './AvailableFrom';
import { SourceSettingsForm, type SourceSettingsState } from './SourceSettingsForm';
import { sourceFormParameters, type SourceDeclaration } from './sourceDeclaration';
import { TamsSourcePreview } from './TamsSourcePreview';

export interface AddSourceDialogProps {
  connectorId: string;
  isOpen: boolean;
  onClose: () => void;
  /** Refs already watched — shown as such instead of offered again. */
  watchedRefs: ReadonlySet<string>;
  /**
   * Where the store's media now begins for each watched source that reports it. Only
   * watched rows show it: an unwatched one would cost two store reads per flow.
   */
  availableFromByRef?: ReadonlyMap<string, string>;
  /** The connector type's declaration; its `sourceParameters` make the settings step. */
  declaration?: SourceDeclaration | null;
  /**
   * The connector's read integration, when its type declares `source_preview`: each
   * source can then be previewed before it is watched.
   */
  integrationId?: string | null;
}

export function AddSourceDialog({
  connectorId,
  isOpen,
  onClose,
  watchedRefs,
  availableFromByRef,
  declaration,
  integrationId,
}: AddSourceDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const [query, setQuery] = useState('');
  const debouncedQuery = useDebouncedValue(query);
  const available = useAvailableSources(connectorId, debouncedQuery, { enabled: isOpen });
  const watchSource = useWatchSource();
  const hasSettings = sourceFormParameters(declaration).length > 0;
  // The source whose settings are being chosen before the watch; null while searching.
  const [chosen, setChosen] = useState<AvailableSource | null>(null);
  const [settings, setSettings] = useState<SourceSettingsState>({ config: {}, isValid: true });
  const [refusal, setRefusal] = useState<unknown>(null);
  // The source being previewed; null while searching.
  const [previewing, setPreviewing] = useState<AvailableSource | null>(null);

  const items = available.data?.pages.flatMap((page) => page.items) ?? [];

  const handleWatch = (source: AvailableSource, config?: ConnectorSettings) => {
    setRefusal(null);
    watchSource.mutate(
      { connectorId, sourceRef: source.sourceRef, label: source.label || undefined, config },
      {
        onSuccess: () => {
          toast.success(t('CONNECTORS.SOURCES.TOAST.ADDED', { label: source.label }));
          onClose();
        },
        onError: (error) => {
          setRefusal(error);
          if (!(config && ApiError.isApiError(error) && error.details)) {
            toast.error(
              ApiError.isApiError(error) && error.message
                ? error.message
                : t('CONNECTORS.SOURCES.TOAST.ADD_FAILED')
            );
          }
        },
      }
    );
  };

  const handleChoose = (source: AvailableSource) => {
    if (!hasSettings || !declaration) {
      handleWatch(source);
      return;
    }
    setSettings({ config: { ...(declaration.sourceDefaults ?? {}) }, isValid: true });
    setRefusal(null);
    setChosen(source);
  };

  if (previewing && integrationId && !chosen) {
    const label = previewing.label || previewing.sourceRef;
    const watched = watchedRefs.has(previewing.sourceRef);
    return (
      <Dialog
        isOpen={isOpen}
        onClose={onClose}
        size="xl"
        aria-label={t('CONNECTORS.SOURCES.PREVIEW_TITLE', { label })}
      >
        <h2 className="mb-3 text-lg font-semibold text-text">
          {t('CONNECTORS.SOURCES.PREVIEW_TITLE', { label })}
        </h2>
        <PermissionGate action="create" subject="Connector">
          <TamsSourcePreview
            integrationId={integrationId}
            sourceRef={previewing.sourceRef}
            autoPlay
          />
        </PermissionGate>
        <div className="mt-6 flex items-center justify-between gap-2">
          <Button
            variant="ghost"
            onPress={() => setPreviewing(null)}
            isDisabled={watchSource.isPending}
            data-testid="source-preview-back"
          >
            <ArrowLeft className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
            {t('common:ACTIONS.BACK')}
          </Button>
          {!watched && (
            <Button
              onPress={() => handleChoose(previewing)}
              isDisabled={watchSource.isPending}
              isPending={watchSource.isPending}
              data-testid="source-preview-watch"
            >
              <Plus className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
              {t('CONNECTORS.SOURCES.WATCH')}
            </Button>
          )}
        </div>
      </Dialog>
    );
  }

  if (chosen && declaration) {
    const label = chosen.label || chosen.sourceRef;
    return (
      <Dialog
        isOpen={isOpen}
        onClose={onClose}
        size="lg"
        aria-label={t('CONNECTORS.SOURCES.SETTINGS_TITLE', { label })}
      >
        <h2 className="mb-1 text-lg font-semibold text-text">
          {t('CONNECTORS.SOURCES.SETTINGS_TITLE', { label })}
        </h2>
        <p className="mb-4 text-sm text-text-secondary">
          {t('CONNECTORS.SOURCES.SETTINGS_BEFORE_WATCH_DESC')}
        </p>
        <SourceSettingsForm
          declaration={declaration}
          initial={null}
          onChange={setSettings}
          refusal={refusal}
        />
        <div className="mt-6 flex items-center justify-between gap-2">
          <Button
            variant="ghost"
            onPress={() => setChosen(null)}
            isDisabled={watchSource.isPending}
            data-testid="source-settings-back"
          >
            <ArrowLeft className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
            {t('common:ACTIONS.BACK')}
          </Button>
          <div className="flex gap-2">
            <Button variant="ghost" onPress={onClose} isDisabled={watchSource.isPending}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              onPress={() => handleWatch(chosen, settings.config)}
              isDisabled={!settings.isValid || watchSource.isPending}
              isPending={watchSource.isPending}
              data-testid="watch-with-settings"
            >
              <Plus className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
              {t('CONNECTORS.SOURCES.WATCH')}
            </Button>
          </div>
        </div>
      </Dialog>
    );
  }

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="lg"
      aria-label={t('CONNECTORS.SOURCES.ADD_TITLE')}
    >
      <h2 className="text-lg font-semibold text-text mb-1">{t('CONNECTORS.SOURCES.ADD_TITLE')}</h2>
      <p className="text-sm text-text-secondary mb-4">{t('CONNECTORS.SOURCES.ADD_DESC')}</p>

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
          autoFocus
          data-testid="available-sources-search"
        />
      </div>

      <div className="mt-4 max-h-80 overflow-y-auto" data-testid="available-sources">
        {available.isLoading ? (
          <div className="flex justify-center py-8">
            <Spinner />
          </div>
        ) : available.isError ? (
          <p className="py-6 text-center text-sm text-danger" role="alert">
            {ApiError.isApiError(available.error) && available.error.message
              ? available.error.message
              : t('CONNECTORS.SOURCES.AVAILABLE_FAILED')}
          </p>
        ) : items.length === 0 ? (
          <p className="py-6 text-center text-sm text-text-secondary">
            {t('CONNECTORS.SOURCES.NO_AVAILABLE')}
          </p>
        ) : (
          <ul className="divide-y divide-border/40">
            {items.map((source) => {
              const watched = watchedRefs.has(source.sourceRef);
              const cut = source.createdByMediaLake;
              return (
                <li
                  key={source.sourceRef}
                  className="flex items-center justify-between gap-3 py-2"
                  data-testid="available-source"
                  aria-disabled={cut ? true : undefined}
                >
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium text-text">
                      {source.label || source.sourceRef}
                    </p>
                    {source.description && (
                      <p className="truncate text-xs text-text-secondary">{source.description}</p>
                    )}
                    <p className="truncate font-mono text-[11px] text-text-secondary">
                      {source.sourceRef}
                    </p>
                  </div>
                  {cut ? (
                    <div
                      className="flex shrink-0 flex-col items-end gap-0.5 text-right"
                      data-testid="available-source-created-by-media-lake"
                    >
                      <span
                        className="text-xs text-text-secondary"
                        title={t('CONNECTORS.SOURCES.CREATED_BY_MEDIA_LAKE_HINT')}
                      >
                        {t('CONNECTORS.SOURCES.CREATED_BY_MEDIA_LAKE', {
                          origin: cut.originLabel || cut.originSourceRef || source.label,
                        })}
                      </span>
                      {cut.assetId && (
                        <Link
                          to="/assets/$assetId"
                          params={{ assetId: cut.assetId }}
                          className="inline-flex items-center gap-1 rounded px-1 text-xs text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                        >
                          <ExternalLink className="h-3 w-3" aria-hidden="true" />
                          {t('CONNECTORS.SOURCES.OPEN_ASSET')}
                        </Link>
                      )}
                    </div>
                  ) : watched ? (
                    <div className="flex shrink-0 items-center gap-2">
                      {integrationId && (
                        <PreviewButton
                          label={source.label || source.sourceRef}
                          onPress={() => setPreviewing(source)}
                        />
                      )}
                      <div className="flex flex-col items-end gap-0.5 text-right">
                        <span className="text-xs text-text-secondary">
                          {t('CONNECTORS.SOURCES.ALREADY_WATCHED')}
                        </span>
                        <AvailableFrom ns={availableFromByRef?.get(source.sourceRef)} />
                      </div>
                    </div>
                  ) : (
                    <div className="flex shrink-0 items-center gap-1">
                      {integrationId && (
                        <PreviewButton
                          label={source.label || source.sourceRef}
                          onPress={() => setPreviewing(source)}
                        />
                      )}
                      <Button
                        size="sm"
                        variant="outline"
                        onPress={() => handleChoose(source)}
                        isDisabled={watchSource.isPending}
                        aria-label={t('CONNECTORS.SOURCES.WATCH_ARIA', {
                          label: source.label || source.sourceRef,
                        })}
                      >
                        <Plus className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
                        {t('CONNECTORS.SOURCES.WATCH')}
                      </Button>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
        {available.hasNextPage && (
          <div className="flex justify-center pt-3">
            <Button
              size="sm"
              variant="ghost"
              onPress={() => available.fetchNextPage()}
              isPending={available.isFetchingNextPage}
            >
              {t('CONNECTORS.SOURCES.LOAD_MORE')}
            </Button>
          </div>
        )}
      </div>

      <div className="mt-6 flex justify-end">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CLOSE')}
        </Button>
      </div>
    </Dialog>
  );
}

/** Preview, offered only to a holder of `connectors:create` (the preview routes need it). */
function PreviewButton({ label, onPress }: { label: string; onPress: () => void }) {
  const { t } = useI18n(['settings']);
  return (
    <PermissionGate action="create" subject="Connector">
      <Button
        size="sm"
        variant="ghost"
        onPress={onPress}
        aria-label={t('CONNECTORS.SOURCES.PREVIEW_ARIA', { label })}
        data-testid="available-source-preview"
      >
        <Eye className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
        {t('CONNECTORS.SOURCES.PREVIEW')}
      </Button>
    </PermissionGate>
  );
}

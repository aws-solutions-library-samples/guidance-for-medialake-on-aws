/**
 * AddSourceDialog — find a source the connector could watch, and watch it.
 *
 * A worker that lists a tree (its entries carry a `parent`: a folder store) is shown as
 * a lazy folder tree, a level at a time ({@link AvailableSourceTree}); any other keeps the
 * flat list below.
 *
 * Searches `GET /connectors/{id}/sources/available` as the reader types (debounced
 * `q`), a page at a time (`cursor`, "Load more"). Watching sends the source's own label,
 * which becomes the asset's title. When the connector type declares `sourceParameters`,
 * choosing a source first shows its settings (how it is divided into assets, how much new
 * media is announced for analysis at a time), seeded with the declared defaults, and the
 * watch sends them as `config`; a type that declares none watches in one step.
 *
 * A refusal with its own copy (the Box folder rules: a folder beside a watched root, the
 * root beside a watched folder, an overlap, the folder cap) is shown in the dialog in the
 * reader's language ({@link watchRefusalKey}); any other keeps the server's message.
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
import { AlertTriangle, ArrowLeft, Plus, Search } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { Button, Dialog, Input, Spinner, toast } from '@/shared/components/ui/primitives';
import { ApiError } from '@/shared/api';
import { PermissionGate } from '@/authorization';
import { useAvailableSources, useWatchSource } from '../../api/sources';
import type { SourcesKeys } from '../../model/typePages';
import { watchRefusalKey } from '../../model/watchRefusal';
import type { AvailableSource, ConnectorSettings } from '../../types';
import { AvailableSourceRow } from './AvailableSourceRow';
import { AvailableSourceTree } from './AvailableSourceTree';
import { isTreeListing } from './sourceTree';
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
  /** The connector type's own wording (`model/typePages`); the generic one when absent. */
  wording?: Pick<
    SourcesKeys,
    'addTitle' | 'addDesc' | 'searchLabel' | 'searchPlaceholder' | 'settingsBeforeWatchDesc'
  >;
}

export function AddSourceDialog({
  connectorId,
  isOpen,
  onClose,
  watchedRefs,
  availableFromByRef,
  declaration,
  integrationId,
  wording,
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
  // A worker that says where each entry sits (its `parent`) lists a tree: folders are
  // opened one at a time. One that does not keeps the flat, searchable list.
  const treeMode = !debouncedQuery.trim() && isTreeListing(items);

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
          const ownKey = watchRefusalKey(error);
          if (ownKey) {
            toast.error(t(ownKey));
          } else if (!(config && ApiError.isApiError(error) && error.details)) {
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

  const refusalKey = watchRefusalKey(refusal);
  const refusalNotice = refusalKey ? (
    <div
      className="mt-3 flex items-start gap-2 rounded-md border border-danger/40 bg-danger/5 p-3"
      role="alert"
      data-testid="watch-refusal"
    >
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-danger" aria-hidden="true" />
      <p className="min-w-0 text-xs text-text-secondary">{t(refusalKey)}</p>
    </div>
  ) : null;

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
          {t(wording?.settingsBeforeWatchDesc ?? 'CONNECTORS.SOURCES.SETTINGS_BEFORE_WATCH_DESC')}
        </p>
        <SourceSettingsForm
          declaration={declaration}
          initial={null}
          onChange={setSettings}
          refusal={refusal}
        />
        {refusalNotice}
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
      aria-label={t(wording?.addTitle ?? 'CONNECTORS.SOURCES.ADD_TITLE')}
    >
      <h2 className="text-lg font-semibold text-text mb-1">
        {t(wording?.addTitle ?? 'CONNECTORS.SOURCES.ADD_TITLE')}
      </h2>
      <p className="text-sm text-text-secondary mb-4">
        {t(wording?.addDesc ?? 'CONNECTORS.SOURCES.ADD_DESC')}
      </p>

      {!treeMode && (
        <div className="relative">
          <Search
            className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-secondary"
            aria-hidden="true"
          />
          <Input
            value={query}
            onChange={setQuery}
            placeholder={t(wording?.searchPlaceholder ?? 'CONNECTORS.SOURCES.SEARCH_PLACEHOLDER')}
            aria-label={t(wording?.searchLabel ?? 'CONNECTORS.SOURCES.SEARCH_LABEL')}
            inputClassName="pl-9"
            className="w-full"
            autoFocus
            data-testid="available-sources-search"
          />
        </div>
      )}

      {refusalNotice}

      <div className="mt-4 max-h-80 overflow-y-auto" data-testid="available-sources">
        {treeMode ? (
          <AvailableSourceTree
            connectorId={connectorId}
            enabled={isOpen}
            watchedRefs={watchedRefs}
            availableFromByRef={availableFromByRef}
            canPreview={Boolean(integrationId)}
            isBusy={watchSource.isPending}
            onWatch={handleChoose}
            onPreview={setPreviewing}
          />
        ) : available.isLoading ? (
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
            {items.map((source) => (
              <li key={source.sourceRef} className="flex">
                <AvailableSourceRow
                  source={source}
                  watched={watchedRefs.has(source.sourceRef)}
                  availableFrom={availableFromByRef?.get(source.sourceRef)}
                  canPreview={Boolean(integrationId)}
                  isBusy={watchSource.isPending}
                  onWatch={handleChoose}
                  onPreview={setPreviewing}
                />
              </li>
            ))}
          </ul>
        )}
        {!treeMode && available.hasNextPage && (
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

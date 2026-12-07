/**
 * Search providers — the settings surface for the tenant's Bedrock knowledge base.
 *
 * One provider per tenant, provisioned by the platform when an operator adds it.
 * The add button is DISABLED with a reason outside the Regions where TwelveLabs
 * Marengo 3.0 is offered in-Region (the backend refuses regardless — a disabled
 * button is not an access control, it is a courtesy). Every mutation is accepted,
 * not completed, so the list polls while a row is in flight and the row's status
 * is the operator's progress indicator.
 */

import { useState } from 'react';
import { AlertTriangle, RefreshCw } from 'lucide-react';

import { RequirePermission } from '@/authorization';
import { useI18n } from '@/i18n';
import {
  Badge,
  Button,
  Dialog,
  Input,
  Select,
  SelectItem,
  Spinner,
  Surface,
  Switch,
  Tooltip,
} from '@/shared/components/ui/primitives';
import { formatDateTime } from '@/shared/utils/format';
import { logger } from '@/utils/logger';

import {
  useCreateSearchProvider,
  useDeleteSearchProvider,
  useSearchProviders,
  useSyncSearchProvider,
} from '../api';
import {
  DEFAULT_SEGMENT_DURATION_SEC,
  SEGMENT_DURATION_MAX_SEC,
  SEGMENT_DURATION_MIN_SEC,
  type KbRerankMode,
  type ProviderAvailability,
  type ProviderStatus,
  type SearchProvider,
  type SegmentationMethod,
} from '../types';

type BadgeVariant = 'default' | 'primary' | 'success' | 'warning' | 'danger';

const STATUS_VARIANT: Record<ProviderStatus, BadgeVariant> = {
  provisioning: 'primary',
  initial_sync: 'primary',
  ready: 'success',
  syncing: 'primary',
  failed: 'danger',
  deleting: 'warning',
};

const IN_FLIGHT: ReadonlySet<ProviderStatus> = new Set([
  'provisioning',
  'initial_sync',
  'syncing',
  'deleting',
]);

// ---------------------------------------------------------------------------
// Row
// ---------------------------------------------------------------------------

function ProviderRow({ provider }: { provider: SearchProvider }) {
  const { t } = useI18n('settings');
  const sync = useSyncSearchProvider();
  const remove = useDeleteSearchProvider();
  const [confirmDelete, setConfirmDelete] = useState(false);

  const inFlight = IN_FLIGHT.has(provider.status);
  const canSync = provider.status === 'ready';
  const canDelete = provider.status !== 'deleting';

  return (
    <Surface className="p-4" data-testid="provider-row">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 flex-1 space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-semibold text-text">{provider.name}</h2>
            <Badge variant={STATUS_VARIANT[provider.status]} data-testid="provider-status">
              {t(`SEARCH_PROVIDERS.STATUS.${provider.status.toUpperCase()}`)}
            </Badge>
            {inFlight ? <Spinner size="sm" aria-label={t('SEARCH_PROVIDERS.IN_FLIGHT')} /> : null}
          </div>
          <p className="text-sm text-text-secondary">
            {t('SEARCH_PROVIDERS.KIND_BEDROCK_MANAGED_KB')}
          </p>
          {provider.description ? (
            <p className="text-sm text-text-secondary">{provider.description}</p>
          ) : null}

          <dl className="grid grid-cols-1 gap-x-6 gap-y-1 text-xs sm:grid-cols-2 lg:grid-cols-3">
            <Detail label={t('SEARCH_PROVIDERS.DETAIL.REGION')} value={provider.region} />
            <Detail
              label={t('SEARCH_PROVIDERS.DETAIL.KNOWLEDGE_BASE')}
              value={provider.resources.knowledgeBaseId ?? '—'}
              mono
            />
            <Detail
              label={t('SEARCH_PROVIDERS.DETAIL.SEGMENTATION')}
              value={t('SEARCH_PROVIDERS.DETAIL.SEGMENTATION_VALUE', {
                video: provider.settings.videoSegmentation.durationSec,
                audio: provider.settings.audioSegmentation.durationSec,
              })}
            />
            <Detail
              label={t('SEARCH_PROVIDERS.DETAIL.IMAGES')}
              value={
                provider.settings.includeImages
                  ? t('SEARCH_PROVIDERS.DETAIL.INCLUDED')
                  : t('SEARCH_PROVIDERS.DETAIL.EXCLUDED')
              }
            />
            <Detail
              label={t('SEARCH_PROVIDERS.DETAIL.LAST_SYNC')}
              value={
                provider.sync.completedAt
                  ? formatDateTime(provider.sync.completedAt)
                  : provider.sync.startedAt
                    ? t('SEARCH_PROVIDERS.DETAIL.SYNC_RUNNING_SINCE', {
                        when: formatDateTime(provider.sync.startedAt),
                      })
                    : '—'
              }
            />
            <Detail
              label={t('SEARCH_PROVIDERS.DETAIL.DOCUMENTS')}
              value={
                provider.sync.documentsIndexed == null
                  ? '—'
                  : t('SEARCH_PROVIDERS.DETAIL.DOCUMENTS_VALUE', {
                      indexed: provider.sync.documentsIndexed,
                      failed: provider.sync.documentsFailed ?? 0,
                    })
              }
            />
          </dl>

          {provider.lastError ? (
            <div
              className="flex items-start gap-2 rounded-md border border-danger/30 bg-danger/5 p-2 text-xs text-danger"
              data-testid="provider-error"
            >
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span className="break-words">{provider.lastError}</span>
            </div>
          ) : null}
        </div>

        <div className="flex shrink-0 flex-wrap gap-2">
          <Button
            variant="secondary"
            size="sm"
            isDisabled={!canSync || sync.isPending}
            onPress={async () => {
              try {
                await sync.mutateAsync(provider.providerId);
              } catch (error) {
                logger.error('Starting a provider sync failed', { error });
              }
            }}
            data-testid="provider-sync"
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            {t('SEARCH_PROVIDERS.SYNC_NOW')}
          </Button>
          <Button
            variant="danger"
            size="sm"
            isDisabled={!canDelete}
            onPress={() => setConfirmDelete(true)}
            data-testid="provider-delete"
          >
            {t('SEARCH_PROVIDERS.DELETE')}
          </Button>
        </div>
      </div>

      <Dialog
        isOpen={confirmDelete}
        onClose={() => setConfirmDelete(false)}
        size="sm"
        aria-label={t('SEARCH_PROVIDERS.DELETE')}
      >
        <div className="space-y-4 p-2" data-testid="provider-delete-confirm">
          <h3 className="text-lg font-semibold text-text">{t('SEARCH_PROVIDERS.DELETE')}</h3>
          <p className="text-sm text-text-secondary">
            {t('SEARCH_PROVIDERS.DELETE_CONFIRM', { name: provider.name })}
          </p>
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onPress={() => setConfirmDelete(false)}>
              {t('SEARCH_PROVIDERS.CANCEL')}
            </Button>
            <Button
              variant="danger"
              isDisabled={remove.isPending}
              onPress={async () => {
                try {
                  await remove.mutateAsync(provider.providerId);
                } catch (error) {
                  logger.error('Deleting the provider failed', { error });
                } finally {
                  setConfirmDelete(false);
                }
              }}
              data-testid="provider-delete-confirm-btn"
            >
              {t('SEARCH_PROVIDERS.DELETE')}
            </Button>
          </div>
        </div>
      </Dialog>
    </Surface>
  );
}

function Detail({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div>
      <dt className="text-text-secondary">{label}</dt>
      <dd className={mono ? 'font-mono text-text' : 'text-text'}>{value}</dd>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Add dialog
// ---------------------------------------------------------------------------

function clampDuration(raw: string): number {
  const n = Number.parseInt(raw, 10);
  if (Number.isNaN(n)) return DEFAULT_SEGMENT_DURATION_SEC;
  return Math.min(SEGMENT_DURATION_MAX_SEC, Math.max(SEGMENT_DURATION_MIN_SEC, n));
}

function AddProviderDialog({ isOpen, onClose }: { isOpen: boolean; onClose: () => void }) {
  const { t } = useI18n('settings');
  const create = useCreateSearchProvider();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [videoMethod, setVideoMethod] = useState<SegmentationMethod>('dynamic');
  const [videoDuration, setVideoDuration] = useState(String(DEFAULT_SEGMENT_DURATION_SEC));
  const [audioMethod, setAudioMethod] = useState<SegmentationMethod>('dynamic');
  const [audioDuration, setAudioDuration] = useState(String(DEFAULT_SEGMENT_DURATION_SEC));
  const [includeImages, setIncludeImages] = useState(true);
  const [rerank, setRerank] = useState<KbRerankMode>('none');
  const [error, setError] = useState<string | null>(null);

  const methodItems = [
    { id: 'dynamic', name: t('SEARCH_PROVIDERS.ADD.SEGMENTATION_DYNAMIC') },
    { id: 'fixed', name: t('SEARCH_PROVIDERS.ADD.SEGMENTATION_FIXED') },
  ];

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="lg"
      aria-label={t('SEARCH_PROVIDERS.ADD.TITLE')}
    >
      <div className="space-y-6" data-testid="provider-add-dialog">
        <header>
          <h2 className="text-lg font-semibold text-text">{t('SEARCH_PROVIDERS.ADD.TITLE')}</h2>
          <p className="mt-1 text-sm text-text-secondary">{t('SEARCH_PROVIDERS.ADD.SUBTITLE')}</p>
        </header>

        <div className="space-y-3">
          <Input
            label={t('SEARCH_PROVIDERS.ADD.NAME')}
            value={name}
            onChange={setName}
            data-testid="provider-add-name"
          />
          <Input
            label={t('SEARCH_PROVIDERS.ADD.DESCRIPTION')}
            value={description}
            onChange={setDescription}
            data-testid="provider-add-description"
          />
        </div>

        <fieldset className="space-y-3">
          <legend className="text-sm font-medium text-text">
            {t('SEARCH_PROVIDERS.ADD.SECTION_SEGMENTATION')}
          </legend>
          <p className="text-xs text-text-secondary">
            {t('SEARCH_PROVIDERS.ADD.SEGMENTATION_HELP')}
          </p>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Select
              label={t('SEARCH_PROVIDERS.ADD.VIDEO_METHOD')}
              items={methodItems}
              selectedKey={videoMethod}
              onSelectionChange={(key) => setVideoMethod(key as SegmentationMethod)}
              data-testid="provider-add-video-method"
            >
              {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
            </Select>
            <Input
              label={t('SEARCH_PROVIDERS.ADD.VIDEO_DURATION')}
              type="number"
              value={videoDuration}
              onChange={setVideoDuration}
              data-testid="provider-add-video-duration"
            />
            <Select
              label={t('SEARCH_PROVIDERS.ADD.AUDIO_METHOD')}
              items={methodItems}
              selectedKey={audioMethod}
              onSelectionChange={(key) => setAudioMethod(key as SegmentationMethod)}
              data-testid="provider-add-audio-method"
            >
              {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
            </Select>
            <Input
              label={t('SEARCH_PROVIDERS.ADD.AUDIO_DURATION')}
              type="number"
              value={audioDuration}
              onChange={setAudioDuration}
              data-testid="provider-add-audio-duration"
            />
          </div>
        </fieldset>

        <div className="space-y-3">
          <Switch
            isSelected={includeImages}
            onChange={setIncludeImages}
            data-testid="provider-add-include-images"
          >
            {t('SEARCH_PROVIDERS.ADD.INCLUDE_IMAGES')}
          </Switch>
          <p className="text-xs text-text-secondary">{t('SEARCH_PROVIDERS.ADD.RERANK_HELP')}</p>
          <Select
            label={t('SEARCH_PROVIDERS.ADD.RERANK')}
            items={[
              { id: 'none', name: t('SEARCH_PROVIDERS.ADD.RERANK_NONE') },
              { id: 'cohere', name: t('SEARCH_PROVIDERS.ADD.RERANK_COHERE') },
            ]}
            selectedKey={rerank}
            onSelectionChange={(key) => setRerank(key as KbRerankMode)}
            data-testid="provider-add-rerank"
          >
            {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
          </Select>
        </div>

        {error ? (
          <p className="text-sm text-danger" data-testid="provider-add-error">
            {error}
          </p>
        ) : null}

        <div className="flex justify-end gap-2">
          <Button variant="secondary" onPress={onClose} data-testid="provider-add-cancel">
            {t('SEARCH_PROVIDERS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            isDisabled={!name.trim() || create.isPending}
            onPress={async () => {
              setError(null);
              try {
                await create.mutateAsync({
                  name: name.trim(),
                  description: description.trim() || undefined,
                  videoSegmentation: {
                    method: videoMethod,
                    durationSec: clampDuration(videoDuration),
                  },
                  audioSegmentation: {
                    method: audioMethod,
                    durationSec: clampDuration(audioDuration),
                  },
                  includeImages,
                  rerank,
                });
                onClose();
              } catch (err) {
                logger.error('Creating the search provider failed', { error: err });
                setError(t('SEARCH_PROVIDERS.ADD.FAILED'));
              }
            }}
            data-testid="provider-add-submit"
          >
            {t('SEARCH_PROVIDERS.ADD.SUBMIT')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Panel
// ---------------------------------------------------------------------------

function AddButton({
  availability,
  atLimit,
  onPress,
}: {
  availability: ProviderAvailability | null;
  atLimit: boolean;
  onPress: () => void;
}) {
  const { t } = useI18n('settings');
  const unavailable = availability !== null && !availability.available;
  const disabled = unavailable || atLimit;
  const reason = unavailable
    ? t('SEARCH_PROVIDERS.UNAVAILABLE_IN_REGION', {
        region: availability.region,
        regions: availability.supportedRegions.join(', '),
      })
    : atLimit
      ? t('SEARCH_PROVIDERS.AT_LIMIT')
      : null;

  const button = (
    <Button
      variant="primary"
      isDisabled={disabled}
      onPress={onPress}
      data-testid="provider-add"
      aria-describedby={reason ? 'provider-add-reason' : undefined}
    >
      {t('SEARCH_PROVIDERS.ADD.TITLE')}
    </Button>
  );

  if (!reason) return button;
  return (
    <div className="flex flex-col items-end gap-1">
      <Tooltip content={reason}>{button}</Tooltip>
      <p id="provider-add-reason" className="max-w-xs text-right text-xs text-text-secondary">
        {reason}
      </p>
    </div>
  );
}

export function SearchProvidersPanel() {
  const { t } = useI18n('settings');
  const { data, isLoading, error } = useSearchProviders();
  const [adding, setAdding] = useState(false);

  if (isLoading) {
    return <Spinner aria-label={t('SEARCH_PROVIDERS.LOADING')} />;
  }
  if (error) {
    return (
      <Surface className="p-4" data-testid="providers-error">
        <p className="text-danger">{t('SEARCH_PROVIDERS.LOAD_ERROR')}</p>
      </Surface>
    );
  }

  const providers = data?.providers ?? [];
  const atLimit = providers.length >= (data?.maxProvidersPerTenant ?? 1);

  return (
    <RequirePermission action="configure" subject="Tenant">
      <section className="space-y-4" data-testid="search-providers">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="max-w-2xl">
            <h2 className="text-xl font-semibold text-text">{t('SEARCH_PROVIDERS.TITLE')}</h2>
            <p className="mt-1 text-sm text-text-secondary">{t('SEARCH_PROVIDERS.SUBTITLE')}</p>
          </div>
          <AddButton
            availability={data?.availability ?? null}
            atLimit={atLimit}
            onPress={() => setAdding(true)}
          />
        </div>

        {providers.length === 0 ? (
          <Surface className="p-8 text-center" data-testid="providers-empty">
            <p className="text-text">{t('SEARCH_PROVIDERS.EMPTY_TITLE')}</p>
            <p className="mx-auto mt-1 max-w-md text-sm text-text-secondary">
              {t('SEARCH_PROVIDERS.EMPTY_DESC')}
            </p>
          </Surface>
        ) : (
          <div className="space-y-3" data-testid="providers-list">
            {providers.map((provider) => (
              <ProviderRow key={provider.providerId} provider={provider} />
            ))}
          </div>
        )}

        {adding ? <AddProviderDialog isOpen={adding} onClose={() => setAdding(false)} /> : null}
      </section>
    </RequirePermission>
  );
}

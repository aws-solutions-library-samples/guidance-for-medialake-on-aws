/**
 * ProviderDetail — provider health status dashboard and model list.
 */

import { useState } from 'react';
import { Surface, Button, Badge, Spinner, Dialog } from '@/shared/components/ui/primitives';
import { ArrowLeft, RefreshCw, Trash2 } from 'lucide-react';
import { formatDate } from '@/features/asset-detail/utils/metadata-formatters';
import { useI18n } from '@/i18n';
import { useProvider, useDeleteProvider, useSyncProvider } from '../api';
import { ModelCatalogList } from './ModelCatalogList';
import { HuggingFaceProviderCard } from './HuggingFaceProviderCard';
import { providerTypeLabel } from '../utils/providerTypeLabel';
import { toast } from '@/shared/toast';
import { PermissionGate } from '@/authorization';

// Lifecycle statuses and canonical health bands share this map because the badge
// renders whichever of the two a provider carries. `unknown` is `default` (neutral),
// not `warning`: it shares a severity with `degraded` but not a meaning, and an
// operator needs to tell "not measured" from "measured and bad" at a glance.
const statusVariantMap: Record<string, 'success' | 'warning' | 'danger' | 'default'> = {
  active: 'success',
  inactive: 'default',
  healthy: 'success',
  unknown: 'default',
  degraded: 'warning',
  error: 'danger',
};

interface ProviderDetailProps {
  providerId: string;
  onBack?: () => void;
}

export function ProviderDetail({ providerId, onBack }: ProviderDetailProps) {
  const { t } = useI18n('workflows');
  const { data: provider, isLoading, error } = useProvider(providerId);
  const deleteProvider = useDeleteProvider();
  const syncProvider = useSyncProvider();
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [inUseDetails, setInUseDetails] = useState<{ id: string; name: string }[] | null>(null);

  const handleDelete = () => {
    setInUseDetails(null);
    deleteProvider.mutate(providerId, {
      onSuccess: () => {
        toast.success(t('AI_MODELS.PROVIDERS.DELETE_TITLE'));
        onBack?.();
      },
      onError: (err: unknown) => {
        const apiErr = err as {
          response?: {
            data?: { error?: { code?: string; details?: { id: string; name: string }[] } };
          };
        };
        const errorData = apiErr?.response?.data?.error;
        if (errorData?.code === 'PROVIDER_IN_USE' && errorData?.details) {
          setInUseDetails(errorData.details);
        } else {
          toast.error(t('common:ERRORS.GENERIC'));
          setDeleteOpen(false);
        }
      },
    });
  };

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-24">
        <Spinner size="lg" />
      </div>
    );
  }

  if (error || !provider) {
    return (
      <div className="text-center py-24">
        <p className="text-lg text-danger">{t('common:ERRORS.LOAD_FAILED')}</p>
        {onBack && (
          <Button variant="ghost" onPress={onBack} className="mt-4">
            <ArrowLeft className="w-4 h-4 mr-1.5" />
            {t('common:ACTIONS.BACK')}
          </Button>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center gap-4">
        {onBack && (
          <Button variant="ghost" size="sm" onPress={onBack}>
            <ArrowLeft className="w-4 h-4" />
          </Button>
        )}
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-[var(--color-text)] truncate">
              {provider.displayName}
            </h1>
            <Badge variant={statusVariantMap[provider.status] ?? 'default'}>
              {t(`AI_MODELS.PROVIDERS.STATUS_${provider.status.toUpperCase()}`)}
            </Badge>
            {provider.isSystem && (
              <Badge variant="default">{t('AI_MODELS.PROVIDERS.SYSTEM')}</Badge>
            )}
          </div>
          {provider.description && (
            <p className="text-sm text-[var(--color-text-secondary)] mt-1">
              {provider.description}
            </p>
          )}
        </div>
        {/* Sync needs models:update and delete models:delete; a reader sees neither. */}
        <PermissionGate action="update" subject="Model">
          <Button
            variant="secondary"
            size="sm"
            isDisabled={syncProvider.isPending}
            onPress={() =>
              syncProvider.mutate(providerId, {
                onSuccess: () => toast.success(t('AI_MODELS.PROVIDERS.SYNC_STARTED')),
                onError: () => toast.error(t('AI_MODELS.PROVIDERS.SYNC_FAILED')),
              })
            }
          >
            <RefreshCw
              className={`w-4 h-4 mr-1 ${syncProvider.isPending ? 'animate-spin' : ''}`}
              aria-hidden="true"
            />
            {t('AI_MODELS.PROVIDERS.SYNC_NOW')}
          </Button>
        </PermissionGate>
        <PermissionGate action="delete" subject="Model">
          {!provider.isSystem && (
            <Button variant="danger" size="sm" onPress={() => setDeleteOpen(true)}>
              <Trash2 className="w-4 h-4 mr-1" />
              {t('common:ACTIONS.DELETE')}
            </Button>
          )}
        </PermissionGate>
      </div>

      {/* Metadata */}
      <Surface variant="card">
        <Surface.Body>
          <div className="grid grid-cols-2 xl:grid-cols-4 gap-4">
            <div>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {t('AI_MODELS.FIELDS.PROVIDER_ID')}
              </p>
              <p className="text-sm font-mono text-[var(--color-text)]">{provider.providerId}</p>
            </div>
            <div>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {t('AI_MODELS.FIELDS.PROVIDER_TYPE')}
              </p>
              <p className="text-sm text-[var(--color-text)]">
                {providerTypeLabel(t, provider.type)}
              </p>
            </div>
            <div>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {t('AI_MODELS.PROVIDERS.MODEL_COUNT', { count: provider.modelCount })}
              </p>
            </div>
            <div>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {t('AI_MODELS.PROVIDERS.AUTO_SYNC')}
              </p>
              <p className="text-sm text-[var(--color-text)]">
                {provider.config?.autoSyncModels
                  ? t('common:STATUS.ACTIVE')
                  : t('common:STATUS.INACTIVE')}
              </p>
            </div>
            {provider.config?.region && (
              <div>
                <p className="text-xs text-[var(--color-text-secondary)]">
                  {t('AI_MODELS.PROVIDERS.REGION')}
                </p>
                <p className="text-sm text-[var(--color-text)]">{provider.config.region}</p>
              </div>
            )}
            <div>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {t('AI_MODELS.PROVIDERS.LAST_SYNC')}
              </p>
              <p className="text-sm text-[var(--color-text)]">
                {provider.lastSyncedAt
                  ? formatDate(provider.lastSyncedAt)
                  : t('AI_MODELS.PROVIDERS.NEVER_SYNCED')}
              </p>
            </div>
            <div>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {t('AI_MODELS.FIELDS.CREATED_AT')}
              </p>
              <p className="text-sm text-[var(--color-text)]">
                {provider.createdAt ? formatDate(provider.createdAt) : '—'}
              </p>
            </div>
          </div>
        </Surface.Body>
      </Surface>

      {provider.type === 'huggingface' && <HuggingFaceProviderCard providerId={providerId} />}

      {/* Provider models (read-only, synced catalog) — searchable, filterable,
          sortable, and paginated server-side via the shared catalog grid. */}
      <div>
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-sm font-semibold text-[var(--color-text)]">
            {t('AI_MODELS.PROVIDERS.MODELS')}
          </h2>
          {provider.modelCount > 0 && (
            <span className="text-xs text-[var(--color-text-secondary)]">
              {t('AI_MODELS.PROVIDERS.MODEL_COUNT', { count: provider.modelCount })}
            </span>
          )}
        </div>
        <ModelCatalogList providerId={providerId} />
      </div>

      <Dialog
        isOpen={deleteOpen}
        onClose={() => {
          setDeleteOpen(false);
          setInUseDetails(null);
        }}
        size="sm"
      >
        {inUseDetails ? (
          <div className="space-y-4">
            <h2 className="text-lg font-semibold text-danger">
              {t('AI_MODELS.PROVIDERS.DELETE_IN_USE_TITLE')}
            </h2>
            <p className="text-sm text-[var(--color-text-secondary)]">
              {t('AI_MODELS.PROVIDERS.DELETE_IN_USE_DESC')}
            </p>
            <div className="space-y-2">
              {inUseDetails.map((item) => (
                <div
                  key={item.id}
                  className="flex items-center gap-2 p-2 rounded-lg bg-[var(--surface-bg)]"
                >
                  <span className="text-sm text-[var(--color-text)]">{item.name || item.id}</span>
                </div>
              ))}
            </div>
            <div className="flex justify-end">
              <Button
                variant="ghost"
                onPress={() => {
                  setDeleteOpen(false);
                  setInUseDetails(null);
                }}
              >
                {t('common:ACTIONS.CLOSE')}
              </Button>
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            <h2 className="text-lg font-semibold text-[var(--color-text)]">
              {t('AI_MODELS.PROVIDERS.DELETE_TITLE')}
            </h2>
            <p className="text-sm text-[var(--color-text-secondary)]">
              {t('AI_MODELS.PROVIDERS.DELETE_CONFIRM')}
            </p>
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onPress={() => setDeleteOpen(false)}>
                {t('common:ACTIONS.CANCEL')}
              </Button>
              <Button variant="danger" onPress={handleDelete} isPending={deleteProvider.isPending}>
                {t('common:ACTIONS.DELETE')}
              </Button>
            </div>
          </div>
        )}
      </Dialog>
    </div>
  );
}

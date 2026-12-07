/**
 * IndexDetailPanel
 *
 * Slide-over panel (right drawer) displaying full index configuration,
 * status, timestamps, physical index name and error messages. Provides
 * action buttons for activate/deactivate and delete (hidden for system indexes).
 */

import { useCallback } from 'react';
import { useI18n } from '@/i18n';
import { formatDate } from '@/shared/utils/format';
import { Dialog, Button, Badge, Surface, Spinner } from '@/shared/components/ui/primitives';
import { toast } from '@/shared/components/ui/primitives';
import {
  useSearchIndex,
  useActivateSearchIndex,
  useDeactivateSearchIndex,
  useDeleteSearchIndex,
} from '../api';
import type { BadgeVariant } from '@/shared/components/ui/primitives/Badge';
import type { IndexStatus } from '../types';

// Props

export interface IndexDetailPanelProps {
  /** ID of the index to display, or null to hide the panel */
  indexId: string | null;
  /** Callback to close the panel */
  onClose: () => void;
}

// Helpers

const statusVariantMap: Record<IndexStatus, BadgeVariant> = {
  active: 'success',
  pending: 'warning',
  creating: 'warning',
  failed: 'danger',
  deactivated: 'default',
  deleting: 'warning',
  deleted: 'default',
};

const statusI18nMap: Record<IndexStatus, string> = {
  active: 'INDEXES.STATUS.ACTIVE',
  pending: 'INDEXES.STATUS.PENDING',
  creating: 'INDEXES.STATUS.CREATING',
  failed: 'INDEXES.STATUS.FAILED',
  deactivated: 'INDEXES.STATUS.DEACTIVATED',
  deleting: 'INDEXES.STATUS.DELETING',
  deleted: 'INDEXES.STATUS.DELETED',
};

/** Simple label-value row for the detail sections. */
function DetailRow({ label, value }: { label: string; value: React.ReactNode }) {
  if (value === undefined || value === null || value === '') return null;
  return (
    <div className="flex justify-between gap-4 py-1.5">
      <span className="text-sm text-[var(--color-text-secondary)] shrink-0">{label}</span>
      <span className="text-sm text-[var(--color-text)] text-right break-all">{value}</span>
    </div>
  );
}

// Component

export function IndexDetailPanel({ indexId, onClose }: IndexDetailPanelProps) {
  const { t } = useI18n('settings');
  const { data: index, isLoading, error } = useSearchIndex(indexId);

  const activateMutation = useActivateSearchIndex();
  const deactivateMutation = useDeactivateSearchIndex();
  const deleteMutation = useDeleteSearchIndex();

  const handleActivate = useCallback(() => {
    if (!index) return;
    activateMutation.mutate(
      { id: index.indexId },
      {
        onSuccess: () => toast.success(t('INDEXES.TOAST.ACTIVATE_SUCCESS')),
        onError: () => toast.error(t('INDEXES.ERRORS.ACTIVATE_FAILED')),
      }
    );
  }, [index, activateMutation, t]);

  const handleDeactivate = useCallback(() => {
    if (!index) return;
    deactivateMutation.mutate(
      { id: index.indexId },
      {
        onSuccess: () => toast.success(t('INDEXES.TOAST.DEACTIVATE_SUCCESS')),
        onError: () => toast.error(t('INDEXES.ERRORS.DEACTIVATE_FAILED')),
      }
    );
  }, [index, deactivateMutation, t]);

  const handleDelete = useCallback(() => {
    if (!index) return;
    deleteMutation.mutate(index.indexId, {
      onSuccess: () => {
        toast.success(t('INDEXES.TOAST.DELETE_SUCCESS'));
        onClose();
      },
      onError: () => toast.error(t('INDEXES.ERRORS.DELETE_FAILED')),
    });
  }, [index, deleteMutation, t, onClose]);

  return (
    <Dialog isOpen={!!indexId} onClose={onClose} size="lg" placement="right">
      {/* Loading state */}
      {isLoading && (
        <div className="flex items-center justify-center py-24">
          <Spinner size="lg" label={t('common:ACCESSIBILITY.LOADING')} />
        </div>
      )}

      {/* Error state */}
      {error && !isLoading && (
        <div className="py-12 text-center text-danger">{t('INDEXES.ERRORS.LOAD_FAILED')}</div>
      )}

      {/* Detail content */}
      {index && !isLoading && (
        <div className="flex flex-col h-full">
          {/* Header */}
          <div className="flex items-start justify-between gap-4 pb-4 border-b border-[var(--surface-border)]">
            <div className="min-w-0">
              <h2 className="text-lg font-semibold text-[var(--color-text)] truncate">
                {index.name}
              </h2>
              {index.description && (
                <p className="text-sm text-[var(--color-text-secondary)] mt-1">
                  {index.description}
                </p>
              )}
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <Badge variant={index.isSystem ? 'primary' : 'default'}>
                {index.isSystem ? t('INDEXES.TYPE.SYSTEM') : t('INDEXES.TYPE.CUSTOM')}
              </Badge>
              <Badge variant={statusVariantMap[index.status]}>
                {t(statusI18nMap[index.status])}
              </Badge>
            </div>
          </div>

          {/* Scrollable body */}
          <div className="flex-1 overflow-y-auto py-4 space-y-4">
            {/* Error message for failed indexes */}
            {index.status === 'failed' && index.errorMessage && (
              <Surface variant="raised" className="border-danger/50">
                <Surface.Body>
                  <p className="text-sm font-medium text-danger">
                    {t('INDEXES.DETAIL.ERROR_MESSAGE')}
                  </p>
                  <p className="text-sm text-[var(--color-text-secondary)] mt-1">
                    {index.errorMessage}
                  </p>
                </Surface.Body>
              </Surface>
            )}

            {/* Configuration section */}
            <div>
              <h3 className="text-sm font-medium text-[var(--color-text)] mb-2">
                {t('INDEXES.DETAIL.CONFIGURATION')}
              </h3>
              <Surface variant="raised">
                <Surface.Body className="divide-y divide-[var(--surface-border)]">
                  <DetailRow
                    label={t('INDEXES.DETAIL.INDEX_TYPE')}
                    value={t(`INDEXES.TYPE.${index.indexType.toUpperCase()}`)}
                  />
                  <DetailRow
                    label={t('INDEXES.DETAIL.STORAGE_BACKEND')}
                    value={
                      index.storageBackend === 'opensearch'
                        ? t('INDEXES.STORAGE.OPENSEARCH')
                        : t('INDEXES.STORAGE.S3_VECTOR')
                    }
                  />
                  <DetailRow
                    label={t('INDEXES.DETAIL.PROVISIONING_MODE')}
                    value={index.provisioningMode}
                  />
                  <DetailRow
                    label={t('INDEXES.DETAIL.PHYSICAL_INDEX')}
                    value={index.physicalIndexName}
                  />
                  <DetailRow label={t('INDEXES.DETAIL.VERSION')} value={index.version} />
                </Surface.Body>
              </Surface>
            </div>

            {/* Keyword config */}
            {index.indexType === 'keyword' && index.keywordConfig && (
              <div>
                <h3 className="text-sm font-medium text-[var(--color-text)] mb-2">
                  {t('INDEXES.FORM.KEYWORD_CONFIG')}
                </h3>
                <Surface variant="raised">
                  <Surface.Body className="divide-y divide-[var(--surface-border)]">
                    <DetailRow
                      label={t('INDEXES.FORM.SCHEMA')}
                      value={index.keywordConfig.schemaId}
                    />
                    {index.keywordConfig.schemaVersion != null && (
                      <DetailRow
                        label={t('INDEXES.DETAIL.PENDING_SCHEMA_VERSION')}
                        value={index.keywordConfig.schemaVersion}
                      />
                    )}
                    {index.keywordConfig.analyzerType && (
                      <DetailRow
                        label={t('INDEXES.FORM.ANALYZER_TYPE')}
                        value={index.keywordConfig.analyzerType}
                      />
                    )}
                  </Surface.Body>
                </Surface>
              </div>
            )}

            {/* Vector config */}
            {index.indexType === 'vector' && index.vectorConfig && (
              <div>
                <h3 className="text-sm font-medium text-[var(--color-text)] mb-2">
                  {t('INDEXES.FORM.VECTOR_CONFIG')}
                </h3>
                <Surface variant="raised">
                  <Surface.Body className="divide-y divide-[var(--surface-border)]">
                    <DetailRow
                      label={t('INDEXES.FORM.DIMENSIONS')}
                      value={index.vectorConfig.dimensions}
                    />
                    <DetailRow
                      label={t('INDEXES.FORM.SIMILARITY_METRIC')}
                      value={t(
                        `INDEXES.METRIC.${index.vectorConfig.similarityMetric.toUpperCase()}`
                      )}
                    />
                    <DetailRow
                      label={t('INDEXES.FORM.MODALITY')}
                      value={t(`INDEXES.MODALITY.${index.vectorConfig.modality.toUpperCase()}`)}
                    />
                    {index.vectorConfig.modelId && (
                      <DetailRow
                        label={t('INDEXES.FORM.MODEL_ID')}
                        value={index.vectorConfig.modelId}
                      />
                    )}
                    {index.vectorConfig.modelVersion && (
                      <DetailRow
                        label={t('INDEXES.FORM.MODEL_VERSION')}
                        value={index.vectorConfig.modelVersion}
                      />
                    )}
                  </Surface.Body>
                </Surface>
              </div>
            )}

            {/* Timestamps */}
            <div>
              <h3 className="text-sm font-medium text-[var(--color-text)] mb-2">
                {t('INDEXES.COLUMNS.CREATED')}
              </h3>
              <Surface variant="raised">
                <Surface.Body className="divide-y divide-[var(--surface-border)]">
                  <DetailRow label={t('INDEXES.DETAIL.CREATED_BY')} value={index.createdBy} />
                  <DetailRow
                    label={t('INDEXES.COLUMNS.CREATED')}
                    value={formatDate(index.createdAt)}
                  />
                  <DetailRow label={t('INDEXES.DETAIL.UPDATED_BY')} value={index.updatedBy} />
                  <DetailRow
                    label={t('INDEXES.COLUMNS.UPDATED')}
                    value={formatDate(index.updatedAt)}
                  />
                  <DetailRow
                    label={t('INDEXES.DETAIL.PROVISIONED_AT')}
                    value={formatDate(index.provisionedAt)}
                  />
                </Surface.Body>
              </Surface>
            </div>
          </div>

          {/* Footer actions */}
          <div className="flex items-center justify-between gap-2 pt-4 border-t border-[var(--surface-border)]">
            <div className="flex gap-2">
              {/* Activate / Deactivate */}
              {index.status === 'deactivated' && (
                <Button
                  variant="primary"
                  size="sm"
                  onPress={handleActivate}
                  isDisabled={activateMutation.isPending}
                >
                  {t('INDEXES.ACTIONS.ACTIVATE')}
                </Button>
              )}
              {index.status === 'active' && (
                <Button
                  variant="outline"
                  size="sm"
                  onPress={handleDeactivate}
                  isDisabled={deactivateMutation.isPending}
                >
                  {t('INDEXES.ACTIONS.DEACTIVATE')}
                </Button>
              )}
            </div>

            <div className="flex gap-2">
              {/* Delete — hidden for system indexes */}
              {!index.isSystem && (
                <Button
                  variant="danger"
                  size="sm"
                  onPress={handleDelete}
                  isDisabled={
                    deleteMutation.isPending ||
                    (index.status !== 'active' && index.status !== 'deactivated')
                  }
                >
                  {t('INDEXES.ACTIONS.DELETE')}
                </Button>
              )}
            </div>
          </div>
        </div>
      )}
    </Dialog>
  );
}

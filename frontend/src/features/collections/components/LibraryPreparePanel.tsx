/**
 * Reference-library controls on a voice / character / style collection (prompts v3
 * design §10): the prepared-resource status per provider, a stale badge when the
 * items changed since the resource was built, and **Prepare for {provider}**. The
 * Models service owns the resource; this page reads only its status.
 */

import { useI18n } from '@/i18n';
import { Button, Chip, Surface, toast } from '@/shared/components/ui/primitives';
import { useLibraryStatus, usePrepareLibrary } from '@/features/prompts/api/playground';

const PROVIDERS_BY_KIND: Record<string, string[]> = {
  voice: ['elevenlabs'],
  character: ['higgsfield'],
  style: ['higgsfield'],
};

const STATUS_CLASSES: Record<string, string> = {
  ready: 'bg-status-success-bg text-status-success-text',
  stale: 'bg-status-warning-bg text-status-warning-text',
  preparing: 'bg-status-info-bg text-status-info-text',
  failed: 'bg-status-error-bg text-status-error-text',
};

export interface LibraryPreparePanelProps {
  collectionId: string;
  collectionTypeId: string;
  canEdit: boolean;
}

export function LibraryPreparePanel({
  collectionId,
  collectionTypeId,
  canEdit,
}: LibraryPreparePanelProps) {
  const { t } = useI18n(['collections']);
  const providers = PROVIDERS_BY_KIND[collectionTypeId];
  const { data: status, refetch } = useLibraryStatus(providers ? collectionId : undefined);
  const prepare = usePrepareLibrary();
  if (!providers) return null;

  return (
    <Surface variant="card" className="p-4" data-testid="library-prepare-panel">
      <h2 className="text-sm font-semibold text-text">{t('LIBRARY.TITLE')}</h2>
      <p className="mt-1 text-xs text-text-secondary">{t('LIBRARY.HELP')}</p>
      <ul className="mt-3 flex flex-col gap-2">
        {providers.map((providerId) => {
          const resource = status?.resources.find((r) => r.providerId === providerId);
          return (
            <li key={providerId} className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-sm">
                <span className="text-text">{providerId}</span>
                {resource ? (
                  <Chip size="sm" className={STATUS_CLASSES[resource.status] ?? ''}>
                    {t(`LIBRARY.STATUS_${resource.status.toUpperCase()}`)}
                    {resource.attached ? ` · ${t('LIBRARY.ATTACHED')}` : ''}
                  </Chip>
                ) : (
                  <Chip size="sm" className="bg-surface text-text-secondary">
                    {t('LIBRARY.STATUS_NONE')}
                  </Chip>
                )}
                {resource?.status === 'failed' && resource.error && (
                  <span className="text-xs text-status-error-text">{resource.error}</span>
                )}
              </div>
              {canEdit && (
                <Button
                  size="sm"
                  variant="secondary"
                  isDisabled={prepare.isPending || resource?.status === 'preparing'}
                  onPress={() =>
                    prepare.mutate(
                      { collectionId, providerId },
                      {
                        onSuccess: () => {
                          toast.success(t('LIBRARY.PREPARE_STARTED', { provider: providerId }));
                          void refetch();
                        },
                        onError: (e) =>
                          toast.error(e instanceof Error ? e.message : t('LIBRARY.PREPARE_FAILED')),
                      }
                    )
                  }
                  data-testid={`library-prepare-${providerId}`}
                >
                  {t(resource?.resourceId ? 'LIBRARY.REPREPARE' : 'LIBRARY.PREPARE', {
                    provider: providerId,
                  })}
                </Button>
              )}
            </li>
          );
        })}
      </ul>
    </Surface>
  );
}

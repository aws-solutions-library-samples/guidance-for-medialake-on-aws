/**
 * The lifecycle banner over an entity page.
 *
 * - In Trash: "In trash · purges on {date}", with Restore for a caller who may.
 * - Being purged: "Being permanently deleted"; an admin sees the job's progress.
 * - Merged: "Merged into {survivor}", linking to it.
 *
 * Renders nothing for a live entity. The page stays readable in every state (the
 * Origin and Activity panel still work); writes are refused server-side.
 */

import { Link } from '@/shared/components/navigation/spaceLinks';
import { AlertTriangle, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { Button, toast } from '@/shared/components/ui/primitives';
import { formatDate, formatDateTime } from '@/shared/utils';
import { useEntity } from '../api';
import {
  ENTITY_LIFECYCLE_ERRORS,
  isPurgeStalled,
  usePurgeJob,
  useRestoreEntities,
} from '../api/lifecycle';
import type { Entity } from '../types';

export function EntityLifecycleBanner({ entity }: { entity: Entity | undefined }) {
  if (!entity) return null;
  if (entity.status === 'deleted') return <TrashedBanner entity={entity} />;
  if (entity.status === 'purging') return <PurgingBanner entity={entity} />;
  if (entity.lifecycleState === 'merged' && entity.mergedInto) {
    return <MergedBanner survivorId={entity.mergedInto} />;
  }
  return null;
}

const BANNER = 'mx-4 mt-3 flex flex-wrap items-center gap-3 rounded-lg border px-3 py-2 text-sm';

function TrashedBanner({ entity }: { entity: Entity }) {
  const { t } = useI18n('entities');
  const { can } = usePermission();
  const restore = useRestoreEntities();
  const onRestore = async () => {
    const [outcome] = await restore.mutateAsync([entity.id]);
    if (outcome?.ok) {
      toast.success(t('TRASH.RESTORED_ONE', { name: entity.name }));
    } else if (outcome?.code === ENTITY_LIFECYCLE_ERRORS.ENTITY_TYPE_UNAVAILABLE) {
      toast.error(t('TRASH.RESTORE_TYPE_UNAVAILABLE'));
    } else {
      toast.error(t('TRASH.RESTORE_FAILED', { count: 1 }));
    }
  };
  return (
    <div
      role="status"
      className={`${BANNER} border-status-warning-border bg-status-warning-bg text-status-warning-text`}
      data-testid="entity-banner-trashed"
    >
      <Trash2 aria-hidden="true" className="size-4" />
      <span className="flex-1">
        {entity.purgeAt
          ? t('TRASH.BANNER', { date: formatDate(entity.purgeAt) })
          : t('TRASH.BANNER_NO_DATE')}
      </span>
      {can('restore', 'Entity') ? (
        <Button
          size="sm"
          variant="secondary"
          isDisabled={restore.isPending}
          onPress={() => void onRestore()}
        >
          {t('TRASH.RESTORE')}
        </Button>
      ) : null}
    </div>
  );
}

function PurgingBanner({ entity }: { entity: Entity }) {
  const { t } = useI18n('entities');
  const { can } = usePermission();
  const isAdmin = can('purge', 'Entity');
  const job = usePurgeJob(entity.id, { enabled: isAdmin });
  return (
    <div
      role="status"
      className={`${BANNER} border-status-error-border bg-status-error-bg text-status-error-text`}
      data-testid="entity-banner-purging"
    >
      <AlertTriangle aria-hidden="true" className="size-4" />
      <span className="flex-1">{t('TRASH.BANNER_PURGING')}</span>
      {isAdmin && job.data ? (
        isPurgeStalled(job.data, job.dataUpdatedAt) ? (
          <span className="text-xs font-semibold" data-testid="entity-banner-purge-stalled">
            {t('TRASH.PURGE_STALLED', {
              since: job.data.updatedAt ? formatDateTime(job.data.updatedAt) : '',
              id: job.data.entityId,
              done: job.data.completedSteps.length,
            })}
          </span>
        ) : (
          <span className="text-xs" data-testid="entity-banner-purge-job">
            {t('TRASH.PURGE_PROGRESS', {
              done: job.data.completedSteps.length,
              id: job.data.entityId,
            })}
          </span>
        )
      ) : null}
    </div>
  );
}

function MergedBanner({ survivorId }: { survivorId: string }) {
  const { t } = useI18n('entities');
  const survivor = useEntity(survivorId);
  return (
    <div
      role="status"
      className={`${BANNER} border-[var(--surface-border)] bg-[var(--surface-hover)]`}
      data-testid="entity-banner-merged"
    >
      <span className="flex-1">
        {t('TRASH.BANNER_MERGED')}{' '}
        <Link
          to="/metadata/entities/$entityId"
          params={{ entityId: survivorId }}
          className="font-semibold underline"
        >
          {survivor.data?.name || survivorId}
        </Link>
      </span>
    </div>
  );
}

/**
 * StatusStrip — the sub-header status row (`.hd2`).
 *
 * Left cluster: collections / projects membership chips (names resolved via
 * the collections list, id fallback) + a ＋ add affordance.
 * Right cluster: CONDITIONAL status chips — embargo / rights-contract /
 * expiry render only when the field exists on the payload (null-hidden rule).
 * These fields are schema-conditional and deferred server-side today, so the
 * cluster is simply empty until a rights schema ships — no placeholder text.
 */

import { memo, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { CircleSlash, ScrollText, Timer, Plus, Square, Columns2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { useCollections } from '@/features/collections/api';

/** Schema-conditional status fields (absent today; render only when set). */
export interface AssetStatusFields {
  embargoUntil?: string | null;
  rightsContract?: boolean | null;
  expiresAt?: string | null;
}

export interface StatusStripProps {
  /** Collection membership ids. */
  collections: string[];
  /** Project membership ids. */
  projects: string[];
  /** Schema-conditional status fields (null-hidden). */
  status?: AssetStatusFields;
  /** Open the add-to-collection/project affordance. */
  onAdd?: () => void;
  /** How many versions the asset keeps; renders itself or nothing. */
  retention?: ReactNode;
  className?: string;
}

const chipBase =
  'inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-semibold whitespace-nowrap';

export const StatusStrip = memo(function StatusStrip({
  collections,
  projects,
  status,
  onAdd,
  retention,
  className,
}: StatusStripProps) {
  const { t } = useI18n(['assets']);
  // Name resolution for membership chips — id fallback keeps
  // the strip honest while names load or when a collection is unknown.
  const { data: collectionList } = useCollections();
  const nameById = new Map<string, string>(
    (collectionList ?? []).map((c) => [c.collectionId, c.name] as [string, string])
  );
  const resolve = (id: string) => nameById.get(id) || id;

  const hasMembership = collections.length > 0 || projects.length > 0 || onAdd;
  const showEmbargo = status?.embargoUntil != null && status.embargoUntil !== '';
  const showRights = status?.rightsContract === true;
  const showExpiry = status?.expiresAt != null && status.expiresAt !== '';

  return (
    <div className={clsx('flex flex-wrap items-center gap-x-4 gap-y-1.5 px-3.5 py-1', className)}>
      {hasMembership && (
        <span className="flex flex-wrap items-center gap-1.5">
          {collections.map((id) => (
            <span
              key={`c-${id}`}
              className={clsx(chipBase, 'border-border bg-surface text-text-secondary')}
              title={t('DETAIL.SHELL.STRIP.COLLECTION')}
            >
              <Square size={11} aria-hidden="true" />
              {resolve(id)}
            </span>
          ))}
          {projects.map((id) => (
            <span
              key={`p-${id}`}
              className={clsx(chipBase, 'border-border bg-surface text-text-secondary')}
              title={t('DETAIL.SHELL.STRIP.PROJECT')}
            >
              <Columns2 size={11} aria-hidden="true" />
              {resolve(id)}
            </span>
          ))}
          {onAdd && (
            <Button
              variant="ghost"
              size="sm"
              onPress={onAdd}
              aria-label={t('DETAIL.SHELL.STRIP.ADD_MEMBERSHIP')}
              className="h-6 min-w-0 rounded-full px-2 text-text-tertiary"
            >
              <Plus size={12} aria-hidden="true" />
            </Button>
          )}
        </span>
      )}

      {retention}

      {/* Right cluster — conditional chips only; empty when all fields are null. */}
      <span className="ml-auto flex flex-wrap items-center gap-1.5">
        {showEmbargo && (
          <span className={clsx(chipBase, 'border-danger/40 bg-danger/10 text-danger')}>
            <CircleSlash size={11} aria-hidden="true" />
            {t('DETAIL.SHELL.STRIP.EMBARGOED_UNTIL', { date: status?.embargoUntil })}
          </span>
        )}
        {showRights && (
          <span className={clsx(chipBase, 'border-primary/40 bg-primary/10 text-primary')}>
            <ScrollText size={11} aria-hidden="true" />
            {t('DETAIL.SHELL.STRIP.UNDER_RIGHTS_CONTRACT')}
          </span>
        )}
        {showExpiry && (
          <span className={clsx(chipBase, 'border-warning/40 bg-warning/10 text-warning')}>
            <Timer size={11} aria-hidden="true" />
            {t('DETAIL.SHELL.STRIP.EXPIRES', { date: status?.expiresAt })}
          </span>
        )}
      </span>
    </div>
  );
});

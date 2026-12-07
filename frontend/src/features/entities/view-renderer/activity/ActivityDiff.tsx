/**
 * Before/after detail for an Activity row.
 *
 * A core update reads `GET /entities/{id}/versions/diff`; a metadata write reads the
 * existing namespace diff (grant-gated: a plain reader gets an explanation, not a
 * failure). Each change is labelled in words ("Added", "Removed", "Changed") with a
 * +/−/~ glyph and "Before"/"After" text, so no meaning rests on colour.
 */

import { Plus, Minus, Pencil } from 'lucide-react';
import { useI18n } from '@/i18n';
import { ApiError } from '@/shared/api';
import { Spinner } from '@/shared/components/ui/primitives';
import { useEntityMetadataDiff } from '../../api';
import { useCoreVersionDiff, type ActivityItem } from '../../api/lifecycle';
import { CORE_FIELD_KEYS, diffSourceOf, formatDiffValue } from '../../model/activityModel';
import { humanizeFieldName } from '../../components/entity-metadata-model';
import { useNamespaceLabel } from './useNamespaceLabel';

interface Change {
  field: string;
  change: 'added' | 'removed' | 'modified';
  oldValue?: unknown;
  newValue?: unknown;
}

const GLYPH = { added: Plus, removed: Minus, modified: Pencil } as const;
const LABEL = {
  added: 'ACTIVITY.DIFF_ADDED',
  removed: 'ACTIVITY.DIFF_REMOVED',
  modified: 'ACTIVITY.DIFF_CHANGED',
} as const;

export function DiffTable({ changes }: { changes: Change[] }) {
  const { t } = useI18n('entities');
  const labelNamespace = useNamespaceLabel();
  const fieldLabel = (field: string) =>
    CORE_FIELD_KEYS[field] ? t(CORE_FIELD_KEYS[field]) : humanizeFieldName(field);
  if (changes.length === 0) {
    return <p className="text-xs text-text-secondary">{t('ACTIVITY.DIFF_NONE')}</p>;
  }
  return (
    <ul className="space-y-1.5" data-testid="activity-diff">
      {changes.map((c) => {
        const Glyph = GLYPH[c.change];
        return (
          <li key={c.field} className="rounded border border-[var(--surface-border)] p-1.5 text-xs">
            <div className="flex items-center gap-1 font-semibold">
              <Glyph aria-hidden="true" className="size-3" />
              <span>{t(LABEL[c.change])}</span>
              <span>{fieldLabel(c.field)}</span>
            </div>
            {c.change !== 'added' ? (
              <p className="break-all">
                <span className="text-text-tertiary">− {t('ACTIVITY.DIFF_BEFORE')}: </span>
                <span>{formatDiffValue(c.oldValue, labelNamespace)}</span>
              </p>
            ) : null}
            {c.change !== 'removed' ? (
              <p className="break-all">
                <span className="text-text-tertiary">+ {t('ACTIVITY.DIFF_AFTER')}: </span>
                <span>{formatDiffValue(c.newValue, labelNamespace)}</span>
              </p>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

export function ActivityDiff({ item, entityId }: { item: ActivityItem; entityId: string }) {
  const { t } = useI18n('entities');
  const source = diffSourceOf(item);
  const core = useCoreVersionDiff(entityId, item.fromVersion, item.toVersion, {
    enabled: source === 'core',
  });
  const metadata = useEntityMetadataDiff(
    entityId,
    source === 'metadata' ? (item.namespace ?? null) : null,
    source === 'metadata' ? (item.fromVersion ?? null) : null,
    source === 'metadata' ? (item.toVersion ?? null) : null
  );
  const query = source === 'core' ? core : metadata;
  if (!source) return null;
  if (query.isPending) return <Spinner size="sm" />;
  if (query.error) {
    const forbidden = ApiError.isApiError(query.error) && Number(query.error.status) === 403;
    return (
      <p className="text-xs text-text-secondary" role="alert" data-testid="activity-diff-error">
        {forbidden ? t('ACTIVITY.DIFF_FORBIDDEN') : t('ACTIVITY.DIFF_ERROR')}
      </p>
    );
  }
  return <DiffTable changes={query.data?.changes ?? []} />;
}

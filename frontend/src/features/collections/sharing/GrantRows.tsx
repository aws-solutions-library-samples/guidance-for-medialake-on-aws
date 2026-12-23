/**
 * GrantRows: who has access to a collection, direct grants first and inherited ones after.
 *
 * A direct row can be changed (level) or removed. An inherited row is read only on this
 * collection, because the grant lives on an ancestor: it says "inherited from <collection>"
 * and links there, where it can be changed. An expired grant is shown as expired.
 */

import { Link } from '@/shared/components/navigation/spaceLinks';
import { Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, Button, Select, SelectItem } from '@/shared/components/ui/primitives';
import { formatDate } from '@/shared/utils/format';
import { COLLECTION_DETAIL_ROUTE } from '../paths';
import type { GrantLevel, GrantRow } from '../types';

export interface GrantRowsProps {
  rows: GrantRow[];
  /** Display name for a user or team id, when the directory knows it. */
  nameOf: (row: GrantRow) => string | undefined;
  /** Levels the caller may set; empty makes every direct row read only. */
  levels: GrantLevel[];
  isBusy: boolean;
  onChangeLevel: (row: GrantRow, level: GrantLevel) => void;
  onRemove: (row: GrantRow) => void;
}

export function GrantRows({
  rows,
  nameOf,
  levels,
  isBusy,
  onChangeLevel,
  onRemove,
}: GrantRowsProps) {
  const { t } = useI18n(['collections', 'common']);

  const displayName = (row: GrantRow) =>
    row.granteeKind === 'tenant' ? t('SHARING.TENANT_ROW') : (nameOf(row) ?? row.granteeId);

  return (
    <ul className="divide-y divide-[var(--color-border)]" data-testid="grant-rows">
      {rows.map((row) => {
        const name = displayName(row);
        const levelItems = (levels.includes(row.level) ? levels : [row.level, ...levels]).map(
          (level) => ({ id: level, label: t(`SHARE.PERMISSION.${level.toUpperCase()}`) })
        );
        return (
          <li
            key={`${row.inherited ? 'i' : 'd'}:${row.granteeKind}:${row.granteeId}:${row.sourceCollectionId ?? ''}`}
            className="flex flex-wrap items-center justify-between gap-3 py-2"
            data-testid={row.inherited ? 'grant-row-inherited' : 'grant-row'}
          >
            <div className="min-w-0">
              <p className="truncate text-sm text-[var(--color-text)]">{name}</p>
              <p className="text-xs text-[var(--color-text-secondary)]">
                {t(`SHARING.KIND.${row.granteeKind.toUpperCase()}`)}
                {row.expiresAt
                  ? ` · ${t(row.active ? 'SHARE.EXPIRES_ON' : 'SHARING.EXPIRED_ON', { date: formatDate(row.expiresAt) })}`
                  : ''}
              </p>
              {row.inherited && row.sourceCollectionId && (
                <p
                  className="text-xs text-[var(--color-text-secondary)]"
                  data-testid="grant-source"
                >
                  {t('SHARING.INHERITED_FROM')}{' '}
                  <Link
                    to={COLLECTION_DETAIL_ROUTE}
                    params={{ collectionId: row.sourceCollectionId }}
                    className="text-[var(--color-primary)] hover:underline"
                  >
                    {row.sourceCollectionName ?? row.sourceCollectionId}
                  </Link>
                </p>
              )}
            </div>
            <div className="flex shrink-0 items-center gap-2">
              {!row.active && <Badge variant="warning">{t('SHARING.INACTIVE')}</Badge>}
              {row.inherited || levels.length === 0 ? (
                <Badge variant="default" data-testid="grant-level">
                  {t(`SHARE.PERMISSION.${row.level.toUpperCase()}`)}
                </Badge>
              ) : (
                <>
                  <Select
                    aria-label={t('SHARING.LEVEL_FOR', { name })}
                    selectedKey={row.level}
                    onSelectionChange={(key) => key && onChangeLevel(row, key as GrantLevel)}
                    items={levelItems}
                    isDisabled={isBusy}
                    className="w-40"
                    data-testid="grant-level-select"
                  >
                    {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
                  </Select>
                  <Button
                    variant="ghost"
                    size="sm"
                    onPress={() => onRemove(row)}
                    isDisabled={isBusy}
                    aria-label={t('SHARING.REMOVE_FOR', { name })}
                    data-testid="share-remove"
                  >
                    <Trash2 className="h-4 w-4" />
                  </Button>
                </>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

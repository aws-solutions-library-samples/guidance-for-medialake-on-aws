/**
 * Data Grid — row actions cell (inline icon buttons or kebab menu).
 *
 * - `variant="inline"` renders icon buttons with tooltips (default).
 * - `variant="menu"` renders a single kebab trigger opening a RAC Menu.
 *
 * Both variants honour `isHidden` / `isDisabled` / `variant` on each action.
 * The menu trigger and items call `stopPropagation` so they do not activate
 * the surrounding clickable row (`<Row onAction>`).
 */

import { MoreHorizontal } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Menu, MenuItem, Tooltip } from '@/shared/components/ui/primitives';
import type { RowAction } from '../types';

interface RowActionsProps<TRow> {
  row: TRow;
  actions: RowAction<TRow>[];
  variant: 'inline' | 'menu';
}

export function RowActions<TRow>({ row, actions, variant }: RowActionsProps<TRow>) {
  const { t } = useI18n('data-grid');
  const visible = actions.filter((a) => !a.isHidden?.(row));
  if (visible.length === 0) return null;

  if (variant === 'menu') {
    return (
      <span onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
        <Menu
          menuChildren={
            <>
              {visible.map((a) => (
                <MenuItem
                  key={a.id}
                  variant={a.variant === 'danger' ? 'danger' : 'default'}
                  isDisabled={a.isDisabled?.(row)}
                  onAction={() => a.onAction(row)}
                >
                  {a.label}
                </MenuItem>
              ))}
            </>
          }
        >
          <Button variant="ghost" size="sm" isIconOnly aria-label={t('ACTIONS.MENU_LABEL')}>
            <MoreHorizontal size={16} />
          </Button>
        </Menu>
      </span>
    );
  }

  return (
    <div className="inline-flex items-center gap-1">
      {visible.map((action) => (
        <Tooltip key={action.id} content={action.label}>
          <Button
            variant="ghost"
            size="sm"
            isIconOnly
            aria-label={action.label}
            isDisabled={action.isDisabled?.(row)}
            onPress={() => action.onAction(row)}
            className={
              action.variant === 'danger'
                ? 'text-status-error-text hover:text-status-error-text'
                : undefined
            }
          >
            {action.icon}
          </Button>
        </Tooltip>
      ))}
    </div>
  );
}

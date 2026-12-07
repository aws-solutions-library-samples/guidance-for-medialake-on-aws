/**
 * CardActionBar — inline primary actions + overflow menu.
 *
 * Renders resolved CardActions:
 * - `placement: 'primary'` — ONE centered, labeled button (e.g. "Details"
 *   on asset cards). When present, inline icons split around it (left /
 *   right) in a 1fr-auto-1fr grid.
 * - `placement: 'inline'` — compact icon buttons.
 * - `placement: 'overflow'` — RAC Menu items behind a "more" trigger
 *   (always at the far right).
 *
 * Visibility: revealed on card hover/focus (CardInteractionContext) and
 * pinned open while the overflow menu is up — or permanently shown with
 * `alwaysVisible` (asset cards, horizontal/list cards).
 *
 * Propagation: our Button primitive is a RAC Button, whose press handling
 * does not bubble into CardRoot's usePress — but the bar's WRAPPER also
 * stops pointer events defensively so a miss-click between buttons never
 * opens the card.
 */

import { useState, type PointerEvent, type MouseEvent } from 'react';
import { clsx } from 'clsx';
import { MoreVerticalIcon } from 'lucide-react';
import { Button, Menu, MenuItem } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useCardInteraction } from './CardInteractionContext';
import type { GenericCardAction } from '../types';

export interface CardActionBarProps<TData> {
  data: TData;
  /** Resolved actions (from useAssetCardActions().getActions(data)). */
  actions: GenericCardAction<TData>[];
  /** Always visible instead of hover-revealed (horizontal/list cards). */
  alwaysVisible?: boolean;
  className?: string;
}

export function CardActionBar<TData>({
  data,
  actions,
  alwaysVisible,
  className,
}: CardActionBarProps<TData>) {
  const { t } = useI18n(['assets', 'entities']);
  const { isHovered, isFocused } = useCardInteraction();
  const [menuOpen, setMenuOpen] = useState(false);

  const primary = actions.find((a) => a.placement === 'primary');
  const inline = actions.filter((a) => a.placement === 'inline');
  const overflow = actions.filter((a) => a.placement === 'overflow');

  if (actions.length === 0) return null;

  const visible = alwaysVisible || isHovered || isFocused || menuOpen;

  const stop = (e: PointerEvent | MouseEvent) => {
    e.stopPropagation();
  };

  const renderIconButton = (action: GenericCardAction<TData>) => {
    const Icon = action.icon;
    const active = action.isActive?.(data) ?? false;
    return (
      <Button
        key={action.id}
        variant="ghost"
        size="icon"
        isIconOnly
        onPress={() => void action.onAction(data)}
        isDisabled={action.isDisabled?.(data)}
        aria-label={t(action.labelKey)}
        aria-pressed={action.isActive ? active : undefined}
        className="!h-7 !w-7 !min-w-7"
        data-action={action.id}
      >
        <Icon
          className={clsx(
            'h-4 w-4',
            active ? 'fill-current text-card-actionbar-icon-active' : 'text-card-actionbar-icon'
          )}
        />
      </Button>
    );
  };

  const overflowMenu = overflow.length > 0 && (
    <Menu
      aria-label={t('CARD_ACTIONS.MORE')}
      placement="bottom end"
      isOpen={menuOpen}
      onOpenChange={setMenuOpen}
      onAction={(key) => {
        const action = overflow.find((a) => a.id === key);
        if (action) void action.onAction(data);
      }}
      menuChildren={overflow.map((action) => {
        const Icon = action.icon;
        return (
          <MenuItem
            key={action.id}
            id={action.id}
            variant={action.variant === 'danger' ? 'danger' : 'default'}
            isDisabled={action.isDisabled?.(data)}
          >
            <Icon className="h-4 w-4" aria-hidden="true" />
            {t(action.labelKey)}
          </MenuItem>
        );
      })}
    >
      <Button
        variant="ghost"
        size="icon"
        isIconOnly
        aria-label={t('CARD_ACTIONS.MORE')}
        className="!h-7 !w-7 !min-w-7"
        data-action="more"
      >
        <MoreVerticalIcon className="h-4 w-4 text-card-actionbar-icon" />
      </Button>
    </Menu>
  );

  const barClass = clsx(
    'px-2 py-1.5',
    'border-t border-card-actionbar-border bg-card-actionbar',
    'transition-opacity duration-150',
    visible ? 'opacity-100' : 'opacity-0',
    'focus-within:opacity-100',
    className
  );

  // Primary layout: [left icons] [Details] [right icons + more]
  if (primary) {
    const split = Math.ceil(inline.length / 2);
    const left = inline.slice(0, split);
    const right = inline.slice(split);
    return (
      <div
        className={clsx('grid grid-cols-[1fr_auto_1fr] items-center gap-0.5', barClass)}
        data-slot="card-action-bar"
        onPointerDown={stop}
        onPointerUp={stop}
        onClick={stop}
        onMouseDown={stop}
      >
        <div className="flex items-center justify-start gap-0.5">{left.map(renderIconButton)}</div>
        <Button
          variant="ghost"
          size="sm"
          onPress={() => void primary.onAction(data)}
          isDisabled={primary.isDisabled?.(data)}
          className="!h-7 px-2.5 text-xs font-medium text-card-actionbar-icon"
          data-action={primary.id}
        >
          {t(primary.labelKey)}
        </Button>
        <div className="flex items-center justify-end gap-0.5">
          {right.map(renderIconButton)}
          {overflowMenu}
        </div>
      </div>
    );
  }

  return (
    <div
      className={clsx('flex items-center gap-0.5', barClass)}
      data-slot="card-action-bar"
      onPointerDown={stop}
      onPointerUp={stop}
      onClick={stop}
      onMouseDown={stop}
    >
      {inline.map(renderIconButton)}
      <div className="ml-auto" />
      {overflowMenu}
    </div>
  );
}

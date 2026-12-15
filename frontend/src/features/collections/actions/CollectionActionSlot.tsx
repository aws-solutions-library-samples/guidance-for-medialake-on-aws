/**
 * `CollectionActionSlot`: renders one slot of a collection's type actions.
 *
 * ## Integration points (for the detail screens)
 *
 * - Toolbar:   `<CollectionActionSlot slot="toolbar" collection={summary} />`
 * - Bulk bar:  `<CollectionActionSlot slot="bulkBar" collection={summary} selection={refKeys} />`
 * - Item menu: `<CollectionActionSlot slot="itemMenu" collection={summary} selection={[refKey]} />`
 *   renders a menu button. A screen that owns its own context menu calls
 *   `useCollectionActions(collection).actionsFor('itemMenu', [refKey])` and renders the items
 *   itself, then runs one with `run(action, 'itemMenu', [refKey])`.
 *
 * `selection` is the ref keys of the selected items. An action the caller lacks the permission
 * for, or an item action with an empty selection, is shown disabled with a reason. A started
 * run opens a drawer that follows it; a link action navigates.
 */

import { useState } from 'react';
import { clsx } from 'clsx';
import { Download, MoreHorizontal, Play, Share2, Sparkles, Upload, Zap } from 'lucide-react';
import { Button, Menu, MenuItem, Tooltip, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import type { ActionSlot, CollectionSummary, TypeAction } from '../types';
import { ActionRunStatus, type ActionRunStatusProps } from './ActionRunStatus';
import type { ResolvedAction } from './actionModel';
import { useCollectionActions } from './useCollectionActions';

const ICONS: Record<string, typeof Zap> = {
  download: Download,
  upload: Upload,
  play: Play,
  share: Share2,
  sparkles: Sparkles,
};

export interface CollectionActionSlotProps {
  slot: ActionSlot;
  collection: CollectionSummary;
  /** Ref keys of the selected items (bulk bar) or of the one item (item menu). */
  selection?: readonly string[];
  /** `buttons` is the default for the toolbar and bulk bar; the item menu defaults to `menu`. */
  layout?: 'buttons' | 'menu';
  className?: string;
}

export function CollectionActionSlot({
  slot,
  collection,
  selection = [],
  layout,
  className,
}: CollectionActionSlotProps) {
  const { t } = useI18n(['collections', 'common']);
  const { actionsFor, run, isRunning } = useCollectionActions(collection);
  const [tracked, setTracked] = useState<{
    outcome: NonNullable<ActionRunStatusProps['outcome']>;
    label: string;
  } | null>(null);

  const resolved = actionsFor(slot, selection);
  const labelOf = (action: TypeAction): string =>
    action.labelKey
      ? t(action.labelKey, { defaultValue: action.label ?? action.labelKey })
      : (action.label ?? action.id);
  const reasonOf = (entry: ResolvedAction): string | undefined =>
    entry.reason === 'permission'
      ? t('ACTION_RUN.NEEDS_PERMISSION', { permission: entry.missing })
      : entry.reason === 'selection'
        ? t('ACTION_RUN.NEEDS_SELECTION')
        : undefined;

  const start = async (entry: ResolvedAction) => {
    if (entry.isDisabled || isRunning) return;
    const label = labelOf(entry.action);
    try {
      const outcome = await run(entry.action, slot, selection);
      if (outcome.kind === 'navigated') return;
      toast.success(t('ACTION_RUN.STARTED', { action: label }));
      setTracked({ outcome, label });
    } catch (error) {
      logger.error('[CollectionActionSlot] Action run failed', {
        collectionId: collection.id,
        actionId: entry.action.id,
        error,
      });
      toast.error(t('ACTION_RUN.FAILED', { action: label }));
    }
  };

  if (resolved.length === 0) return null;

  const asMenu = (layout ?? (slot === 'itemMenu' ? 'menu' : 'buttons')) === 'menu';

  return (
    <>
      {asMenu ? (
        <Menu
          placement="bottom end"
          aria-label={t('ACTION_RUN.MENU_LABEL')}
          onAction={(key) => {
            const entry = resolved.find((r) => r.action.id === key);
            if (entry) void start(entry);
          }}
          menuChildren={resolved.map((entry) => (
            <MenuItem
              key={entry.action.id}
              id={entry.action.id}
              textValue={labelOf(entry.action)}
              isDisabled={entry.isDisabled}
            >
              <span className="flex flex-col">
                <span>{labelOf(entry.action)}</span>
                {entry.isDisabled && (
                  <span className="text-xs text-[var(--color-text-secondary)]">
                    {reasonOf(entry)}
                  </span>
                )}
              </span>
            </MenuItem>
          ))}
        >
          <Button
            variant="ghost"
            size="icon"
            isIconOnly
            aria-label={t('ACTION_RUN.MENU_LABEL')}
            data-testid={`collection-actions-${slot}`}
          >
            <MoreHorizontal className="h-4 w-4" aria-hidden="true" />
          </Button>
        </Menu>
      ) : (
        <div
          className={clsx('flex flex-wrap items-center gap-2', className)}
          role="group"
          aria-label={t('ACTION_RUN.GROUP_LABEL')}
          data-testid={`collection-actions-${slot}`}
        >
          {resolved.map((entry) => (
            <ActionButton
              key={entry.action.id}
              entry={entry}
              label={labelOf(entry.action)}
              reason={reasonOf(entry)}
              isPending={isRunning}
              onRun={() => void start(entry)}
            />
          ))}
        </div>
      )}
      <ActionRunStatus
        outcome={tracked?.outcome ?? null}
        label={tracked?.label ?? ''}
        onClose={() => setTracked(null)}
      />
    </>
  );
}

interface ActionButtonProps {
  entry: ResolvedAction;
  label: string;
  reason?: string;
  isPending: boolean;
  onRun: () => void;
}

/**
 * A disabled action stays focusable (`aria-disabled`, not `isDisabled`) so its reason is
 * reachable by keyboard and screen reader through the tooltip.
 */
function ActionButton({ entry, label, reason, isPending, onRun }: ActionButtonProps) {
  const Icon = (entry.action.icon && ICONS[entry.action.icon]) || Zap;
  const button = (
    <Button
      variant="outline"
      size="sm"
      aria-disabled={entry.isDisabled || undefined}
      isPending={isPending}
      className={clsx(entry.isDisabled && 'opacity-50 cursor-not-allowed')}
      onPress={onRun}
      data-testid={`collection-action-${entry.action.id}`}
    >
      <Icon className="h-4 w-4" aria-hidden="true" />
      {label}
    </Button>
  );
  return entry.isDisabled && reason ? <Tooltip content={reason}>{button}</Tooltip> : button;
}

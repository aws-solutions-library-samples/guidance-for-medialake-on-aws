/**
 * The action-slot editor of a collection type: for each of the three slots (toolbar, item
 * menu, bulk bar) add, reorder and remove actions. An action has a label, an optional icon,
 * the capability the caller needs, and a target: run a pipeline (picked from the pipelines
 * API, on the whole collection or on the selection) or open an in-app route. A slot holds at
 * most ten actions, as the API enforces.
 */

import { ArrowDown, ArrowUp, Plus, Trash2 } from 'lucide-react';
import { Button, Input, Select, SelectItem } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { usePipelines } from '@/features/pipelines/api';
import { ACTION_SLOTS, MAX_ACTIONS_PER_SLOT, type ActionSlot } from '../../types';
import {
  moveRow,
  newActionDraft,
  slotIsFull,
  type ActionDraft,
  type ActionDrafts,
  type ActionProblem,
} from './model';

export interface ActionSlotsEditorProps {
  value: ActionDrafts;
  onChange: (value: ActionDrafts) => void;
  problems: ActionProblem[];
  isDisabled?: boolean;
}

export function ActionSlotsEditor({
  value,
  onChange,
  problems,
  isDisabled = false,
}: ActionSlotsEditorProps) {
  const { t } = useI18n('collections');
  const pipelines = usePipelines({ pageSize: 100 });
  const pipelineItems = (pipelines.data ?? []).map((p) => ({ id: p.pipelineId, label: p.name }));

  const setSlot = (slot: ActionSlot, rows: ActionDraft[]) => onChange({ ...value, [slot]: rows });

  return (
    <div className="space-y-4" data-testid="action-slots-editor">
      {ACTION_SLOTS.map((slot) => {
        const rows = value[slot];
        const slotLabel = t(`TYPES_ADMIN.ACTIONS.SLOTS.${slot.toUpperCase()}`);
        return (
          <fieldset
            key={slot}
            className="space-y-3 rounded-lg border border-border p-3"
            data-testid={`action-slot-${slot}`}
          >
            <legend className="px-1 text-sm font-medium text-text">
              {slotLabel}{' '}
              <span className="text-xs font-normal text-text-secondary">
                {t('TYPES_ADMIN.ACTIONS.COUNT', { count: rows.length, max: MAX_ACTIONS_PER_SLOT })}
              </span>
            </legend>
            {rows.length === 0 && (
              <p className="text-xs text-text-secondary">{t('TYPES_ADMIN.ACTIONS.EMPTY')}</p>
            )}
            <ul className="space-y-3">
              {rows.map((row, index) => (
                <ActionRow
                  key={row.rowId}
                  slot={slot}
                  row={row}
                  index={index}
                  isFirst={index === 0}
                  isLast={index === rows.length - 1}
                  problems={problems.filter((p) => p.rowId === row.rowId)}
                  pipelineItems={pipelineItems}
                  isDisabled={isDisabled}
                  onChange={(next) =>
                    setSlot(
                      slot,
                      rows.map((r) => (r.rowId === row.rowId ? next : r))
                    )
                  }
                  onMove={(delta) => setSlot(slot, moveRow(rows, index, delta))}
                  onRemove={() =>
                    setSlot(
                      slot,
                      rows.filter((r) => r.rowId !== row.rowId)
                    )
                  }
                />
              ))}
            </ul>
            <Button
              variant="secondary"
              size="sm"
              isDisabled={isDisabled || slotIsFull(rows)}
              onPress={() => setSlot(slot, [...rows, newActionDraft()])}
              data-testid={`action-add-${slot}`}
            >
              <Plus className="mr-1 h-4 w-4" aria-hidden="true" />
              {t('TYPES_ADMIN.ACTIONS.ADD', { slot: slotLabel })}
            </Button>
            {slotIsFull(rows) && (
              <p className="text-xs text-text-secondary" data-testid={`action-limit-${slot}`}>
                {t('TYPES_ADMIN.ACTIONS.LIMIT', { max: MAX_ACTIONS_PER_SLOT })}
              </p>
            )}
          </fieldset>
        );
      })}
    </div>
  );
}

interface ActionRowProps {
  slot: ActionSlot;
  row: ActionDraft;
  index: number;
  isFirst: boolean;
  isLast: boolean;
  problems: ActionProblem[];
  pipelineItems: { id: string; label: string }[];
  isDisabled: boolean;
  onChange: (row: ActionDraft) => void;
  onMove: (delta: -1 | 1) => void;
  onRemove: () => void;
}

function ActionRow({
  slot,
  row,
  index,
  isFirst,
  isLast,
  problems,
  pipelineItems,
  isDisabled,
  onChange,
  onMove,
  onRemove,
}: ActionRowProps) {
  const { t } = useI18n('collections');
  const has = (field: ActionProblem['field']) => problems.some((p) => p.field === field);
  const patch = (changes: Partial<ActionDraft>) => onChange({ ...row, ...changes });
  const name = row.label.trim() || row.id.trim() || String(index + 1);
  const errorText = (field: ActionProblem['field'], key: string) =>
    has(field) ? (
      <p role="alert" className="mt-1 text-xs text-[var(--tier-danger-ink)]">
        {t(`TYPES_ADMIN.ACTIONS.ERRORS.${key}`)}
      </p>
    ) : null;

  return (
    <li className="space-y-2 rounded-md border border-border p-2" data-testid="action-row">
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        <div>
          <Input
            label={t('TYPES_ADMIN.ACTIONS.ID')}
            value={row.id}
            onChange={(id) => patch({ id })}
            isInvalid={has('id') || has('id_duplicate')}
            isDisabled={isDisabled}
            data-testid="action-id"
          />
          {errorText('id', 'ID')}
          {errorText('id_duplicate', 'ID_DUPLICATE')}
        </div>
        <div>
          <Input
            label={t('TYPES_ADMIN.ACTIONS.LABEL')}
            value={row.label}
            onChange={(label) => patch({ label })}
            isInvalid={has('label')}
            isDisabled={isDisabled}
            maxLength={100}
            data-testid="action-label"
          />
          {errorText('label', 'LABEL')}
        </div>
        <div>
          <Input
            label={t('TYPES_ADMIN.ACTIONS.ICON')}
            value={row.icon}
            onChange={(icon) => patch({ icon })}
            isInvalid={has('icon')}
            isDisabled={isDisabled}
            data-testid="action-icon"
          />
          {errorText('icon', 'ICON')}
        </div>
        <div>
          <Input
            label={t('TYPES_ADMIN.ACTIONS.REQUIRES')}
            value={row.requires}
            onChange={(requires) => patch({ requires })}
            isInvalid={has('requires')}
            isDisabled={isDisabled}
            data-testid="action-requires"
          />
          {errorText('requires', 'REQUIRES')}
        </div>
        <Select
          label={t('TYPES_ADMIN.ACTIONS.TARGET')}
          items={[
            { id: 'pipeline', label: t('TYPES_ADMIN.ACTIONS.TARGET_PIPELINE') },
            { id: 'link', label: t('TYPES_ADMIN.ACTIONS.TARGET_LINK') },
          ]}
          selectedKey={row.targetKind}
          onSelectionChange={(key) =>
            key && patch({ targetKind: key as ActionDraft['targetKind'] })
          }
          isDisabled={isDisabled}
          data-testid="action-target-kind"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        {row.targetKind === 'pipeline' ? (
          <>
            <div>
              <Select
                label={t('TYPES_ADMIN.ACTIONS.PIPELINE')}
                items={pipelineItems}
                selectedKey={row.pipelineId || null}
                onSelectionChange={(key) => patch({ pipelineId: key ?? '' })}
                placeholder={t('TYPES_ADMIN.ACTIONS.PIPELINE_PLACEHOLDER')}
                isDisabled={isDisabled}
                data-testid="action-pipeline"
              >
                {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
              </Select>
              {errorText('pipeline', 'PIPELINE')}
            </div>
            <Select
              label={t('TYPES_ADMIN.ACTIONS.INPUT')}
              items={[
                { id: 'collection', label: t('TYPES_ADMIN.ACTIONS.INPUT_COLLECTION') },
                { id: 'items', label: t('TYPES_ADMIN.ACTIONS.INPUT_SELECTION') },
              ]}
              selectedKey={row.input}
              onSelectionChange={(key) => key && patch({ input: key as ActionDraft['input'] })}
              isDisabled={isDisabled}
              data-testid="action-input"
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
          </>
        ) : (
          <div>
            <Input
              label={t('TYPES_ADMIN.ACTIONS.ROUTE')}
              value={row.route}
              onChange={(route) => patch({ route })}
              isInvalid={has('route')}
              isDisabled={isDisabled}
              placeholder="/collections/all"
              data-testid="action-route"
            />
            {errorText('route', 'ROUTE')}
          </div>
        )}
      </div>
      <div className="flex gap-1">
        <Button
          variant="ghost"
          size="sm"
          isDisabled={isDisabled || isFirst}
          aria-label={t('TYPES_ADMIN.ACTIONS.MOVE_UP', { name, slot })}
          onPress={() => onMove(-1)}
          data-testid="action-up"
        >
          <ArrowUp className="h-4 w-4" aria-hidden="true" />
        </Button>
        <Button
          variant="ghost"
          size="sm"
          isDisabled={isDisabled || isLast}
          aria-label={t('TYPES_ADMIN.ACTIONS.MOVE_DOWN', { name, slot })}
          onPress={() => onMove(1)}
          data-testid="action-down"
        >
          <ArrowDown className="h-4 w-4" aria-hidden="true" />
        </Button>
        <Button
          variant="ghost"
          size="sm"
          isDisabled={isDisabled}
          aria-label={t('TYPES_ADMIN.ACTIONS.REMOVE', { name, slot })}
          onPress={onRemove}
          data-testid="action-remove"
        >
          <Trash2 className="h-4 w-4" aria-hidden="true" />
        </Button>
      </div>
    </li>
  );
}

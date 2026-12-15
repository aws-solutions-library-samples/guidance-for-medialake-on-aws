/**
 * RulesPanel: the rules of one collection, each with its state, and the editor.
 *
 * Every rule shows its state (pending, backfilling, ready, failed), the time and count of its
 * last backfill, and what went wrong when it failed. A failed rule offers Retry and any other
 * rule "Sync now" (both run a new backfill). Editing a rule's document registers a new version
 * and backfills again. Delete asks whether to keep the rule's items or remove them.
 *
 * The state rows stay current through the collection's realtime channel (the detail route
 * mounts it) and a short poll while a rule is still working.
 */

import { useState } from 'react';
import { Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Spinner, toast } from '@/shared/components/ui/primitives';
import { formatDateTime } from '@/shared/utils/format';
import { useBackfillRule, useCollectionRules } from '../api';
import type { CollectionRule } from '../types';
import { MAX_RULES_PER_COLLECTION } from './document';
import { DeleteRuleDialog } from './DeleteRuleDialog';
import { RuleEditor } from './RuleEditor';
import { RuleStateBadge } from './RuleStateBadge';

export interface RulesPanelProps {
  collectionId: string;
  /** The caller may create, change and delete rules (`collections.rules:write`). */
  canEdit?: boolean;
}

type Mode = { kind: 'list' } | { kind: 'create' } | { kind: 'edit'; rule: CollectionRule };

export function RulesPanel({ collectionId, canEdit = true }: RulesPanelProps) {
  const { t } = useI18n(['collections', 'common']);
  const { data: rules, isLoading, isError } = useCollectionRules(collectionId);
  const backfill = useBackfillRule();
  const [mode, setMode] = useState<Mode>({ kind: 'list' });
  const [toDelete, setToDelete] = useState<CollectionRule | null>(null);

  if (mode.kind !== 'list') {
    return (
      <RuleEditor
        collectionId={collectionId}
        rule={mode.kind === 'edit' ? mode.rule : undefined}
        onDone={() => setMode({ kind: 'list' })}
        onCancel={() => setMode({ kind: 'list' })}
      />
    );
  }

  const atLimit = (rules?.length ?? 0) >= MAX_RULES_PER_COLLECTION;

  const sync = (ruleId: string) =>
    backfill.mutate(
      { collectionId, ruleId },
      { onError: () => toast.error(t('SMART.EVALUATE_ERROR')) }
    );

  return (
    <div className="space-y-3" data-testid="rules-panel">
      <div className="flex items-center justify-between gap-3">
        <p className="text-sm text-[var(--color-text-secondary)]">
          {t('RULES.COUNT', { count: rules?.length ?? 0, max: MAX_RULES_PER_COLLECTION })}
        </p>
        {canEdit && (
          <Button
            variant="primary"
            size="sm"
            onPress={() => setMode({ kind: 'create' })}
            isDisabled={atLimit}
            data-testid="rule-new"
          >
            <Plus className="mr-1 h-4 w-4" />
            {t('RULES.NEW')}
          </Button>
        )}
      </div>
      {atLimit && canEdit && (
        <p className="text-xs text-[var(--color-text-secondary)]" data-testid="rule-limit-note">
          {t('RULES.LIMIT_REACHED', { max: MAX_RULES_PER_COLLECTION })}
        </p>
      )}

      {isLoading ? (
        <div className="flex justify-center py-6">
          <Spinner />
        </div>
      ) : isError ? (
        <p role="alert" className="py-4 text-sm text-[var(--color-danger)]">
          {t('RULES.LOAD_ERROR')}
        </p>
      ) : !rules || rules.length === 0 ? (
        <p className="py-4 text-sm text-[var(--color-text-secondary)]">{t('SMART.NO_RULES')}</p>
      ) : (
        <ul className="divide-y divide-[var(--color-border)]">
          {rules.map((rule) => {
            const working = rule.state === 'backfilling' || rule.state === 'pending';
            const deleting = rule.state === 'deleting';
            const last = rule.lastBackfill;
            return (
              <li key={rule.ruleId} className="space-y-1 py-3" data-testid="rule-row">
                <div className="flex items-center justify-between gap-3">
                  <div className="flex min-w-0 items-center gap-2">
                    <p className="truncate text-sm font-medium text-[var(--color-text)]">
                      {rule.name || t('RULES.UNNAMED')}
                    </p>
                    <RuleStateBadge state={rule.state} />
                  </div>
                  {canEdit && (
                    <div className="flex shrink-0 items-center gap-1">
                      <Button
                        variant="ghost"
                        size="sm"
                        onPress={() => sync(rule.ruleId)}
                        isDisabled={
                          deleting || working || backfill.isPending || !!rule.failureReason
                        }
                        data-testid="rule-sync"
                      >
                        <RefreshCw className="mr-1 h-4 w-4" />
                        {rule.state === 'failed' ? t('RULES.RETRY') : t('SMART.SYNC_NOW')}
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        onPress={() => setMode({ kind: 'edit', rule })}
                        isDisabled={deleting}
                        aria-label={t('RULES.EDIT_RULE', { name: rule.name })}
                        data-testid="rule-edit"
                      >
                        <Pencil className="h-4 w-4" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        onPress={() => setToDelete(rule)}
                        isDisabled={deleting}
                        aria-label={t('SMART.REMOVE_RULE')}
                        data-testid="rule-remove"
                      >
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  )}
                </div>
                <p className="text-xs text-[var(--color-text-secondary)]" data-testid="rule-meta">
                  {last && last.completedAt
                    ? t('RULES.LAST_BACKFILL', {
                        when: formatDateTime(last.completedAt),
                        count: last.hitCount ?? 0,
                      })
                    : t('RULES.NEVER_BACKFILLED')}
                  {rule.progress && (working || deleting)
                    ? ` · ${t('RULES.PROGRESS', { count: rule.progress.processed })}`
                    : ''}
                </p>
                {rule.state === 'failed' && (
                  <p
                    role="alert"
                    className="text-xs text-[var(--color-danger)]"
                    data-testid="rule-error"
                  >
                    {rule.failureReason === 'FIELD_REMOVED'
                      ? t('RULES.FIELD_REMOVED', { fields: (rule.failedFields ?? []).join(', ') })
                      : rule.failureReason
                        ? t('RULES.RULE_INVALID')
                        : rule.error
                          ? t('RULES.FAILED_WITH', { reason: rule.error })
                          : t('RULES.FAILED')}
                  </p>
                )}
              </li>
            );
          })}
        </ul>
      )}

      <DeleteRuleDialog
        collectionId={collectionId}
        rule={toDelete}
        onClose={() => setToDelete(null)}
      />
    </div>
  );
}

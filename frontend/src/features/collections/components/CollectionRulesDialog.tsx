/**
 * CollectionRulesDialog — the smart-collection rule builder.
 *
 * Three behaviours here are not cosmetic:
 *
 * 1. **Preview before saving.** `POST /rules/preview` never touches membership, so
 *    a user can see what a predicate would match before committing to it.
 * 2. **`evaluated: false` is surfaced, not hidden.** When the search backend
 *    cannot be reached the API reports "not evaluated" instead of an empty match
 *    set — because an empty set would read as "nothing matches any more" and, on
 *    evaluation, remove every rule-added asset. Showing 0 matches in that case
 *    would be a lie that invites the user to save a rule that empties their
 *    collection, so the dialog says the check could not run.
 * 3. **Deleting a rule keeps its assets.** Detaching a predicate does not retract
 *    what it already added; the copy says so, because the opposite is assumed.
 */

import { useState } from 'react';
import { Eye, Play, Plus, Trash2 } from 'lucide-react';
import {
  Button,
  Dialog,
  Input,
  Select,
  SelectItem,
  Spinner,
  toast,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import {
  useCollectionRules,
  useCreateCollectionRule,
  useDeleteCollectionRule,
  useEvaluateCollectionRules,
  usePreviewCollectionRule,
  type RuleCondition,
  type RuleOperator,
  type RulePreviewResult,
} from '../api';

export interface CollectionRulesDialogProps {
  isOpen: boolean;
  onClose: () => void;
  collectionId: string | null;
  collectionName?: string;
  /** Manual collections have no rules; the dialog explains rather than pretends. */
  membershipType?: 'manual' | 'dynamic' | 'hybrid';
}

/** Operators the backend translates. `exists` takes no value. */
const OPERATORS: RuleOperator[] = [
  'equals',
  'not_equals',
  'contains',
  'in',
  'not_in',
  'gt',
  'gte',
  'lt',
  'lte',
  'exists',
];

export function CollectionRulesDialog({
  isOpen,
  onClose,
  collectionId,
  collectionName,
  membershipType = 'manual',
}: CollectionRulesDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const { data: rules, isLoading } = useCollectionRules(isOpen ? collectionId : null);
  const createRule = useCreateCollectionRule();
  const deleteRule = useDeleteCollectionRule();
  const previewRule = usePreviewCollectionRule();
  const evaluateRules = useEvaluateCollectionRules();

  const [ruleName, setRuleName] = useState('');
  const [field, setField] = useState('asset_type');
  const [operator, setOperator] = useState<RuleOperator>('equals');
  const [value, setValue] = useState('');
  const [preview, setPreview] = useState<RulePreviewResult | null>(null);

  const supportsRules = membershipType === 'dynamic' || membershipType === 'hybrid';
  const needsValue = operator !== 'exists';
  const isValid =
    ruleName.trim().length > 0 &&
    field.trim().length > 0 &&
    (!needsValue || value.trim().length > 0);

  const conditions = (): RuleCondition[] => [
    {
      field: field.trim(),
      operator,
      ...(needsValue
        ? {
            value:
              operator === 'in' || operator === 'not_in'
                ? value.split(',').map((v) => v.trim())
                : value.trim(),
          }
        : {}),
    },
  ];

  const handlePreview = () => {
    if (!collectionId || !isValid) return;
    setPreview(null);
    previewRule.mutate(
      { collectionId, ruleType: 'metadata', conditions: conditions() },
      {
        onSuccess: setPreview,
        onError: () => toast.error(t('SMART.PREVIEW_ERROR')),
      }
    );
  };

  const handleCreate = () => {
    if (!collectionId || !isValid) return;
    createRule.mutate(
      {
        collectionId,
        name: ruleName.trim(),
        ruleType: 'metadata',
        conditions: conditions(),
        logicalOperator: 'AND',
        isActive: true,
      },
      {
        onSuccess: () => {
          toast.success(t('SMART.RULE_ADDED'));
          setRuleName('');
          setValue('');
          setPreview(null);
        },
        onError: () => toast.error(t('SMART.RULE_ERROR')),
      }
    );
  };

  const handleEvaluate = () => {
    if (!collectionId) return;
    evaluateRules.mutate(
      { collectionId },
      {
        onSuccess: (r) => {
          if (!r.evaluated) {
            // Same reasoning as preview: not-evaluated is not "no matches".
            toast.warning(t('SMART.NOT_EVALUATED'));
            return;
          }
          toast.success(t('SMART.EVALUATED', { added: r.added, removed: r.removed }));
        },
        onError: () => toast.error(t('SMART.EVALUATE_ERROR')),
      }
    );
  };

  // i18n keys are SCREAMING_SNAKE_CASE by convention; the API values are lowercase.
  const operatorOptions = OPERATORS.map((op) => ({
    id: op,
    label: t(`SMART.OPERATOR.${op.toUpperCase()}`),
  }));

  // One title for both the visible heading and the dialog's accessible name — see
  // CollectionFormDialog for why a heading inside the dialog does not name it.
  const title = collectionName
    ? t('SMART.TITLE_NAMED', { name: collectionName })
    : t('SMART.RULES');

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={title}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>

      {!supportsRules ? (
        <p className="py-6 text-sm text-[var(--color-text-secondary)]">{t('SMART.MANUAL_ONLY')}</p>
      ) : (
        <>
          {/* Builder */}
          <div className="mt-4 space-y-3 rounded-md border border-[var(--color-border)] p-3">
            <Input
              label={t('SMART.RULE_NAME')}
              value={ruleName}
              onChange={setRuleName}
              placeholder={t('SMART.RULE_NAME_PLACEHOLDER')}
              data-testid="rule-name"
            />

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <Input
                label={t('SMART.FIELD')}
                value={field}
                onChange={setField}
                placeholder="asset_type"
                data-testid="rule-field"
              />
              <Select
                label={t('SMART.OPERATOR_LABEL')}
                selectedKey={operator}
                onSelectionChange={(k) => k && setOperator(k as RuleOperator)}
                items={operatorOptions}
                data-testid="rule-operator"
              >
                {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
              </Select>
              <Input
                label={t('SMART.VALUE')}
                value={value}
                onChange={setValue}
                isDisabled={!needsValue}
                placeholder={
                  operator === 'in' || operator === 'not_in'
                    ? t('SMART.VALUE_LIST_PLACEHOLDER')
                    : t('SMART.VALUE_PLACEHOLDER')
                }
                data-testid="rule-value"
              />
            </div>

            {/* Preview result, including the not-evaluated case. */}
            {preview && (
              <div
                className="rounded-md bg-[var(--color-surface-secondary)] p-3 text-sm"
                data-testid="rule-preview-result"
              >
                {preview.evaluated ? (
                  <>
                    <p className="text-[var(--color-text)]">
                      {t('SMART.PREVIEW_MATCHES', { count: preview.totalMatches })}
                    </p>
                    {preview.sample.length > 0 && (
                      <p className="mt-1 break-words text-xs text-[var(--color-text-secondary)]">
                        {preview.sample.slice(0, 8).join(', ')}
                        {preview.totalMatches > 8 ? ' …' : ''}
                      </p>
                    )}
                    {preview.excludedCount > 0 && (
                      <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
                        {t('SMART.PREVIEW_EXCLUDED', { count: preview.excludedCount })}
                      </p>
                    )}
                  </>
                ) : (
                  <p className="text-[var(--color-warning)]">{t('SMART.NOT_EVALUATED')}</p>
                )}
              </div>
            )}

            <div className="flex justify-end gap-2">
              <Button
                variant="secondary"
                size="sm"
                onPress={handlePreview}
                isDisabled={!isValid || previewRule.isPending}
                isPending={previewRule.isPending}
                data-testid="rule-preview"
              >
                <Eye className="mr-1 h-4 w-4" />
                {t('SMART.PREVIEW')}
              </Button>
              <Button
                variant="primary"
                size="sm"
                onPress={handleCreate}
                isDisabled={!isValid || createRule.isPending}
                isPending={createRule.isPending}
                data-testid="rule-add"
              >
                <Plus className="mr-1 h-4 w-4" />
                {t('SMART.ADD_RULE')}
              </Button>
            </div>
          </div>

          {/* Existing rules */}
          <div className="mt-4">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-medium text-[var(--color-text)]">
                {t('SMART.CURRENT_RULES')}
              </h3>
              <Button
                variant="secondary"
                size="sm"
                onPress={handleEvaluate}
                isDisabled={evaluateRules.isPending || !rules || rules.length === 0}
                isPending={evaluateRules.isPending}
                data-testid="rules-evaluate"
              >
                <Play className="mr-1 h-4 w-4" />
                {t('SMART.EVALUATE_NOW')}
              </Button>
            </div>

            {isLoading ? (
              <div className="flex justify-center py-6">
                <Spinner />
              </div>
            ) : !rules || rules.length === 0 ? (
              <p className="py-4 text-sm text-[var(--color-text-secondary)]">
                {t('SMART.NO_RULES')}
              </p>
            ) : (
              <ul className="mt-2 divide-y divide-[var(--color-border)]">
                {rules.map((r) => (
                  <li
                    key={r.ruleId}
                    className="flex items-center justify-between gap-3 py-2"
                    data-testid="rule-row"
                  >
                    <div className="min-w-0">
                      <p className="truncate text-sm text-[var(--color-text)]">{r.name}</p>
                      <p className="break-words text-xs text-[var(--color-text-secondary)]">
                        {r.conditions
                          .map((c) => `${c.field} ${c.operator} ${String(c.value ?? '')}`.trim())
                          .join(` ${r.logicalOperator} `)}
                      </p>
                      <p className="text-xs text-[var(--color-text-secondary)]">
                        {t('SMART.MATCH_COUNT', { count: r.matchCount })}
                        {r.lastEvaluatedAt
                          ? ` · ${t('SMART.LAST_EVALUATED', { date: r.lastEvaluatedAt })}`
                          : ` · ${t('SMART.NEVER_EVALUATED')}`}
                      </p>
                    </div>
                    <Button
                      variant="ghost"
                      size="sm"
                      onPress={() =>
                        collectionId &&
                        deleteRule.mutate(
                          { collectionId, ruleId: r.ruleId },
                          {
                            onSuccess: () => toast.success(t('SMART.RULE_REMOVED')),
                            onError: () => toast.error(t('SMART.RULE_REMOVE_ERROR')),
                          }
                        )
                      }
                      isDisabled={deleteRule.isPending}
                      aria-label={t('SMART.REMOVE_RULE')}
                      data-testid="rule-remove"
                    >
                      <Trash2 className="h-4 w-4" />
                    </Button>
                  </li>
                ))}
              </ul>
            )}

            {/* Detaching a rule does not retract what it added. */}
            <p className="mt-3 text-xs text-[var(--color-text-secondary)]">
              {t('SMART.DELETE_KEEPS_ASSETS')}
            </p>
          </div>
        </>
      )}

      <div className="flex justify-end pt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CLOSE')}
        </Button>
      </div>
    </Dialog>
  );
}

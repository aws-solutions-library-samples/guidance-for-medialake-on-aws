/**
 * DeleteRuleDialog: deleting a rule asks what happens to the items it added.
 *
 * `keep` turns them into manual items of the collection; `remove` takes them out (items that
 * were also added by hand, or by another rule, stay). The delete runs as a background job, so
 * the rule shows as "being deleted" until it finishes.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Dialog, Radio, RadioGroup, toast } from '@/shared/components/ui/primitives';
import { useDeleteRule } from '../api';
import type { CollectionRule, DeleteRuleItems } from '../types';

export interface DeleteRuleDialogProps {
  collectionId: string;
  rule: CollectionRule | null;
  onClose: () => void;
}

export function DeleteRuleDialog({ collectionId, rule, onClose }: DeleteRuleDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const deleteRule = useDeleteRule();
  const [items, setItems] = useState<DeleteRuleItems>('keep');

  const confirm = () => {
    if (!rule) return;
    deleteRule.mutate(
      { collectionId, ruleId: rule.ruleId, items },
      {
        onSuccess: () => {
          toast.success(t('RULES.DELETE.STARTED'));
          onClose();
        },
        onError: () => toast.error(t('SMART.RULE_REMOVE_ERROR')),
      }
    );
  };

  const title = t('RULES.DELETE.TITLE', { name: rule?.name ?? '' });

  return (
    <Dialog isOpen={rule !== null} onClose={onClose} size="md" aria-label={title}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>
      <p className="mt-2 text-sm text-[var(--color-text-secondary)]">{t('RULES.DELETE.INTRO')}</p>
      <RadioGroup
        aria-label={t('RULES.DELETE.CHOICE')}
        value={items}
        onChange={(v) => setItems(v as DeleteRuleItems)}
        className="mt-4"
      >
        <Radio value="keep" data-testid="rule-delete-keep">
          <span>
            <span className="block font-medium">{t('RULES.DELETE.KEEP')}</span>
            <span className="block text-xs text-[var(--color-text-secondary)]">
              {t('RULES.DELETE.KEEP_HINT')}
            </span>
          </span>
        </Radio>
        <Radio value="remove" data-testid="rule-delete-remove">
          <span>
            <span className="block font-medium">{t('RULES.DELETE.REMOVE')}</span>
            <span className="block text-xs text-[var(--color-text-secondary)]">
              {t('RULES.DELETE.REMOVE_HINT')}
            </span>
          </span>
        </Radio>
      </RadioGroup>
      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="danger"
          onPress={confirm}
          isPending={deleteRule.isPending}
          data-testid="rule-delete-confirm"
        >
          {t('common:ACTIONS.DELETE')}
        </Button>
      </div>
    </Dialog>
  );
}

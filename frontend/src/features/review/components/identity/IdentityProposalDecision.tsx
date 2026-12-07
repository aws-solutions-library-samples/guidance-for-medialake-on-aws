/**
 * IdentityProposalDecision — the decision form of one identity proposal.
 *
 * Offers exactly the decisions the item's `allowedDecisions` lists (computed by the server
 * from the row shape), so it never offers one the API refuses. A `name.variant` merge asks
 * which person survives, `bind_to` asks for the person, `choose` picks one of the listed
 * persons. The entities domain applies the decision after the review closes; an apply
 * failure comes back as a retry item carrying `applyError`.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button, Input, Select, SelectItem, toast } from '@/shared/components/ui/primitives';
import { useDecideIdentityProposal } from '../../api';
import type {
  IdentityProposalDecisionInput,
  IdentityProposalDecisionVerb,
  IdentityProposalPayload,
} from '../../types/review';
import {
  proposalDecisionBlocker,
  proposalDecisionLabelKey,
  proposalPersons,
} from '../../utils/identity-logic';

type Option = { id: string; label: string };

export function IdentityProposalDecision({
  reviewId,
  payload,
  onDecided,
}: {
  reviewId: string;
  payload: IdentityProposalPayload;
  onDecided?: () => void;
}) {
  const { t } = useI18n('review');
  const decide = useDecideIdentityProposal(reviewId);
  const [decision, setDecision] = useState<IdentityProposalDecisionVerb | null>(null);
  const [personId, setPersonId] = useState<string>('');
  const [targetId, setTargetId] = useState<string>('');

  const persons: Option[] = proposalPersons(payload).map((subject) => ({
    id: subject.entityId ?? '',
    label: subject.name ? `${subject.name} (${subject.entityId})` : (subject.entityId ?? ''),
  }));
  const needsPerson =
    decision === 'choose' || (decision === 'merge' && payload.proposalKind === 'name.variant');

  const input: IdentityProposalDecisionInput | null = decision
    ? {
        decision,
        survivorId: decision === 'merge' ? personId || null : null,
        chosenEntityId: decision === 'choose' ? personId || null : null,
        targetEntityId: decision === 'bind_to' ? targetId || null : null,
      }
    : null;
  const blocker = input ? proposalDecisionBlocker(payload, input) : null;

  const submit = () => {
    if (!input || blocker) return;
    decide.mutate(input, {
      onSuccess: () => {
        toast.success(t('IDENTITY_QUEUE.DECIDED'));
        onDecided?.();
      },
      onError: (error) => {
        // The server's message is English; the reviewer sees the translated fallback.
        logger.warn('Identity proposal decision failed', { error: error.message });
        toast.error(t('IDENTITY_QUEUE.DECIDE_FAILED'));
      },
    });
  };

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2" role="group" aria-label={t('IDENTITY_QUEUE.DECIDE')}>
        {payload.allowedDecisions.map((verb) => (
          <Button
            key={verb}
            size="sm"
            variant={decision === verb ? 'primary' : 'outline'}
            aria-pressed={decision === verb}
            onPress={() => {
              setDecision(verb);
              setPersonId('');
            }}
          >
            {t(proposalDecisionLabelKey(verb))}
          </Button>
        ))}
      </div>

      {needsPerson ? (
        <div className="max-w-sm">
          <Select<Option>
            label={
              decision === 'merge'
                ? t('IDENTITY_QUEUE.SURVIVOR_LABEL')
                : t('IDENTITY_QUEUE.CHOOSE_LABEL')
            }
            items={persons}
            selectedKey={personId || null}
            onSelectionChange={(key) => setPersonId(String(key ?? ''))}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        </div>
      ) : null}

      {decision === 'bind_to' ? (
        <div className="max-w-sm">
          <Input
            label={t('IDENTITY_QUEUE.BIND_TARGET_LABEL')}
            value={targetId}
            onChange={setTargetId}
            placeholder={t('IDENTITY_QUEUE.BIND_TARGET_PLACEHOLDER')}
          />
        </div>
      ) : null}

      {decision ? (
        <div className="flex items-center gap-3">
          <Button
            size="sm"
            variant="primary"
            isDisabled={Boolean(blocker) || decide.isPending}
            onPress={submit}
          >
            {t('IDENTITY_QUEUE.SUBMIT')}
          </Button>
          {blocker ? <span className="text-xs text-text-secondary">{t(blocker)}</span> : null}
        </div>
      ) : null}
    </div>
  );
}

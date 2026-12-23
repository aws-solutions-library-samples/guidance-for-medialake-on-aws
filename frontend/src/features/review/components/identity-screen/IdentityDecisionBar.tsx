/**
 * IdentityDecisionBar — the decisions of one identity question, in one horizontal bar.
 *
 * Offers exactly the decisions the item's `allowedDecisions` lists (computed by the
 * server from the row shape), each with its own key. Deciding takes two steps on purpose:
 * a key or a click picks the decision, Enter sends it. A decision here changes person
 * records, so one stray key press must not be able to merge two people.
 *
 * A decision that needs one more answer (which person survives a name-variant merge,
 * which listed person is chosen, which person a cluster is bound to) asks for it in the
 * strip that opens above the buttons.
 */

import { useEffect, useState, type FormEvent } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { usePermission } from '@/authorization';
import { useEntities, useEntity } from '@/features/entities/api';
import {
  Badge,
  Button,
  ComboBox,
  ComboBoxItem,
  Input,
  Kbd,
  Surface,
  toast,
} from '@/shared/components/ui/primitives';
import { useDecideIdentityProposal } from '../../api';
import type {
  IdentityProposalDecisionInput,
  IdentityProposalDecisionVerb,
  IdentityProposalPayload,
  Review,
} from '../../types/review';
import { isTerminalStatus } from '../../utils/decision-logic';
import {
  proposalDecisionBlocker,
  proposalDecisionLabelKey,
  proposalKindLabelKey,
  proposalPersons,
} from '../../utils/identity-logic';
import {
  DECISION_KEYS,
  NEXT_KEY,
  PREVIOUS_KEY,
  decisionDetailOf,
  decisionForKey,
  keyBelongsElsewhere,
} from '../../utils/identity-screen';

/** Shortest search text the person picker sends. */
const MIN_PERSON_QUERY = 2;

type PersonOption = { id: string; name: string };

/** A decision being prepared: the verb, and the one more answer it may need. */
interface DecisionDraft {
  decision: IdentityProposalDecisionVerb | null;
  /** The survivor of a merge, or the chosen person. */
  personId: string;
  /** The person a cluster is linked to, and the text in its search field. */
  target: PersonOption | null;
  targetQuery: string;
}

const NO_DRAFT: DecisionDraft = { decision: null, personId: '', target: null, targetQuery: '' };

/** A fresh draft of `verb`: a newly picked decision never carries the last one's answers. */
function draftOf(verb: IdentityProposalDecisionVerb): DecisionDraft {
  return { ...NO_DRAFT, decision: verb };
}

/**
 * A listed person's name. The question carries it for most kinds; where it does not, the
 * record is read for a reviewer who may read entities, and the id shows otherwise.
 */
function PersonName({ entityId, name }: { entityId: string; name?: string | null }) {
  const { can } = usePermission();
  const { data } = useEntity(name || !can('read', 'Entity') ? null : entityId);
  return <>{name || data?.name || entityId}</>;
}

export interface IdentityDecisionBarProps {
  review: Review;
  payload: IdentityProposalPayload;
  /** Called after the decision is recorded, so the screen can move on. */
  onDecided?: () => void;
  onPrevious: () => void;
  onNext: () => void;
  hasPrevious: boolean;
  hasNext: boolean;
}

export function IdentityDecisionBar({
  review,
  payload,
  onDecided,
  onPrevious,
  onNext,
  hasPrevious,
  hasNext,
}: IdentityDecisionBarProps) {
  const { t } = useI18n(['review', 'common']);
  const decide = useDecideIdentityProposal(review.reviewId);
  const [draft, setDraft] = useState<DecisionDraft>(NO_DRAFT);
  const { decision, personId, target, targetQuery } = draft;
  const [rationale, setRationale] = useState('');

  const closed = isTerminalStatus(review.status);
  const closedElsewhere =
    review.status === 'cancelled' && payload.outcome && payload.outcome !== 'proposal_gone';
  const detail = decision ? decisionDetailOf(payload, decision) : null;
  const persons = proposalPersons(payload);

  // The person search behind `bind_to`. Runs only while that decision is open.
  const query = useDebouncedValue(targetQuery.trim());
  const search = useEntities(
    { type: 'person', q: query },
    { enabled: detail === 'target' && query.length >= MIN_PERSON_QUERY }
  );
  const searchItems: PersonOption[] = (search.data ?? []).map((entity) => ({
    id: entity.id,
    name: entity.name || entity.id,
  }));
  // Keep the picked person in the list so the field can show their name.
  const targetItems =
    target && !searchItems.some((item) => item.id === target.id)
      ? [target, ...searchItems]
      : searchItems;

  const input: IdentityProposalDecisionInput | null = decision
    ? {
        decision,
        survivorId: detail === 'survivor' ? personId || null : null,
        chosenEntityId: detail === 'chosen' ? personId || null : null,
        targetEntityId: detail === 'target' ? (target?.id ?? null) : null,
        rationale,
      }
    : null;
  const blocker = input ? proposalDecisionBlocker(payload, input) : null;

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    if (!input || blocker || decide.isPending) return;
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

  // A letter picks its decision; Escape puts it down. Sending is the form's own Enter.
  useEffect(() => {
    if (closed) return;
    const allowed = payload.allowedDecisions;
    const handler = (event: KeyboardEvent) => {
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      // A field, an open list and the player keep their own keys: Escape there closes
      // the list, a letter is text or a jump to an option.
      if (keyBelongsElsewhere(event.target)) return;
      if (event.key === 'Escape') {
        setDraft(NO_DRAFT);
        return;
      }
      const verb = decisionForKey(event.key, allowed);
      if (!verb) return;
      event.preventDefault();
      setDraft(draftOf(verb));
    };
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, [closed, payload.allowedDecisions]);

  return (
    <Surface
      variant="panel"
      className="flex shrink-0 flex-col gap-3 p-3"
      role="region"
      aria-label={t('IDENTITY_SCREEN.BAR_LABEL')}
    >
      {decision && !closed ? (
        // Says what the picked decision will do, and that it is not sent yet: a reviewer
        // who has only pressed a key must not think the person records already changed.
        <p className="text-sm text-text" role="status">
          <span className="font-semibold">{t(proposalDecisionLabelKey(decision))}</span>
          {': '}
          {t(`IDENTITY_SCREEN.EFFECT.${decision.toUpperCase()}`)}{' '}
          <span className="text-text-secondary">
            {blocker ? t(blocker) : t('IDENTITY_SCREEN.NOT_SENT_YET')}
          </span>
        </p>
      ) : null}

      {decision && !closed ? (
        <form onSubmit={submit} className="flex flex-wrap items-end gap-3">
          {detail === 'survivor' || detail === 'chosen' ? (
            <div
              role="group"
              aria-label={
                detail === 'survivor'
                  ? t('IDENTITY_QUEUE.SURVIVOR_LABEL')
                  : t('IDENTITY_QUEUE.CHOOSE_LABEL')
              }
              className="flex flex-wrap items-center gap-2"
            >
              <span className="text-xs font-medium text-text-secondary">
                {detail === 'survivor'
                  ? t('IDENTITY_QUEUE.SURVIVOR_LABEL')
                  : t('IDENTITY_QUEUE.CHOOSE_LABEL')}
              </span>
              {persons.map((subject) => {
                const id = subject.entityId ?? '';
                return (
                  <Button
                    key={id}
                    size="sm"
                    variant={personId === id ? 'secondary' : 'outline'}
                    aria-pressed={personId === id}
                    onPress={() => setDraft((current) => ({ ...current, personId: id }))}
                  >
                    <PersonName entityId={id} name={subject.name} />
                  </Button>
                );
              })}
            </div>
          ) : null}

          {detail === 'target' ? (
            <div className="w-72 max-w-full">
              <ComboBox<PersonOption>
                label={t('IDENTITY_SCREEN.BIND_LABEL')}
                placeholder={t('IDENTITY_SCREEN.BIND_PLACEHOLDER')}
                items={targetItems}
                inputValue={targetQuery}
                onInputChange={(value) =>
                  // Typing over a picked person's name drops the pick.
                  setDraft((current) => ({
                    ...current,
                    targetQuery: value,
                    target: current.target && value !== current.target.name ? null : current.target,
                  }))
                }
                selectedKey={target?.id ?? null}
                onSelectionChange={(key) => {
                  const picked = targetItems.find((item) => item.id === key) ?? null;
                  setDraft((current) => ({
                    ...current,
                    target: picked,
                    targetQuery: picked ? picked.name : current.targetQuery,
                  }));
                }}
                allowsEmptyCollection
                emptyLabel={t('IDENTITY_SCREEN.BIND_EMPTY')}
              >
                {(item) => <ComboBoxItem id={item.id}>{item.name}</ComboBoxItem>}
              </ComboBox>
            </div>
          ) : null}

          <div className="w-64 max-w-full">
            <Input
              label={t('IDENTITY_SCREEN.RATIONALE_LABEL')}
              value={rationale}
              onChange={setRationale}
            />
          </div>

          <div className="flex items-center gap-2">
            <Button
              type="submit"
              size="sm"
              variant="primary"
              // Focus lands here when nothing else is asked, so Enter sends the decision.
              autoFocus={detail === null}
              isDisabled={Boolean(blocker) || decide.isPending}
            >
              {t('IDENTITY_QUEUE.SUBMIT')}
              <Kbd className="ml-1 border-current bg-transparent text-current shadow-none">
                {t('IDENTITY_SCREEN.SUBMIT_HINT')}
              </Kbd>
            </Button>
            <Button size="sm" variant="ghost" onPress={() => setDraft(NO_DRAFT)}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
          </div>
        </form>
      ) : null}

      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-sm font-semibold text-text">
            {t(proposalKindLabelKey(payload.proposalKind))}
          </span>
          {payload.score != null ? (
            <span className="shrink-0 text-xs tabular-nums text-text-secondary">
              {t('IDENTITY_QUEUE.SCORE', { score: payload.score.toFixed(1) })}
            </span>
          ) : null}
        </div>

        <div className="flex flex-1 flex-wrap items-center justify-center gap-2">
          {closed ? (
            <>
              <Badge>{t(`STATUS.${review.status.toUpperCase()}`)}</Badge>
              <span className="text-xs text-text-secondary">
                {payload.applyError === 'proposal_gone'
                  ? t('IDENTITY_QUEUE.PROPOSAL_GONE')
                  : closedElsewhere
                    ? t('IDENTITY_QUEUE.DECIDED_ELSEWHERE')
                    : t('IDENTITY_SCREEN.CLOSED')}
              </span>
            </>
          ) : (
            <>
              {payload.applyError && payload.applyError !== 'proposal_gone' ? (
                <Badge variant="warning">
                  {t('IDENTITY_QUEUE.APPLY_FAILED', { reason: payload.applyError })}
                </Badge>
              ) : null}
              <div
                role="group"
                aria-label={t('IDENTITY_QUEUE.DECIDE')}
                className="flex flex-wrap items-center justify-center gap-2"
              >
                {payload.allowedDecisions.map((verb) => (
                  <Button
                    key={verb}
                    size="sm"
                    // Tonal, not outline: an outline button's border all but vanishes on
                    // the light theme, and a decision has to look pressable.
                    variant={decision === verb ? 'primary' : 'secondary'}
                    aria-pressed={decision === verb}
                    aria-keyshortcuts={DECISION_KEYS[verb]}
                    onPress={() => setDraft(draftOf(verb))}
                  >
                    {t(proposalDecisionLabelKey(verb))}
                    <Kbd
                      className={
                        // Drawn in the button's own colours so the key stays readable on
                        // both the tonal and the filled button.
                        'ml-1 border-current bg-transparent text-current shadow-none'
                      }
                    >
                      {DECISION_KEYS[verb].toUpperCase()}
                    </Kbd>
                  </Button>
                ))}
              </div>
            </>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1">
          <Button
            size="sm"
            variant="ghost"
            isDisabled={!hasPrevious}
            onPress={onPrevious}
            aria-label={t('IDENTITY_SCREEN.PREVIOUS')}
            aria-keyshortcuts={PREVIOUS_KEY}
          >
            <ChevronLeft size={16} aria-hidden="true" />
            <span className="hidden xl:inline">{t('common:ACTIONS.PREVIOUS')}</span>
            <Kbd>{PREVIOUS_KEY.toUpperCase()}</Kbd>
          </Button>
          <Button
            size="sm"
            variant="ghost"
            isDisabled={!hasNext}
            onPress={onNext}
            aria-label={t('IDENTITY_SCREEN.NEXT')}
            aria-keyshortcuts={NEXT_KEY}
          >
            <Kbd>{NEXT_KEY.toUpperCase()}</Kbd>
            <span className="hidden xl:inline">{t('common:ACTIONS.NEXT')}</span>
            <ChevronRight size={16} aria-hidden="true" />
          </Button>
        </div>
      </div>
    </Surface>
  );
}

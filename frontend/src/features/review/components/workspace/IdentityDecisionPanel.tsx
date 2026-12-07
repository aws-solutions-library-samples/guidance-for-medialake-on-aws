/**
 * The structured decision form for an identity review.
 *
 * Identity reviews do not resolve through the generic approve/reject vocabulary, so this
 * replaces the generic decision panel when `review.purpose` is an identity purpose. Four
 * kinds, and the form enforces the same per-kind required fields the API does — so an
 * under-specified decision is a disabled button with a reason, not a 400 the reviewer has to
 * interpret.
 *
 * **The generic verb still travels with it, and that is not redundancy.** Queues, SLA and
 * history are all built on the generic verb; it says whether the review was resolved. The
 * identity decision says what was decided about the *person*. `defer` maps to
 * `request_changes` because it is the only non-terminal verb — a deferral must leave the
 * review open, and mapping it to `approve` would close a review nobody has answered.
 *
 * **There is no enrol-or-not choice**, deliberately. Whether the platform stores a face
 * vector is `faces.enrollment_enabled` — a deployment property — and which crops it uses is
 * answered by quality rank. Offering it here would make a governance decision look like a
 * checkbox on a triage screen.
 */

import { useEffect, useState } from 'react';
import { useI18n } from '@/i18n';
import {
  Button,
  Input,
  Select,
  SelectItem,
  TextArea,
  toast,
} from '@/shared/components/ui/primitives';
import { newIdempotencyKey, useSubmitDecision } from '../../api';
import type { IdentityDecision, IdentityDecisionKind, Review } from '../../types/review';
import {
  allowedDecisionKinds,
  decisionBlocker,
  namingPayload,
  pruneDecision,
  rankMatches,
  verbForKind,
} from '../../utils/identity-logic';
import { keyForAction, resolveTriageAction } from '../../utils/triage-shortcuts';
import { Gated } from './Gated';
import { useCapabilityReason } from '../../hooks/useCapabilityReason';

/**
 * Identity kinds a reviewer may assign to a NEW identity.
 *
 * Mirrors the Entity Service's closed set. `unknown_recurring_identity` is deliberately
 * absent: that is what an unattended run mints for somebody it could not name, and a human
 * who is filling in this form has, by definition, more than that to say.
 */
const IDENTITY_KIND_OPTIONS = [
  'human_person',
  'fictional_character',
  'animated_character',
] as const;

/**
 * Assemble the decision from the form's per-kind state.
 *
 * A plain function rather than a `useMemo` — React Compiler is enabled, and hand-rolled
 * memoization made it bail out on this component with "existing memoization could not be
 * preserved", which costs the whole component its optimization for no measured gain.
 */
function buildDecision(state: {
  kind: IdentityDecisionKind;
  effectiveExistingId: string;
  newName: string;
  identityKind: string;
  mergeTargetId: string;
  deferReason: string;
  rationale: string;
}): IdentityDecision {
  const { kind, rationale } = state;
  switch (kind) {
    case 'name':
      return {
        kind,
        // Exactly one of the two, decided by which field the reviewer filled. Sending both
        // is what the API refuses, so the form never assembles both.
        target: state.effectiveExistingId
          ? { entityId: state.effectiveExistingId }
          : { name: state.newName.trim(), identityKind: state.identityKind },
        rationale,
      };
    case 'merge_into':
      return { kind, mergeTargetEntityId: state.mergeTargetId.trim(), rationale };
    case 'reject_not_person':
      // No negativeConstraint. On a merge review the server derives the suppressed pair
      // from the two identities being compared; on a naming review there is no pair.
      return { kind, rationale };
    case 'defer':
      return { kind, defer: { reason: state.deferReason.trim() }, rationale };
    default:
      return { kind };
  }
}

export interface IdentityDecisionPanelProps {
  review: Review;
  /** Pre-filled from a ranked match the reviewer picked in the evidence panel. */
  prefilledEntityId?: string | null;
  onDecided?: () => void;
  /**
   * Advance to the next candidate without deciding this one (the `n` shortcut).
   *
   * Separate from `onDecided` even though the shell passes the same function to both: skipping
   * and finishing are different reviewer intents, and a future queue that wanted to remember
   * a skip would need to tell them apart.
   */
  onNextCandidate?: () => void;
}

export function IdentityDecisionPanel({
  review,
  prefilledEntityId,
  onDecided,
  onNextCandidate,
}: IdentityDecisionPanelProps) {
  const { t } = useI18n(['review', 'common']);
  const submitDecision = useSubmitDecision(review.reviewId);

  // No `useMemo` anywhere in this component: React Compiler is enabled, and hand-rolled
  // memoization here made it bail out with "existing memoization could not be preserved" —
  // which turns the whole component into un-optimized output. The work below is a handful of
  // string lookups per render.
  const kinds = allowedDecisionKinds(review.purpose);
  const [kind, setKind] = useState<IdentityDecisionKind>(kinds[0] ?? 'defer');

  // Which "not the same person" this is. On a merge review the decision suppresses the
  // pair under comparison; on a naming review it means "that is not a person at all",
  // which suppresses nothing. Same kind, two different outcomes, and the reviewer should
  // be told which one they are choosing.
  const isMerge = review.purpose === 'identity.merge';

  // The Select primitive takes `items` plus a render function, so the label mapping lives
  // here. Literal keys per branch, because the i18n checker only sees static dotted literals
  // — a computed key would go missing in French with nothing failing.
  const kindLabel = (option: IdentityDecisionKind): string => {
    if (option === 'name') return t('IDENTITY.DECISION.KIND_NAME');
    if (option === 'merge_into') return t('IDENTITY.DECISION.KIND_MERGE');
    if (option === 'reject_not_person') return t('IDENTITY.DECISION.KIND_REJECT');
    return t('IDENTITY.DECISION.KIND_DEFER');
  };
  const kindItems = kinds.map((option) => ({ id: option, label: kindLabel(option) }));

  const identityKindLabel = (option: string): string => {
    if (option === 'human_person') return t('IDENTITY.DECISION.KIND_HUMAN');
    if (option === 'fictional_character') return t('IDENTITY.DECISION.KIND_FICTIONAL');
    return t('IDENTITY.DECISION.KIND_ANIMATED');
  };
  const identityKindItems = IDENTITY_KIND_OPTIONS.map((option) => ({
    id: option,
    label: identityKindLabel(option),
  }));

  // One piece of state per kind rather than a shared "target" field. A shared field would
  // carry a name into a merge decision, which the API refuses as misplaced — and pruning at
  // submit time only helps if the values were never conflated in the first place.
  // SEEDED from the prefill rather than OR-ed with it at read time. The previous
  // `existingEntityId || prefilledEntityId` meant clearing the field fell straight back
  // to the prefill, so a reviewer who disagreed with the suggested match could not empty
  // it — and because the new-name inputs are disabled while this has a value, they could
  // not reach "this is somebody else" at all. The prop re-seeds on change, which is the
  // right behaviour when the reviewer moves to the next subject, and does NOT fire while
  // they type, which is what makes the field clearable.
  const [existingEntityId, setExistingEntityId] = useState(prefilledEntityId ?? '');
  const [newName, setNewName] = useState('');
  const [identityKind, setIdentityKind] = useState<string>(IDENTITY_KIND_OPTIONS[0]);
  const [mergeTargetId, setMergeTargetId] = useState('');
  const [deferReason, setDeferReason] = useState('');
  const [rationale, setRationale] = useState('');
  // Set only when the reviewer reached `defer` by keyboard, so the reason field takes focus
  // and they can keep typing. Choosing `defer` from the Select leaves focus where it is —
  // stealing it out of a control somebody just operated is disorienting.
  const [deferAutoFocus, setDeferAutoFocus] = useState(false);

  // The evidence panel's "use this match" affordance lands here. It fills the existing-id
  // field rather than submitting, because a strong match is a suggestion and the point of a
  // review is that a person confirms it.
  // Re-seeded during RENDER, not in an effect. React's documented "adjusting state when a
  // prop changes" pattern: setting state while rendering makes React discard the in-progress
  // output and re-render immediately, with nothing committed in between — whereas the same
  // assignment in an effect commits the stale value first and then cascades a second render,
  // which is what `react-hooks` flags.
  const [seededFrom, setSeededFrom] = useState(prefilledEntityId ?? '');
  if ((prefilledEntityId ?? '') !== seededFrom) {
    setSeededFrom(prefilledEntityId ?? '');
    setExistingEntityId(prefilledEntityId ?? '');
  }

  const decision: IdentityDecision = buildDecision({
    kind,
    effectiveExistingId: existingEntityId,
    newName,
    identityKind,
    mergeTargetId,
    deferReason,
    rationale,
  });

  const blocker = decisionBlocker(decision);
  // The server's verdict on whether THIS caller may decide (same rules as the route). The
  // form stays visible so the panel never changes shape; submitting and the decide
  // shortcuts are disabled, with the reason shown.
  const reasonText = useCapabilityReason();
  const decideReason = reasonText(review.viewer?.decide);
  const canDecide = review.viewer?.decide?.allowed ?? true;

  /**
   * The identity the ranked matches point at, or null.
   *
   * Suppressed matches are skipped: a pairing somebody already rejected as "not the same
   * person" must never be what a single key accepts. Only a naming review has one — a merge
   * review names no survivor, and picking `left` because it is first would decide, silently
   * and on a keystroke, which of two people's records is absorbed into the other.
   */
  const naming = namingPayload(review);
  const suggestedEntityId =
    rankMatches(naming?.rankedMatches ?? []).find((match) => !match.suppressed)?.entityId ?? null;

  const submit = () => {
    if (blocker) {
      toast.error(t(blocker as 'IDENTITY.DECISION.ERROR_TARGET_MISSING'));
      return;
    }
    submitDecision.mutate(
      {
        input: {
          decision: verbForKind(kind),
          notes: rationale.trim(),
          identityDecision: pruneDecision(decision),
        },
        idempotencyKey: newIdempotencyKey(),
      },
      {
        onSuccess: () => {
          toast.success(t('IDENTITY.DECISION.SUBMITTED'));
          // A deferral leaves the review open, so advancing to the next one is right for
          // every kind — the reviewer is done with THIS review either way.
          onDecided?.();
        },
        onError: () => toast.error(t('IDENTITY.DECISION.FAILED')),
      }
    );
  };

  /**
   * Keyboard-first triage: accept-suggestion / defer / next-candidate / submit.
   *
   * Bound at the document rather than on a container, because a reviewer's focus spends most
   * of a triage pass in the evidence gallery on the other side of the workspace — a layer that
   * only fired while the form had focus would need a click before every shortcut, which is the
   * mouse round-trip the shortcuts exist to remove. `resolveTriageAction` is what keeps that
   * safe: it stands down for every modified press and for anything typed into a field.
   *
   * `accept-suggestion` fills the form; it does not submit. A single unconfirmed keystroke that
   * permanently names a person is how a triage queue produces two hundred wrong identities,
   * and the whole argument for a review is that a human confirms the match.
   */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const action = resolveTriageAction(event);
      if (!action) return;
      // Next candidate stays available; everything that fills or submits a decision does not.
      if (!canDecide && action !== 'next-candidate') return;
      if (action === 'accept-suggestion') {
        if (!suggestedEntityId || !kinds.includes('name')) return;
        event.preventDefault();
        setKind('name');
        setExistingEntityId(suggestedEntityId);
        return;
      }
      if (action === 'defer') {
        if (!kinds.includes('defer')) return;
        event.preventDefault();
        setKind('defer');
        setDeferAutoFocus(true);
        return;
      }
      if (action === 'next-candidate') {
        if (!onNextCandidate) return;
        event.preventDefault();
        onNextCandidate();
        return;
      }
      // `submit` deliberately does nothing while the decision is under-specified. The visible
      // blocker already says which field is missing, and firing a toast on a stray `s` would
      // turn a mistyped key into an error message.
      if (blocker || submitDecision.isPending) return;
      event.preventDefault();
      submit();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  });

  if (kinds.length === 0) return null;

  return (
    <div className="space-y-3 p-3" data-testid="identity-decision-panel">
      <h3 className="text-sm font-semibold text-text">{t('IDENTITY.DECISION.TITLE')}</h3>

      <Select
        label={t('IDENTITY.DECISION.KIND_LABEL')}
        items={kindItems}
        selectedKey={kind}
        onSelectionChange={(key) => {
          setKind(key as IdentityDecisionKind);
          setDeferAutoFocus(false);
        }}
      >
        {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
      </Select>

      {kind === 'name' ? (
        <div className="space-y-2">
          <Input
            label={t('IDENTITY.DECISION.EXISTING_LABEL')}
            value={existingEntityId}
            onChange={setExistingEntityId}
            placeholder={t('IDENTITY.DECISION.EXISTING_PLACEHOLDER')}
          />
          <p className="text-xs text-text-secondary">{t('IDENTITY.DECISION.OR')}</p>
          <Input
            label={t('IDENTITY.DECISION.NEW_NAME_LABEL')}
            value={newName}
            onChange={setNewName}
            isDisabled={Boolean(existingEntityId)}
          />
          <Select
            label={t('IDENTITY.DECISION.KIND_OF_IDENTITY')}
            items={identityKindItems}
            selectedKey={identityKind}
            onSelectionChange={(key) => setIdentityKind(String(key))}
            isDisabled={Boolean(existingEntityId)}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        </div>
      ) : null}

      {kind === 'merge_into' ? (
        <Input
          label={t('IDENTITY.DECISION.MERGE_TARGET_LABEL')}
          value={mergeTargetId}
          onChange={setMergeTargetId}
          placeholder={t('IDENTITY.DECISION.EXISTING_PLACEHOLDER')}
        />
      ) : null}

      {kind === 'reject_not_person' ? (
        <div className="space-y-1">
          {/*
            No entity field, and no scope or expiry either.

            On a MERGE review the pair being suppressed is exactly the two identities
            on screen, so the server derives it — asking would make a reviewer retype what
            they are looking at, and give them a way to get it wrong. On a NAMING review
            this decision means "that is not a person" (a poster, a reflection), which has
            no second party at all; an earlier version of this form demanded an entity id
            and so made that case impossible to record.

            Scope and expiry default to tenant-wide for 180 days, filled in by the service
            that owns the row. Somebody asked would pick "forever", which keeps blocking
            correct matches after an appearance legitimately changes.
          */}
          <p className="text-xs text-text-secondary">
            {isMerge
              ? t('IDENTITY.DECISION.REJECT_MERGE_HINT')
              : t('IDENTITY.DECISION.REJECT_NAMING_HINT')}
          </p>
          {isMerge ? (
            <p className="text-xs text-text-secondary">{t('IDENTITY.DECISION.CONSTRAINT_HINT')}</p>
          ) : null}
        </div>
      ) : null}

      {kind === 'defer' ? (
        <TextArea
          label={t('IDENTITY.DECISION.DEFER_REASON_LABEL')}
          value={deferReason}
          onChange={setDeferReason}
          rows={2}
          autoFocus={deferAutoFocus}
        />
      ) : null}

      <TextArea
        label={t('IDENTITY.DECISION.RATIONALE_LABEL')}
        value={rationale}
        onChange={setRationale}
        rows={2}
      />

      {blocker && canDecide ? (
        <p className="text-xs text-warning" data-testid="identity-decision-blocker">
          {t(blocker as 'IDENTITY.DECISION.ERROR_TARGET_MISSING')}
        </p>
      ) : null}

      <Gated reason={decideReason} className="w-full">
        <Button
          variant="primary"
          onPress={submit}
          isDisabled={!canDecide || Boolean(blocker) || submitDecision.isPending}
          className="w-full justify-center"
        >
          {t('IDENTITY.DECISION.SUBMIT')}
        </Button>
      </Gated>
      {decideReason && (
        <p className="text-xs text-text-secondary" data-testid="decide-reason">
          {decideReason}
        </p>
      )}

      {/*
        The shortcuts are stated, not discovered. A keyboard layer nobody can see is a layer
        nobody uses, and an unannounced one is invisible to a screen reader entirely — so this
        is a real list with a real heading rather than a tooltip.
      */}
      <div className="border-t border-border pt-2">
        <h4 className="text-xs font-semibold text-text-secondary">
          {t('IDENTITY.DECISION.SHORTCUTS_TITLE')}
        </h4>
        <ul className="mt-1 space-y-0.5 text-xs text-text-secondary">
          {suggestedEntityId ? (
            <li>
              <kbd className="rounded border border-border px-1">
                {keyForAction('accept-suggestion')}
              </kbd>{' '}
              {t('IDENTITY.DECISION.SHORTCUT_ACCEPT')}
            </li>
          ) : null}
          <li>
            <kbd className="rounded border border-border px-1">{keyForAction('defer')}</kbd>{' '}
            {t('IDENTITY.DECISION.SHORTCUT_DEFER')}
          </li>
          {onNextCandidate ? (
            <li>
              <kbd className="rounded border border-border px-1">
                {keyForAction('next-candidate')}
              </kbd>{' '}
              {t('IDENTITY.DECISION.SHORTCUT_NEXT')}
            </li>
          ) : null}
          <li>
            <kbd className="rounded border border-border px-1">{keyForAction('submit')}</kbd>{' '}
            {t('IDENTITY.DECISION.SHORTCUT_SUBMIT')}
          </li>
        </ul>
      </div>
    </div>
  );
}

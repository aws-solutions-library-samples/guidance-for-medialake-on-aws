/**
 * Resolving a parked import's integration bindings, one decision per node.
 *
 * Four rules, and each one is a correctness rule rather than a layout preference:
 *
 * 1. **One control per (node, requirement), and the node reference is in its accessible
 *    name.** Bindings resolve per requirement *per node*, and two nodes wanting Slack are
 *    two decisions the user may answer differently. A control labelled only "Slack" is
 *    unanswerable when four nodes want Slack — and for a screen-reader user it is
 *    unanswerable *and* indistinguishable, because the label is all they have.
 * 2. **The candidate list comes from the server**. No client-side matching: the
 *    rules are auth-method family plus provider, name plays no part, and a second
 *    implementation here would drift from the one that decides whether the job parks.
 * 3. **Focus returns to the control that opened the create dialog.** Not to the top of
 *    the panel, not to the dialog's trigger-shaped sibling — to the same control, whose
 *    accessible name says which node it belongs to, so a keyboard user knows where they
 *    landed without exploring.
 * 4. **Committing resumes the job; it does not start one.** The button is disabled until
 *    the server-computed `needsDecision` is false everywhere, because the server refuses
 *    a partial commit anyway and offering a button that will be refused is worse than
 *    offering one that is not yet live.
 */
import { useCallback, useMemo, useRef, useState } from 'react';

import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { Button, Select, SelectItem } from '@/shared/components/ui/primitives';
import { CreateIntegrationDialog } from '@/shared/components/integrations';

import { bindingKeyOf } from '../config/bindingKeys';
import type { BindingRequirement } from '../types';

export interface BindingResolutionPanelProps {
  requirements: BindingRequirement[];
  /** Answers the user has made in this sitting, keyed by binding key. */
  onCommit: (answers: Record<string, string>) => void;
  isCommitting?: boolean;
}

export function BindingResolutionPanel({
  requirements,
  onCommit,
  isCommitting = false,
}: BindingResolutionPanelProps) {
  const { t } = useI18n();
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [creatingFor, setCreatingFor] = useState<string | null>(null);
  // Keyed by binding key so focus returns to the *same* control, not to whichever one
  // happens to be first.
  const controls = useRef(new Map<string, HTMLElement | null>());

  const answered = useCallback(
    (requirement: BindingRequirement) =>
      answers[bindingKeyOf(requirement)] ?? requirement.integrationId ?? null,
    [answers]
  );

  const outstanding = useMemo(
    () =>
      requirements.filter(
        (requirement) => requirement.needsDecision && !answers[bindingKeyOf(requirement)]
      ),
    [requirements, answers]
  );

  const restoreFocus = useCallback((key: string) => {
    // Deferred a frame: the dialog is still unmounting on this tick and would take focus
    // back with it.
    requestAnimationFrame(() => controls.current.get(key)?.focus());
  }, []);

  const onCreated = useCallback(
    (integrationId: string) => {
      const key = creatingFor;
      setCreatingFor(null);
      if (!key) return;
      if (integrationId) {
        // Available to the requirement without the job restarting: the answer is local
        // until commit, and commit resumes the same job.
        setAnswers((current) => ({ ...current, [key]: integrationId }));
      }
      restoreFocus(key);
    },
    [creatingFor, restoreFocus]
  );

  if (requirements.length === 0) return null;

  return (
    <section className={`${surfaceClasses('card')} flex flex-col gap-4 p-4`}>
      <header className="flex flex-col gap-1">
        <h2 className="text-text text-sm font-semibold">{t('templates:BINDINGS.HEADING')}</h2>
        <p className="text-text-secondary text-sm">
          {t('templates:BINDINGS.OUTSTANDING', { amount: outstanding.length })}
        </p>
      </header>

      <ul className="flex flex-col gap-4">
        {requirements.map((requirement) => {
          const key = bindingKeyOf(requirement);
          const selected = answered(requirement);
          // The label carries the node reference, so it is in the accessible name of the
          // control rather than only in text beside it.
          const label = t('templates:BINDINGS.CONTROL_LABEL', {
            ref: requirement.ref,
            node: requirement.logicalNodeRef,
          });
          return (
            <li key={key} className={`${surfaceClasses('raised')} flex flex-col gap-2 p-3`}>
              <div className="flex flex-col gap-1">
                <span className="text-text-secondary font-mono text-xs">
                  {requirement.logicalNodeRef}
                </span>
                <span className="text-text text-sm">
                  {t('templates:BINDINGS.REQUIRES', {
                    provider: requirement.provider,
                    auth: requirement.authType,
                  })}
                </span>
              </div>

              <div
                ref={(node) => {
                  controls.current.set(key, node);
                }}
                tabIndex={-1}
                className="outline-none"
              >
                <Select
                  label={label}
                  items={requirement.candidates ?? []}
                  selectedKey={selected}
                  onSelectionChange={(value) =>
                    setAnswers((current) => ({ ...current, [key]: String(value) }))
                  }
                  placeholder={t('templates:BINDINGS.CHOOSE')}
                >
                  {(candidate) => (
                    <SelectItem key={candidate.integrationId} id={candidate.integrationId}>
                      {candidate.name || candidate.integrationId}
                    </SelectItem>
                  )}
                </Select>
              </div>

              {(requirement.candidates ?? []).length === 0 && (
                <p className="text-text-secondary text-xs">
                  {t('templates:BINDINGS.NO_CANDIDATES')}
                </p>
              )}

              {requirement.scopeGap.length > 0 && (
                <p className="text-xs" style={{ color: 'var(--tier-warning-ink)' }}>
                  {/*
                    A warning, not a refusal. The import proceeds and the resource
                    lands created-inactive with the gap named, which is why this says what
                    *will* happen rather than what is forbidden.
                  */}
                  {t('templates:BINDINGS.SCOPE_GAP', {
                    scopes: requirement.scopeGap.join(', '),
                  })}
                </p>
              )}

              <div>
                <Button
                  size="sm"
                  variant="secondary"
                  onPress={() => setCreatingFor(key)}
                  // Also names the node, because this is a decision about one node too.
                  // Deliberately *not* phrased as a superset of the picker's label: two
                  // controls whose accessible names contain one another are two controls
                  // a screen reader cannot tell apart by name.
                  aria-label={t('templates:BINDINGS.CREATE_FOR', {
                    node: requirement.logicalNodeRef,
                    ref: requirement.ref,
                  })}
                >
                  {t('templates:BINDINGS.CREATE')}
                </Button>
              </div>
            </li>
          );
        })}
      </ul>

      <div className="flex items-center gap-3">
        <Button
          size="sm"
          variant="primary"
          isDisabled={outstanding.length > 0 || isCommitting}
          onPress={() => onCommit(answers)}
        >
          {t('templates:BINDINGS.COMMIT')}
        </Button>
        {outstanding.length > 0 && (
          <span className="text-text-secondary text-xs">
            {t('templates:BINDINGS.COMMIT_BLOCKED', { amount: outstanding.length })}
          </span>
        )}
      </div>

      {/*
        The owning service creates the integration — Templates never writes another
        domain's store. Mounted once rather than per row so there is one dialog to
        reason about, with `creatingFor` naming which control is waiting for it.
      */}
      <CreateIntegrationDialog
        isOpen={creatingFor !== null}
        onClose={() => {
          const key = creatingFor;
          setCreatingFor(null);
          if (key) restoreFocus(key);
        }}
        onCreated={onCreated}
      />
    </section>
  );
}

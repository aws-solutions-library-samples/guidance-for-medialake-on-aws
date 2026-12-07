/**
 * Updating a prior import to a newer template version.
 *
 * The design's own framing of what this surface must not do: hydration's
 * delete-and-reimport is not a safe user-facing update because it destroys tenant
 * customization (AR31), and re-running the import produces a *second* independent
 * resource while leaving the original flagged out of date forever. So this panel is not
 * an "update" button — it shows what the author changed, what this tenant changed, and
 * where the two collide, and it refuses to submit until every collision has an answer.
 *
 * Six rules, each a correctness rule rather than a layout preference:
 *
 * 1. **The preview is explicit and the plan is held.** Nothing is fetched on mount: the
 *    preview reads every affected resource from its destination, so it happens when
 *    asked. Once held, it does not refetch under the reader — a diff that changed while
 *    being read is a diff nobody agreed to.
 * 2. **Choices come from the server, per resource**. `availableChoices` is
 *    rendered as returned. `take_theirs` requires the destination to be reversible and
 *    `merge` requires the drift to have been fully observable, and a local copy of those
 *    rules would eventually offer a discard that cannot be undone.
 * 3. **Nothing is preselected on a conflict.** The default is *no answer*, so the submit
 *    stays disabled until a person decides. Defaulting to `keep_mine` would be safe and
 *    still wrong: it would let a user update without seeing that a resource silently
 *    stayed behind.
 * 4. **A conflict shows all three values.** `base`, `theirs` and `target` are what the
 *    choice is *between*; a list of paths asks someone to pick between two values they
 *    were never shown. This is the difference between a decision and a coin toss.
 * 5. **Irreversibility is stated before the button, not beside the row.** An agent
 *    update cannot be undone, and that is a fact about the whole submission.
 * 6. **A `removed_from_template` row says the resource keeps running.** It is the one
 *    disposition a reader is most likely to misread as a deletion.
 */
import { useCallback, useMemo, useState } from 'react';

import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import { Button, Select, SelectItem, Spinner } from '@/shared/components/ui/primitives';

import { tierForResourceStatus, tierStyle } from '../config/statusTiers';
import type { FieldConflict, UpdateChoice, UpdatePlan, UpdateResourcePlan } from '../types';

/**
 * Which update-axis status word best describes a planned disposition.
 *
 * A *presentation* mapping, not a second copy of the server's axis: the plan has no
 * `update_status` yet — nothing has run — so this is the only way to tint a planned row
 * with the same vocabulary the executed row will use. The alternative, leaving planned
 * rows untinted, means the preview and the resulting job look like different features.
 */
const STATUS_FOR_DISPOSITION: Record<string, string> = {
  add: 'added',
  update: 'updated',
  unchanged: 'unchanged',
  removed_from_template: 'orphaned',
  conflict: 'conflict',
  refused: 'refused',
};

/** Every pill in this feature: `rounded-full`, 11px. Matched, not re-invented. */
const PILL_CLASSES =
  'inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium';

export interface UpdatePanelProps {
  plan: UpdatePlan | null;
  isPreviewing?: boolean;
  isSubmitting?: boolean;
  /**
   * A failed preview or submit, surfaced **in the panel**.
   *
   * Without this the mutation's error went to `logger` and the panel re-rendered
   * unchanged, so a rejected update was indistinguishable from a click that did not
   * register — and the server's refusals are the most useful text on this surface
   * ("'x' is not available for 'y'", "would change nothing").
   */
  error?: Error | null;
  onPreview?: () => void;
  onSubmit: (choices: Record<string, UpdateChoice>) => void;
  /** Hidden entirely when the caller cannot update (no import capability). */
  canUpdate?: boolean;
  /**
   * `submit` — starting a new update. An undecided conflict is fine: the job parks and
   * asks. `resolve` — answering a job that has already parked, where resuming with one
   * still open would just park it again, so every conflict must be decided first.
   *
   * The two modes disagree about exactly one thing and it is worth a prop rather than a
   * guess: blocking in `submit` mode makes the park unreachable, and not blocking in
   * `resolve` mode would loop.
   */
  mode?: 'submit' | 'resolve';
  /** Decisions already recorded on the job, so a parked update shows what was answered. */
  initialChoices?: Record<string, UpdateChoice>;
}

export function UpdatePanel({
  plan,
  isPreviewing = false,
  isSubmitting = false,
  error = null,
  onPreview,
  onSubmit,
  canUpdate = true,
  mode = 'submit',
  initialChoices,
}: UpdatePanelProps) {
  const { t } = useI18n('templates');
  const [choices, setChoices] = useState<Record<string, UpdateChoice>>(initialChoices ?? {});

  /*
    Answers belong to the plan they were given for.

    "Preview again" replaces the plan under the reader, and the choices are keyed by
    logical id — so a `take_theirs` chosen against one diff silently satisfied the same
    resource's conflict in a *different* diff, and the submit gate read as answered. That
    is precisely the "a diff that changed under the reader is a diff nobody agreed to"
    hazard this panel's own contract claims to prevent, arriving through the answers
    rather than through the plan.

    Keyed on the plan's identity — source job, target version, and the conflicted set —
    rather than on object identity, so an unrelated re-render never discards a decision
    someone has already made. Reset during render, which is React's documented pattern for
    deriving state from a changed input and what `useJobAnnouncement` already does.
    */
  const planIdentity = plan
    ? `${plan.sourceJobId}|${plan.toVersion}|${plan.conflicted.join(',')}`
    : '';
  const [answeredFor, setAnsweredFor] = useState(planIdentity);
  if (answeredFor !== planIdentity) {
    setAnsweredFor(planIdentity);
    setChoices(initialChoices ?? {});
  }

  const setChoice = useCallback((logicalId: string, choice: UpdateChoice) => {
    setChoices((prev) => ({ ...prev, [logicalId]: choice }));
  }, []);

  /**
   * The two kinds of "needs a person", which are answered in different places.
   *
   * `undecided` — a conflict with no answer yet. It does **not** block the submit: the
   * job parks on `awaiting_conflict_resolution` and asks, which is what that state is
   * for. Blocking here instead forced someone facing twelve conflicts to answer all
   * twelve before anything started, and to lose the preview if they walked away.
   *
   * `unanswerable` — a refusal. The planner could not establish what to do at all, so
   * there is nothing to offer and this is a hard gate.
   *
   * Derived from the server's own lists rather than from the rows, so the panel and the
   * route's own gate cannot disagree about which is which.
   */
  const undecided = useMemo(
    () => (plan ? plan.conflicted.filter((id) => !choices[id]) : []),
    [plan, choices]
  );
  const unanswerable = plan?.refused ?? [];

  if (!canUpdate) return null;

  const problem = error ? (
    <p role="alert" className="text-xs" style={{ color: 'var(--tier-danger-ink)' }}>
      {error.message}
    </p>
  ) : null;

  /*
    Absent on a parked update, where the plan is the frozen one on the job and a
    re-preview would produce a *different* diff to the one the person is answering. The
    button is not rendered rather than rendered inert: a control that does nothing when
    pressed is worse than no control.
  */
  const previewButton = onPreview ? (
    <Button size="sm" variant="secondary" isDisabled={isPreviewing} onPress={onPreview}>
      {plan ? t('templates:UPDATE.REFRESH_CTA') : t('templates:UPDATE.PREVIEW_CTA')}
    </Button>
  ) : null;

  /*
    A visible progress indicator, not just a greyed button. The preview reads every
    affected resource from its destination — seconds, not milliseconds — and a disabled
    button is the same thing a page shows when it is broken.
  */
  const busy = isPreviewing ? (
    <div className="flex items-center gap-2" aria-live="polite">
      <Spinner size="sm" />
      <span className="text-text-secondary text-xs">{t('templates:UPDATE.PREVIEWING')}</span>
    </div>
  ) : null;

  if (!plan) {
    return (
      <section className={`${surfaceClasses('card')} flex flex-col gap-2 p-4`}>
        <h2 className="text-text text-sm font-medium">{t('templates:UPDATE.HEADING')}</h2>
        <p className="text-text-secondary text-sm">{t('templates:UPDATE.INTRO')}</p>
        {problem}
        {busy}
        <div>{previewButton}</div>
      </section>
    );
  }

  return (
    <section className={`${surfaceClasses('card')} flex flex-col gap-3 p-4`}>
      <div className="flex flex-wrap items-baseline gap-2">
        <h2 className="text-text text-sm font-medium">{t('templates:UPDATE.HEADING')}</h2>
        <span className="text-text-secondary text-xs">
          {t('templates:UPDATE.TARGET', {
            from: plan.fromEntry.version,
            to: plan.toVersion,
          })}
        </span>
      </div>

      {plan.isNoop && (
        <p className="text-text-secondary text-sm">{t('templates:UPDATE.NOTHING_TO_DO')}</p>
      )}

      {plan.warnings.map((warning) => (
        <p key={warning} className="text-xs" style={{ color: 'var(--tier-warning-ink)' }}>
          {warning}
        </p>
      ))}

      {plan.resources.length === 0 ? (
        <p className="text-text-secondary text-sm">{t('templates:UPDATE.NO_RESOURCES')}</p>
      ) : (
        <ul className="flex flex-col gap-2" aria-label={t('templates:UPDATE.RESOURCES')}>
          {plan.resources.map((row) => (
            <UpdateRow
              key={row.resourceLogicalId}
              row={row}
              choice={choices[row.resourceLogicalId]}
              onChoose={setChoice}
            />
          ))}
        </ul>
      )}

      {/*
        Before the button, because it is a fact about the whole submission rather than
        about a row a reader may not reach. "We changed your agent and cannot undo it" is
        not an acceptable outcome of clicking a chip.
      */}
      {plan.irreversible.length > 0 && (
        <p className="text-xs" style={{ color: 'var(--tier-warning-ink)' }}>
          {t('templates:UPDATE.IRREVERSIBLE', { resources: plan.irreversible.join(', ') })}
        </p>
      )}

      {unanswerable.length > 0 && (
        <p className="text-xs" style={{ color: 'var(--tier-danger-ink)' }}>
          {t('templates:UPDATE.BLOCKED', { resources: unanswerable.join(', ') })}
        </p>
      )}

      {/* Not a blocker — a statement of what pressing the button will do. The run starts,
          reaches these resources, and stops to ask. Saying so is the difference between a
          pause the user expected and one that looks like a stall. */}
      {undecided.length > 0 && unanswerable.length === 0 && (
        <p className="text-xs" style={{ color: 'var(--tier-warning-ink)' }}>
          {mode === 'resolve'
            ? t('templates:UPDATE.STILL_UNDECIDED', { resources: undecided.join(', ') })
            : t('templates:UPDATE.WILL_PARK', {
                count: undecided.length,
                resources: undecided.join(', '),
              })}
        </p>
      )}

      {problem}
      {busy}

      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          // In `submit` mode only a refusal disables it: an undecided conflict is
          // answered later, on the parked job, which is the whole point of
          // `awaiting_conflict_resolution`. In `resolve` mode the job has already parked,
          // so resuming with one still open would simply park it again.
          isDisabled={
            isSubmitting ||
            unanswerable.length > 0 ||
            (mode === 'resolve' ? undecided.length > 0 : plan.isNoop)
          }
          onPress={() => onSubmit(choices)}
        >
          {mode === 'resolve'
            ? t('templates:UPDATE.RESUME_CTA')
            : undecided.length > 0
              ? t('templates:UPDATE.SUBMIT_AND_DECIDE_CTA', { version: plan.toVersion })
              : t('templates:UPDATE.SUBMIT_CTA', { version: plan.toVersion })}
        </Button>
        {previewButton}
      </div>
    </section>
  );
}

function UpdateRow({
  row,
  choice,
  onChoose,
}: {
  row: UpdateResourcePlan;
  choice?: UpdateChoice;
  onChoose: (logicalId: string, choice: UpdateChoice) => void;
}) {
  const { t } = useI18n('templates');
  // Off the row, not from a prop. The server puts the author's name there because the
  // client has nothing to look it up with — the resource has no catalog page of its own
  // and the entry's name is the package's, not this one's.
  const displayName = row.displayName;
  const status = STATUS_FOR_DISPOSITION[row.disposition] ?? 'unchanged';
  const tier = tierForResourceStatus('', 'none', status);

  return (
    <li className="border-border/40 flex flex-col gap-1 border-t pt-2 first:border-t-0 first:pt-0">
      <div className="flex flex-wrap items-center gap-2">
        {/* Friendly name first, the identifier after it — and the identifier is still
            here because it is the join key every other surface and every log line uses. */}
        {displayName ? (
          <>
            <span className="text-text text-sm">{displayName}</span>
            <span className="text-text-secondary font-mono text-[11px]">
              {row.resourceLogicalId}
            </span>
          </>
        ) : (
          <span className="text-text font-mono text-xs">{row.resourceLogicalId}</span>
        )}
        <span
          className={PILL_CLASSES}
          style={tierStyle(tier)}
          data-testid={`update-disposition-${row.resourceLogicalId}`}
        >
          {t(`templates:UPDATE.DISPOSITION.${toKeySegment(row.disposition)}`)}
        </span>
        <span className="text-text-secondary text-xs">
          {t(`templates:UPDATE.VERB.${toKeySegment(row.updateVerb)}`)}
        </span>
        {row.kind && <span className="text-text-secondary text-xs">{row.kind}</span>}
      </div>

      {row.reason && <p className="text-text-secondary text-xs">{row.reason}</p>}

      {/*
        Counts by default, paths on demand.

        A hundred-path dump buries the decision, but the paths were previously only in a
        `title` attribute on a non-focusable `<span>` — unreachable by keyboard, by screen
        reader and on touch, which is to say unreachable. `<details>` is the native
        disclosure: focusable, announced, and it works before any JavaScript runs.
      */}
      {(row.templateChanges.length > 0 || row.tenantDrift.length > 0) && (
        <details className="text-xs">
          <summary className="text-text-secondary cursor-pointer">
            {t('templates:UPDATE.TEMPLATE_CHANGES', { count: row.templateChanges.length })}
            {row.tenantDrift.length > 0 && (
              <>
                {' · '}
                {t('templates:UPDATE.TENANT_DRIFT', { count: row.tenantDrift.length })}
              </>
            )}
            {row.converged.length > 0 && (
              <>
                {' · '}
                {t('templates:UPDATE.CONVERGED', { count: row.converged.length })}
              </>
            )}
          </summary>
          <div className="mt-1 flex flex-col gap-1">
            {row.templateChanges.length > 0 && (
              <PathList
                label={t('templates:UPDATE.TEMPLATE_CHANGE_PATHS')}
                paths={row.templateChanges.map((change) => change.path)}
              />
            )}
            {row.tenantDrift.length > 0 && (
              <PathList
                label={t('templates:UPDATE.TENANT_DRIFT_PATHS')}
                paths={row.tenantDrift.map((change) => change.path)}
              />
            )}
            {row.converged.length > 0 && (
              <PathList label={t('templates:UPDATE.CONVERGED_PATHS')} paths={row.converged} />
            )}
            {row.unobservable.length > 0 && (
              <PathList label={t('templates:UPDATE.UNOBSERVABLE_PATHS')} paths={row.unobservable} />
            )}
          </div>
        </details>
      )}

      {row.disposition === 'removed_from_template' && (
        <p className="text-text-secondary text-xs">{t('templates:UPDATE.KEEPS_RUNNING')}</p>
      )}

      {row.conflicts.length > 0 && (
        <ul
          className="flex flex-col gap-1.5 text-xs"
          aria-label={t('templates:UPDATE.CONFLICTS_FOR', {
            resource: displayName ?? row.resourceLogicalId,
          })}
        >
          {row.conflicts.map((conflict) => (
            <ConflictRow key={conflict.path} conflict={conflict} />
          ))}
        </ul>
      )}

      {row.availableChoices.length > 0 && (
        <Select
          // Both a label and a placeholder. The trigger renders `selectedText ||
          // placeholder || '\u00A0'`, so with neither it is a blank box: the one control
          // on this surface that decides whether a tenant's edit survives looked like
          // an empty field.
          label={t('templates:UPDATE.CHOICE_FOR', {
            resource: displayName ?? row.resourceLogicalId,
          })}
          placeholder={t('templates:UPDATE.CHOOSE_PLACEHOLDER')}
          items={row.availableChoices.map((option) => ({ id: option }))}
          // No preselection: the submit stays disabled until a person decides. A default
          // of `keep_mine` would be safe and still wrong — it would let a user update
          // without noticing that a resource stayed behind.
          selectedKey={choice ?? null}
          onSelectionChange={(key) => onChoose(row.resourceLogicalId, key as UpdateChoice)}
        >
          {(option) => (
            <SelectItem
              key={(option as { id: UpdateChoice }).id}
              id={(option as { id: UpdateChoice }).id}
            >
              {t(`templates:UPDATE.CHOICE.${toKeySegment((option as { id: UpdateChoice }).id)}`)}
            </SelectItem>
          )}
        </Select>
      )}
    </li>
  );
}

/** One conflicted path with the three values the choice is between. */
function ConflictRow({ conflict }: { conflict: FieldConflict }) {
  const { t } = useI18n('templates');

  return (
    <li className="flex flex-col gap-0.5">
      <span className="text-text font-mono text-[11px]">{conflict.path}</span>
      <dl className="text-text-secondary grid grid-cols-[auto_1fr] gap-x-2 text-[11px]">
        <dt>{t('templates:UPDATE.CONFLICT_BASE')}</dt>
        <dd className="truncate font-mono">{renderValue(conflict.base)}</dd>
        <dt>{t('templates:UPDATE.CONFLICT_THEIRS')}</dt>
        <dd className="truncate font-mono">{renderValue(conflict.theirs)}</dd>
        <dt>{t('templates:UPDATE.CONFLICT_TARGET')}</dt>
        <dd className="truncate font-mono">{renderValue(conflict.target)}</dd>
      </dl>
    </li>
  );
}

function PathList({ label, paths }: { label: string; paths: string[] }) {
  return (
    <div>
      <p className="text-text-secondary text-[11px] font-medium">{label}</p>
      <ul className="text-text-secondary flex flex-col font-mono text-[11px]">
        {paths.map((path) => (
          <li key={path}>{path}</li>
        ))}
      </ul>
    </div>
  );
}

/**
 * A field value as a single readable line.
 *
 * **Not localized, deliberately.** These are the literal bytes in the tenant's resource
 * and in the author's template — a prompt body, a model id, an instruction written by
 * whoever wrote it. Translating or reformatting them would show the user something other
 * than what is stored, on the one screen where the exact value is the entire question.
 */
function renderValue(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'string') return value;
  return JSON.stringify(value);
}

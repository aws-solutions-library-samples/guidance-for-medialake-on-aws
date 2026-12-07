/**
 * The side panel's "what changed upstream" section: currency, diff, and the two choices.
 *
 * The mockup's "What changed in v5 — view-level diff" card, which the list could only
 * describe as unavailable. It renders four states and they are genuinely different answers:
 *
 * 1. **an update exists and may be taken** — the diff, then Re-adopt / Keep my version;
 * 2. **an update exists and something is in the way** — the diff (so the admin can judge
 *    whether clearing the obstacle is worth it) with the one obstacle named;
 * 3. **no update to take** — the currency sentence alone (current, locally authored,
 *    deprecated, withdrawn, or unreadable), no controls;
 * 4. **an update exists but its body could not be read** — the offer WITHOUT a diff, said
 *    out loud. `diff` absent and `diff.entries === []` are different facts and rendering
 *    them the same would tell an admin nothing would change while offering an import that
 *    changes something.
 *
 * ## Every row says its change in words
 *
 * `+`/`−`/`~` are decoration (`aria-hidden`); each entry's accessible name carries the
 * translated change and kind. An earlier finding: "Ada · 12 ↔ 3 ▤" announces as
 * punctuation, and an option's label IS its accessible name.
 *
 * ## Re-adopt is an import, and it is watched
 *
 * The button submits a Templates import as the operator and then polls the job to
 * settlement, because the write lands through Step Functions — a fire-and-forget button
 * would return to a surface that still shows the old version and look like it failed.
 * "Keep my version" performs NO request by AC; it collapses the section for the session, so
 * the choice is visible without pretending a decision was persisted.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Chip, Spinner, toast } from '@/shared/components/ui/primitives';
import type { ReAdoptDecision, TemplateDiffEntry, TemplateDiffResponse } from '../api/templateDiff';
import {
  isSubmittable,
  reAdoptSucceeded,
  useReAdoptTemplate,
  useReAdoptWatcher,
} from '../api/templateDiff';
import {
  diffChangeGlyph,
  diffChangeLabelKey,
  diffChangeVariant,
  diffComparandLabelKey,
  diffKindLabelKey,
  readoptReasonLabelKey,
  sourceUpdateAvailabilityLabelKey,
  sourceUpdateAvailabilityVariant,
  sourceUpdateAvailabilityChipKey,
} from '../model/viewsList';

export interface TemplateDriftSectionProps {
  entityTypeId: string;
  /** The panel's own read. `null` while loading or when the read failed. */
  data: TemplateDiffResponse | null;
  isLoading: boolean;
  isError: boolean;
}

/**
 * What a response with no currency block means: we do not know.
 *
 * The payload is foreign — a server that predates this field, a partial response, a
 * truncated body — and a missing block is indistinguishable from a failed read, so it gets
 * the same answer. Substituting rather than destructuring is deliberate: this section sits
 * inside the panel that is the tenant's only map of their views, and a thrown TypeError here
 * takes the whole panel to the error boundary (observed: the section crashed on a response
 * shaped like a different route's).
 */
const UNKNOWN_CURRENCY = { currency: 'unknown' } as const;

/** One diff row: glyph + kind + label on top, the two values beneath. */
function DiffRow({ entry }: { entry: TemplateDiffEntry }) {
  const { t } = useI18n(['entities']);
  const change = t(`entities:${diffChangeLabelKey(entry.change)}`);
  const kind = t(`entities:${diffKindLabelKey(entry.kind)}`);
  return (
    <li className="py-2" data-testid="template-diff-entry">
      <div className="flex items-baseline gap-2">
        <span aria-hidden="true" className="font-mono text-xs text-[var(--color-text-secondary)]">
          {diffChangeGlyph(entry.change)}
        </span>
        <Chip size="sm" variant={diffChangeVariant(entry.change)}>
          {/* The chip carries BOTH words: the glyph above is decoration, and a chip reading
              only "SECTION" would announce the kind without the act. */}
          {t('entities:VIEW_BUILDER.LIST.DIFF.CHANGE_OF_KIND', { change, kind })}
        </Chip>
        <span className="min-w-0 flex-1 truncate text-sm text-[var(--color-text)]">
          {entry.label}
        </span>
      </div>
      <dl className="mt-1 ml-6 space-y-0.5 text-xs">
        {entry.theirs !== undefined ? (
          <div className="flex gap-2">
            <dt className="shrink-0 font-semibold text-[var(--color-text-secondary)]">
              {t('entities:VIEW_BUILDER.LIST.DIFF.THEIRS')}
            </dt>
            <dd className="min-w-0 truncate text-[var(--color-text)]">{entry.theirs}</dd>
          </div>
        ) : null}
        {entry.mine !== undefined ? (
          <div className="flex gap-2">
            <dt className="shrink-0 font-semibold text-[var(--color-text-secondary)]">
              {t('entities:VIEW_BUILDER.LIST.DIFF.MINE')}
            </dt>
            <dd className="min-w-0 truncate text-[var(--color-text)]">{entry.mine}</dd>
          </div>
        ) : null}
      </dl>
      {/* The path, so the reader can find the control in their own editor. Monospace and
          last: it addresses, it does not describe. */}
      <p className="mt-1 ml-6 font-mono text-[10px] text-[var(--color-text-secondary)]">
        {entry.path}
      </p>
    </li>
  );
}

export function TemplateDriftSection({
  entityTypeId,
  data,
  isLoading,
  isError,
}: TemplateDriftSectionProps) {
  const { t } = useI18n(['entities', 'common']);
  const [kept, setKept] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);

  // A payload with no `reAdopt` block gets the same answer as a failed read, for the same
  // reason `currency` does: an "Update available" chip beside neither a control nor an
  // explanation is the one shape an admin cannot act on or understand.
  const decision: ReAdoptDecision = data?.reAdopt ?? {
    available: false,
    reasonKey: 'currencyUnknown',
  };
  const reAdopt = useReAdoptTemplate(decision);
  const watcher = useReAdoptWatcher(entityTypeId, jobId);

  if (isLoading) {
    return (
      <div className="flex justify-center py-4">
        <Spinner size="sm" label={t('common:ACCESSIBILITY.LOADING')} />
      </div>
    );
  }

  // The read failing is NOT the same as "no source": the panel says so, because a silent
  // section on a view that does have a template reads as "nothing to update".
  if (isError || !data) {
    return (
      <p className="text-xs text-[var(--color-text-secondary)]">
        {t('entities:VIEW_BUILDER.LIST.CURRENCY.UNKNOWN')}
      </p>
    );
  }

  const currency = data.currency ?? UNKNOWN_CURRENCY;
  const diff = data.diff;
  // `available` is not enough on its own: without coordinates the button renders as
  // "Re-adopt v" and its press can only fail. One predicate, shared with the submit it
  // guards, so the control's enabled-ness and the guard cannot disagree.
  const offered = isSubmittable(decision) && !kept;
  const blockedByDraft = !decision.available && decision.reasonKey === 'draftInProgress';

  const handleReAdopt = () => {
    reAdopt
      .submit()
      .then((job) => {
        setJobId(job.jobId ?? null);
        toast.success(t('entities:VIEW_BUILDER.LIST.READOPT.STARTED'));
      })
      .catch(() => toast.error(t('entities:VIEW_BUILDER.LIST.READOPT.FAILED')));
  };

  return (
    <div data-testid="template-drift">
      <div className="flex flex-wrap items-center gap-2">
        <Chip size="sm" variant={sourceUpdateAvailabilityVariant(currency.currency)}>
          {t(`entities:${sourceUpdateAvailabilityChipKey(currency.currency)}`)}
        </Chip>
        {currency.newestVersion ? (
          <span className="text-xs text-[var(--color-text-secondary)]">
            {t('entities:VIEW_BUILDER.LIST.CURRENCY.VERSIONS', {
              imported: currency.importedVersion ?? '—',
              newest: currency.newestVersion,
            })}
          </span>
        ) : null}
      </div>
      <p className="mt-2 text-xs leading-relaxed text-[var(--color-text-secondary)]">
        {t(`entities:${sourceUpdateAvailabilityLabelKey(currency.currency)}`)}
      </p>

      {/* ── The diff ──────────────────────────────────────────────────────── */}
      {offered || blockedByDraft ? (
        diff === undefined ? (
          // The offer stands (Templates named a newer release) but its body was unreadable.
          // Saying so is the only honest option: an empty diff here would read as "identical".
          <p className="mt-3 text-xs text-[var(--color-text-secondary)]">
            {t('entities:VIEW_BUILDER.LIST.DIFF.UNAVAILABLE')}
          </p>
        ) : diff.entries.length === 0 ? (
          <p className="mt-3 text-xs text-[var(--color-text-secondary)]">
            {t('entities:VIEW_BUILDER.LIST.DIFF.IDENTICAL')}
          </p>
        ) : (
          <div className="mt-3">
            <p className="text-xs text-[var(--color-text-secondary)]">
              {t('entities:VIEW_BUILDER.LIST.DIFF.SUMMARY', {
                added: diff.counts.added,
                removed: diff.counts.removed,
                changed: diff.counts.changed,
              })}
            </p>
            <p className="mt-0.5 text-xs text-[var(--color-text-secondary)]">
              {t(`entities:${diffComparandLabelKey(data.comparand)}`)}
            </p>
            <ul className="mt-2 divide-y divide-[var(--surface-border)]">
              {diff.entries.map((entry) => (
                <DiffRow key={`${entry.path}:${entry.change}:${entry.label}`} entry={entry} />
              ))}
            </ul>
          </div>
        )
      ) : null}

      {/* ── The decision ──────────────────────────────────────────────────── */}
      {offered ? (
        <>
          <div className="mt-3 flex flex-wrap gap-2">
            <Button
              size="sm"
              isDisabled={reAdopt.isPending || watcher.isPolling}
              onPress={handleReAdopt}
              aria-describedby="template-drift-readopt-note"
            >
              {t('entities:VIEW_BUILDER.LIST.READOPT.ACTION', {
                version: decision.version ?? '',
              })}
            </Button>
            <Button size="sm" variant="ghost" onPress={() => setKept(true)}>
              {t('entities:VIEW_BUILDER.LIST.READOPT.KEEP')}
            </Button>
          </div>
          {/* The note is the button's description, not decoration beside it: it states
              what re-adopting does to the tenant's current version, which is what an
              admin needs before pressing rather than after. */}
          <p
            id="template-drift-readopt-note"
            className="mt-2 text-xs leading-relaxed text-[var(--color-text-secondary)]"
          >
            {t('entities:VIEW_BUILDER.LIST.READOPT.NOTE')}
          </p>
        </>
      ) : kept ? (
        <p className="mt-3 text-xs text-[var(--color-text-secondary)]">
          {t('entities:VIEW_BUILDER.LIST.READOPT.KEPT')}
        </p>
      ) : decision.reasonKey ? (
        // A refusal names its one obstacle and offers no control. The feature has shipped a
        // live-looking dead affordance six times; the reason IS the affordance here.
        <p className="mt-3 text-xs leading-relaxed text-[var(--color-text-secondary)]">
          {t(`entities:${readoptReasonLabelKey(decision.reasonKey)}`)}
        </p>
      ) : null}

      {/* ── The running import ────────────────────────────────────────────
          The live region is mounted UNCONDITIONALLY and starts empty. A `role="status"`
          that appears in the same commit as its first content announces nothing —
          assistive technology has to be watching the region before the text arrives —
          and this is the one message the admin is waiting for. */}
      <p
        className="mt-3 text-xs text-[var(--color-text-secondary)]"
        role="status"
        data-testid="readopt-status"
      >
        {!jobId
          ? ''
          : watcher.unreadable
            ? // A failed job READ is not an in-flight import: saying "importing…" forever
              // is the never-false-flag rule broken in the reassuring direction.
              t('entities:VIEW_BUILDER.LIST.READOPT.STATUS_UNKNOWN')
            : watcher.isPolling
              ? t('entities:VIEW_BUILDER.LIST.READOPT.RUNNING')
              : reAdoptSucceeded(watcher.job)
                ? t('entities:VIEW_BUILDER.LIST.READOPT.DONE')
                : t('entities:VIEW_BUILDER.LIST.READOPT.CHECK_IMPORT')}
      </p>
    </div>
  );
}

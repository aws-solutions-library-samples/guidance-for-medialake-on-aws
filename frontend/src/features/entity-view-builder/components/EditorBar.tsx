/**
 * The editor bar: what is being edited, what state it is in, and the two writes.
 *
 * ## The validation chip is the running truth
 *
 * It reports the LAST write's findings, and it distinguishes three states that are easy
 * to collapse into one:
 *
 * - **clean** — a write came back with no findings;
 * - **unchecked** — a write came back clean but `fieldSetResolved` was false, so the
 *   server SKIPPED every field-level rule. "0 issues" would be a claim nobody made;
 * - **n issues** — with the count, and warnings counted separately because a warning
 *   does not refuse anything.
 *
 * Before the first write there is nothing to report, so the chip says the draft has not
 * been validated rather than implying it passed.
 *
 * ## The Preview button arrived with the surface it opens
 *
 * The editor first shipped without one, deliberately: a button that opens nothing is the dead
 * affordance this feature has removed six times. The preview surface exists now, so the
 * button exists — and it is a TOGGLE, because preview is a mode of the workspace rather
 * than a place you navigate to. The author keeps their library, their inspector and their
 * selection while they look, and comes back to exactly where they were.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import type { FindingsReport } from '../model/findings';

/*
  Decorative glyphs, kept OUT of the locale strings.

  A `←` baked into the copy reaches the accessible name and is read aloud ('left arrow
  Settings'), and it is not a word any locale should have to carry. Declared as named
  constants rather than JSX literals so the no-literal-string rule stays on.
*/
const BACK_GLYPH = '\u2190';
const CRUMB_GLYPH = '\u203A';
const CHECK_GLYPH = '\u2713';

export interface EditorBarProps {
  entityTypeId: string;
  /** The draft's next published version — "Draft v4" is `nextVersion`, not `version`. */
  nextVersion: number | null;
  dirty: boolean;
  saving: boolean;
  publishing: boolean;
  canPublish: boolean;
  /** `null` until a write has been attempted. */
  findings: FindingsReport | null;
  /** Whether the canvas region is currently showing the preview. */
  previewOpen: boolean;
  onSave: () => void;
  onTogglePreview: () => void;
  onPublish: () => void;
  onBack: () => void;
}

export function EditorBar({
  entityTypeId,
  nextVersion,
  dirty,
  saving,
  publishing,
  canPublish,
  findings,
  previewOpen,
  onSave,
  onTogglePreview,
  onPublish,
  onBack,
}: EditorBarProps) {
  const { t } = useI18n(['entities', 'common']);

  return (
    <header
      className="flex items-center gap-3 border-b border-[var(--surface-border)] px-4 py-2.5 surface-backdrop"
      data-testid="builder-editor-bar"
    >
      {/*
        Glyphs live in the MARKUP, aria-hidden, not inside the translated string. A `←`
        baked into the copy reaches the accessible name and is read out ("left arrow
        Settings"), and it is not a word any locale should have to carry.
      */}
      <Button variant="ghost" onPress={onBack} data-testid="builder-back">
        <span aria-hidden="true">{BACK_GLYPH}</span> {t('VIEW_BUILDER.BAR.BACK')}
      </Button>
      <span className="text-[10px] uppercase tracking-[0.08em] text-ev-micro-muted">
        {t('VIEW_BUILDER.BAR.BREADCRUMB')} <span aria-hidden="true">{CRUMB_GLYPH}</span>
      </span>
      <h1 className="text-sm font-semibold text-text" data-testid="builder-title">
        {t('VIEW_BUILDER.BAR.TITLE', { type: entityTypeId })}
      </h1>
      <span
        className="rounded border border-[var(--surface-border)] px-1.5 py-0.5 text-micro-2 font-extrabold uppercase text-ev-micro-muted"
        data-testid="builder-type-chip"
      >
        {entityTypeId}
      </span>
      {nextVersion === null ? null : (
        <span
          className="rounded bg-[var(--surface-bg)] px-1.5 py-0.5 text-micro-2 font-extrabold uppercase text-text-secondary"
          data-testid="builder-draft-pill"
        >
          {t('VIEW_BUILDER.BAR.DRAFT_VERSION', { version: nextVersion })}
        </span>
      )}

      <div className="ml-auto flex items-center gap-2">
        <ValidationChip findings={findings} />
        <Button
          variant="ghost"
          onPress={onSave}
          isDisabled={!dirty || saving}
          data-testid="builder-save"
        >
          {saving ? t('VIEW_BUILDER.BAR.SAVING') : t('VIEW_BUILDER.BAR.SAVE')}
        </Button>
        {/*
          A toggle, and it says which way it is pointing — `aria-pressed` alone would
          leave the label static while the surface underneath changed completely.
        */}
        <Button
          variant="ghost"
          onPress={onTogglePreview}
          aria-pressed={previewOpen}
          data-testid="builder-preview-toggle"
        >
          {previewOpen ? t('VIEW_BUILDER.BAR.EXIT_PREVIEW') : t('VIEW_BUILDER.BAR.PREVIEW')}
        </Button>
        <Button
          variant="primary"
          onPress={onPublish}
          isDisabled={!canPublish || publishing}
          data-testid="builder-publish"
        >
          {publishing ? t('VIEW_BUILDER.BAR.PUBLISHING') : t('VIEW_BUILDER.BAR.PUBLISH')}
        </Button>
      </div>
    </header>
  );
}

function ValidationChip({ findings }: { findings: FindingsReport | null }) {
  const { t } = useI18n('entities');

  if (findings === null) {
    return (
      <span
        className="text-[10px] text-ev-micro-muted"
        data-testid="builder-validation"
        data-validation-state="unvalidated"
      >
        {t('VIEW_BUILDER.BAR.NOT_VALIDATED')}
      </span>
    );
  }

  const blocking = findings.blocking.length;
  const warnings = findings.warnings.length;

  if (blocking === 0 && warnings === 0) {
    const unchecked = !findings.fieldSetResolved;
    return (
      <span
        className={clsx(
          'text-[10px]',
          unchecked ? 'text-ev-micro-muted' : 'text-status-success-text'
        )}
        role="status"
        data-testid="builder-validation"
        data-validation-state={unchecked ? 'unchecked' : 'clean'}
      >
        {unchecked ? (
          t('VIEW_BUILDER.BAR.UNCHECKED')
        ) : (
          <>
            <span aria-hidden="true">{CHECK_GLYPH}</span> {t('VIEW_BUILDER.BAR.CLEAN')}
          </>
        )}
      </span>
    );
  }

  return (
    <span
      className={clsx(
        'text-[10px]',
        blocking > 0 ? 'text-status-error-text' : 'text-text-secondary'
      )}
      // The count a save came back with is the one state change an author most needs
      // told about, and it lands in a corner of the bar they are not looking at.
      role="status"
      data-testid="builder-validation"
      data-validation-state={blocking > 0 ? 'blocking' : 'warnings'}
    >
      {blocking > 0
        ? t('VIEW_BUILDER.BAR.ISSUES', { count: blocking })
        : t('VIEW_BUILDER.BAR.WARNINGS', { count: warnings })}
    </span>
  );
}

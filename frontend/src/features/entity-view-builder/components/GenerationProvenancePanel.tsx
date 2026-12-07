/**
 * What the AI run did, and what the model CLAIMED — kept visibly apart.
 *
 * The provenance account names five things and they do not have the same standing. Two are observations the
 * server's loop made and no model can misreport: which attempt produced the document, what the
 * definition validator refused, whether the facts moved mid-run. Three are the model's own unverified
 * account of its reasoning: an uncalibrated confidence, its assumptions, and its rationale.
 *
 * So this panel has TWO sections with two different headings, and the model's half is labelled as
 * the model's. The alternative — one list of bullet points — would put "0.55 confidence" beside
 * "1 model call, 4 findings repaired" and let an author read the first as a measurement. It is
 * not one: nothing in this system has checked it against an outcome, and the copy says
 * "uncalibrated" in both locales for that reason.
 *
 * ## Why a fallback shows the observations and NO claims
 *
 * On every fallback branch the stored notes are empty, because the model's account describes the
 * document that was thrown away. The outcome line still renders — "the model could not produce a
 * valid page, so the platform's own plan was used" is exactly what an author needs — and the
 * claims section disappears rather than showing a rationale for sections the rules composed.
 */

import { useI18n } from '@/i18n';
import { Chip } from '@/shared/components/ui/primitives';
import type { WizardGenerationProvenance } from '../api/wizard';
import { generationReport } from '../model/wizard';
import {
  confidencePercent,
  hasModelClaims,
  hasProvenance,
  noteLines,
  provenanceFacts,
  rationaleEntries,
} from '../model/generationProvenance';

export interface GenerationProvenancePanelProps {
  provenance: WizardGenerationProvenance | null | undefined;
}

export function GenerationProvenancePanel({ provenance }: GenerationProvenancePanelProps) {
  const { t } = useI18n(['entities']);

  // Nothing to render for a draft that came from a path with no model run. An empty panel would
  // imply a generation that recorded nothing, which is a different and false claim.
  if (!hasProvenance(provenance)) return null;

  const report = generationReport(provenance);
  const facts = provenanceFacts(provenance);
  const confidence = confidencePercent(provenance);
  const assumptions = noteLines(provenance, 'assumptions');
  const questions = noteLines(provenance, 'openQuestions');
  const rationale = rationaleEntries(provenance);
  const findings = provenance.residualFindings ?? [];

  return (
    <div className="space-y-3" data-testid="view-provenance">
      {/* ── What the platform observed ─────────────────────────────────────── */}
      <div>
        <div className="flex flex-wrap items-center gap-2">
          <Chip
            size="sm"
            variant={report.tone === 'success' ? 'success' : 'warning'}
            data-testid="view-provenance-outcome"
          >
            {t(
              provenance.usedModel
                ? 'entities:VIEW_BUILDER.PROVENANCE.BY_MODEL'
                : 'entities:VIEW_BUILDER.PROVENANCE.BY_RULES'
            )}
          </Chip>
          <span className="text-xs text-[var(--color-text-secondary)]">
            {t(`entities:${report.key}`)}
          </span>
        </div>

        {facts.length > 0 ? (
          <dl
            className="mt-2 grid gap-x-4 gap-y-1 sm:grid-cols-2"
            data-testid="view-provenance-facts"
          >
            {facts.map((fact) => (
              <div key={fact.key} className="flex items-baseline justify-between gap-2">
                <dt className="text-[11px] uppercase tracking-[0.06em] text-[var(--color-text-secondary)]">
                  {t(`entities:${fact.key}`)}
                </dt>
                <dd className="min-w-0 truncate font-mono text-[11px] text-[var(--color-text)]">
                  {fact.value}
                </dd>
              </div>
            ))}
          </dl>
        ) : null}

        {findings.length > 0 ? (
          <div className="mt-2" data-testid="view-provenance-findings">
            <h5 className="text-[10px] font-bold uppercase tracking-[0.09em] text-[var(--status-warning-text)]">
              {t('entities:VIEW_BUILDER.PROVENANCE.RESIDUAL', { count: findings.length })}
            </h5>
            <ul className="mt-1 space-y-1">
              {findings.map((finding, index) => (
                <li
                  key={`${String(finding.code ?? '')}-${index}`}
                  className="text-xs text-[var(--color-text-secondary)]"
                >
                  <span className="font-mono">{String(finding.code ?? '')}</span>
                  {finding.message ? ` — ${String(finding.message)}` : null}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>

      {/* ── What the MODEL said. Its own section, labelled as claims. ───────── */}
      {hasModelClaims(provenance) ? (
        <div
          className="rounded-xl border border-dashed border-[var(--surface-border)] p-3"
          data-testid="view-provenance-claims"
        >
          <h5 className="text-[10px] font-bold uppercase tracking-[0.09em] text-[var(--color-text-secondary)]">
            {t('entities:VIEW_BUILDER.PROVENANCE.CLAIMS_TITLE')}
          </h5>
          {/* The one sentence that keeps the number honest. Not a tooltip: an author who does not
              hover would read the percentage as the platform's own estimate. */}
          <p className="mt-1 text-[11px] text-[var(--color-text-secondary)]">
            {t('entities:VIEW_BUILDER.PROVENANCE.CLAIMS_CAVEAT')}
          </p>

          {confidence !== null ? (
            <p
              className="mt-2 text-xs text-[var(--color-text)]"
              data-testid="view-provenance-confidence"
            >
              {t('entities:VIEW_BUILDER.PROVENANCE.CONFIDENCE', { percent: String(confidence) })}
            </p>
          ) : null}

          {rationale.length > 0 ? (
            <div className="mt-2" data-testid="view-provenance-rationale">
              <h6 className="text-[10px] font-semibold uppercase text-[var(--color-text-secondary)]">
                {t('entities:VIEW_BUILDER.PROVENANCE.RATIONALE')}
              </h6>
              <ul className="mt-1 space-y-1">
                {rationale.map((entry) => (
                  <li key={`${entry.target}-${entry.why}`} className="text-xs">
                    {/* The target is a section id or `header`/`graph`/`document`, and the server
                        already dropped entries pointing at sections the document does not have —
                        so this label is always addressable, which is the point. */}
                    <span className="font-mono text-[var(--color-text)]">{entry.target}</span>
                    <span className="text-[var(--color-text-secondary)]">{` — ${entry.why}`}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {assumptions.length > 0 ? (
            <div className="mt-2" data-testid="view-provenance-assumptions">
              <h6 className="text-[10px] font-semibold uppercase text-[var(--color-text-secondary)]">
                {t('entities:VIEW_BUILDER.PROVENANCE.ASSUMPTIONS')}
              </h6>
              <ul className="mt-1 list-inside list-disc space-y-1">
                {assumptions.map((line) => (
                  <li key={line} className="text-xs text-[var(--color-text-secondary)]">
                    {line}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {questions.length > 0 ? (
            <div className="mt-2" data-testid="view-provenance-questions">
              <h6 className="text-[10px] font-semibold uppercase text-[var(--status-warning-text)]">
                {t('entities:VIEW_BUILDER.PROVENANCE.QUESTIONS')}
              </h6>
              <ul className="mt-1 list-inside list-disc space-y-1">
                {questions.map((line) => (
                  <li key={line} className="text-xs text-[var(--color-text-secondary)]">
                    {line}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

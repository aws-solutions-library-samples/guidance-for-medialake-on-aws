/**
 * SearchRationale — why THESE results, and in this order.
 *
 * A hybrid ranking is otherwise unfalsifiable. The same query against the same corpus
 * returns different, equally plausible orderings depending on which channels ran, what
 * each was weighted, how the scores were normalised before being combined, and what the
 * merge and the per-asset cap then removed. Every one of those numbers is already in
 * `searchPlan`; until now none of it reached the user, so the ranking could only be taken
 * on faith.
 *
 * TWO TIERS, because the audiences are different and so is the cost of showing them.
 *
 * 1. **The summary is always visible.** One weight strip and, when an intent model chose
 *    the weights, its own sentence explaining why. This is the part a searcher acts on:
 *    "it weighted visual highest" tells them why a transcript match is below a pixel
 *    match, and tells them the fix is to rephrase rather than to complain about the index.
 *    Putting it behind a click would mean nobody sees it, which is the state we are
 *    fixing.
 * 2. **The detail is disclosed.** Fusion constants, per-channel yield, normalisation,
 *    rerank, merge and cap figures. This is incident and tuning material — necessary, but
 *    it would drown the summary if it were always on screen.
 *
 * WHAT IT REFUSES TO DO
 * - It does not invent an explanation. Every line is gated on the field that backs it, so
 *   a profile with no router, no rerank or no cap simply shows fewer rows rather than
 *   "not applied" filler — the absence of a stage is not a fact worth a line of its own.
 * - It does not paraphrase the model. `reasoning` is prose from a language model, so it is
 *   presented as an attributed quote and never parsed, summarised or corrected.
 * - It does not conflate the two weight layers. `router.modalityWeights` is what the model
 *   decided; `fusion.channelWeights` is the derived per-channel projection of that
 *   decision. They are shown as cause and effect, in that order, because presenting them
 *   as two peer tables invites the reader to look for a disagreement between them.
 */

import { type ReactNode } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Dialog } from '@/config/design-system';
import type { SearchMergeReport, SearchPlan } from '../types';
import { asPercent, toWeightShares, type WeightSlice } from './weightShares';

/**
 * i18n keys for the lexical projections a channel id can name. Static so the EN/FR sync
 * check sees them; an unmapped id falls back to the server label or the id itself.
 */
const PROJECTION_LABEL_KEYS: Readonly<Record<string, string>> = {
  asset: 'RATIONALE.CHANNEL_ASSET_SEARCH',
  segment: 'RATIONALE.CHANNEL_SEGMENT_SEARCH',
  entity: 'RATIONALE.CHANNEL_ENTITY_SEARCH',
};

export interface SearchRationaleProps {
  plan?: SearchPlan;
  /**
   * The page's merge report.
   *
   * Taken as its own prop rather than read from the plan because it is PAGE-scoped where
   * the plan is request-scoped, and the panel labels it as such.
   */
  merge?: SearchMergeReport;
  /**
   * The results toolbar, rendered right-aligned on the same row as the explanation.
   *
   * A slot rather than an import so this component keeps knowing nothing about saved
   * searches, sort menus or card appearance — it hosts them, it does not own them. Kept
   * rendered even when there is no rationale to show (see `nothingToExplain`).
   */
  actions?: ReactNode;
  /**
   * Left-aligned controls that lead the row, ahead of the explanation (e.g. the profile
   * selector). Separate from {@link actions} because these sit with the "what am I
   * searching" context on the left, not with the action buttons on the right — and, like
   * `actions`, they must survive a search with no rationale.
   */
  leadingActions?: ReactNode;
  className?: string;
}

/**
 * The weight strip: one bar, segmented by share, with a legend beneath.
 *
 * A single stacked bar rather than one meter per modality, because the question is how the
 * lanes compare to EACH OTHER. Four separate bars invite reading each in isolation, which
 * is the one reading that does not matter.
 *
 * `aria-hidden` on the bar with the legend carrying the numbers: the bar is a redundant
 * encoding of text that is already present, so announcing both makes a screen reader say
 * everything twice.
 */
function WeightStrip({ slices, testId }: { slices: WeightSlice[]; testId: string }) {
  return (
    <div className="flex flex-col gap-1" data-testid={testId}>
      <div
        className="flex h-1.5 w-full max-w-md overflow-hidden rounded-full border border-border"
        aria-hidden="true"
      >
        {slices.map((slice, index) => (
          <div
            key={slice.key}
            className={clsx(
              // `transition-opacity`, NOT `transition-all`: the inline `width` below changes
              // between renders, and `transition-all` animated it — a layout property, so
              // every frame of the 300ms ramp relaid out the strip, once per slice. Only the
              // opacity ramp is animated now; the width snaps.
              'h-full transition-opacity duration-300',
              // Opacity ramp off ONE token rather than a palette of per-modality colours.
              // The modality set is server-defined and open, so a colour map would need a
              // fallback the moment a new modality appears — and the ordering already
              // carries the ranking.
              index === 0 ? 'bg-primary' : 'bg-primary/60'
            )}
            style={{
              width: `${slice.share * 100}%`,
              // FLOORED, because the ramp is open-ended and the modality list is not ours.
              // `0.85 - index * 0.15` reaches 0.10 at the sixth lane and goes NEGATIVE at
              // the seventh — an invalid CSS value — so two extra server-side modalities
              // would render the tail invisible and three would make it malformed. The
              // floor keeps every lane visible; the legend below carries the exact figures
              // either way, so the ramp only has to suggest an order.
              opacity: index === 0 ? 1 : Math.max(0.35, 0.85 - index * 0.15),
            }}
          />
        ))}
      </div>
      <p className="flex flex-wrap gap-x-2 gap-y-0.5 text-xs text-text-tertiary">
        {slices.map((slice) => (
          <span key={slice.key}>
            {slice.label} {asPercent(slice.share)}
          </span>
        ))}
      </p>
    </div>
  );
}

/** DOM id linking the disclosure button to the panel it controls. */
const DETAIL_PANEL_ID = 'search-rationale-detail';

/**
 * Is there a ranking story worth offering for this plan?
 *
 * Exported because the button that opens the detail no longer lives in this component — it
 * sits beside the result counts, which is where a reader asks the question — and it must not
 * render when there is nothing behind it.
 *
 * **Keyword-only searches are excluded outright.** A lexical search has no channel weights,
 * no router decision, no fusion story a reader can act on; its ranking is field boosts and
 * BM25, which the panel does not explain. It still carries `fusion.strategy` in the plan,
 * which is why gating on that alone offered "Why these results?" on a keyword search and
 * opened a panel with nothing in it but constants.
 */
export function hasSearchRationale(plan?: SearchPlan): boolean {
  if (!plan) return false;
  if (plan.semantic?.applied !== true) return false;
  const fusion = plan.fusion;
  const router = fusion?.router;
  const hasSummary =
    toWeightShares(router?.modalityWeights, (key) => key).length > 0 || Boolean(router?.reasoning);
  if (hasSummary) return true;
  /*
    `fusion.strategy` alone is not an explanation.

    It is always present — `rrf` is the only strategy — so falling back to it offered "Why
    these results?" on a provider-backed profile, where ONE lane produced every row: the
    panel opened to describe a blend that never happened. Fusing means more than one
    contributing channel, so that is what the offer is gated on.
  */
  const contributing = (plan.channels ?? []).filter((channel) => (channel.total ?? 0) > 0).length;
  return Boolean(fusion?.strategy) && contributing > 1;
}

/** One `label: value` row in the disclosed detail. */
function DetailRow({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4 py-0.5">
      <dt className="text-xs text-text-tertiary">{label}</dt>
      <dd className="text-xs text-text-secondary text-right">{value}</dd>
    </div>
  );
}

function DetailSection({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-0.5">
      <h3 className="text-[11px] font-semibold uppercase tracking-wide text-text-tertiary">
        {title}
      </h3>
      <dl className="flex flex-col">{children}</dl>
    </section>
  );
}

/**
 * The ranking detail, as a MODAL rather than an inline disclosure.
 *
 * It was an expander directly beneath the summary, which put a tall block of constants
 * between the header and the first row of results and pushed the grid down the page. The
 * content is reference material read once — the shape a dialog is for — and the button that
 * opens it now sits beside the counts, where the question occurs to the reader.
 */
export function SearchRationaleModal({
  isOpen,
  onClose,
  plan,
  merge,
}: {
  isOpen: boolean;
  onClose: () => void;
  plan?: SearchPlan;
  merge?: SearchMergeReport;
}) {
  const { t } = useI18n(['search']);
  const fusion = plan?.fusion;
  const router = fusion?.router;
  // A friendly name per channel id: the server's index name for a vector lane, the
  // translated projection for a lexical one, and only then the raw id.
  const channelLabels = new Map(
    (plan?.channels ?? []).map((channel) => [channel.channelId, channel.label ?? null] as const)
  );
  const channelLabel = (channelId: string): string => {
    const serverLabel = channelLabels.get(channelId);
    if (serverLabel) return serverLabel;
    const key = PROJECTION_LABEL_KEYS[channelId];
    return key ? t(key) : channelId;
  };
  const channelShares = toWeightShares(fusion?.channelWeights, channelLabel);
  const routerChose = fusion?.weightSource === 'router';
  const contributing = (plan?.channels ?? [])
    .filter((channel) => channel.searched && (channel.documents ?? 0) > 0)
    .sort((left, right) => (right.documents ?? 0) - (left.documents ?? 0));

  // Every section below reads `plan`, and the caller only renders this when
  // `hasSearchRationale(plan)` held — but that is the caller's invariant, not this
  // component's, so it is asserted here rather than assumed.
  if (!plan) return null;

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={t('RATIONALE.PANEL_LABEL')}>
      <h2 className="mb-4 text-lg font-semibold text-[var(--color-text)]">
        {t('RATIONALE.PANEL_LABEL')}
      </h2>
      <div
        id={DETAIL_PANEL_ID}
        className="flex max-h-[60vh] flex-col gap-3 overflow-y-auto pr-1"
        data-testid="search-rationale-detail"
      >
        {(router?.modelId || router?.latencyMs != null) && (
          <DetailSection title={t('RATIONALE.SECTION_INTENT')}>
            {router.modelId && <DetailRow label={t('RATIONALE.MODEL')} value={router.modelId} />}
            {router.latencyMs != null && (
              <DetailRow
                label={t('RATIONALE.DECIDED_IN')}
                value={
                  // Whether it was cached belongs WITH the latency: 5 ms is otherwise an
                  // implausible number for a language model and reads as a bug.
                  router.cached
                    ? t('RATIONALE.LATENCY_CACHED', { ms: router.latencyMs })
                    : t('RATIONALE.LATENCY_MS', { ms: router.latencyMs })
                }
              />
            )}
          </DetailSection>
        )}

        {contributing.length > 0 && (
          <DetailSection title={t('RATIONALE.SECTION_SOURCES')}>
            {contributing.map((channel) => (
              <DetailRow
                key={channel.channelId}
                label={channelLabel(channel.channelId)}
                value={t('RATIONALE.CHANNEL_YIELD', { count: channel.documents ?? 0 })}
              />
            ))}
          </DetailSection>
        )}

        {channelShares.length > 0 && (
          <DetailSection title={t('RATIONALE.SECTION_CHANNEL_WEIGHTS')}>
            {/* Introduced as DERIVED. Without this line the two weight tables read as
      independent settings and the reader hunts for the contradiction. */}
            <p className="pb-1 text-[11px] text-text-tertiary">
              {routerChose ? t('RATIONALE.CHANNEL_WEIGHTS_DERIVED') : ''}
            </p>
            {channelShares.map((slice) => (
              <DetailRow key={slice.key} label={slice.label} value={asPercent(slice.share)} />
            ))}
          </DetailSection>
        )}

        <DetailSection title={t('RATIONALE.SECTION_RANKING')}>
          {fusion?.strategy && (
            <DetailRow
              label={t('RATIONALE.STRATEGY')}
              value={
                fusion.rrfK != null
                  ? t('RATIONALE.STRATEGY_RRF', { k: fusion.rrfK })
                  : fusion.strategy
              }
            />
          )}
          {fusion?.normalization && (
            <DetailRow label={t('RATIONALE.NORMALIZATION')} value={fusion.normalization} />
          )}
          {fusion?.rowsFused != null && (
            <DetailRow
              label={t('RATIONALE.ROWS_FUSED')}
              value={t('RATIONALE.ROWS_FUSED_VALUE', {
                count: fusion.rowsFused,
                depth: fusion.depth ?? 0,
              })}
            />
          )}
          {/* Only when the stage RAN. `requested: false` is the shipped default and
    saying "rerank: not applied" on every search is noise that trains the
    reader to skip the panel. */}
          {plan.rerank?.applied && (
            <DetailRow
              label={t('RATIONALE.RERANK')}
              value={t('RATIONALE.RERANK_APPLIED', {
                model: plan.rerank.model ?? '',
                count: plan.rerank.rowsScored ?? 0,
              })}
            />
          )}
        </DetailSection>

        {(merge?.applied || plan.diversity?.applied) && (
          <DetailSection title={t('RATIONALE.SECTION_SHAPING')}>
            {merge?.applied && (merge.contributors ?? 0) > 0 && (
              <DetailRow
                label={t('RATIONALE.MERGE')}
                value={t('RATIONALE.MERGE_VALUE', {
                  count: merge.moments ?? 0,
                  segments: merge.contributors ?? 0,
                })}
              />
            )}
            {plan.diversity?.applied && plan.diversity.maxRowsPerAsset != null && (
              <DetailRow
                label={t('RATIONALE.PER_ASSET_CAP')}
                value={t('RATIONALE.PER_ASSET_CAP_VALUE', {
                  count: plan.diversity.maxRowsPerAsset,
                  suppressed: plan.diversity.rowsSuppressed ?? 0,
                })}
              />
            )}
          </DetailSection>
        )}

        {plan.keywordPlan?.parsedQuery?.display && (
          <DetailSection title={t('RATIONALE.SECTION_KEYWORDS')}>
            <DetailRow
              label={t('RATIONALE.PARSED_AS')}
              value={<code className="font-mono">{plan.keywordPlan.parsedQuery.display}</code>}
            />
          </DetailSection>
        )}
      </div>
    </Dialog>
  );
}

export function SearchRationale({
  plan,
  actions,
  leadingActions,
  className,
}: SearchRationaleProps) {
  const { t } = useI18n(['search']);

  const fusion = plan?.fusion;
  const router = fusion?.router;

  // Modality labels are translated where known and fall back to the server's own key.
  // A modality set is server-defined and open, so an unknown key must still render — as
  // itself, which is informative — rather than as a missing-translation blank.
  const modalityShares = toWeightShares(router?.modalityWeights, (key) =>
    t(`RATIONALE.MODALITY.${key.toUpperCase()}`, { defaultValue: key })
  );

  const routerChose = fusion?.weightSource === 'router' && modalityShares.length > 0;

  // Nothing to explain: a keyword-only search has no ranking decision to account for beyond
  // the field boosts, and an empty explanation is worse than none. Same predicate the
  // counts-row button uses, so the summary and the button appear and disappear together.
  const nothingToExplain = !hasSearchRationale(plan);
  // ...but the slotted controls must survive that. They are the results toolbar and the
  // profile selector, not part of the explanation, and a keyword-only search still needs
  // them. Returning null on `nothingToExplain` alone would delete them on exactly the
  // searches that have no ranking story to tell.
  if (nothingToExplain && !actions && !leadingActions) return null;

  // The left column renders when there is either an explanation to show or a leading
  // control to host; without this a search with `leadingActions` but no rationale would
  // drop the profile selector entirely.
  const showLeftColumn = !nothingToExplain || Boolean(leadingActions);

  return (
    /*
      Two columns on one row: context on the left, controls on the right.

      LEFT (grows): the profile selector, then the explanation stacked beneath it.
      RIGHT (shrink-0, right-aligned stack): the relevance slider on top, the action
      buttons below — so the whole control cluster occupies two tight rows hard against
      the right edge rather than one long wrapping strip.

      `items-end` so the two columns share a BASELINE AT THE BOTTOM. They used to align at
      the top, which left whichever column was shorter floating beside empty space — the
      right-hand control stack in particular looked like it sat on a row of its own with
      nothing to its left. Aligning at the bottom keeps the last line of the explanation
      level with the last row of buttons however tall either grows.

      `flex-wrap` so the right stack drops below the left on a narrow viewport instead of
      crushing it.
    */
    <div
      className={clsx('flex flex-wrap items-end gap-x-3 gap-y-1.5', className)}
      data-testid="search-rationale"
    >
      {(actions || leadingActions) && (
        // Ordered FIRST in the DOM but painted last via `order`, so keyboard and screen
        // reader users reach the controls before the optional expandable panel rather than
        // after it — the controls are the thing they came to use.
        <div className="order-2 ml-auto flex shrink-0 flex-col items-end gap-1.5">{actions}</div>
      )}
      {showLeftColumn && (
        <div className="order-1 flex min-w-0 flex-1 flex-col gap-1.5">
          {leadingActions && <div className="flex items-center gap-2">{leadingActions}</div>}
          {modalityShares.length > 0 && (
            <div className="flex flex-col gap-1">
              <p className="text-xs text-text-secondary">
                {routerChose ? t('RATIONALE.WEIGHTS_BY_ROUTER') : t('RATIONALE.WEIGHTS_BY_PROFILE')}
              </p>
              <WeightStrip slices={modalityShares} testId="search-rationale-modality-weights" />
            </div>
          )}

          {router?.reasoning && (
            // A QUOTE, visibly attributed. The sentence is a language model's output, so
            // presenting it in the product's own voice would pass off a generated claim as a
            // system fact.
            <blockquote
              className="border-l-2 border-border pl-2 text-xs italic text-text-secondary"
              data-testid="search-rationale-reasoning"
            >
              {router.reasoning}
            </blockquote>
          )}
        </div>
      )}
    </div>
  );
}

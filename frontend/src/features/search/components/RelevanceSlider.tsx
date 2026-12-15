/**
 * RelevanceSlider — how strong a hit has to be to stay on the page.
 *
 * A track with a single thumb, low relevance at the left and high at the right. The value
 * is a FRACTION of the top hit's score, not a raw score: the underlying numbers are
 * RRF-fused (measured 0.00893–0.03217 on one query), so their magnitude tracks channel
 * count and rank depth rather than match quality, and showing them would be showing the
 * user an implementation detail they cannot reason about. See `../relevance`.
 *
 * The end labels are the affordance, not the number. "0.35" answers nothing; "low
 * relevance ←→ high relevance" tells a reader which way to drag and what they will get.
 * They FLANK the track for that reason — the direction is read along the axis it applies
 * to, rather than from a legend sitting underneath it. The live count of what is hidden
 * goes above, centred on the track, and is the feedback that closes the loop; it is why
 * the control does not need to expose a score at all.
 */

import { useId } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Slider } from '@/shared/components/ui/primitives';
import { RELEVANCE_SHOW_ALL, SIMILARITY_MAX, SIMILARITY_MIN } from '../relevance';

export interface RelevanceSliderProps {
  /** Current position, 0 (show everything) to 1 (top hit only). */
  value: number;
  onChange: (value: number) => void;
  /**
   * Rows the gate is currently hiding, for the feedback line.
   *
   * Only meaningful when the gate actually ran — pass 0 when it did not, so the control
   * never reports "0 hidden" in a way that reads as "nothing was weak" when in fact
   * nothing was evaluated.
   */
  hidden?: number;
  /**
   * Whether gating applies to the current ordering at all.
   *
   * False under a non-relevance sort, where a score threshold would remove rows from the
   * middle of the order the user asked for. The control is disabled and says why rather
   * than silently doing nothing when dragged — a dead slider looks broken.
   */
  disabled?: boolean;
  className?: string;
}

export function RelevanceSlider({
  value,
  onChange,
  hidden = 0,
  disabled = false,
  className,
}: RelevanceSliderProps) {
  const { t } = useI18n(['search']);
  // Generated rather than a static id: two of these on one page would otherwise both claim
  // the same id and `aria-describedby` would resolve to whichever mounted first.
  const messageId = useId();

  // One slot, one message, decided here rather than in three sibling branches in the markup.
  // The `data-testid` travels WITH the message so a state that has nothing to say renders the
  // slot without a testid — callers keep asserting presence/absence per state as before.
  const [message, messageTestId] = disabled
    ? [t('RELEVANCE.SORT_UNSUPPORTED'), 'relevance-slider-disabled']
    : hidden > 0
      ? [
          t('RELEVANCE.HIDDEN', { count: hidden, value: value.toFixed(2) }),
          'relevance-slider-hidden',
        ]
      : value <= RELEVANCE_SHOW_ALL
        ? [t('RELEVANCE.SHOWING_ALL'), 'relevance-slider-showing-all']
        : [t('RELEVANCE.MIN_SIMILARITY', { value: value.toFixed(2) }), 'relevance-slider-value'];

  return (
    /*
      A three-column grid, not a flex column, because the feedback line has to centre on the
      TRACK and not on the whole control. The two end labels are different widths — and
      different again in French ("Faible pertinence" / "Forte pertinence") — so centring
      against the full row would sit the message visibly off the thumb's midpoint.
      Addressing the slider's column directly makes it exact in any locale.
    */
    <div
      className={clsx('grid shrink-0 grid-cols-[auto_8rem_auto] items-center gap-x-2', className)}
      data-testid="relevance-slider"
    >
      {/* Row 1: the consequence, above the track and centred on it. Height is reserved
          whether or not there is a message, so the header does not jump by a line the moment
          the gate starts or stops hiding rows.

          ANNOUNCED, not just drawn. This component's whole argument for exposing no number is
          that the hidden-count closes the loop — but that loop was visual only: a screen
          reader got the slider's value and never the consequence, nor the reason the control
          was dead under a non-relevance sort. `aria-describedby` carries it on focus, and
          `aria-live="polite"` reports it when it changes without interrupting the value
          announcement the slider already makes. */}
      <div
        className={clsx(
          'col-start-2 row-start-1 h-3.5',
          'whitespace-nowrap text-center text-[10px] leading-[0.875rem] text-text-tertiary'
        )}
        id={messageId}
        aria-live="polite"
        data-testid={messageTestId}
      >
        {message}
      </div>

      {/* Row 2: the ends of the scale flank the track, so which way to drag is legible
          without reading a legend underneath it. `whitespace-nowrap` because both labels are
          two words in every locale and the narrow column wrapped them onto a second line,
          which is what made a one-line control three lines tall. */}
      <span className="col-start-1 row-start-2 whitespace-nowrap text-[10px] text-text-tertiary">
        {t('RELEVANCE.LOW')}
      </span>
      <div className="col-start-2 row-start-2">
        <Slider
          // Deliberately no `label`, which would make the primitive render a value readout
          // in the grid beside it. The number is the thing this control is hiding.
          aria-label={t('RELEVANCE.LABEL')}
          // Only when there is something to describe — pointing at an empty slot would
          // announce the control as having a description it does not have.
          aria-describedby={message ? messageId : undefined}
          value={value}
          onChange={(next) => onChange(Array.isArray(next) ? next[0] : next)}
          minValue={SIMILARITY_MIN}
          maxValue={SIMILARITY_MAX}
          // 0.05 rather than continuous: each notch is a visible change in the list, and a
          // continuous slider re-gates on every pixel of drag, which on a virtualized grid
          // is a re-measure per frame for a distinction nobody can see.
          step={0.01}
          isDisabled={disabled}
        />
      </div>
      <span className="col-start-3 row-start-2 whitespace-nowrap text-[10px] text-text-tertiary">
        {t('RELEVANCE.HIGH')}
      </span>
    </div>
  );
}

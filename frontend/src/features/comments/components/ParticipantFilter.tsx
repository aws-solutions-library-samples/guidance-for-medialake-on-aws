/**
 * ParticipantFilter — multi-select chips for everyone who has participated in a
 * subject's discussion (authored a root comment OR a reply).
 *
 * All participants are ON by default. Deselecting narrows the thread list to
 * threads that at least one still-selected participant took part in — and a
 * matching thread is always shown WHOLE (root plus every reply), so picking your
 * own name shows the full context of the conversations you engaged in rather
 * than your messages in isolation.
 *
 * State is tracked as the set of DESELECTED ids rather than selected ones, so
 * "all on" is the empty set. That keeps the default correct as comments load
 * asynchronously and means a participant who appears later (a live arrival) is
 * automatically included instead of silently filtered out.
 */

import { Users } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';

/**
 * Matches the panel toolbar's chip metrics, minus the extra horizontal padding —
 * these chips carry a name plus a count and there can be several, so they stay
 * tight to keep the row from wrapping in the narrow panel.
 */
const CHIP_CLASSES = 'h-5 min-w-0 gap-1 rounded-full border border-border px-2 text-[10px]';

export interface Participant {
  id: string;
  name: string;
  /** Number of comments (roots + replies) this person authored on the subject. */
  count: number;
}

export interface ParticipantFilterProps {
  participants: Participant[];
  /** Ids explicitly turned OFF. Empty means everyone is shown. */
  deselected: Set<string>;
  onToggle: (id: string) => void;
  onReset: () => void;
}

export function ParticipantFilter({
  participants,
  deselected,
  onToggle,
  onReset,
}: ParticipantFilterProps) {
  const { t } = useI18n(['assets']);

  // Nothing to filter by until at least two people have taken part.
  if (participants.length < 2) return null;

  const anyDeselected = deselected.size > 0;

  return (
    <div className="flex flex-col gap-1" data-testid="participant-filter">
      <div className="flex items-center justify-between">
        <span className="flex items-center gap-1.5 text-[10px] font-medium text-text-tertiary">
          <Users size={11} aria-hidden="true" />
          {t('DETAIL.COMMENTS.FILTER_BY_PARTICIPANT')}
        </span>
        {anyDeselected && (
          <button
            type="button"
            className="text-[10px] text-primary hover:underline"
            onClick={onReset}
            data-testid="participant-filter-reset"
          >
            {t('DETAIL.COMMENTS.SHOW_ALL')}
          </button>
        )}
      </div>

      <div
        className="flex flex-wrap items-center gap-x-1 gap-y-0.5"
        role="group"
        aria-label={t('DETAIL.COMMENTS.FILTER_BY_PARTICIPANT')}
      >
        {participants.map((p) => {
          const on = !deselected.has(p.id);
          return (
            <Button
              key={p.id}
              variant={on ? 'primary' : 'ghost'}
              size="sm"
              onPress={() => onToggle(p.id)}
              // The primitive carries no pressed state of its own, so the
              // selection would otherwise be visual-only for screen readers.
              aria-pressed={on}
              className={CHIP_CLASSES}
              data-testid={`participant-chip-${p.id}`}
            >
              {p.name}
              {/*
                Count contrast: inherits the chip's own text colour at reduced
                opacity instead of a fixed tertiary token. A fixed grey was
                near-invisible on the selected chip's filled background, and
                currentColor adapts to both the selected and unselected variants.
                `tabular-nums` keeps widths stable as counts change.
              */}
              <span className="tabular-nums opacity-60">{p.count}</span>
            </Button>
          );
        })}
      </div>
    </div>
  );
}

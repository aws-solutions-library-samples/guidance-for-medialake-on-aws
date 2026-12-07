/**
 * CardBadges — file-type / duration badges.
 *
 * Three placements:
 * - 'overlay' — absolute top-right over the media area (collections etc.,
 *   where nothing interactive lives under that corner)
 * - 'overlay-center' — absolute top-center over the media. Asset cards use
 *   this: the media CORNERS host interactive controls (status chip and
 *   selection top-left, the stamp player's own mute/play bottom corners),
 *   so the top middle is the one safe overlay slot.
 * - 'inline'  — a static strip in the card body.
 *
 * Uses the theme's card badge tokens so badges stay readable everywhere.
 */

import { clsx } from 'clsx';
import { CARD_TOKENS, tokenVar } from '../tokens';

export interface CardBadgesProps {
  /** Short labels, already localized/formatted (e.g. "Video", "02:31"). */
  badges: string[];
  /**
   * 'overlay' = absolute top-right over media;
   * 'overlay-center' = absolute top-center over media;
   * 'inline' = static row.
   */
  placement?: 'overlay' | 'overlay-center' | 'inline';
  className?: string;
  /** Test id on the container, for surfaces that assert on a specific badge group. */
  'data-testid'?: string;
}

const PLACEMENT_CLASSES: Record<NonNullable<CardBadgesProps['placement']>, string> = {
  overlay: 'pointer-events-none absolute right-2 top-2 z-10 flex flex-wrap justify-end gap-1',
  'overlay-center':
    'pointer-events-none absolute inset-x-2 top-2 z-10 flex flex-wrap justify-center gap-1',
  inline: 'pointer-events-none flex flex-wrap items-center gap-1 px-2.5 pt-2',
};

export function CardBadges({
  badges,
  placement = 'overlay',
  className,
  'data-testid': testId,
}: CardBadgesProps) {
  const visible = badges.filter(Boolean);
  if (visible.length === 0) return null;

  return (
    <div
      className={clsx(PLACEMENT_CLASSES[placement], className)}
      data-slot="card-badges"
      data-placement={placement}
      data-testid={testId}
    >
      {visible.map((badge) => (
        <span
          key={badge}
          className="inline-flex items-center rounded-md px-1.5 py-0.5 text-[10px] font-medium backdrop-blur-sm"
          style={{
            background: tokenVar(CARD_TOKENS.badgeBackground),
            color: tokenVar(CARD_TOKENS.badgeText),
          }}
        >
          {badge}
        </span>
      ))}
    </div>
  );
}

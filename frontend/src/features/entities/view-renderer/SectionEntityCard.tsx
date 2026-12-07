/**
 * THE entity card, as a section renders it.
 *
 * ## Why this exists
 *
 * Three sections draw a card that stands for an entity — `relationship-list`'s `cards`
 * renderer, `hierarchy-cards`, and anything added next — and they had each made their own
 * choices: one drew `PresentationCard`, another `CompactEntityCard` inside a
 * `CardConfigProvider`, and each read the "show card details" preference separately. The
 * reader saw two different cards for the same kind of thing on one page, and a fourth
 * section would have guessed a third time.
 *
 * So there is one component. A section supplies the model and the identity; everything about
 * how an entity card LOOKS lives here and in the card it delegates to:
 *
 * - the card component itself (`PresentationCard`, which is also what the entities LIST
 *   draws, so a person looks the same wherever you meet them);
 * - the square box and the fit, which are the props that let that card render with no
 *   `CardConfigProvider` at all;
 * - the page-scoped "show card details" preference, read ONCE here rather than per section;
 * - the cued poster, passed through from the section's page-level resolver.
 *
 * The column ladder that decides card SIZE is the other half of the same story, and it lives
 * in exactly one place too: `SKELETON_GRIDS`' shared tier constants, which every card grid
 * and its height placeholder read together.
 *
 * ## What it deliberately does not own
 *
 * Navigation. A relationship row pivots through `CounterpartLink` (which carries the
 * tombstone treatment and the pivot telemetry for an edge), an ancestor through a plain
 * `Link` (an ancestry node is a smaller shape with no `relationshipId` to report). Wrapping
 * this component is how a section says which; a card that navigated itself would have to be
 * told, and the two callers would drift again.
 */

import { useShowEntityMetadata } from '@/stores/cardPreferencesStore';
import { PresentationCard } from '../components/PresentationCard';
import type { EntityCardModel } from '../model/entityCard';
import type { EntityIdentity } from './identity';

export interface SectionEntityCardProps {
  model: EntityCardModel;
  /** Resolved by the section from ONE catalog read, not looked up per card. */
  identity: EntityIdentity;
  /**
   * The frame at this entity's cue, from the section's page-level resolver
   * (`useCuedPosterResolver`). `null` when there is none — the card falls back to whatever
   * thumbnail the model carries.
   */
  cuedPosterUrl?: string | null;
}

export function SectionEntityCard({
  model,
  identity,
  cuedPosterUrl = null,
}: SectionEntityCardProps) {
  /*
    The header's `⋯` "Hide card details" toggle. Read HERE so every card-drawing section
    honours it identically and none has to remember to — it used to be wired in one section
    and absent from the other, so the toggle worked on participants and did nothing to an
    ancestry chain on the same page.
  */
  const showMetadata = useShowEntityMetadata();
  return (
    <PresentationCard
      model={model}
      identity={identity}
      showMetadata={showMetadata}
      cuedPosterUrl={cuedPosterUrl}
    />
  );
}

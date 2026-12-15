/**
 * `sequence-strip` — prev · current · next, with a NON-INTERACTIVE current.
 *
 * ## No ordinal, no sibling lookup, no contract change
 *
 * The epics closure table asks for a "sequential prev/next contract", and the model
 * that satisfies it needs nothing new: **a sequential relationship type whose
 * OUTGOING edge is `next` and whose INCOMING edge is `prev`.** Both neighbours are
 * one hop from the page entity, so the strip issues two reads on the same
 * `relationshipType` — one per direction — and takes the first row of each.
 *
 * That is also why `direction` is absent from the profile for this component: the
 * strip is the one consumer that needs both. And it is exactly the jump-chip count
 * rule (`min(count, 2)` = "linked neighbour count (0–2)").
 *
 * See {@link SEQUENCE_STRIP_DIRECTIONS} for what this assumes about how a
 * sequential type is authored, which nothing in `RelationshipType` can currently
 * state.
 *
 * ## The current card is not a link, and that is the assertion
 *
 * It is the page you are already on. A link to here would be a no-op navigation
 * that steals a tab stop, so the middle card is a `<span>` with
 * `aria-current="page"` — the same treatment `EntityBreadcrumb` gives its last
 * crumb.
 */

import { clsx } from 'clsx';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { useI18n } from '@/i18n';
import type { ViewComponentProps } from '../componentContract';
import { resolveTitle } from '../headerBindings';
import { useEntityIdentity } from '../identity';
import { SectionErrorState } from '../ViewSection';
import {
  CounterpartLink,
  RelationshipEmpty,
  RelationshipUnbound,
  RelationshipUnpublished,
} from './RelationshipChrome';
import { SEQUENCE_STRIP_DIRECTIONS, counterpartTitle } from './relationshipSectionModel';
import { useRelationshipSection } from './useRelationshipSection';
import { InterviewRangeLink } from './InterviewRangeLink';

const CARD = 'flex min-w-0 flex-1 flex-col gap-0.5 rounded-lg border p-2 text-[12.5px]';

export function SequenceStripSection({ section, entityId, entity, summary }: ViewComponentProps) {
  const { t } = useI18n('entities');
  const identity = useEntityIdentity(entity?.entityTypeId || summary?.entityType);
  // One row per side is all the strip draws. The skeleton for this key is a STATIC
  // 90px, so there is nothing for a preview size to keep in step with here — 1 is
  // the honest request size rather than a number borrowed from the list default.
  const previewSize = 1;
  const prev = useRelationshipSection({
    section,
    entityId,
    entity,
    summary,
    previewSize,
    direction: SEQUENCE_STRIP_DIRECTIONS.prev,
  });
  const next = useRelationshipSection({
    section,
    entityId,
    entity,
    summary,
    previewSize,
    direction: SEQUENCE_STRIP_DIRECTIONS.next,
  });

  if (prev.profile === null) return <RelationshipUnbound sectionId={section.id} />;
  if (prev.isUnpublished) {
    return (
      <RelationshipUnpublished
        sectionId={section.id}
        relationshipType={prev.profile.relationshipType}
      />
    );
  }

  const untitled = t('VIEW_RENDERER.UNTITLED_ENTITY');
  const previousRow = prev.rows[0];
  const nextRow = next.rows[0];

  // Either side failing fails the strip: a strip missing one neighbour with no
  // explanation would read as "there is nothing that way", which is a claim.
  if (prev.isError || next.isError) {
    return (
      <SectionErrorState
        onRetry={() => {
          prev.refetch();
          next.refetch();
        }}
      />
    );
  }

  // BOTH halves have to have ANSWERED with nothing. `!isPending` would have been
  // wrong twice over: a held or disabled query is `pending` forever, and "no
  // neighbour either way" is a claim about a sequence, not a description of a wait.
  if (prev.isEmpty && next.isEmpty) {
    return (
      <RelationshipEmpty
        sectionId={section.id}
        label={section.label || t('VIEW_RENDERER.UNTITLED_SECTION')}
        // No direction gate here: the strip forces both halves and a new neighbour
        // is an OUTGOING `next` edge from this entity, which the dialog can create.
        canLink={summary?.actions?.link === true}
      />
    );
  }

  /*
    The page entity's own title, through the header's binding resolver rather than
    a second guess at the same string.

    `header` is passed as `undefined` because a section CANNOT see it:
    `ViewComponentProps` is frozen and carries no definition body. So a view that
    sets `header.titleBinding` would title its `h1` from that binding while this
    card titles from the Presentation Block — recorded as a residual, since the fix
    is a header-bindings channel on `ViewSurfaceContext`, not a wider props shape.
  */
  const currentTitle = resolveTitle(entity, undefined, identity.presentation, identity.label);
  // `previousRow`/`nextRow` capture below is what keeps the neighbour slots'
  // relationshipType on the pivot telemetry — the row IS the edge.
  return (
    // No `aria-label` here: `ViewSection` already names the `<section>` this sits
    // inside, and a second label on a role-less div is either ignored or duplicate
    // noise depending on the engine.
    <div data-testid={`sequence-strip-${section.id}`} className="flex items-stretch gap-2">
      {previousRow ? (
        <CounterpartLink
          entityId={entityId}
          row={previousRow}
          via="sequence-strip"
          testId={`sequence-strip-prev-${section.id}`}
          className={clsx(
            CARD,
            'border-[var(--surface-border)] bg-[var(--surface-bg)] hover:bg-[var(--surface-bg-hover)]'
          )}
        >
          <span className="flex items-center gap-0.5 text-micro-1 font-extrabold uppercase tracking-[0.08em] text-ev-micro-muted">
            <ChevronLeft aria-hidden="true" className="size-3" />
            {t('VIEW_RENDERER.SEQUENCE_PREVIOUS')}
          </span>
          <span className="truncate font-semibold text-text">
            {counterpartTitle(previousRow, untitled)}
          </span>
        </CounterpartLink>
      ) : (
        <SequenceEdge sectionId={section.id} side="prev" />
      )}
      {previousRow ? <InterviewRangeLink row={previousRow} className="self-center" /> : null}

      {/* The current entity — a `<span>`, never an anchor. */}
      <span
        data-testid={`sequence-strip-current-${section.id}`}
        aria-current="page"
        className={clsx(CARD, 'border-[var(--color-primary)] bg-[var(--surface-raised-bg)]')}
      >
        <span className="text-micro-1 font-extrabold uppercase tracking-[0.08em] text-ev-micro-muted">
          {t('VIEW_RENDERER.SEQUENCE_CURRENT')}
        </span>
        <span className="truncate font-extrabold text-text">{currentTitle}</span>
      </span>

      {nextRow ? (
        <CounterpartLink
          entityId={entityId}
          row={nextRow}
          via="sequence-strip"
          testId={`sequence-strip-next-${section.id}`}
          className={clsx(
            CARD,
            'items-end border-[var(--surface-border)] bg-[var(--surface-bg)] hover:bg-[var(--surface-bg-hover)]'
          )}
        >
          <span className="flex items-center gap-0.5 text-micro-1 font-extrabold uppercase tracking-[0.08em] text-ev-micro-muted">
            {t('VIEW_RENDERER.SEQUENCE_NEXT')}
            <ChevronRight aria-hidden="true" className="size-3" />
          </span>
          <span className="max-w-full truncate font-semibold text-text">
            {counterpartTitle(nextRow, untitled)}
          </span>
        </CounterpartLink>
      ) : (
        <SequenceEdge sectionId={section.id} side="next" />
      )}
      {nextRow ? <InterviewRangeLink row={nextRow} className="self-center" /> : null}
    </div>
  );
}

/**
 * The end of the sequence — a labelled, non-interactive slot.
 *
 * Rendered rather than omitted so the strip keeps its three-slot shape: a strip
 * that silently collapsed to two cards would make "this is the last episode" look
 * like a layout accident. Nothing to click, and nothing claimed beyond "there is no
 * neighbour this way".
 */
function SequenceEdge({ sectionId, side }: { sectionId: string; side: 'prev' | 'next' }) {
  const { t } = useI18n('entities');
  return (
    <span
      data-testid={`sequence-strip-${side}-end-${sectionId}`}
      className={clsx(
        CARD,
        'items-center justify-center border-dashed border-[var(--surface-border)] text-micro-1 text-ev-micro-muted'
      )}
    >
      {t('VIEW_RENDERER.SEQUENCE_END')}
    </span>
  );
}

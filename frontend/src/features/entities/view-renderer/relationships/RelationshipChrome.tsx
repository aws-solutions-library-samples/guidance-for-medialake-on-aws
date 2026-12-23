/**
 * The frame chrome every relationship section shares — the count line, the
 * overflow footer, the three non-list states, and the row/card anchor.
 *
 * Role two of the section split (model → chrome → thin key components). It is
 * here rather than duplicated four times because these are exactly the parts a
 * reviewer has to be able to check ONCE: which state a reader sees, whether a row
 * is a real anchor, and whether the counts on screen agree.
 *
 * `ViewSection.tsx` already owns the `<section>` frame, the focusable `<h2>`, the
 * `aria-label`, per-section telemetry and the `FeatureErrorBoundary`. **Nothing in
 * this file renders a second `<section>` or `<h2>`.** The count line is section
 * CONTENT that sits above the list — which is what "counts render in section
 * headers before lists" resolves to inside that frame.
 *
 * ## The three states must not look alike
 *
 * A reader has to be able to tell "nobody configured this" from "this is
 * configured and genuinely empty" from "this failed":
 *
 * - {@link RelationshipUnbound} — dashed border, `relationship-unbound-{id}`,
 *   mirroring `MetadataTableSection`'s register for the same authoring gap.
 * - {@link RelationshipEmpty} — the DESIGNED empty state,
 *   `relationship-empty-{id}`, centred, with the capability-gated CTA.
 * - `SectionErrorState` from `../ViewSection` — `section-error`, with a retry.
 *   A query error is not a thrown error, so it never reaches the boundary; the
 *   component renders it (the `sectionTimeout.test.tsx` harness is the precedent).
 *
 * {@link RelationshipPending} is the fourth, and it is not one of the three: it is
 * the absence of an answer, and it exists so that absence can never be mistaken for
 * one of them.
 *
 * Only components are exported, so this file spends none of the zero-headroom
 * `react-refresh/only-export-components` budget.
 */

import { clsx } from 'clsx';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { ChevronRight, Link2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Chip, Skeleton } from '@/shared/components/ui/primitives';
import { formatDate } from '@/shared/utils';
import { usePermission } from '@/authorization';
import type { RelationshipSectionRow } from '../../api';
import { usePersonName } from '../../api/people';
import { useCountRepeatsBand } from '../bandCounts';
import { AUTHORING_GAP_CLASS, DESIGNED_EMPTY_CLASS } from '../emptyBlocks';
import { sectionSkeletonHeight } from '../sectionSkeletons';
import { edgeDateText } from '../edgeDates';
import { trackPivotNavigation } from '../telemetry';
import type { ViewSectionDefinition } from '../types';
import { useViewSurface } from '../ViewSurfaceContext';
import {
  isInTrash,
  isTombstone,
  linkedByLabel,
  linkedByNeedsDirectory,
  type EdgeCell,
  type OverflowFooter,
} from './relationshipSectionModel';

/**
 * No `relationshipProfile`, or one with no `relationshipType`.
 *
 * The honest authoring gap: without a type there is nothing to read and no legal
 * request to issue (the route requires `relationshipType`). Same dashed-border
 * register as `MetadataTableSection`'s unbound state, so the two read as the same
 * class of problem.
 */
export function RelationshipUnbound({ sectionId }: { sectionId: string }) {
  const { t } = useI18n('entities');
  return (
    <div className={AUTHORING_GAP_CLASS} data-testid={`relationship-unbound-${sectionId}`}>
      <p className="text-xs font-medium text-text-secondary">
        {t('VIEW_RENDERER.RELATIONSHIP_UNBOUND')}
      </p>
      <p className="mt-1 text-micro-1 text-ev-micro-muted">
        {t('VIEW_RENDERER.RELATIONSHIP_UNBOUND_DESC')}
      </p>
    </div>
  );
}

/**
 * The section binds a relationship type this tenant does not publish.
 *
 * Only an AUTHOR sees it: the reader leaves such a section out of the page
 * (`visibleSectionsOf`), because a reader can do nothing about a contract the tenant never
 * installed. The builder's preview keeps every section, so it says why this one would not
 * appear — the same authoring-gap register as {@link RelationshipUnbound}.
 */
export function RelationshipUnpublished({
  sectionId,
  relationshipType,
}: {
  sectionId: string;
  relationshipType: string;
}) {
  const { t } = useI18n('entities');
  return (
    <div className={AUTHORING_GAP_CLASS} data-testid={`relationship-unpublished-${sectionId}`}>
      <p className="text-xs font-medium text-text-secondary">
        {t('VIEW_RENDERER.RELATIONSHIP_UNPUBLISHED')}
      </p>
      <p className="mt-1 text-micro-1 text-ev-micro-muted">
        {t('VIEW_RENDERER.RELATIONSHIP_UNPUBLISHED_DESC', { relationshipType })}
      </p>
    </div>
  );
}

/**
 * The section is configured but nothing on screen is an answer yet.
 *
 * Two situations reach it, and neither may be drawn as one of the three states:
 * the direction is still being decided (the catalog has not answered), or the read
 * is in flight. Both are "we do not know", and the designed empty state says "we
 * know, and it is nothing" — a claim this section exists to make correctly.
 *
 * Sized from the SAME `sectionSkeletons` entry the lazy placeholder used, so the
 * section does not change height when the rows arrive. Same shape as
 * `HierarchyCardsSection`'s summary-pending state, for the same reason.
 */
export function RelationshipPending({ section }: { section: ViewSectionDefinition }) {
  return (
    <div data-testid={`relationship-pending-${section.id}`}>
      <Skeleton variant="rectangular" height={`${sectionSkeletonHeight(section)}px`} />
    </div>
  );
}

/**
 * The DESIGNED empty state — radius 12, pad 22×16, centred, with a
 * capability-gated CTA.
 *
 * `canLink` is the caller's effective capability, read from the context summary's
 * `actions.link` and **fail-closed**: an absent key means the affordance was not
 * evaluated, so it must not render. Same two-key discipline as inline editing —
 * the author placed the section, the caller's capability decides the CTA. The
 * caller ANDs one more condition in: `LinkRelationshipDialog` makes the page entity
 * the source, so an `incoming` section's own type is not even in its picker (see
 * the callers).
 *
 * The CTA goes through `ViewSurfaceContext` rather than mounting its own dialog,
 * so four empty sections cannot open four dialogs.
 *
 * `counterpartTypes` names the kinds that WOULD show up here (the empty-state voice: "shoots,
 * broadcasts and screenings will appear here when linked"), resolved from the
 * relationship type's far endpoint. It is only affordable because the catalog is
 * already a dependency of the direction; when the endpoint is unconstrained or the
 * type is not in the catalog it is empty and the generic sentence stands.
 */
export function RelationshipEmpty({
  sectionId,
  label,
  canLink,
  counterpartTypes,
}: {
  sectionId: string;
  /** The section's own label, so the copy names what is missing. */
  label: string;
  canLink: boolean;
  /** Resolved counterpart type LABELS, already humanized. Empty = say it generically. */
  counterpartTypes?: readonly string[];
}) {
  const { t } = useI18n('entities');
  const surface = useViewSurface();
  const types = counterpartTypes ?? [];
  return (
    <div className={DESIGNED_EMPTY_CLASS} data-testid={`relationship-empty-${sectionId}`}>
      <p className="text-[11.5px] font-extrabold text-text-secondary">
        {t('VIEW_RENDERER.RELATIONSHIP_EMPTY', { label })}
      </p>
      {/*
        Both keys are LITERALS inside `t(` — a computed key would be invisible to
        `check-i18n-keys.mjs`, so a missing translation would ship unnoticed.
      */}
      <p
        className="mt-1 text-[11px] text-ev-micro-muted"
        data-testid={`relationship-empty-desc-${sectionId}`}
      >
        {types.length > 0
          ? t('VIEW_RENDERER.RELATIONSHIP_EMPTY_DESC_TYPES', { types: types.join(', '), label })
          : t('VIEW_RENDERER.RELATIONSHIP_EMPTY_DESC', { label })}
      </p>
      {canLink ? (
        <Button
          variant="ghost"
          size="sm"
          onPress={() => surface.openLinkRelationship()}
          data-testid={`relationship-empty-cta-${sectionId}`}
          className="mt-2 h-7 min-w-0 px-2 text-micro-1"
        >
          <Link2 aria-hidden="true" className="size-3" />
          {t('VIEW_RENDERER.RELATIONSHIP_EMPTY_CTA')}
        </Button>
      ) : null}
    </div>
  );
}

/**
 * The SUMMARY-borne row count, rendered above the list.
 *
 * "Counts render in section headers before lists" is only true if the number does
 * not come from the section read — so this renders from `groupCounts`'
 * `sectionPrimaryCount`, which is summary-only, and is therefore on screen while
 * the section query is still pending.
 *
 * It is left out when the section is the only counted member of a drawn group band and
 * the band already shows the same number (`bandCounts.ts`): the same figure twice, one
 * above the other, reads as two different facts.
 *
 * `null` = countless, which renders nothing. `0` is a REAL zero and renders — the
 * same rule the jump-chip badge keeps ("a gap, not a hidden section").
 */
export function RelationshipCount({
  sectionId,
  count,
}: {
  sectionId: string;
  count: number | null;
}) {
  const { t } = useI18n('entities');
  const repeatsBand = useCountRepeatsBand(sectionId, count);
  if (count === null || repeatsBand) return null;
  return (
    <p
      data-testid={`relationship-count-${sectionId}`}
      className="text-micro-1 font-bold text-ev-micro-muted"
    >
      {t('VIEW_RENDERER.RELATIONSHIP_COUNT', { count })}
    </p>
  );
}

/**
 * "N of M · View all ›" — rendered iff `M > previewSize`.
 *
 * "View all ›" is an in-section EXPAND, not a navigation: there is no
 * relationship-list route, so it re-reads at `profile.pageSize ?? 25`. Once
 * expanded the button is gone and the numbers stand as the record of what is
 * loaded — there is no infinite-query hook for this endpoint, so there is no
 * honest second page to offer.
 */
export function RelationshipFooter({
  sectionId,
  footer,
  expanded,
  onExpand,
}: {
  sectionId: string;
  footer: OverflowFooter;
  expanded: boolean;
  onExpand: () => void;
}) {
  const { t } = useI18n('entities');
  if (!footer.show) return null;
  return (
    <div
      data-testid={`relationship-footer-${sectionId}`}
      className="mt-2 flex items-center gap-1.5 border-t border-[var(--surface-border)] pt-1.5 text-micro-1 text-ev-micro-muted"
    >
      <span data-testid={`relationship-footer-count-${sectionId}`}>
        {t('VIEW_RENDERER.RELATIONSHIP_SHOWING', { shown: footer.shown, total: footer.total })}
      </span>
      {expanded ? null : (
        <Button
          variant="unstyled"
          onPress={onExpand}
          data-testid={`relationship-view-all-${sectionId}`}
          className="inline-flex items-center gap-0.5 rounded text-primary hover:underline"
        >
          {t('VIEW_RENDERER.RELATIONSHIP_VIEW_ALL')}
          <ChevronRight aria-hidden="true" className="size-3" />
        </Button>
      )}
    </div>
  );
}

/**
 * The counterpart anchor — the ONE navigation element every row, card and strip
 * neighbour goes through.
 *
 * **A real `Link`, never a `<div onClick={navigate}>`.** Middle-click, cmd-click,
 * copy-link, focus order and the status-bar href are all things an anchor gives
 * for free and a click handler silently removes. Copied from the header's
 * `EntityBreadcrumb`: `to="/metadata/entities/$entityId"`, `params`, and an
 * `onClick` that ONLY emits telemetry — navigation is the `Link`'s job.
 *
 * **A tombstoned counterpart is a plain `<span>`**, `data-tombstone="true"`,
 * `italic opacity-70` — the same treatment, because a tombstoned row has no live
 * target and a link into a 404 is the platform tombstone rule's one prohibition.
 * This is the explicit exception.
 *
 * The marking is also TEXT (`sr-only`), not only style and a data attribute.
 * Neither of those reaches a screen reader, so without it the only difference an
 * assistive-technology user could perceive between a deleted counterpart and a
 * live one was the ABSENCE of a link — and an absence is not a signal. The key is
 * shared with the graph list and the breadcrumb so the phrasing cannot drift
 * between the four surfaces that state the same fact.
 */
export function CounterpartLink({
  entityId,
  row,
  via,
  className,
  style,
  testId,
  children,
}: {
  /** The PAGE entity id — the pivot telemetry's `from`. */
  entityId: string;
  row: RelationshipSectionRow;
  /** What was clicked: `relationship-row` / `relationship-card` / `relationship-chip` / `sequence-strip`. */
  via: string;
  className?: string;
  /** For the chip renderer's identity tint, which is a computed custom property, not a class. */
  style?: React.CSSProperties;
  testId: string;
  children: React.ReactNode;
}) {
  const { t } = useI18n('entities');
  const targetId = row.counterpart.entityId;
  const inTrash = isInTrash(row) && Boolean(targetId);
  // `isTombstone` is the model's, so the flag is read in exactly one place; the
  // missing-id arm is the same class of problem (there is nothing to link to). A
  // counterpart in Trash is the exception: its page opens read-only, so it links.
  if ((isTombstone(row) && !inTrash) || !targetId) {
    return (
      <span
        data-testid={testId}
        data-tombstone="true"
        className={clsx(className, 'italic opacity-70')}
        style={style}
      >
        {children}
        <span className="sr-only">{t('VIEW_RENDERER.GRAPH_TOMBSTONE_ANNOUNCEMENT')}</span>
      </span>
    );
  }
  return (
    <Link
      to="/metadata/entities/$entityId"
      params={{ entityId: targetId }}
      data-testid={testId}
      className={className}
      style={style}
      onClick={() =>
        trackPivotNavigation({
          fromEntityId: entityId,
          toEntityId: targetId,
          via,
          // The optional param that exists for this story — the breadcrumb never
          // passes it, and a pivot metric with no edge type cannot answer which
          // relationship people actually traverse.
          relationshipType: row.relationshipType,
        })
      }
    >
      {children}
      {inTrash ? (
        <span
          className="ml-2 shrink-0 rounded-full border border-[var(--surface-border)] px-1.5 py-0.5 text-xs not-italic text-text-secondary"
          data-testid={`${testId}-in-trash`}
        >
          {t('RELATIONSHIPS.IN_TRASH')}
        </span>
      ) : null}
    </Link>
  );
}

/**
 * One classified edge value, rendered per its shape.
 *
 * `date` / `date-range` are mono (a column of dates has to line up to be
 * scannable); short scalars are `Chip size="sm"` — the `rtag` role, where `rtag`
 * is a DESIGN token name and **there is no `rtag` component**; a long string is
 * plain truncated text, because a pill around a sentence is not a tag; and
 * anything this renderer cannot draw is an em-dash, never `[object Object]`.
 *
 * `Chip` is a `<span>` and inert, which is what keeps it legal inside a row that
 * is itself an anchor. Never an `onClose` chip in here.
 */
export function EdgeValue({ cell }: { cell: EdgeCell }) {
  const { t } = useI18n('entities');
  switch (cell.kind) {
    case 'date':
      return (
        <span className="font-mono text-micro-1 text-text-secondary">
          {edgeDateText(cell.parts[0])}
        </span>
      );
    case 'date-range':
      return (
        <span className="whitespace-nowrap font-mono text-micro-1 text-text-secondary">
          {`${edgeDateText(cell.parts[0])}\u2013${edgeDateText(cell.parts[1])}`}
        </span>
      );
    case 'tag':
      return (
        <Chip size="sm" variant="soft">
          {cell.parts[0]}
        </Chip>
      );
    case 'text':
      return <span className="line-clamp-1 text-micro-1 text-text-secondary">{cell.parts[0]}</span>;
    default:
      // An em-dash, not an empty cell: the column exists because the author asked
      // for it, so the row has to say "nothing here" rather than look broken.
      return (
        // The dash alone reads as "none", "unknown" or "not applicable". The words say
        // which: nothing was recorded here.
        <span className="text-ev-micro-muted" title={t('VIEW_RENDERER.RELATIONSHIP_VALUE_ABSENT')}>
          <span aria-hidden="true">{'\u2014'}</span>
          <span className="sr-only">{t('VIEW_RENDERER.RELATIONSHIP_VALUE_ABSENT')}</span>
        </span>
      );
  }
}

/**
 * The trailing provenance cell — who made the link, and when.
 *
 * The row's `linkedBy` names the actor (see `linkedByLabel`): a pipeline by its name at
 * write time, as a link to its run for a caller who may open runs; an agent by name; a
 * person by their directory name; anything else as the platform. The raw actor id is
 * never the visible text. It stays reachable as the cell's `title`, for support.
 *
 * What still does NOT reach a relationship row: `modelId` and `confidence`. Those live on
 * a metadata VERSION, not on an edge, so nothing here claims them.
 */
export function RelationshipProvenance({ row }: { row: RelationshipSectionRow }) {
  const { t } = useI18n('entities');
  const { can } = usePermission();
  // The directory is read only for a row whose writer is, or may be, a person.
  const resolvePerson = usePersonName({ enabled: linkedByNeedsDirectory(row) });
  const who = linkedByLabel(row, resolvePerson);
  const linkedAt = row.createdAt ? formatDate(row.createdAt) : '';
  const actorId = row.linkedBy?.id || row.createdBy?.trim() || undefined;

  let label: string;
  switch (who.kind) {
    case 'pipeline':
      label = who.name
        ? t('ACTIVITY.ACTOR_PIPELINE', { name: who.name })
        : t('VIEW_RENDERER.LINKED_BY_PIPELINE');
      break;
    case 'agent':
      label = who.name
        ? t('ACTIVITY.ACTOR_AGENT', { name: who.name })
        : t('VIEW_RENDERER.LINKED_BY_AGENT');
      break;
    case 'person':
      label =
        who.name === ''
          ? t('ACTIVITY.ACTOR_FORMER_USER')
          : (who.name ?? t('ACTIVITY.ACTOR_PERSON'));
      break;
    case 'system':
      label = t('ACTIVITY.ACTOR_SYSTEM');
      break;
    default:
      label = t('VIEW_RENDERER.METADATA_UNKNOWN_AUTHOR');
  }

  const runId = who.kind === 'pipeline' ? who.executionId : '';
  return (
    <span className="flex min-w-0 flex-col" data-linked-by={who.kind}>
      {runId && can('read', 'PipelineExecution') ? (
        <Link
          to="/workflows/executions"
          search={{ executionId: runId }}
          title={actorId}
          data-testid={`relationship-linked-by-run-${row.relationshipId}`}
          className="truncate text-micro-1 text-primary underline-offset-2 hover:underline"
        >
          {label}
        </Link>
      ) : (
        <span className="truncate text-micro-1 text-text-secondary" title={actorId}>
          {label}
        </span>
      )}
      {linkedAt ? (
        <span className="font-mono text-micro-2 text-ev-micro-muted">
          {t('VIEW_RENDERER.RELATIONSHIP_LINKED_ON', { date: linkedAt })}
        </span>
      ) : null}
    </span>
  );
}

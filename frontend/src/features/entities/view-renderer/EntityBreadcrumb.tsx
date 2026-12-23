/**
 * `EntityBreadcrumb` — the hierarchy trail in the page header row.
 *
 * ## Which precedent this copies, and which it does not
 *
 * Copied: `features/templates/components/Breadcrumbs.tsx` — data-driven crumbs, a
 * TanStack `Link` per segment, `nav[aria-label]` wrapping an `<ol>`,
 * `aria-current="page"` on the last crumb, and an `aria-hidden` `ChevronRight`
 * (read aloud, the chevrons turn "Season 1 Episode 4" into "Season 1 greater than
 * Episode 4"). Its docstring records that this repo has no RAC breadcrumb
 * primitive, which is still true.
 *
 * NOT copied: `features/asset-detail/components/header/Breadcrumb.tsx`. It derives
 * its segments from a hardcoded `NavigationContext` switch and renders raw
 * `<a href>` instead of the router, so every crumb is a full page load. Its
 * `truncateText` helper is the one part worth lifting, and is lifted (as
 * {@link truncateCrumb}).
 *
 * Every crumb links to the target's **resolved view** — the same route
 * this page is on — so a pivot up the hierarchy lands on the configured page, not
 * on a generic one.
 *
 * ## Per-type identity per crumb
 *
 * The spec puts identity "everywhere a type is identified", and the rationale is that
 * identity must not drift "between the header, the breadcrumb crumbs, and (later) rows
 * and graph nodes". So each ancestor crumb renders `EntityTypeChip size='sm'` — the
 * variant documented "for inline crumbs" — resolved through
 * {@link useEntityIdentityResolver}, whose docstring names this component as its
 * caller. All three of those existed with no consumer until now:
 * `AncestryCrumb.entityTypeId` was populated and never read.
 *
 * Two placement rules, both deliberate:
 *
 * - **Chip PLUS text, never a chip instead of the label.** The chip identifies the
 *   *type*; the crumb's job is to name the *entity*. Replacing "Season 1" with a
 *   "Season" chip would make the trail unreadable, and the identity rule forbids dropping
 *   either half anyway.
 * - **No chip on the CURRENT crumb.** The page header row renders the page entity's
 *   own `EntityTypeChip` immediately after this `<nav>`, so a chip here would be the
 *   same identity twice in one row — noise, not identification. The ellipsis crumb
 *   has no type at all and gets none for that reason.
 *
 * The chip sits OUTSIDE the `Link`, so a crumb's accessible name stays the entity
 * title and the click target stays the title.
 *
 * ## What renders and what does not
 *
 * Chain selection, reversal, the ellipsis, the untitled fallback and the tombstone
 * rule all live in `ancestry.ts` so they are testable without a router; this file
 * renders the result. `crumbs.length === 0` renders `null` — "missing
 * relation → no breadcrumb", not a one-crumb trail.
 */

import { Link } from '@/shared/components/navigation/spaceLinks';
import { ChevronRight } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import type { ContextSummary } from '../api';
import { buildAncestryCrumbs, truncateCrumb, type AncestryCrumb } from './ancestry';
import { EntityTypeChip, useEntityIdentityResolver } from './identity';
import { trackPivotNavigation } from './telemetry';

/**
 * Which crumbs carry a type chip.
 *
 * Ancestors only, and only when the payload actually carried a type. The current
 * crumb is excluded because the header row's own chip sits inches away; the ellipsis
 * stands in for entities it does not name, so it has no single type.
 */
function showsTypeChip(crumb: AncestryCrumb): boolean {
  return !crumb.isCurrent && !crumb.isEllipsis && (crumb.entityTypeId ?? '').trim() !== '';
}

interface EntityBreadcrumbProps {
  summary?: ContextSummary;
  /** The page entity's resolved title — the last crumb's text. */
  currentTitle: string;
  currentEntityTypeId: string | null;
  /** The page entity id, for the pivot-navigation telemetry's `from`. */
  entityId: string;
}

export function EntityBreadcrumb({
  summary,
  currentTitle,
  currentEntityTypeId,
  entityId,
}: EntityBreadcrumbProps) {
  const { t } = useI18n('entities');
  // ONE catalog read for the whole row, rather than a hook per crumb (which the
  // rules of hooks forbid inside a `.map()` anyway). It is the same shared query
  // `useHeaderModel` already issued, so this costs no extra request.
  const resolveIdentity = useEntityIdentityResolver();
  const crumbs = buildAncestryCrumbs(
    summary,
    currentTitle,
    currentEntityTypeId,
    t('VIEW_RENDERER.UNTITLED_ENTITY')
  );

  if (crumbs.length === 0) return null;

  return (
    <nav
      aria-label={t('VIEW_RENDERER.BREADCRUMB_LABEL')}
      data-testid="entity-view-breadcrumb"
      className="min-w-0 text-[12.5px] text-text-secondary"
    >
      <ol className="flex min-w-0 flex-wrap items-center gap-1.5">
        {crumbs.map((crumb, index) => (
          <li
            key={crumb.key}
            // The ellipsis is punctuation, and it is hidden at the LIST ITEM level
            // rather than only on its span: hiding the span alone left a present,
            // nameless `<li>` in the `<ol>`, which a screen reader announces as an
            // empty list item.
            aria-hidden={crumb.isEllipsis ? 'true' : undefined}
            className="flex min-w-0 items-center gap-1.5"
          >
            {index > 0 ? (
              <ChevronRight aria-hidden="true" className="size-3.5 shrink-0 opacity-70" />
            ) : null}
            {showsTypeChip(crumb) ? (
              <EntityTypeChip
                identity={resolveIdentity(crumb.entityTypeId)}
                size="sm"
                data-testid={`breadcrumb-type-chip-${crumb.key}`}
              />
            ) : null}
            {crumb.isPlain || crumb.entityId === null ? (
              <span
                aria-current={crumb.isCurrent ? 'page' : undefined}
                data-testid={`breadcrumb-crumb-${crumb.key}`}
                data-tombstone={crumb.isTombstone ? 'true' : undefined}
                className={clsx(
                  'truncate',
                  crumb.isCurrent ? 'font-bold text-text' : 'text-text-secondary',
                  crumb.isTombstone && 'italic opacity-70'
                )}
              >
                {truncateCrumb(crumb.label)}
                {/*
                  TEXT, not just `italic opacity-70` and a `data-` attribute —
                  neither of which a screen reader can perceive. Shares the graph
                  list's key so the four surfaces stating this fact cannot drift.
                  An ellipsis crumb is `aria-hidden`, so it is silent either way.
                */}
                {crumb.isTombstone ? (
                  <span className="sr-only">{t('VIEW_RENDERER.GRAPH_TOMBSTONE_ANNOUNCEMENT')}</span>
                ) : null}
              </span>
            ) : (
              <Link
                to="/metadata/entities/$entityId"
                params={{ entityId: crumb.entityId }}
                data-testid={`breadcrumb-crumb-${crumb.key}`}
                className="truncate text-accent hover:underline"
                onClick={() =>
                  trackPivotNavigation({
                    fromEntityId: entityId,
                    toEntityId: crumb.entityId as string,
                    via: 'ancestry-breadcrumb',
                  })
                }
              >
                {truncateCrumb(crumb.label)}
              </Link>
            )}
          </li>
        ))}
      </ol>
    </nav>
  );
}

/**
 * PageHeader — the title block every page renders above its content.
 *
 * WHY THIS EXISTS: 62 pages hand-rolled this block and drifted into five different
 * shapes. The h1 alone appeared as `text-4xl`, `text-3xl md:text-4xl`, `text-2xl
 * font-bold`, `text-2xl font-semibold` (referencing the same colour via a raw CSS
 * var instead of the token class), and `text-xl` — none of which was a design
 * decision. Four pages showed an item count; the rest did not.
 *
 * THE SHAPE IS NOT A VOTE. It is the anatomy recorded in the templates-service UX
 * design pass: page container
 * `space-y-6 p-6` with a 0.3s entrance, header row
 * `flex items-start justify-between gap-4 flex-wrap`, `h1.text-2xl.font-bold.text-text`,
 * a one-line `p.text-text-secondary.mt-1`, and a primary action at `size="sm"` with a
 * lucide icon. The reasoning behind it holds up independently:
 *
 * * **Hierarchy.** `text-sm` (14px) is this app's body workhorse, so a 24px title is
 *   a 1.7x step — clearly dominant without becoming decorative. The `text-4xl` pages
 *   were at 2.6x, a hero ratio on a dense data screen.
 * * **Vertical budget.** A 4xl title with a `text-lg` description costs ~40px more
 *   above the fold than this, on every page view, which on a laptop viewport is
 *   about one grid row of data traded for nothing.
 * * **`items-start`, not `items-center`.** With a wrapped description or a long
 *   title, centring drifts the action button away from the title's baseline. Even
 *   the users and teams pages had this wrong.
 * * **`flex-wrap`.** Without it a narrow viewport compresses the action button
 *   instead of moving it to its own line.
 *
 * THREE SHAPES, ONE COMPONENT. The families are real — list pages (title +
 * description + count + one gated action), detail pages (back link + entity name +
 * status badge + several actions), and section pages (title + description only) —
 * but they differ in WHICH SLOTS ARE FILLED, not in layout. So `actions`, `badge`
 * and `back` are optional slots rather than variants: a new shape is a new
 * combination of slots, not a new prop to add here.
 */

import type { ReactNode } from 'react';
import { ArrowLeft } from 'lucide-react';
import { Link } from '@tanstack/react-router';
import { Button } from '@/shared/components/ui/primitives';
import { cn } from '@/shared/utils';

export interface PageHeaderCount {
  /** Rows actually loaded. */
  loaded: number;
  /** Whether more pages remain behind a cursor. */
  hasMore: boolean;
}

export interface PageHeaderProps {
  /** The page title. Should match the nav label that reaches this page. */
  title: ReactNode;
  /** One line under the title. Omit on a detail page, where the title is the subject. */
  description?: ReactNode;
  /**
   * Item count beside the title.
   *
   * Rendered `(9)`, or `(9+)` while more pages remain: these lists are cursor-paged
   * and the APIs report no tenant-wide total, so a bare `9` would claim a number
   * nobody actually has. Rendered BESIDE the `h1` rather than inside it — see the
   * comment at the call site — at body size and secondary colour so it does not
   * compete with the title.
   */
  count?: PageHeaderCount;
  /**
   * Primary action(s), right-aligned. A slot rather than props because the caller
   * owns the permission gate — whether an action is allowed is not this component's
   * question.
   */
  actions?: ReactNode;
  /** Status chip beside the title, for detail pages. */
  badge?: ReactNode;
  /**
   * Up-navigation above the title, for detail pages.
   *
   * Two forms, and the difference is not cosmetic:
   *
   * * `{ to }` renders a LINK — correct for a real nested route.
   * * `{ onPress }` renders a BUTTON — required when leaving is not a plain
   *   navigation. Two cases in this codebase: a detail view that is a STATE SWAP with
   *   no URL of its own (teams, integrations), and a page that must INTERCEPT
   *   leaving (the permission-set editor runs an unsaved-changes guard, which a link
   *   would sail straight past and lose the user's edits).
   */
  back?:
    | { label: string; to: string; onPress?: never }
    | { label: string; onPress: () => void; to?: never };
  /**
   * Generic slot above the title — breadcrumbs, or any other navigation chrome.
   *
   * Primer calls this the context bar and hides it on regular viewports, because
   * GitHub's surrounding chrome carries the hierarchy there. This app has no
   * breadcrumb trail in its chrome at ANY width, and its left rail collapses to icons
   * on narrow viewports, so hiding the trail would remove the only statement of where
   * the user is. It stays visible at all widths until something else provides that.
   */
  contextBar?: ReactNode;
  className?: string;
}

export function PageHeader({
  title,
  description,
  count,
  actions,
  badge,
  back,
  contextBar,
  className,
}: PageHeaderProps) {
  const backClasses =
    'inline-flex items-center gap-1 text-sm text-text-secondary hover:text-text mb-2 rounded-sm';
  return (
    // `data-onboarding` anchors let guided tours point at "this page" and "its
    // primary actions" on any page without each page wiring its own target.
    <div
      data-onboarding="page-header"
      className={cn('flex items-start justify-between gap-4 flex-wrap', className)}
    >
      <div className="min-w-0">
        {contextBar && <div className="mb-2">{contextBar}</div>}
        {back &&
          (back.to !== undefined ? (
            <Link to={back.to} className={backClasses}>
              <ArrowLeft className="w-4 h-4" />
              {back.label}
            </Link>
          ) : (
            // The shared Button rather than a native one, so the button form gets the
            // same keyboard-only focus ring and press behaviour as every other
            // control. `unstyled` keeps it looking like the link form beside it —
            // this is up-navigation, not a call to action.
            <Button variant="unstyled" onPress={back.onPress} className={backClasses}>
              <ArrowLeft className="w-4 h-4" />
              {back.label}
            </Button>
          ))}
        {/*
          The count sits BESIDE the h1, not inside it.
          
          Inside, it became part of the heading's accessible name — "Pipelines 9" —
          which fights the guidance that a page's heading should match the link that
          led to it (NHS service manual, Ontario Design System) and that the h1 should
          read like the page title (WebAIM). It also made the heading's name change as
          pages loaded. GitHub's Primer treats auxiliary title information the same
          way: a trailing visual/text next to the title, not part of it.

          Nothing is lost for screen reader users — the count is still read in normal
          reading order, just not when jumping between headings, where a stable
          "Pipelines" is the more useful landmark.
        */}
        {/* `flex-wrap`: on a narrow viewport the badge drops under the title instead of
            squeezing it. Without it the chips kept their width and the truncating h1 took
            the loss — a detail title of "video" rendered as "v…" on a phone. */}
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 min-w-0">
          <h1 className="text-2xl font-bold text-text truncate max-w-full">{title}</h1>
          {count && count.loaded > 0 && (
            <span className="text-base font-normal text-text-secondary shrink-0">
              ({count.loaded}
              {count.hasMore ? '+' : ''})
            </span>
          )}
          {badge}
        </div>
        {description && <p className="text-text-secondary mt-1">{description}</p>}
      </div>
      {actions && (
        <div data-onboarding="page-actions" className="flex items-center gap-2 shrink-0">
          {actions}
        </div>
      )}
    </div>
  );
}

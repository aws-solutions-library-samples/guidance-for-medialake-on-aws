/**
 * Breadcrumbs — the parent trail above a page title.
 *
 * Recorded as a missing primitive in the design-system extract, and the reason it
 * was missing shows in the detail pages: nine of them hand-rolled an `ArrowLeft`
 * button that says only "Back", which tells a user how to leave but not where they
 * are. A trail names the parent.
 *
 * Wraps React Aria's `Breadcrumbs`, so the list semantics and the "not a link"
 * treatment of the final crumb are handled rather than approximated. `aria-current`
 * on that crumb is set by this component, not by RAC — RAC puts it on a crumb's
 * `Link`, and the current-page crumb deliberately has none. Renders a `<nav>` with
 * an accessible name, which is what lets a screen reader jump to it.
 *
 * WHEN NOT TO USE IT: a crumb is a LINK, so it navigates immediately. A page that
 * must intercept leaving — the permission-set editor guards unsaved changes — has to
 * keep a button that runs the guard, or the trail becomes a way to lose work.
 * `PageHeader`'s `back` slot takes an `onPress` form for exactly that case.
 */

import { Breadcrumbs as RACBreadcrumbs, Breadcrumb } from 'react-aria-components';
import { useI18n } from '@/i18n';
import { Link } from '@tanstack/react-router';
import { ChevronRight } from 'lucide-react';
import { cn } from '@/shared/utils/cn';

export interface BreadcrumbItem {
  /** Visible label. */
  label: string;
  /**
   * Route to navigate to. Omit on the LAST crumb — the page you are already on is
   * not somewhere to navigate, and React Aria marks it `aria-current="page"`.
   */
  to?: string;
  /** Path params for `to`, e.g. `{ entryId }` for a `/$entryId` route. */
  params?: Record<string, string>;
  /**
   * Search params to carry, e.g. `{ view: 'imports' }`.
   *
   * Not cosmetic: a trail crumb that drops the search lands on a different view of
   * the parent than the one the user came through. The templates job trail points
   * its Imports crumb at `?view=imports` for exactly that reason, and a test pins it.
   */
  search?: Record<string, string>;
}

export interface BreadcrumbsProps {
  items: BreadcrumbItem[];
  /**
   * Accessible name for the nav landmark. Defaults to a translated "Breadcrumbs".
   *
   * The default is translated because it IS announced: it is the only thing a screen
   * reader user hears when they land on this landmark, so an English literal would
   * be an untranslated string read aloud in a French session.
   */
  'aria-label'?: string;
  className?: string;
}

export function Breadcrumbs({ items, 'aria-label': ariaLabel, className }: BreadcrumbsProps) {
  const { t } = useI18n('common');
  return (
    // React Aria renders the `<ol>` with list semantics but leaves the landmark to
    // the caller, so the nav wrapper is ours. The WAI breadcrumb pattern is a named
    // `nav` around an ordered list — without the nav there is no landmark to jump to,
    // and the label lives on the nav so the list is not announced twice.
    <nav aria-label={ariaLabel ?? t('NAVIGATION.BREADCRUMBS')}>
      <RACBreadcrumbs
        // `flex-wrap`: a four-crumb trail with a package name in it overflows a
        // phone-width column, and an unwrapped trail clips the current page — the
        // one crumb that says where you are.
        className={cn('flex flex-wrap items-center gap-1 text-sm text-text-secondary', className)}
      >
        {items.map((item, index) => (
          <Breadcrumb key={`${item.label}-${index}`} className="flex items-center gap-1">
            {item.to ? (
              <Link
                to={item.to}
                params={item.params}
                search={item.search}
                className="hover:text-text rounded-sm"
              >
                {item.label}
              </Link>
            ) : (
              // The current page: still announced as part of the trail, but not a
              // link. `aria-current` is set HERE rather than left to React Aria:
              // RAC applies it to a crumb's `Link`, and the final crumb has none,
              // so relying on it left the trail with no current-page marker at all
              // — caught by the templates trail's own test when this primitive
              // replaced its hand-rolled version. Pinned by a test now.
              <span aria-current="page" className="text-text">
                {item.label}
              </span>
            )}
            {index < items.length - 1 && (
              <ChevronRight className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
            )}
          </Breadcrumb>
        ))}
      </RACBreadcrumbs>
    </nav>
  );
}

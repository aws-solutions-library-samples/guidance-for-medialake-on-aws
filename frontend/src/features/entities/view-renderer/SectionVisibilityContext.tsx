/**
 * Which sections the page has taken off itself because they have nothing to show, and the
 * page's `sectionDefaults`.
 *
 * ## Why a context and not a prop
 *
 * Emptiness is only known INSIDE a section: it is the answer to that section's own query.
 * The frame that has to act on it (the lazy wrapper, the group band, the jump bar, the
 * zone grid) is several components up. So a section REPORTS (`useReportSectionEmpty`) and
 * the page READS (`hiddenIds`). A section outside a provider (a test, the legacy screen)
 * reports into a no-op and is never hidden.
 *
 * ## A hidden section stays MOUNTED
 *
 * It is taken off the page with the `hidden` attribute, not unmounted. Its query keeps
 * running, so when a row arrives later (a link made elsewhere, a refetch) the section
 * reports "not empty" and comes back. Unmounting would strand it hidden for good, because
 * the component that knows it is no longer empty would be gone.
 *
 * ## Not while loading, not on an error
 *
 * Callers pass `empty` only once the read has answered with nothing. A pending read and a
 * failed read are both "not empty": hiding a section because its fetch failed would turn
 * an outage into a silently shorter page.
 *
 * ## The builder draws everything
 *
 * `drawEmptySections` is set by the builder's preview. An author must be able to select a
 * section that currently has nothing to show; hiding it there would make it unreachable
 * from the surface they edit on.
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { resolveSectionFlags, type ResolvedSectionFlags } from './sectionFlags';
import type { ViewSectionDefaults, ViewSectionDefinition } from './types';

interface SectionVisibility {
  defaults: ViewSectionDefaults | undefined;
  /** Section ids the page must not draw. Always empty in a preview. */
  hiddenIds: ReadonlySet<string>;
  reportEmpty: (sectionId: string, empty: boolean) => void;
}

const NO_IDS: ReadonlySet<string> = new Set<string>();

const INERT: SectionVisibility = {
  defaults: undefined,
  hiddenIds: NO_IDS,
  reportEmpty: () => {},
};

const SectionVisibilityContext = createContext<SectionVisibility>(INERT);

export function SectionVisibilityProvider({
  defaults,
  drawEmptySections = false,
  children,
}: {
  defaults?: ViewSectionDefaults;
  /** Draw sections that report empty (the builder's preview). */
  drawEmptySections?: boolean;
  children: ReactNode;
}) {
  const [emptyIds, setEmptyIds] = useState<ReadonlySet<string>>(NO_IDS);
  const reportEmpty = useCallback((sectionId: string, empty: boolean) => {
    setEmptyIds((previous) => {
      if (previous.has(sectionId) === empty) return previous;
      const next = new Set(previous);
      if (empty) next.add(sectionId);
      else next.delete(sectionId);
      return next;
    });
  }, []);
  const hiddenIds = drawEmptySections ? NO_IDS : emptyIds;
  const value = useMemo(
    () => ({ defaults, hiddenIds, reportEmpty }),
    [defaults, hiddenIds, reportEmpty]
  );
  return (
    <SectionVisibilityContext.Provider value={value}>{children}</SectionVisibilityContext.Provider>
  );
}

/** The page's hidden section ids. */
export function useHiddenSectionIds(): ReadonlySet<string> {
  return useContext(SectionVisibilityContext).hiddenIds;
}

/** Both flags for one section, against this page's `sectionDefaults`. */
export function useSectionFlags(
  section: Pick<ViewSectionDefinition, 'hideEmptyFields' | 'hideWhenEmpty'>
): ResolvedSectionFlags {
  const { defaults } = useContext(SectionVisibilityContext);
  return resolveSectionFlags(section, defaults);
}

/**
 * Tell the page whether this section has nothing to show.
 *
 * Pass `true` ONLY once the read has answered with nothing (see the module doc). The report
 * is dropped when the section's own `hideWhenEmpty` resolves off, so a section that does
 * not opt in never enters the page's set.
 */
export function useReportSectionEmpty(
  section: Pick<ViewSectionDefinition, 'id' | 'hideEmptyFields' | 'hideWhenEmpty'>,
  empty: boolean
): void {
  const { defaults, reportEmpty } = useContext(SectionVisibilityContext);
  const hide = resolveSectionFlags(section, defaults).hideWhenEmpty && empty;
  const { id } = section;
  useEffect(() => {
    reportEmpty(id, hide);
    return () => reportEmpty(id, false);
  }, [id, hide, reportEmpty]);
}

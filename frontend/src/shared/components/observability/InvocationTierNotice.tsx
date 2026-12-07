/**
 * InvocationTierNotice — says where the rows on screen came from.
 *
 * WHY THIS IS SHARED
 * ------------------
 * Every surface that lists invocations reads a tiered store, and the rule is the same
 * for all of them: a cold read must SAY it came from cold storage. A copy per surface is
 * how one of them quietly stops saying it — and the surface that stops is the one whose
 * users are then misled, with nothing failing to reveal it.
 *
 * The i18n key prefix is a prop rather than the strings themselves, so each surface can
 * name its own entity ("this model", "this agent") while the structure and the states
 * stay identical.
 *
 * WHY THIS IS A COMPONENT AND NOT A TOOLTIP
 * -----------------------------------------
 * The difference between tiers is visible to the user in ways they can act on:
 *
 * * An empty page can mean "this has never run" OR "it ran, but longer ago than this
 *   tier keeps". Rendering a bare "no invocations" for the second case is simply wrong,
 *   and the user has no way to tell which they got.
 * * Rows from the archive came from cold storage — a slower, costlier query over the
 *   durable export. Presenting them identically to live rows hides that a different
 *   system answered, which matters when someone is reasoning about freshness or
 *   wondering why the page took seconds.
 *
 * So the tier is stated, always. Not as a debug affordance behind a hover, but as a line
 * of text next to the data it describes.
 *
 * WHY ESCALATION IS A BUTTON AND NOT AUTOMATIC
 * -------------------------------------------
 * Each step down costs more — the archive is an Athena scan billed by bytes. A UI that
 * escalated on its own would run a full-history scan every time a page happened to be
 * empty, which is most of them for a new tenant.
 */

import { Button, Surface } from '@/shared/components/ui/primitives';
import { useI18n, type I18nNamespace } from '@/i18n';

/** Which tier answered. Part of the API contract, not a debug field. */
export type SearchedTier = 'hot' | 'recent' | 'archive';

export interface InvocationTierMeta {
  searchedTier: SearchedTier;
  /** Human-readable window the answering tier covers, such as `30d`. */
  window?: string;
  /** Whether a wider searchable tier can be queried. */
  recentQueryAvailable?: boolean;
  /** Whether long-term storage can be queried. */
  coldQueryAvailable?: boolean;
}

export interface InvocationTierNoticeProps {
  meta: InvocationTierMeta;
  /** Whether any rows are on screen. Drives which message is the honest one. */
  hasRows: boolean;
  /**
   * i18n key prefix, e.g. `AI_MODELS.INVOCATIONS.TIER`. Each surface owns its wording
   * while sharing this structure.
   */
  keyPrefix: string;
  /** i18n namespace the prefix resolves in. Typed, so a bundle that does not exist is a compile error rather than a runtime miss that renders the raw key. */
  namespace?: I18nNamespace;
  /** Invoked when the user chooses to search the wider searchable tier. */
  onSearchRecent?: () => void;
  /** Invoked when the user chooses to search long-term storage. */
  onSearchArchive?: () => void;
  /** True while a deeper query is running. */
  isSearching?: boolean;
}

export function InvocationTierNotice({
  meta,
  hasRows,
  keyPrefix,
  namespace = 'workflows',
  onSearchRecent,
  onSearchArchive,
  isSearching = false,
}: InvocationTierNoticeProps) {
  const { t } = useI18n(namespace);
  const key = (suffix: string) => `${keyPrefix}.${suffix}`;

  // Archive rows: say so plainly. They are correct but not live, and a reader reasoning
  // about freshness needs to know which they are looking at.
  if (meta.searchedTier === 'archive') {
    return (
      <Surface variant="panel" className="px-3 py-2 text-sm" data-testid="tier-notice-archive">
        {hasRows ? t(key('FROM_COLD_STORAGE')) : t(key('NONE_IN_COLD_STORAGE'))}
      </Surface>
    );
  }

  // Rows present in a live tier: nothing to explain. Saying "these are live" on every
  // successful page would be noise, and noise is what makes a real notice ignored.
  if (hasRows) return null;

  // The cases this component exists for. An empty page is ambiguous, so it is never
  // rendered as a flat "nothing found" while a deeper tier might hold matches.
  //
  // The wider searchable tier is offered FIRST when both are available: it is cheaper
  // and faster than a scan, so escalating straight to the archive would spend money to
  // answer a question the middle tier could have.
  if (meta.searchedTier === 'hot' && meta.recentQueryAvailable && onSearchRecent) {
    return (
      <Surface variant="panel" className="px-3 py-2 text-sm" data-testid="tier-notice-offer-recent">
        <span>{t(key('NONE_IN_HOT_WINDOW'))}</span>{' '}
        <Button
          variant="ghost"
          size="sm"
          onPress={onSearchRecent}
          isDisabled={isSearching}
          data-testid="search-recent"
        >
          {isSearching ? t(key('SEARCHING_RECENT')) : t(key('SEARCH_RECENT'))}
        </Button>
      </Surface>
    );
  }

  if (meta.coldQueryAvailable && onSearchArchive) {
    return (
      <Surface variant="panel" className="px-3 py-2 text-sm" data-testid="tier-notice-offer">
        <span>{t(key('NONE_IN_WINDOW'), { window: meta.window })}</span>{' '}
        <Button
          variant="ghost"
          size="sm"
          onPress={onSearchArchive}
          isDisabled={isSearching}
          data-testid="search-archive"
        >
          {isSearching ? t(key('SEARCHING_COLD_STORAGE')) : t(key('SEARCH_COLD_STORAGE'))}
        </Button>
      </Surface>
    );
  }

  // Empty, and there is genuinely nowhere else to look. Only now is a plain
  // "nothing found" the truth.
  return (
    <Surface variant="panel" className="px-3 py-2 text-sm" data-testid="tier-notice-empty">
      {t(key('NONE'))}
    </Surface>
  );
}

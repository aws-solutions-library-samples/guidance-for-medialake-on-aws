/**
 * SearchSuggestionMenu — the search bar's popup: recent searches, completions, commands.
 *
 * Replaces `SearchInlineCommandMenu`, which rendered slash commands only and was
 * **mouse-only**: no arrow keys, every option hardcoded `aria-selected={false}`, no
 * `aria-activedescendant`, and the input was a plain `<input>` rather than a combobox. Query
 * auto-completion is a keyboard-first interaction, so that was a functional gap as much as an
 * accessibility one.
 *
 * ## What this component does and does not own
 *
 * It renders rows and reports intent. It owns no keyboard state — `useListboxNavigation`
 * (shared with `CommandPalette`) owns the active index, and the INPUT owns focus and the
 * key handler, because that is what a combobox is: focus never enters the popup, and the
 * active row is advertised through `aria-activedescendant`. Composition comes from
 * `../suggestions`, so ranking is testable without rendering.
 *
 * ## Sections are distinct on purpose
 *
 * A recent search and a slash command produce different outcomes — one runs a search, the
 * other invokes an action — so they get different icons, different labelled groups, and
 * different commit behaviour. Rendering them as one flat list would make the outcome of
 * pressing Enter unpredictable.
 *
 * `value` rows (inline `@` filters) add a third outcome: they neither run a search nor invoke
 * an action, they rewrite the token under the caret. There is one section per field, each
 * headed by the field name, because the same value can exist on two fields and `mp4` alone
 * would not say which filter the row would apply.
 */

import { memo } from 'react';
import {
  AtSign,
  Clock,
  CornerDownLeft,
  Hash,
  ListFilter,
  Slash,
  SlidersHorizontal,
  X,
} from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import type { SuggestionKind, SuggestionRow, SuggestionSection } from '../suggestions';

export interface SearchSuggestionMenuProps {
  sections: SuggestionSection[];
  /** Flat index of the active row, or `-1` when none — see `useListboxNavigation`. */
  activeIndex: number;
  /** Base for each row's DOM id, so the input can point `aria-activedescendant` at it. */
  idPrefix: string;
  /** Scroll container, so the hook can bring the active row into view. */
  listRef: React.RefObject<HTMLElement | null>;
  onSelect: (row: SuggestionRow) => void;
  onHover: (index: number) => void;
  /** Delete one history entry. Absent hides the per-row remove control. */
  onRemoveRecent?: (historyId: string) => void;
  /** Clear all history. Absent hides the section action. */
  onClearRecent?: () => void;
  /** The `/token` being typed, when the profile matched no command — drives the empty state. */
  unmatchedCommandToken?: string | null;
  className?: string;
}

/**
 * Fallback heading per kind.
 *
 * `value` sections normally carry their own `label` — the field name — because there is one
 * section per field and "Values" repeated four times says nothing. The entry here is what shows
 * when a field has no resolvable label at all.
 */
const SECTION_LABEL: Record<SuggestionKind, string> = {
  recent: 'RECENT.TITLE',
  completion: 'SUGGESTIONS.COMPLETIONS',
  command: 'COMMANDS.LABEL',
  value: 'SUGGESTIONS.VALUES',
  facetField: 'SUGGESTIONS.FILTER_FIELDS',
  entityType: 'SUGGESTIONS.ENTITY_TYPES',
  entity: 'SUGGESTIONS.ENTITIES',
};

const ROW_ICON: Record<SuggestionKind, typeof Clock> = {
  recent: Clock,
  completion: CornerDownLeft,
  command: Slash,
  // The sigil itself, so the row's origin is legible without reading the heading.
  value: AtSign,
  // A field to filter on, not a value — sliders read as "filter", distinct from the @ value row.
  facetField: SlidersHorizontal,
  // The `#` sigil, mirroring `@` for values: the row's origin is legible from its icon.
  entityType: Hash,
  entity: Hash,
};

/**
 * Whether a section is the `@` side's entity filter: media linked to an entity or an entity
 * type. It must not read as an entity SEARCH, which is what `#` does — the heading and icon say
 * "filter media", and each type row says what it keeps.
 */
function isMediaLinkSection(section: SuggestionSection): boolean {
  return (
    (section.kind === 'entityType' || section.kind === 'entity') &&
    section.rows.some((row) => row.sigil === '@')
  );
}

const MEDIA_LINK_LABEL: Partial<Record<SuggestionKind, string>> = {
  entityType: 'SUGGESTIONS.MEDIA_LINKED_TO_TYPE',
  entity: 'SUGGESTIONS.MEDIA_LINKED_TO',
};

export const SearchSuggestionMenu = memo(function SearchSuggestionMenu({
  sections,
  activeIndex,
  idPrefix,
  listRef,
  onSelect,
  onHover,
  onRemoveRecent,
  onClearRecent,
  unmatchedCommandToken,
  className,
}: SearchSuggestionMenuProps) {
  const { t } = useI18n(['search', 'common']);

  const hasRows = sections.some((s) => s.rows.length > 0);
  // An unmatched `/token` renders a message rather than nothing: an empty popup reads as a
  // loading state, and silently closing reads as the command not existing at all.
  if (!hasRows && !unmatchedCommandToken) return null;

  /**
   * Where each section begins in the flat index space the arrow keys move through.
   *
   * Precomputed rather than counted with a mutable variable during render: React Compiler
   * rejects reassignment after render completes, and rightly — a render that mutates as it
   * walks is not idempotent, so a re-render could assign different indices to the same rows
   * and `aria-activedescendant` would point at the wrong option.
   */
  const sectionOffsets: number[] = [];
  sections.reduce((offset, section) => {
    sectionOffsets.push(offset);
    return offset + section.rows.length;
  }, 0);

  return (
    <div className={className} data-testid="search-suggestions">
      <div
        ref={listRef as React.RefObject<HTMLDivElement>}
        className="surface-elevated-backdrop surface-noise mt-2 max-h-80 overflow-y-auto rounded-xl border border-[var(--surface-border)] bg-[var(--surface-bg)] py-1 shadow-xl"
      >
        {!hasRows && unmatchedCommandToken !== null && unmatchedCommandToken !== undefined && (
          <p
            className="px-3 py-2.5 text-sm text-[var(--color-text-secondary)]"
            data-testid="search-suggestions-no-command"
          >
            {t('COMMANDS.NO_MATCH', { token: unmatchedCommandToken })}
          </p>
        )}

        {sections.map((section, sectionIndex) => {
          const mediaLink = isMediaLinkSection(section);
          const Icon = mediaLink ? ListFilter : ROW_ICON[section.kind];
          const heading =
            section.label ??
            t((mediaLink && MEDIA_LINK_LABEL[section.kind]) || SECTION_LABEL[section.kind]);
          const offset = sectionOffsets[sectionIndex];
          // Keyed and labelled by INDEX, not by kind: `value` produces one section per field,
          // so several sections share a kind and a kind-based DOM id would give two headings
          // the same id — leaving `aria-labelledby` pointing at whichever the browser found
          // first.
          const headingId = `${idPrefix}-h-${sectionIndex}`;
          return (
            <div key={`${section.kind}-${sectionIndex}`} role="group" aria-labelledby={headingId}>
              <div className="flex items-center justify-between px-3 pb-0.5 pt-1.5">
                <span
                  id={headingId}
                  className="text-[10px] font-semibold uppercase tracking-wide text-[var(--color-text-tertiary)]"
                >
                  {heading}
                </span>
                {section.kind === 'recent' && onClearRecent && (
                  <button
                    type="button"
                    // Mouse-down everywhere in this popup: the input blurs on click and the
                    // blur handler unmounts the popup before a click could land.
                    onMouseDown={(e) => {
                      e.preventDefault();
                      onClearRecent();
                    }}
                    className="rounded text-[10px] text-[var(--color-text-secondary)] underline hover:text-[var(--color-text)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                    data-testid="search-suggestions-clear-recent"
                  >
                    {t('RECENT.CLEAR')}
                  </button>
                )}
              </div>
              <ul>
                {section.rows.map((row, rowIndex) => {
                  const index = offset + rowIndex;
                  const isActive = index === activeIndex;
                  // On the `@` side a type row says what it keeps ("Assets linked to a Person"),
                  // so it cannot be mistaken for the `#` entity search.
                  const secondary =
                    mediaLink && row.kind === 'entityType'
                      ? t('SUGGESTIONS.MEDIA_LINKED_TYPE_HINT', {
                          type: row.label,
                          token: row.description ?? '',
                        })
                      : row.description;
                  return (
                    <li key={row.id} className="flex items-center">
                      <button
                        type="button"
                        role="option"
                        id={`${idPrefix}-o-${index}`}
                        data-index={index}
                        aria-selected={isActive}
                        onMouseDown={(e) => {
                          e.preventDefault();
                          onSelect(row);
                        }}
                        onMouseEnter={() => onHover(index)}
                        data-testid={`search-suggestion-${row.id}`}
                        className={clsx(
                          'flex min-w-0 flex-1 items-start gap-2 px-3 py-2 text-left transition-colors',
                          isActive && 'bg-[var(--surface-bg-hover)]'
                        )}
                      >
                        <Icon
                          size={12}
                          aria-hidden="true"
                          className="mt-1 shrink-0 text-[var(--color-text-tertiary)]"
                        />
                        <span className="min-w-0">
                          <span className="block truncate text-sm text-[var(--color-text)]">
                            {row.label}
                          </span>
                          {secondary && (
                            <span className="block truncate text-[11px] text-[var(--color-text-secondary)]">
                              {secondary}
                            </span>
                          )}
                        </span>
                      </button>
                      {row.historyId && onRemoveRecent && (
                        <button
                          type="button"
                          onMouseDown={(e) => {
                            e.preventDefault();
                            // Stop the row's own mousedown from also running the search the
                            // user is trying to delete.
                            e.stopPropagation();
                            onRemoveRecent(row.historyId!);
                          }}
                          aria-label={t('HISTORY.REMOVE_ENTRY')}
                          data-testid={`search-suggestion-remove-${row.historyId}`}
                          className="mr-2 shrink-0 rounded p-1 text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--surface-bg-hover)] hover:text-[var(--color-text)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                        >
                          <X size={12} aria-hidden="true" />
                        </button>
                      )}
                    </li>
                  );
                })}
              </ul>
            </div>
          );
        })}
      </div>
    </div>
  );
});

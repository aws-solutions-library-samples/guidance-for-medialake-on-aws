/**
 * MentionSuggestions — the grouped suggestion popover for the mention composer
 * Renders one of the two-step lists (type / key / value) using
 * the RAC `ListBox` primitive so arrow-key navigation, Enter-to-select, and
 * focus-visible styling come from RAC. Everything shown derives from the
 * fetched capabilities document — no hardcoded type/key lists.
 */

import { clsx } from 'clsx';
import { ListBox, ListBoxItem } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import type { KeySuggestion, TypeSuggestion } from '../mentions/contract';
import type { ResolverSuggestion } from '../mentions/types';

// A discriminated union of rows the ListBox can render. Group headers are
// non-selectable dividers (RAC skips disabled items during keyboard nav).
type SuggestionRow =
  | { kind: 'header'; id: string; label: string }
  | { kind: 'type'; id: string; suggestion: TypeSuggestion }
  | { kind: 'key'; id: string; suggestion: KeySuggestion }
  | { kind: 'value'; id: string; suggestion: ResolverSuggestion };

const panelClasses = clsx(
  surfaceClasses('dropdown'),
  'rounded-xl p-1 z-50 max-h-60 overflow-auto',
  'entering:animate-in entering:fade-in entering:zoom-in-95'
);

// Row content renderers

function TypeRow({
  suggestion,
  deprecatedLabel,
  dormantLabel,
}: {
  suggestion: TypeSuggestion;
  deprecatedLabel: string;
  dormantLabel: string;
}) {
  return (
    <span className="flex w-full items-center justify-between gap-2">
      <span className="truncate">{suggestion.displayName}</span>
      {suggestion.deprecated && (
        <span className="text-[10px] text-[var(--color-text-tertiary)]">{deprecatedLabel}</span>
      )}
      {!suggestion.deprecated && suggestion.dormant && (
        <span className="text-[10px] text-[var(--color-text-tertiary)]">{dormantLabel}</span>
      )}
    </span>
  );
}

function KeyRow({ suggestion, defaultLabel }: { suggestion: KeySuggestion; defaultLabel: string }) {
  return (
    <span className="flex w-full items-center justify-between gap-2">
      <span className="font-mono truncate">{suggestion.key}</span>
      <span className="flex items-center gap-1.5 text-[10px] text-[var(--color-text-tertiary)]">
        {suggestion.type && <span>{suggestion.type}</span>}
        {suggestion.isDefault && (
          <span className="text-[var(--color-primary)]">{defaultLabel}</span>
        )}
      </span>
    </span>
  );
}

function ValueRow({ suggestion }: { suggestion: ResolverSuggestion }) {
  return (
    <span className="flex w-full flex-col">
      <span className="truncate">{suggestion.displayValue}</span>
      {suggestion.value !== suggestion.displayValue && (
        <span className="text-[10px] text-[var(--color-text-tertiary)] truncate">
          {suggestion.value}
        </span>
      )}
    </span>
  );
}

// MentionSuggestions

export interface MentionSuggestionsProps {
  stage: 'type' | 'key' | 'value';
  typeSuggestions: TypeSuggestion[];
  keySuggestions: KeySuggestion[];
  valueSuggestions: ResolverSuggestion[];
  /** The ordered default-key policy for the current type (value/key hint). */
  defaultKeyPolicy: string[];
  isResolving: boolean;
  autoFocus: boolean;
  onSelectType: (suggestion: TypeSuggestion) => void;
  onSelectKey: (suggestion: KeySuggestion) => void;
  onSelectValue: (suggestion: ResolverSuggestion) => void;
  onEscape: () => void;
}

export function MentionSuggestions({
  stage,
  typeSuggestions,
  keySuggestions,
  valueSuggestions,
  defaultKeyPolicy,
  isResolving,
  autoFocus,
  onSelectType,
  onSelectKey,
  onSelectValue,
  onEscape,
}: MentionSuggestionsProps) {
  const { t } = useI18n('chat');

  const rows = buildRows({ stage, typeSuggestions, keySuggestions, valueSuggestions, t });

  const handleAction = (key: React.Key) => {
    const row = rows.find((r) => r.id === key);
    if (!row) return;
    if (row.kind === 'type') onSelectType(row.suggestion);
    else if (row.kind === 'key') onSelectKey(row.suggestion);
    else if (row.kind === 'value') onSelectValue(row.suggestion);
  };

  const emptyMessage =
    stage === 'value'
      ? isResolving
        ? t('MENTIONS.RESOLVING')
        : t('MENTIONS.NO_MATCHES')
      : t('MENTIONS.NO_TYPES');

  return (
    <div
      className={panelClasses}
      role="presentation"
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          e.stopPropagation();
          onEscape();
        }
      }}
    >
      {stage === 'key' && defaultKeyPolicy.length > 0 && (
        <p className="px-3 py-1.5 text-[10px] text-[var(--color-text-tertiary)]">
          {t('MENTIONS.DEFAULT_KEY_HINT', { keys: defaultKeyPolicy.join(', ') })}
        </p>
      )}
      {rows.length === 0 ? (
        <p className="px-3 py-2 text-xs text-[var(--color-text-secondary)]">{emptyMessage}</p>
      ) : (
        <ListBox
          aria-label={t('MENTIONS.SUGGESTIONS_LABEL')}
          items={rows}
          selectionMode="none"
          autoFocus={autoFocus ? 'first' : undefined}
          shouldFocusWrap
          onAction={handleAction}
          className="border-0 bg-transparent p-0"
        >
          {(row: SuggestionRow) => (
            <ListBoxItem
              id={row.id}
              textValue={rowTextValue(row)}
              isDisabled={
                row.kind === 'header' || (row.kind === 'type' && !row.suggestion.selectable)
              }
              className={row.kind === 'header' ? 'px-3 py-1 !cursor-default' : undefined}
            >
              {renderRow(row, t)}
            </ListBoxItem>
          )}
        </ListBox>
      )}
    </div>
  );
}

// Row assembly (pure)

function buildRows({
  stage,
  typeSuggestions,
  keySuggestions,
  valueSuggestions,
  t,
}: {
  stage: 'type' | 'key' | 'value';
  typeSuggestions: TypeSuggestion[];
  keySuggestions: KeySuggestion[];
  valueSuggestions: ResolverSuggestion[];
  t: (key: string, options?: Record<string, unknown>) => string;
}): SuggestionRow[] {
  if (stage === 'type') {
    const entityTypes = typeSuggestions.filter((s) => s.group === 'entityType');
    const resourceFamilies = typeSuggestions.filter((s) => s.group === 'resourceFamily');
    const rows: SuggestionRow[] = [];
    if (entityTypes.length > 0) {
      rows.push({
        kind: 'header',
        id: 'header:entityType',
        label: t('MENTIONS.GROUP_ENTITY_TYPES'),
      });
      entityTypes.forEach((s) => rows.push({ kind: 'type', id: `type:${s.token}`, suggestion: s }));
    }
    if (resourceFamilies.length > 0) {
      rows.push({
        kind: 'header',
        id: 'header:resourceFamily',
        label: t('MENTIONS.GROUP_RESOURCES'),
      });
      resourceFamilies.forEach((s) =>
        rows.push({ kind: 'type', id: `type:${s.token}`, suggestion: s })
      );
    }
    return rows;
  }
  if (stage === 'key') {
    return keySuggestions.map((s) => ({ kind: 'key', id: `key:${s.key}`, suggestion: s }));
  }
  return valueSuggestions.map((s) => ({ kind: 'value', id: `value:${s.id}`, suggestion: s }));
}

function rowTextValue(row: SuggestionRow): string {
  switch (row.kind) {
    case 'header':
      return row.label;
    case 'type':
      return row.suggestion.displayName;
    case 'key':
      return row.suggestion.key;
    case 'value':
      return row.suggestion.displayValue;
  }
}

function renderRow(
  row: SuggestionRow,
  t: (key: string, options?: Record<string, unknown>) => string
) {
  switch (row.kind) {
    case 'header':
      return (
        <span className="text-[10px] font-semibold uppercase tracking-wide text-[var(--color-text-tertiary)]">
          {row.label}
        </span>
      );
    case 'type':
      return (
        <TypeRow
          suggestion={row.suggestion}
          deprecatedLabel={t('MENTIONS.DEPRECATED')}
          dormantLabel={t('MENTIONS.DORMANT')}
        />
      );
    case 'key':
      return <KeyRow suggestion={row.suggestion} defaultLabel={t('MENTIONS.DEFAULT_BADGE')} />;
    case 'value':
      return <ValueRow suggestion={row.suggestion} />;
  }
}

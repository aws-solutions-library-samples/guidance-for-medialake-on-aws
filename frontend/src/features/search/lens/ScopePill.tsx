/**
 * Scope pill — the `All ▾ / Assets / Entities` menu at the left edge of the search bar.
 *
 * Mirrors the profile selector on the bar's right edge: same `Menu`/`MenuItem` primitives,
 * same explicit check-mark convention for the current choice, so the bar reads as one
 * composed control with a decision at each end.
 *
 * Two visual states beyond the choice itself:
 *
 * - `preview` — the pill shows what the query WILL search once Enter is pressed, when that
 *   differs from the stored scope. Typing `#` turns it to Entities before the search runs, so
 *   the `#` grammar is something the reader can see rather than a rule they have to know.
 * - `selectable={false}` — the profile pins the scope; the pill renders as a static label so
 *   the reader still knows what is searched, but cannot change it.
 */
import { memo } from 'react';
import { Check, ChevronDown, Layers3, Image as ImageIcon, Users } from 'lucide-react';
import { clsx } from 'clsx';

import { useI18n } from '@/i18n';
import { Button, Menu, MenuItem, MenuSeparator } from '@/shared/components/ui/primitives';

import type { SearchScope } from './resolveScope';

export interface ScopePillProps {
  /** The stored scope — what the last search used, or the profile's default. */
  scope: SearchScope;
  /** What the current input WILL search; shown instead of `scope` when it differs. */
  preview?: SearchScope;
  selectable: boolean;
  onChange: (scope: SearchScope) => void;
  className?: string;
}

const ICONS: Record<SearchScope, typeof Layers3> = {
  all: Layers3,
  assets: ImageIcon,
  entities: Users,
};

export const ScopePill = memo(function ScopePill({
  scope,
  preview,
  selectable,
  onChange,
  className,
}: ScopePillProps) {
  const { t } = useI18n(['search']);
  const shown = preview ?? scope;
  const previewing = preview !== undefined && preview !== scope;
  const Icon = ICONS[shown];
  const label = t(`SCOPE.${shown.toUpperCase()}`);

  // The RAC `Button`, not a raw `<button>`: `Menu` composes RAC's `MenuTrigger`, which only
  // opens for a pressable it can attach to. `variant="unstyled"` so the pill owns its look.
  const trigger = (
    <Button
      variant="unstyled"
      isDisabled={!selectable}
      aria-label={t('SCOPE.LABEL', { scope: label })}
      data-testid="search-scope-trigger"
      data-onboarding="search-scope"
      data-scope={shown}
      data-previewing={previewing || undefined}
      className={clsx(
        'inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full pl-2.5 pr-2 text-sm font-medium',
        'border transition-[border-color,background-color] duration-150',
        // A preview is a promise about the NEXT search, not a fact about this one, so it
        // is drawn as an outline in the accent rather than a filled state.
        previewing
          ? 'border-[var(--color-primary)] bg-[var(--color-primary)]/10 text-text'
          : 'border-[var(--surface-border)] bg-[var(--surface-raised-bg)] text-text',
        selectable
          ? 'cursor-pointer hover:bg-[var(--surface-bg-hover)]'
          : 'cursor-default opacity-80',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
        className
      )}
    >
      <Icon size={14} aria-hidden="true" className="text-[var(--color-primary)]" />
      {/* Icon only on phones (the button's aria-label still names the scope). */}
      <span className="hidden sm:inline">{label}</span>
      {selectable && <ChevronDown size={12} aria-hidden="true" className="text-text-secondary" />}
    </Button>
  );

  if (!selectable) return trigger;

  const item = (value: SearchScope) => {
    const ItemIcon = ICONS[value];
    return (
      <MenuItem key={value} id={value} data-testid={`search-scope-${value}`}>
        <span className="flex items-start gap-2.5">
          <span className="mt-0.5 w-3 shrink-0 text-[var(--color-primary)]">
            {scope === value && <Check size={12} aria-hidden="true" />}
          </span>
          <ItemIcon size={14} aria-hidden="true" className="mt-0.5 shrink-0 text-text-secondary" />
          <span className="flex flex-col">
            <span className="text-sm text-text">{t(`SCOPE.${value.toUpperCase()}`)}</span>
            <span className="text-xs text-text-secondary">
              {t(`SCOPE.${value.toUpperCase()}_HINT`)}
            </span>
          </span>
        </span>
      </MenuItem>
    );
  };

  return (
    <Menu
      aria-label={t('SCOPE.MENU_LABEL')}
      onAction={(key) => onChange(String(key) as SearchScope)}
      menuChildren={[
        item('all'),
        item('assets'),
        item('entities'),
        <MenuSeparator key="sep" />,
        <MenuItem key="tip" id="tip" isDisabled>
          <span className="text-xs text-text-secondary">{t('SCOPE.HASH_TIP')}</span>
        </MenuItem>,
      ]}
    >
      {trigger}
    </Menu>
  );
});

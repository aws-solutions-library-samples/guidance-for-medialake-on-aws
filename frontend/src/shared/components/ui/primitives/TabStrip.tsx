/**
 * TabStrip — a compact row of closable tabs with an overflow menu on the left.
 *
 * For views whose tabs come and go (the Agents results area). The caller decides which tabs
 * are shown and which sit in the overflow menu; the strip only draws them. Unlike `Tabs`, it
 * renders no panels: the caller renders the active tab's content beside it.
 *
 * Accessibility: a WAI-ARIA tablist. Each tab is a `role="tab"` button with a close button
 * BESIDE it (never inside it, since a tab must not hold another control). Arrow keys move
 * between tabs, Home and End go to the ends, Delete closes the focused tab. The close buttons
 * are out of the tab order (the Delete key reaches the same action) and carry their own name.
 * Colours come from semantic tokens only, so it follows every theme in light and dark, glass
 * and solid.
 */
import { useRef, type KeyboardEvent, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { ChevronDown, X } from 'lucide-react';
import { Menu, MenuItem } from './Menu';
import { Button } from './Button';

export interface TabStripItem {
  id: string;
  /** The visible label. Cut off with an ellipsis when long; the full text is its tooltip. */
  title: string;
  /** A 14 px icon before the title. Decorative. */
  icon?: ReactNode;
  /** A tab that is always there: no close button, and Delete does nothing on it. */
  fixed?: boolean;
}

export interface TabStripProps {
  /** The tabs in the strip, in order. */
  tabs: TabStripItem[];
  /** Open tabs that did not fit, shown in the menu on the left. */
  overflow?: TabStripItem[];
  activeId: string | null;
  onSelect: (id: string) => void;
  onClose?: (id: string) => void;
  'aria-label': string;
  /** The close button's name for one tab (for example `Close "Festival clips"`). */
  closeLabel: (title: string) => string;
  /** The overflow button's name for `count` hidden tabs. */
  overflowLabel: (count: number) => string;
  /** Id prefix that links each tab to the panel the caller renders (`<prefix>-panel`). */
  idPrefix?: string;
  className?: string;
}

export function TabStrip({
  tabs,
  overflow = [],
  activeId,
  onSelect,
  onClose,
  'aria-label': ariaLabel,
  closeLabel,
  overflowLabel,
  idPrefix = 'tabstrip',
  className,
}: TabStripProps) {
  const listRef = useRef<HTMLDivElement>(null);

  const focusTab = (index: number) => {
    const buttons = listRef.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]');
    buttons?.[index]?.focus();
  };

  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number, id: string) => {
    const last = tabs.length - 1;
    const moves: Record<string, number> = {
      ArrowRight: index === last ? 0 : index + 1,
      ArrowLeft: index === 0 ? last : index - 1,
      Home: 0,
      End: last,
    };
    if (event.key in moves) {
      event.preventDefault();
      const next = moves[event.key];
      focusTab(next);
      onSelect(tabs[next].id);
    } else if (event.key === 'Delete' && onClose && !tabs[index].fixed) {
      event.preventDefault();
      onClose(id);
    }
  };

  return (
    <div
      className={clsx(
        'flex min-w-0 items-center gap-1 border-b border-[var(--surface-border)] px-1.5 py-1',
        className
      )}
    >
      {overflow.length > 0 && (
        <Menu
          aria-label={overflowLabel(overflow.length)}
          placement="bottom start"
          onAction={(key) => onSelect(String(key))}
          menuChildren={overflow.map((tab) => (
            <MenuItem key={tab.id} id={tab.id} textValue={tab.title}>
              {tab.icon}
              <span className="truncate">{tab.title}</span>
            </MenuItem>
          ))}
        >
          <Button
            variant="ghost"
            size="sm"
            aria-label={overflowLabel(overflow.length)}
            className="h-7 shrink-0 gap-0.5 px-1.5 text-xs"
          >
            <span aria-hidden="true">+{overflow.length}</span>
            <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
          </Button>
        </Menu>
      )}
      <div
        ref={listRef}
        role="tablist"
        aria-label={ariaLabel}
        aria-orientation="horizontal"
        className="flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto"
      >
        {tabs.map((tab, index) => {
          const selected = tab.id === activeId;
          return (
            <div
              key={tab.id}
              role="presentation"
              className={clsx(
                'group flex h-7 min-w-0 max-w-[14rem] shrink-0 items-center rounded-md',
                'transition-colors duration-150',
                selected
                  ? 'bg-[var(--color-primary)]/15 text-[var(--color-text)]'
                  : 'text-[var(--color-text-secondary)] hover:bg-[var(--surface-bg-hover)]'
              )}
            >
              <button
                type="button"
                role="tab"
                id={`${idPrefix}-tab-${tab.id}`}
                aria-selected={selected}
                aria-controls={selected ? `${idPrefix}-panel` : undefined}
                tabIndex={selected || (activeId === null && index === 0) ? 0 : -1}
                title={tab.title}
                data-fixed={tab.fixed ? '' : undefined}
                onClick={() => onSelect(tab.id)}
                onKeyDown={(event) => onKeyDown(event, index, tab.id)}
                className={clsx(
                  'flex h-full min-w-0 items-center gap-1.5 rounded-md pl-2 text-xs outline-none',
                  onClose && !tab.fixed ? 'pr-1' : 'pr-2',
                  selected && 'font-semibold',
                  'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]'
                )}
              >
                {tab.icon && (
                  <span className="shrink-0" aria-hidden="true">
                    {tab.icon}
                  </span>
                )}
                <span className="truncate">{tab.title}</span>
              </button>
              {onClose && !tab.fixed && (
                <button
                  type="button"
                  tabIndex={-1}
                  aria-label={closeLabel(tab.title)}
                  onClick={() => onClose(tab.id)}
                  className={clsx(
                    'mr-1 flex h-5 w-5 shrink-0 items-center justify-center rounded',
                    'text-[var(--color-text-tertiary)] hover:bg-[var(--surface-bg-hover)]',
                    'hover:text-[var(--color-text)]',
                    selected ? 'opacity-100' : 'opacity-0 group-hover:opacity-100'
                  )}
                >
                  <X className="h-3 w-3" aria-hidden="true" />
                </button>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

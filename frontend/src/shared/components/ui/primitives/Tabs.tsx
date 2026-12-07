/**
 * Tabs, TabList, Tab & TabPanel — RAC wrappers with theme-aware styling.
 *
 * Composes RAC's Tabs + TabList + Tab + TabPanel for a fully accessible
 * tabbed interface. Keyboard navigation (Arrow keys to move between tabs,
 * Enter/Space to select) is handled by RAC automatically.
 *
 * Focus-visible ring appears only on keyboard navigation (not mouse click),
 * powered by RAC's built-in `isFocusVisible` render prop.
 *
 * Three looks, all the same WAI-ARIA tablist, chosen on the TabList:
 *
 * - `underline` (default): the original underlined row.
 * - `folder`: full-width, equal, compact tabs (36 px, 13 px labels); the selected
 *   tab takes a 600 label and a 2 px primary underline that sits on the list's
 *   rule (the node settings panel's Parameters · Settings · Docs).
 * - `segmented`: a full-width track with a neutral thumb under the selected tab
 *   (the panel's Docs sub-tabs). It looks like a segmented control but stays a
 *   tablist, so arrow keys move and screen readers announce tabs, not radios.
 *
 * A Tab may carry an `icon` before its label, an `indicator` after it, and a
 * `compactIndicator` that replaces the indicator as a badge on the icon when the
 * tab list is 400 px wide or less. The tab list is a size container, so that is
 * the tab list's width, not the viewport's. Whatever the indicators show in
 * marks, the tab's accessible name must carry in words: put those words in
 * `indicator` (visually hidden if need be), because the badge is `aria-hidden`.
 */

import {
  Tabs as RACTabs,
  TabList as RACTabList,
  Tab as RACTab,
  TabPanel as RACTabPanel,
  type TabsProps as RACTabsProps,
  type TabListProps as RACTabListProps,
  type TabProps as RACTabProps,
  type TabPanelProps as RACTabPanelProps,
} from 'react-aria-components';
import { clsx } from 'clsx';
import { createContext, useContext, type ReactNode } from 'react';

// Types

export type TabsVariant = 'underline' | 'folder' | 'segmented';

export type TabsProps = RACTabsProps;

export type TabListProps<T extends object> = RACTabListProps<T> & {
  /** Visual style of the tab row. Defaults to `underline`. */
  variant?: TabsVariant;
};

export type TabProps = RACTabProps & {
  /** A 16 px icon rendered before the label. Decorative; give it `aria-hidden`. */
  icon?: ReactNode;
  /** Rendered after the label (for example a change-count chip). */
  indicator?: ReactNode;
  /**
   * Replaces `indicator` as a badge on the icon when the tab list is 400 px wide
   * or less. Rendered `aria-hidden`: the words belong in `indicator`.
   */
  compactIndicator?: ReactNode;
};

export type TabPanelProps = RACTabPanelProps;

const VariantContext = createContext<TabsVariant>('underline');

// Class constants

const tabListClasses: Record<TabsVariant, string> = {
  underline: clsx('flex items-center gap-1', 'border-b border-[var(--surface-border)]'),
  folder: clsx(
    '@container grid w-full auto-cols-fr grid-flow-col gap-1',
    'border-b border-[var(--field-box-edge)]'
  ),
  segmented: clsx(
    '@container grid w-full auto-cols-fr grid-flow-col gap-0.5',
    'rounded-[10px] p-0.5 bg-[var(--field-group-card)]',
    'border border-[var(--field-box-edge)]'
  ),
};

const tabBaseClasses: Record<TabsVariant, string> = {
  underline: clsx(
    'relative px-4 py-2 text-sm font-medium',
    'cursor-pointer outline-none',
    'text-[var(--color-text-secondary)]',
    'transition-colors duration-200',
    '-mb-px' // overlap the border-bottom of TabList
  ),
  folder: clsx(
    'relative flex h-9 min-w-0 items-center justify-center gap-1.5 px-2.5 text-[13px] font-medium',
    'cursor-pointer outline-none rounded-t-md',
    'border-b-2 border-transparent',
    'text-[var(--color-text-secondary)]',
    'transition-colors duration-200',
    '-mb-px' // the selected tab's underline sits on the list's rule
  ),
  segmented: clsx(
    'relative flex min-w-0 items-center justify-center gap-2 px-3 py-1.5 text-sm font-medium',
    'cursor-pointer outline-none rounded-lg',
    'text-[var(--color-text-secondary)]',
    'transition-colors duration-200'
  ),
};

function selectedClasses(variant: TabsVariant): string {
  switch (variant) {
    case 'folder':
      return clsx('font-semibold text-[var(--color-text)]', 'border-b-[var(--color-primary)]');
    case 'segmented':
      return clsx(
        'bg-[var(--field-box-bg)] text-[var(--color-text)]',
        'shadow-[var(--field-box-shadow)]'
      );
    default:
      return clsx('text-[var(--color-primary)]', 'border-b-2 border-[var(--color-primary)]');
  }
}

// Tabs

export function Tabs({ className, ...props }: TabsProps) {
  return <RACTabs {...props} className={clsx('w-full', className)} />;
}

// TabList

export function TabList<T extends object>({
  className,
  variant = 'underline',
  ...props
}: TabListProps<T>) {
  return (
    <VariantContext.Provider value={variant}>
      <RACTabList
        {...props}
        className={(renderProps) =>
          clsx(
            tabListClasses[variant],
            typeof className === 'function' ? className(renderProps) : className
          )
        }
      />
    </VariantContext.Provider>
  );
}

// Tab

export function Tab({
  className,
  icon,
  indicator,
  compactIndicator,
  children,
  ...props
}: TabProps) {
  const variant = useContext(VariantContext);
  const decorated = icon !== undefined || indicator !== undefined || compactIndicator !== undefined;

  return (
    <RACTab
      {...props}
      className={(renderProps) => {
        const { isSelected, isHovered, isFocusVisible, isDisabled } = renderProps;

        return clsx(
          tabBaseClasses[variant],
          isSelected && selectedClasses(variant),
          !isSelected &&
            isHovered &&
            !isDisabled &&
            clsx(
              'text-[var(--color-text)]',
              variant !== 'folder' && 'bg-[var(--surface-bg-hover)]',
              variant === 'underline' && 'rounded-t-lg'
            ),
          isFocusVisible &&
            clsx(
              'ring-2 ring-[var(--color-primary)] ring-inset outline-none',
              variant === 'underline' && 'rounded-t-lg'
            ),
          isDisabled && 'opacity-50 cursor-not-allowed',
          typeof className === 'function' ? className(renderProps) : className
        );
      }}
    >
      {(renderProps) => {
        const content = typeof children === 'function' ? children(renderProps) : children;
        if (!decorated) return content;
        return (
          <>
            {icon !== undefined && (
              <span className="relative inline-flex h-4 w-4 shrink-0 items-center justify-center">
                {icon}
                {compactIndicator !== undefined && (
                  <span
                    aria-hidden="true"
                    data-slot="compact-indicator"
                    className="absolute -right-2 -top-2 hidden @max-[400px]:flex"
                  >
                    {compactIndicator}
                  </span>
                )}
              </span>
            )}
            <span className="truncate">{content}</span>
            {indicator !== undefined && (
              <span
                data-slot="indicator"
                className={clsx(
                  'inline-flex shrink-0 items-center',
                  compactIndicator !== undefined && icon !== undefined && '@max-[400px]:sr-only'
                )}
              >
                {indicator}
              </span>
            )}
          </>
        );
      }}
    </RACTab>
  );
}

// TabPanel

export function TabPanel({ className, ...props }: TabPanelProps) {
  return (
    <RACTabPanel
      {...props}
      className={(renderProps) =>
        clsx(
          'pt-4 outline-none',
          // A panel with no focusable content is itself a tab stop (RAC); without a ring,
          // keyboard focus vanished there (WCAG 2.4.7).
          renderProps.isFocusVisible && 'ring-2 ring-inset ring-[var(--color-primary)]',
          typeof className === 'function' ? className(renderProps) : className
        )
      }
    />
  );
}

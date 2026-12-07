/**
 * Accordion & AccordionItem — RAC wrappers with theme-aware Tailwind classes.
 *
 * Composes RAC's DisclosureGroup + Disclosure + DisclosurePanel + Button
 * for a fully accessible accordion. Keyboard navigation (Enter/Space to
 * toggle, Tab to move between items) is handled by RAC automatically.
 *
 * Focus-visible ring appears only on keyboard navigation (not mouse click),
 * powered by RAC's built-in `isFocusVisible` render prop.
 *
 * `variant="card"` is the node settings panel's option groups: separate cards
 * 8 px apart instead of one bordered list. An open card takes a 1 px
 * `--field-group-outline` on the `--field-group-card` fill; a card holding a
 * problem (`hasProblem`) takes the neutral `--field-group-problem-outline`
 * instead, so the warning or danger ring inside it is the only coloured mark.
 * The header's top corners are 9 px (the card's 10 px minus its border) and its
 * focus ring is drawn inside it, so neither the outline nor a hover fill ever
 * covers the ring. `summary` sits inside the trigger and is also referenced by
 * `aria-describedby`, so a closed group still says what it holds.
 */

import {
  DisclosureGroup,
  Disclosure,
  DisclosurePanel,
  Button as RACButton,
  type DisclosureGroupProps,
  type DisclosureProps,
} from 'react-aria-components';
import { clsx } from 'clsx';
import { createContext, useContext, useId, type ReactNode } from 'react';

// Types

export type AccordionVariant = 'list' | 'card';

export interface AccordionProps extends DisclosureGroupProps {
  children: ReactNode;
  /** `list` (default): one bordered list. `card`: separate option-group cards. */
  variant?: AccordionVariant;
}

export interface AccordionItemProps extends Omit<DisclosureProps, 'children'> {
  /** Text displayed in the trigger button. */
  title: ReactNode;
  /** Content revealed when the item is expanded. */
  children: ReactNode;
  /** One line under the title inside the trigger (card variant), also its description. */
  summary?: ReactNode;
  /** Status words and chips at the end of the trigger, before the chevron (card variant). */
  trailing?: ReactNode;
  /** The group holds a problem: neutral outline instead of the primary one (card variant). */
  hasProblem?: boolean;
}

const VariantContext = createContext<AccordionVariant>('list');

// Class constants

const triggerClasses = clsx(
  'flex w-full items-center justify-between',
  'px-4 py-3 text-sm font-medium text-left',
  'text-[var(--color-text)]',
  'cursor-pointer outline-none',
  'transition-colors duration-200',
  'hover:bg-[var(--surface-bg-hover)]'
);

const cardTriggerClasses = clsx(
  'flex w-full items-center gap-2',
  'px-3 py-2 text-sm text-left',
  'text-[var(--color-text)]',
  'cursor-pointer outline-none rounded-[9px]',
  'transition-colors duration-200',
  'hover:bg-[var(--surface-bg-hover)]'
);

const focusRing =
  'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-inset focus-visible:outline-none';

const panelClasses = clsx('px-4 pb-3 text-sm', 'text-[var(--color-text-secondary)]');

const cardPanelClasses = clsx('px-2.5 pb-2.5 text-sm', 'text-[var(--color-text)]');

const itemBorderClasses = 'border-b border-[var(--surface-border)]';

// Chevron icon

function ChevronIcon({ isOpen }: { isOpen: boolean }) {
  return (
    <svg
      aria-hidden="true"
      className={clsx(
        'h-4 w-4 shrink-0 text-[var(--color-text-secondary)]',
        'transition-transform duration-200 motion-reduce:transition-none',
        isOpen && 'rotate-180'
      )}
      fill="none"
      viewBox="0 0 24 24"
      stroke="currentColor"
      strokeWidth={2}
    >
      <path strokeLinecap="round" strokeLinejoin="round" d="M19 9l-7 7-7-7" />
    </svg>
  );
}

// Accordion

export function Accordion({ className, children, variant = 'list', ...props }: AccordionProps) {
  return (
    <VariantContext.Provider value={variant}>
      <DisclosureGroup
        {...props}
        className={clsx(
          variant === 'card'
            ? 'flex flex-col gap-1.5'
            : 'rounded-xl border border-[var(--surface-border)]',
          className
        )}
      >
        {children}
      </DisclosureGroup>
    </VariantContext.Provider>
  );
}

// AccordionItem

export function AccordionItem({
  title,
  children,
  className,
  summary,
  trailing,
  hasProblem = false,
  ...props
}: AccordionItemProps) {
  const variant = useContext(VariantContext);
  const summaryId = useId();

  if (variant === 'card') {
    return (
      <Disclosure
        {...props}
        data-has-problem={hasProblem || undefined}
        className={(renderProps) =>
          clsx(
            'rounded-[10px] border bg-[var(--field-group-card)]',
            renderProps.isExpanded
              ? hasProblem
                ? 'border-[var(--field-group-problem-outline)]'
                : 'border-[var(--field-group-outline)]'
              : 'border-[var(--field-box-edge)]',
            typeof className === 'function' ? className(renderProps) : className
          )
        }
      >
        {({ isExpanded }) => (
          <>
            <RACButton
              slot="trigger"
              aria-describedby={summary !== undefined ? summaryId : undefined}
              className={(btnRenderProps) =>
                clsx(
                  cardTriggerClasses,
                  isExpanded && 'rounded-b-none',
                  btnRenderProps.isFocusVisible && focusRing
                )
              }
            >
              <span className="flex min-w-0 flex-1 flex-col">
                <span className="font-semibold">{title}</span>
                {summary !== undefined && (
                  <span
                    id={summaryId}
                    className="truncate text-xs text-[var(--color-text-secondary)]"
                  >
                    {summary}
                  </span>
                )}
              </span>
              {trailing !== undefined && (
                <span className="flex shrink-0 items-center gap-1">{trailing}</span>
              )}
              <ChevronIcon isOpen={isExpanded} />
            </RACButton>
            <DisclosurePanel className={cardPanelClasses}>{children}</DisclosurePanel>
          </>
        )}
      </Disclosure>
    );
  }

  return (
    <Disclosure
      {...props}
      className={(renderProps) =>
        clsx(
          itemBorderClasses,
          'last:border-b-0',
          typeof className === 'function' ? className(renderProps) : className
        )
      }
    >
      {({ isExpanded }) => (
        <>
          <RACButton
            slot="trigger"
            className={(btnRenderProps) =>
              clsx(triggerClasses, btnRenderProps.isFocusVisible && focusRing)
            }
          >
            <span>{title}</span>
            <ChevronIcon isOpen={isExpanded} />
          </RACButton>
          <DisclosurePanel className={panelClasses}>{children}</DisclosurePanel>
        </>
      )}
    </Disclosure>
  );
}

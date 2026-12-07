/**
 * Select & SelectItem — RAC wrappers with theme-aware Tailwind classes.
 *
 * Composes RAC's Select + ListBox + Popover + Button + Label for a
 * fully accessible dropdown select. Keyboard navigation (Arrow keys,
 * Enter, Escape) is handled by RAC automatically.
 *
 * Focus-visible ring appears only on keyboard navigation (not mouse click),
 * powered by RAC's built-in `isFocusVisible` render prop.
 */

import {
  Select as RACSelect,
  ListBox,
  ListBoxItem,
  Popover,
  Button,
  Label,
  SelectValue,
  type ListBoxItemProps as RACListBoxItemProps,
} from 'react-aria-components';
import { clsx } from 'clsx';
import type { ReactNode } from 'react';
import { surfaceClasses } from '@/config/surface';
import { cn } from '@/shared/utils/cn';
import { useControlSize } from './controlSizeContext';

// Types

export interface SelectProps<T extends object> {
  label?: string;
  /** `sm`: a 32 px trigger with 13 px text, for dense forms. Default: the region's `ControlSizeProvider`, else `md`. */
  size?: 'sm' | 'md';
  items: T[];
  /**
   * The selected key, or `null` for NO SELECTION.
   *
   * Must be `null` and never `undefined`. `undefined` means UNCONTROLLED in
   * react-stately, so a value cleared in the model keeps displaying its stale
   * selection while the consumer believes it is bound. `value ?? null` is the
   * conversion; `value ?? undefined` is the bug.
   */
  selectedKey?: string | null;
  /**
   * Receives `null` when the selection is CLEARED. RAC emits null for an empty
   * selection, so a callback typed `(key: string)` made a clearable Select
   * impossible to express — the null was swallowed and the consumer's state
   * kept the stale key.
   */
  onSelectionChange?: (key: string | null) => void;
  children: (item: T) => ReactNode;
  className?: string;
  placeholder?: string;
  /** Disables the trigger (RAC-native; trigger styles already cover it). */
  isDisabled?: boolean;
  /**
   * Keys that cannot be selected. Renders them `aria-disabled` and blocks both
   * pointer and keyboard selection — use it when an option must stay VISIBLE
   * (so the user can see it exists, and why it is refused) but not choosable.
   */
  disabledKeys?: Iterable<string>;
  /**
   * Renders a clear affordance beside the trigger while a selection exists.
   *
   * Opt-in, because clearing is wrong for a required closed choice: absent is a
   * different document from any offered value, and it is what lets a
   * registry/schema default answer instead. Omit it and the control behaves
   * exactly as before.
   */
  clearAction?: SelectClearAction;
  /** Accessible name when no visible `label` is rendered. */
  'aria-label'?: string;
  /**
   * Points at the element describing this control (help or error text). Lands
   * on the rendered trigger button so assistive tech actually announces it.
   */
  'aria-describedby'?: string;
  /**
   * `data-*` hooks land on the rendered trigger button, not the RAC wrapper
   * div, so `getByTestId(...)` resolves the control a user operates.
   */
  [dataAttribute: `data-${string}`]: unknown;
}

/**
 * The clear affordance, opt-in and never unlabelled.
 *
 * One object rather than an `isClearable` / `clearLabel` pair, so the label is
 * INSEPARABLE from the affordance: there is no way to switch clearing on and
 * leave the button nameless, and no discriminated union for a caller to defeat
 * with a conditional spread. A control with no accessible name is not a control.
 *
 * The label belongs to the caller because this is a shared primitive — it cannot
 * reach into a feature's i18n namespace to invent copy, and the consumer is the
 * only one that knows which consequence it is naming ("Clear" vs "Remove
 * binding").
 */
export interface SelectClearAction {
  /** Accessible name for the clear button. Already translated by the caller. */
  label: string;
  /**
   * Test handle for the clear button. Explicit rather than derived from the
   * trigger's `data-testid`, because a consumer's existing handle is a contract
   * with its own suite — deriving one would silently rename it.
   */
  testId?: string;
}

export interface SelectItemProps extends RACListBoxItemProps {
  children: ReactNode;
}

// Class constants

const triggerBase = clsx(
  surfaceClasses('input'),
  'inline-flex items-center justify-between gap-2',
  'cursor-pointer',
  'text-[var(--color-text)]',
  'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-2 focus-visible:outline-none',
  'disabled:opacity-50 disabled:cursor-not-allowed'
);
const triggerSizes = {
  md: 'px-3 py-2 text-sm rounded-xl',
  sm: 'h-8 px-2.5 text-[13px] rounded-lg',
} as const;

const popoverClasses = clsx(
  surfaceClasses('dropdown'),
  'rounded-xl',
  'p-1',
  'min-w-[var(--trigger-width)]',
  'z-50',
  'entering:animate-in entering:fade-in entering:zoom-in-95',
  'exiting:animate-out exiting:fade-out exiting:zoom-out-95'
);

const itemClasses = clsx(
  'relative flex items-center gap-2',
  'px-3 py-2 text-sm rounded-lg',
  'cursor-pointer outline-none',
  'text-[var(--color-text)]',
  'transition-colors duration-150'
);

const clearButtonClasses = clsx(
  'inline-flex shrink-0 items-center justify-center',
  'rounded-lg p-2',
  'cursor-pointer',
  'text-[var(--color-text-secondary)]',
  'hover:bg-[var(--surface-bg-hover)] hover:text-[var(--color-text)]',
  'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-2 focus-visible:outline-none'
);

const chevronSvg = (
  <svg
    aria-hidden="true"
    className="h-4 w-4 text-[var(--color-text-secondary)] shrink-0"
    fill="none"
    stroke="currentColor"
    strokeWidth={2}
    viewBox="0 0 24 24"
  >
    <path d="m6 9 6 6 6-6" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

const clearSvg = (
  <svg
    aria-hidden="true"
    className="h-4 w-4 shrink-0"
    fill="none"
    stroke="currentColor"
    strokeWidth={2}
    viewBox="0 0 24 24"
  >
    <path d="M18 6 6 18M6 6l12 12" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

const checkSvg = (
  <svg
    aria-hidden="true"
    className="h-4 w-4 text-[var(--color-primary)] shrink-0"
    fill="none"
    stroke="currentColor"
    strokeWidth={2}
    viewBox="0 0 24 24"
  >
    <path d="M5 13l4 4L19 7" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

// SelectItem

export function SelectItem({ children, ...props }: SelectItemProps) {
  // Derive textValue from children when it's a plain string so that
  // RAC's SelectValue can display the selected item text.
  const textValue = props.textValue ?? (typeof children === 'string' ? children : undefined);

  return (
    <ListBoxItem
      {...props}
      textValue={textValue}
      className={(renderProps) => {
        const { isHovered, isSelected, isFocusVisible, isDisabled } = renderProps;

        return clsx(
          itemClasses,
          // A disabled option stays VISIBLE (so the author can see the choice
          // exists and why it is refused) but is not selectable, and must not
          // present a pointer or a hover highlight that implies otherwise.
          isDisabled && 'opacity-50 cursor-not-allowed',
          // Hover-while-unselected uses the neutral surface hover; selected
          // items get the tonal primary tint + AA-safe primary text, and a
          // stronger tint on hover so hover ≠ selected.
          isHovered && !isSelected && !isDisabled && 'bg-[var(--surface-bg-hover)]',
          isSelected &&
            'bg-[var(--color-primary-subtle,var(--color-primary))] text-[var(--color-primary-text,var(--color-primary))] font-medium',
          isSelected &&
            isHovered &&
            'bg-[var(--color-primary-subtle-hover,var(--color-primary-subtle))]',
          isFocusVisible && 'ring-2 ring-[var(--color-primary)] ring-inset outline-none'
        );
      }}
    >
      {({ isSelected }) => (
        <>
          <span className="flex-1">{children}</span>
          {isSelected && checkSvg}
        </>
      )}
    </ListBoxItem>
  );
}

// Select

export function Select<T extends object>({
  label,
  items,
  selectedKey,
  onSelectionChange,
  children,
  className,
  size: sizeProp,
  placeholder,
  isDisabled,
  disabledKeys,
  clearAction,
  'aria-label': ariaLabel,
  'aria-describedby': ariaDescribedBy,
  ...rest
}: SelectProps<T>) {
  const controlSize = useControlSize();
  const size = sizeProp ?? controlSize;
  // `data-*` hooks belong on the rendered trigger button, not on the RAC
  // wrapper div: a test doing `getByTestId('x')` must resolve the element a
  // user actually operates, and anything else silently asserts against the
  // wrong node. Same split as Input/TextField.
  const triggerAttributes: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(rest)) {
    if (key.startsWith('data-')) {
      triggerAttributes[key] = value;
    }
  }

  // Only rendered when there is something to clear. A permanently-visible clear
  // button on an empty select is a control that does nothing, and it would be
  // announced as an available action.
  const showsClear = clearAction !== undefined && selectedKey != null && !isDisabled;

  const select = (
    <RACSelect
      selectedKey={selectedKey}
      onSelectionChange={(key) => {
        // A cleared selection (RAC emits `null`) is forwarded as `null` rather
        // than dropped, so a consumer can distinguish "no selection" from
        // "unchanged" and clear its own state.
        onSelectionChange?.(key === null ? null : String(key));
      }}
      isDisabled={isDisabled}
      disabledKeys={disabledKeys}
      aria-label={label ? undefined : ariaLabel}
      className={cn('flex min-w-0 flex-1 flex-col gap-1', showsClear ? undefined : className)}
    >
      {label && <Label className="text-sm font-medium text-[var(--color-text)]">{label}</Label>}
      <Button
        className={clsx(triggerBase, triggerSizes[size])}
        aria-describedby={ariaDescribedBy}
        {...triggerAttributes}
      >
        <SelectValue className="flex-1 truncate text-left">
          {({ selectedText }) => (
            <span className={clsx(!selectedText && 'text-[var(--color-text-secondary)]')}>
              {selectedText || placeholder || '\u00A0'}
            </span>
          )}
        </SelectValue>
        {chevronSvg}
      </Button>
      <Popover className={popoverClasses}>
        <ListBox items={items} className="outline-none max-h-60 overflow-auto">
          {children}
        </ListBox>
      </Popover>
    </RACSelect>
  );

  if (!showsClear) return select;

  // The clear button sits OUTSIDE the `RACSelect`, not merely outside the trigger.
  //
  // Two things forced that. The ticket suggested putting it "inside the trigger",
  // but the trigger IS a button, and nesting an interactive control in one is
  // invalid HTML whose inner press target is unreachable by keyboard because the
  // outer button owns activation. Rendering it as a sibling of the trigger but
  // still WITHIN `RACSelect` was no better, and failed in a way worth recording:
  // RAC wires any `Button` inside a Select through the select's own context, so
  // the clear button became a second TRIGGER — pressing it cleared the value and
  // opened the popover, and the open popover's overlay then swallowed the next
  // click on the page. A neighbouring control's clear button stopped responding.
  //
  // Outside the `RACSelect`, it is an ordinary button. `min-w-0 flex-1` on the
  // select keeps the trigger truncating its own text instead of pushing the clear
  // button out of the row.
  return (
    <div className={cn('flex items-end gap-1', className)}>
      {select}
      <Button
        className={clearButtonClasses}
        aria-label={clearAction.label}
        // Not routed through RAC: `useSelectState` runs with
        // `disallowEmptySelection`, so RAC will not move to an empty selection on
        // its own. The consumer's state is the only thing that can express "no
        // selection", which is why this calls the callback directly.
        onPress={() => onSelectionChange?.(null)}
        {...(clearAction.testId ? { 'data-testid': clearAction.testId } : {})}
      >
        {clearSvg}
      </Button>
    </div>
  );
}

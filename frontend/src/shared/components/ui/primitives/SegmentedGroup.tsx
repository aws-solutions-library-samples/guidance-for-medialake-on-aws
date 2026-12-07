/**
 * SegmentedGroup & Segment — a single-select control group with APG radiogroup
 * semantics, styled as adjoining segments.
 *
 * ## Why this primitive exists
 *
 * A row of buttons where exactly one is active has no correct spelling in terms of
 * `Button`, and the repo worked through the alternatives before landing here:
 *
 * - `aria-pressed` models the members as INDEPENDENT toggles, so the active member
 *   reports `false` whenever a sibling is read. Rejected for that reason.
 * - `aria-current` is a NAVIGATION-set marker (breadcrumbs, pagination, wizard
 *   steps), not a control state, and support on a `<button>` is inconsistent — it is
 *   not surfaced on a button in shipping VoiceOver. Where it is not surfaced, the
 *   only remaining difference between the active and inactive members is a fill
 *   colour, which is WCAG 1.4.1.
 * - `<Button role="radio" aria-checked>` does not work at all: RAC filters both
 *   attributes out of the DOM props, so neither reaches the element. Probed.
 *
 * APG's answer is `radiogroup` / `radio`, which announces "Graph, radio button, 1 of
 * 2, selected" and gives arrow-key traversal within the group.
 *
 * ## Native radios rather than `role="radio"` + `aria-checked`
 *
 * This composes RAC's `RadioGroup`/`Radio`, which render a real
 * `<input type="radio">` inside a visually-hidden span, with roving `tabindex` over
 * the group. So the selected state is `checked` — the native property — rather than
 * an ARIA mirror of it. That is the stronger outcome: `aria-checked` is a promise
 * about an element, `checked` is the element. Assertions read
 * `getByRole('radio', { name }).toBeChecked()`.
 *
 * `Radio.tsx` is not reused because its indicator is a hard-coded circle with a
 * filled dot. A segment IS its own indicator — the whole box changes — so the two
 * need different markup for the same semantics.
 *
 * ## Where a segmented group is the WRONG choice
 *
 * Not every "one of these is highlighted" row is a radiogroup, and the two failure
 * directions are both real:
 *
 * - **In-page navigation** (`JumpBar`, breadcrumbs, a scrollspy rail) is what
 *   `aria-current` is actually for. The reader is not choosing one of N states; they
 *   are moving, and the marker follows their position without them picking anything.
 *   Announcing "radio button, 1 of 5, selected" for a scroll offset is a lie.
 * - **A cleared state in a multi-select group** — an "All" chip that reads active
 *   exactly when nothing is selected — is not a member of a radio set. It has no
 *   value of its own; it is the release for its siblings.
 */

import {
  RadioGroup as RACRadioGroup,
  Radio as RACRadio,
  type RadioGroupProps as RACRadioGroupProps,
} from 'react-aria-components';
import type { ReactNode } from 'react';
import { clsx } from 'clsx';

// Types

export interface SegmentedGroupProps extends Omit<
  RACRadioGroupProps,
  'className' | 'children' | 'orientation'
> {
  /**
   * Required. A radiogroup with no accessible name announces as an unnamed group
   * of radios, which tells a reader what the widget IS and nothing about what it
   * decides. Spelled as a required prop rather than left to `aria-label` so the
   * omission is a type error instead of an audit finding.
   */
  'aria-label': string;
  children: ReactNode;
  className?: string;
}

export interface SegmentProps {
  /** The value reported to `onChange` when this segment is chosen. */
  value: string;
  children: ReactNode;
  /** Per-segment classes, merged after the shared segment styling. */
  className?: string;
  /** Forwarded to the `<label>` that wraps the radio input. */
  'data-testid'?: string;
  isDisabled?: boolean;
}

// SegmentedGroup

export function SegmentedGroup({ children, className, ...props }: SegmentedGroupProps) {
  return (
    <RACRadioGroup
      {...props}
      // Horizontal is the whole point of a segmented control, and it is not only
      // cosmetic: RAC reports it as `aria-orientation`, which is what tells a
      // reader to expect Left/Right rather than Up/Down.
      orientation="horizontal"
      className={clsx(
        'flex items-center gap-0.5 rounded-md p-0.5 ring-1 ring-[var(--surface-border)]',
        className
      )}
    >
      {children}
    </RACRadioGroup>
  );
}

// Segment

export function Segment({ value, children, className, ...props }: SegmentProps) {
  return (
    <RACRadio
      {...props}
      value={value}
      className={(renderProps) =>
        clsx(
          'inline-flex cursor-pointer select-none items-center justify-center rounded',
          'whitespace-nowrap',
          // The selected segment is a filled box, the rest are transparent. The fill
          // is not carrying the state on its own — the radio does that — so this is
          // presentation, which is the only thing colour should ever be.
          //
          // No `transition-colors`: only transform, opacity and filter may be
          // animated. And `text-text-on-primary` rather than a hand-picked ink — it
          // is luminance-computed per theme by `theme-resolver`, and
          // `config/__tests__/contrast-audit.test.ts` asserts it clears AA against
          // `--color-primary`, which a literal white would not for a light accent.
          renderProps.isSelected
            ? 'bg-[var(--color-primary)] text-text-on-primary'
            : 'text-text-secondary hover:bg-[var(--surface-bg-hover)] hover:text-text',
          // On the WRAPPER, because the input is visually hidden: a ring on a 1px
          // clipped element is invisible, and a segmented control with no visible
          // focus is unusable by the keyboard traversal this pattern exists to give.
          renderProps.isFocusVisible &&
            'ring-2 ring-[var(--color-focus-ring,var(--color-primary))] ring-offset-1 outline-none',
          renderProps.isDisabled && 'cursor-not-allowed opacity-50',
          className
        )
      }
    >
      {children}
    </RACRadio>
  );
}

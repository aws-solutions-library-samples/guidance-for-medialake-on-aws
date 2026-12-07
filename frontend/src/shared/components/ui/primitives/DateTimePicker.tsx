/**
 * DateTimePicker — one themed date + time value, with both settable in the popup.
 *
 * WHY NOT A NATIVE INPUT. `<input type="datetime-local">` opens a calendar that is
 * browser chrome, not DOM — proven with Playwright against this app: opening it added
 * ZERO nodes to the document and no calendar text ever reached `body.innerText`. No
 * selector can touch it, so it renders in Chrome's own greys and blues whatever the
 * theme is. React Aria renders every part as an element we own, so all of it takes
 * semantic tokens.
 *
 * WHY SINGLE-VALUE RATHER THAN RAC's DateRangePicker. That component renders
 * `start – end` inline inside one Group, which makes the control roughly twice as wide
 * as a normal input and forces a horizontal layout on the caller. Two of these stacked
 * gives a From/To pair that is the width of any other field, and each end gets its own
 * calendar — which is also what makes per-end TIME editing possible, because a shared
 * popup has no way to say which end a time applies to.
 *
 * TIME IS IN THE POPUP, not only in the segments. `granularity="minute"` alone puts
 * HH:MM in the text field, which is fine for typing but means someone who came to
 * click a date has no way to set the hour without discovering the segments. The popup
 * carries a `TimeField` under the calendar so both halves of the value are reachable
 * from the same surface.
 *
 * Accessibility is RAC's: segment-wise keyboard editing, arrow-key grid navigation,
 * selection and `aria-current` on cells, a labelled dialog. Those are the three things
 * a hand-rolled calendar has to re-earn.
 */

import {
  type CalendarDateTime,
  Time,
  getLocalTimeZone,
  toCalendarDateTime,
  today,
} from '@internationalized/date';
import { clsx } from 'clsx';
import { CalendarDays, ChevronLeft, ChevronRight } from 'lucide-react';
import {
  Button as RACButton,
  Calendar,
  CalendarCell,
  CalendarGrid,
  CalendarGridBody,
  CalendarGridHeader,
  CalendarHeaderCell,
  DateInput,
  DatePicker as RACDatePicker,
  DateSegment,
  Dialog,
  Group,
  Heading,
  Label,
  Popover as RACPopover,
  TimeField,
} from 'react-aria-components';

import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';

/**
 * A name is REQUIRED, and the type is what enforces it.
 *
 * Either a visible `label` or an `aria-label`, never neither: a date picker with no
 * accessible name announces as an unlabelled group of spin buttons, and the segments
 * ("month", "day") describe their own part without ever saying what the field is for.
 * Both props being optional made that omission a compile-time non-event.
 *
 * The repo already guards the same class of defect for dialogs
 * (`src/test/dialogContract.guard.test.ts`); this puts it in the type instead, so it
 * is caught at the call site rather than by a sweep.
 */
type DateTimePickerLabel =
  | { label: string; 'aria-label'?: never }
  | { label?: never; 'aria-label': string };

export type DateTimePickerProps = DateTimePickerLabel & {
  value: CalendarDateTime | null;
  onChange: (value: CalendarDateTime | null) => void;
  /**
   * Accessible name for the calendar popover. An unnamed dialog announces as just
   * "dialog"; the repo has a shrink-only guard against that (`dialogContract.guard`).
   */
  calendarLabel?: string;
  isDisabled?: boolean;
  className?: string;
};

/**
 * Segment styling.
 *
 * `data-placeholder` is RAC's flag for an unfilled segment, which is what makes the
 * placeholder legible without the hack the native control needed — there, each segment
 * contains its own placeholder text, so `:empty` never matched and emptiness had to be
 * signalled from React.
 */
const segmentClasses = clsx(
  'rounded px-0.5 tabular-nums outline-none',
  'text-[var(--color-text)]',
  'data-[placeholder]:text-[var(--color-text-secondary)]',
  // Focus uses the primary token; the native control used the UA's own highlight and
  // ignored the theme entirely.
  'focus:bg-[var(--color-primary)] focus:text-[var(--color-text-on-primary,#fff)]',
  'data-[disabled]:opacity-50'
);

const dayCellClasses = clsx(
  'flex size-8 cursor-pointer items-center justify-center rounded-md text-sm tabular-nums outline-none',
  'text-[var(--color-text)]',
  'hover:bg-[var(--surface-border)]',
  'data-[selected]:bg-[var(--color-primary)] data-[selected]:text-[var(--color-text-on-primary,#fff)]',
  // Today stays marked even when unselected, so the grid has an anchor.
  'data-[today]:font-semibold',
  'data-[outside-month]:opacity-40',
  'data-[disabled]:cursor-not-allowed data-[disabled]:opacity-40',
  'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-1'
);

const navButtonClasses = clsx(
  'inline-flex size-7 items-center justify-center rounded-md outline-none',
  'text-[var(--color-text-secondary)] hover:text-[var(--color-text)]',
  'hover:bg-[var(--surface-border)]',
  'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
  'data-[disabled]:opacity-40'
);

export function DateTimePicker({
  label,
  'aria-label': ariaLabel,
  value,
  onChange,
  calendarLabel,
  isDisabled,
  className,
}: DateTimePickerProps) {
  const { t } = useI18n('common');

  // The TimeField edits only the time half, so it needs a date to attach to. Picking a
  // time before a date is a reasonable order to work in ("11pm, whichever day I click
  // next"), so default to today rather than discarding the input.
  const handleTimeChange = (time: Time | null) => {
    if (!time) return;
    if (value) {
      onChange(value.set({ hour: time.hour, minute: time.minute }));
      return;
    }
    // No date yet: anchor to today. `toCalendarDateTime` keeps the calendar system of
    // `today()` instead of assuming Gregorian.
    onChange(toCalendarDateTime(today(getLocalTimeZone()), time));
  };

  return (
    <RACDatePicker
      value={value}
      onChange={onChange}
      isDisabled={isDisabled}
      aria-label={label ? undefined : ariaLabel}
      // Minute precision: these bounds narrow a run list, where "which hour" is often
      // the whole question. Day precision would round an incident window to a day.
      granularity="minute"
      className={clsx('flex flex-col', className)}
    >
      {label && (
        <Label className="mb-1 block text-sm font-medium text-[var(--color-text)]">{label}</Label>
      )}

      {/* Same surface tokens as `Input`, so it sits beside a text field without
          looking like a different control. */}
      <Group
        className={clsx(
          surfaceClasses('input'),
          'flex w-full items-center gap-1 px-3 py-2 text-sm',
          'focus-within:ring-2 focus-within:ring-[var(--color-primary)]/40',
          'data-[disabled]:opacity-50'
        )}
      >
        <DateInput className="flex flex-1">
          {(segment) => <DateSegment segment={segment} className={segmentClasses} />}
        </DateInput>
        <RACButton
          className={clsx(
            'ml-auto inline-flex size-6 shrink-0 items-center justify-center rounded outline-none',
            'text-[var(--color-text-secondary)] hover:text-[var(--color-text)]',
            'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]'
          )}
        >
          <CalendarDays aria-hidden="true" className="size-4" />
        </RACButton>
      </Group>

      {/* The calendar — real DOM, so the same `dropdown` surface as every other
          popover in the app. This is the part the native control could not provide. */}
      <RACPopover
        className={clsx(
          surfaceClasses('dropdown'),
          'p-3 outline-none',
          // Matches Popover/Menu/Select — without it the portal sits at z:auto and
          // positive-z chrome paints over it.
          'z-50',
          'entering:animate-in entering:fade-in entering:zoom-in-95',
          'exiting:animate-out exiting:fade-out exiting:zoom-out-95'
        )}
      >
        <Dialog className="outline-none" aria-label={calendarLabel ?? t('FILTERS.CALENDAR')}>
          <Calendar className="flex flex-col gap-2">
            <header className="flex items-center justify-between gap-2">
              <RACButton slot="previous" className={navButtonClasses}>
                <ChevronLeft aria-hidden="true" className="size-4" />
              </RACButton>
              {/* RAC fills this with the localised month + year. */}
              <Heading className="text-sm font-semibold text-[var(--color-text)]" />
              <RACButton slot="next" className={navButtonClasses}>
                <ChevronRight aria-hidden="true" className="size-4" />
              </RACButton>
            </header>

            <CalendarGrid className="border-separate border-spacing-0.5">
              <CalendarGridHeader>
                {(day) => (
                  <CalendarHeaderCell className="pb-1 text-[11px] font-medium text-[var(--color-text-secondary)]">
                    {day}
                  </CalendarHeaderCell>
                )}
              </CalendarGridHeader>
              <CalendarGridBody>
                {(date) => <CalendarCell date={date} className={dayCellClasses} />}
              </CalendarGridBody>
            </CalendarGrid>
          </Calendar>

          {/* HH:MM in the popup, not only in the text segments. Someone who came here
              to click a date should not have to discover the segments to set an hour. */}
          <div className="mt-3 flex items-center justify-between gap-2 border-t border-[var(--surface-border)] pt-3">
            <TimeField
              // No `hourCycle`: React Aria derives it from the active locale, which
              // is what the text field's own segments already do. Pinning it to 12
              // made the popup disagree with the segments directly above it in any
              // locale that writes 24-hour time — and this app ships French.
              value={value ? new Time(value.hour, value.minute) : null}
              onChange={handleTimeChange}
              className="flex flex-col"
            >
              <Label className="mb-1 text-[11px] font-medium text-[var(--color-text-secondary)]">
                {t('FILTERS.TIME')}
              </Label>
              <DateInput
                className={clsx(
                  surfaceClasses('input'),
                  'flex w-fit items-center gap-0.5 px-2 py-1 text-sm'
                )}
              >
                {(segment) => <DateSegment segment={segment} className={segmentClasses} />}
              </DateInput>
            </TimeField>
          </div>
        </Dialog>
      </RACPopover>
    </RACDatePicker>
  );
}

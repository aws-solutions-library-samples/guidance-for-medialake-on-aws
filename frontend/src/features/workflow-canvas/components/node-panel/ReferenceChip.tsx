/**
 * ReferenceChip — a text field that holds a step reference.
 *
 * When the trimmed value is exactly one `{{nodes.<alias>.output.<path>}}`, the input is
 * replaced by a chip naming the step and the path, with Clear (empties the value and
 * returns focus to the input) and Insert reference, which then **replaces** the
 * reference. Any other value keeps the input, in the mono font once it holds a
 * reference, and Insert reference **appends**, because such a field is a template.
 *
 * The reference's class (`utils/referenceStatus.ts`) colours the chip: an error is in the
 * danger tone. A retired `{{prev.*}}` reference never becomes a chip.
 */

import { useEffect, useRef, useState, type ReactNode, type Ref } from 'react';
import { clsx } from 'clsx';
import { Braces, Plus, X } from 'lucide-react';
import { Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { FieldControlHandle } from '../FieldControl';
import { ReferencePicker, type UpstreamNode } from '../ReferencePicker';
import { singleReference, type ReferenceFinding } from '../../utils/referenceStatus';

export interface ReferenceChipProps {
  value: unknown;
  onChange: (value: unknown) => void;
  /** The steps this one can read, for the picker. No picker without them. */
  upstream: UpstreamNode[] | undefined;
  /** The display name of the step with an alias, when one has it. */
  stepLabel: (alias: string) => string | undefined;
  /** The value's references, classified. */
  findings: readonly ReferenceFinding[];
  /** The field's own control, given the ref the chip focuses after Clear. */
  renderInput: (controlRef: Ref<FieldControlHandle>) => ReactNode;
  /** The box's status and help ids, for the chip. */
  describedBy?: string;
  disabled?: boolean;
}

export function ReferenceChip({
  value,
  onChange,
  upstream,
  stepLabel,
  findings,
  renderInput,
  describedBy,
  disabled,
}: ReferenceChipProps) {
  const { t } = useI18n('workflows');
  const [pickerOpen, setPickerOpen] = useState(false);
  const inputRef = useRef<FieldControlHandle>(null);
  const focusAfterClear = useRef(false);

  // Clear swaps the chip for the input; focus it once it is in the DOM.
  useEffect(() => {
    if (focusAfterClear.current && inputRef.current) {
      focusAfterClear.current = false;
      inputRef.current.focus();
    }
  });

  const single = singleReference(value);
  const text = typeof value === 'string' ? value : '';
  const isError = findings.some((f) => f.severity === 'error');

  const insert = (reference: string) => {
    // A chip holds one reference: inserting replaces it. A template gets it appended.
    onChange(single ? reference : text ? `${text}${reference}` : reference);
    setPickerOpen(false);
  };

  const picker = upstream && upstream.length > 0 && !disabled && (
    <div className="relative shrink-0">
      <Button
        variant="ghost"
        size="sm"
        className="h-8 px-2 text-xs"
        aria-expanded={pickerOpen}
        onPress={() => setPickerOpen((open) => !open)}
      >
        <Plus className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
        {t('NODE_PANEL.REFERENCE.INSERT')}
      </Button>
      {pickerOpen && (
        <div className="absolute right-0 top-9 z-floating">
          <ReferencePicker
            upstream={upstream}
            onInsert={insert}
            onClose={() => setPickerOpen(false)}
          />
        </div>
      )}
    </div>
  );

  if (single) {
    const step = stepLabel(single.alias) ?? single.alias;
    return (
      <div className="flex items-center gap-2">
        <div
          role="group"
          aria-label={t('NODE_PANEL.REFERENCE.CHIP', { step, path: single.path })}
          aria-describedby={describedBy}
          data-reference-chip=""
          className={clsx(
            'flex min-h-8 min-w-0 flex-1 items-center gap-1.5 rounded-md border px-2 py-0.5 text-[13px]',
            isError
              ? 'border-[var(--tier-danger-raw)] text-danger'
              : 'border-[var(--field-box-edge)] bg-[var(--field-group-card)] text-[var(--color-text)]'
          )}
        >
          <Braces className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span aria-hidden="true" className="min-w-0 truncate">
            {step}
            <span className="mx-1 text-[var(--color-text-secondary)]">›</span>
            <code className="font-mono">{single.path}</code>
          </span>
          {!disabled && (
            <Button
              variant="ghost"
              size="sm"
              isIconOnly
              aria-label={t('NODE_PANEL.REFERENCE.CLEAR')}
              className="ml-auto h-6 w-6"
              onPress={() => {
                focusAfterClear.current = true;
                onChange('');
              }}
            >
              <X className="h-3.5 w-3.5" aria-hidden="true" />
            </Button>
          )}
        </div>
        {picker}
      </div>
    );
  }

  return (
    <div className="flex items-start gap-2">
      <div
        className={clsx(
          'min-w-0 flex-1',
          text.includes('{{') && '[&_input]:font-mono [&_textarea]:font-mono',
          isError && '[&_input]:text-danger [&_textarea]:text-danger'
        )}
      >
        {renderInput(inputRef)}
      </div>
      {picker}
    </div>
  );
}

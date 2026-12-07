/**
 * Data Grid — generic row edit modal.
 *
 * A reusable react-hook-form dialog driven by a consumer-supplied zod schema +
 * field config. Decoupled from the controller: the consumer owns the open state
 * (`row`), so it composes with any grid via a row action. Provides:
 *  - zod validation (per-field error messages),
 *  - `reset()` resync when the edited row changes mid-edit,
 *  - a dirty-guard on close via the shared `confirm()` primitive,
 *  - a saving state; stays open if `onSubmit` rejects (consumer toasts the error).
 */

import { useEffect, useRef, useState } from 'react';
import { Controller, useForm, type FieldValues } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import type { ZodType } from 'zod';
import { useI18n } from '@/i18n';
import { confirm } from '@/shared/components/feedback';
import {
  Button,
  Dialog,
  Input,
  Select,
  SelectItem,
  Spinner,
  TextArea,
} from '@/shared/components/ui/primitives';

export interface EditFieldConfig {
  /** Field key — matches a key in the form values + zod schema. */
  name: string;
  /** Already-translated label. */
  label: string;
  type?: 'text' | 'textarea' | 'select';
  /** Options for `type: 'select'`. */
  options?: Array<{ value: string; label: string }>;
  placeholder?: string;
}

export interface EditFormConfig<TRow> {
  /** Zod schema validating the form values. */
  schema: ZodType<FieldValues>;
  /** Fields to render, in order. */
  fields: EditFieldConfig[];
  /** Map the row to the form's initial values. */
  getValues: (row: TRow) => FieldValues;
  /** Persist the edit (the consumer owns the mutation + optimistic update). */
  onSubmit: (values: FieldValues, row: TRow) => void | Promise<void>;
  /** Already-translated modal title. */
  title?: string;
}

interface EditDialogProps<TRow> {
  /** The row being edited, or null when closed. */
  row: TRow | null;
  config: EditFormConfig<TRow>;
  onClose: () => void;
}

export function EditDialog<TRow>({ row, config, onClose }: EditDialogProps<TRow>) {
  const { t } = useI18n(['data-grid', 'common']);
  const {
    control,
    handleSubmit,
    reset,
    // Destructured here so RHF's formState proxy subscribes during render —
    // reading `isDirty` only inside the close handler would leave it stale.
    formState: { isDirty },
  } = useForm<FieldValues>({
    // zod v4's input-type variance vs RHF's FieldValues; the schema validates to
    // FieldValues at runtime, so the resolver is sound.
    resolver: zodResolver(config.schema as never),
    defaultValues: {},
  });
  const [saving, setSaving] = useState(false);

  // Resync ONLY when the edited ROW identity changes (open, or a different row
  // mid-edit). `config`/`reset` are intentionally excluded from the deps: a
  // churning config (e.g. a consumer whose useMemo depends on an unstable
  // mutation object) must never re-seed and wipe in-progress user input on an
  // unrelated parent re-render.
  const lastRow = useRef<TRow | null>(null);
  useEffect(() => {
    if (row && row !== lastRow.current) {
      lastRow.current = row;
      reset(config.getValues(row));
    } else if (!row) {
      lastRow.current = null;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [row]);

  const submit = handleSubmit(async (values) => {
    if (!row) return;
    setSaving(true);
    try {
      await config.onSubmit(values, row);
      onClose();
    } catch {
      // Keep the dialog open on failure so the user can retry; the consumer
      // surfaces the error (toast).
    } finally {
      setSaving(false);
    }
  });

  const requestClose = async () => {
    if (saving) return;
    if (isDirty) {
      const ok = await confirm({
        message: t('EDIT.DISCARD_MESSAGE'),
        confirmLabel: t('EDIT.DISCARD_CONFIRM'),
        tone: 'danger',
      });
      if (!ok) return;
    }
    onClose();
  };

  const title = config.title ?? t('EDIT.TITLE');

  return (
    <Dialog isOpen={row != null} onClose={requestClose} size="sm" aria-label={title}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
        className="mt-4 space-y-4"
      >
        {config.fields.map((field) => (
          <Controller
            key={field.name}
            name={field.name}
            control={control}
            render={({ field: rhf, fieldState }) => (
              <div>
                {field.type === 'select' ? (
                  <Select
                    label={field.label}
                    selectedKey={(rhf.value as string) ?? ''}
                    onSelectionChange={(key) => rhf.onChange(String(key))}
                    items={field.options ?? []}
                  >
                    {(opt) => <SelectItem id={opt.value}>{opt.label}</SelectItem>}
                  </Select>
                ) : field.type === 'textarea' ? (
                  <TextArea
                    label={field.label}
                    value={(rhf.value as string) ?? ''}
                    onChange={rhf.onChange}
                    placeholder={field.placeholder}
                    isInvalid={!!fieldState.error}
                  />
                ) : (
                  <Input
                    label={field.label}
                    value={(rhf.value as string) ?? ''}
                    onChange={rhf.onChange}
                    placeholder={field.placeholder}
                    isInvalid={!!fieldState.error}
                  />
                )}
                {fieldState.error?.message && (
                  <p className="mt-1 text-xs text-[var(--color-danger,#dc2626)]">
                    {fieldState.error.message}
                  </p>
                )}
              </div>
            )}
          />
        ))}
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="ghost" onPress={requestClose} isDisabled={saving}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button type="button" variant="primary" onPress={() => void submit()} isDisabled={saving}>
            {saving ? <Spinner size="sm" /> : t('common:ACTIONS.SAVE')}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

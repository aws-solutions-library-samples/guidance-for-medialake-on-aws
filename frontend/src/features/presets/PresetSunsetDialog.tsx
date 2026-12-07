/**
 * PresetSunsetDialog — announce (or cancel) a dated withdrawal of a shared preset.
 *
 * Why this is a dialog and not a row action like Deprecate: a sunset carries two
 * values, and both matter. A date with no explanation tells a tenant that something
 * they built pipelines on is going away and nothing else — not what to move to, not
 * why. The note is the part that makes the announcement actionable, so the surface
 * has to be able to ask for it.
 *
 * Why it is not part of `PresetEditDialog`: that dialog edits a MUTABLE TENANT preset
 * (revision bump, 409 reload prompt, schema-driven configuration editor). A sunset is
 * platform governance on the `system`/`platform` planes, where the configuration is
 * immutable and there is no revision to lock against — a different actor, a different
 * set of fields, and a different failure mode. The API enforces the split too: a
 * tenant preset answers 400 `PRESET_015_SUNSET_NOT_APPLICABLE`.
 *
 * The value written is an ABSOLUTE instant (`…Z`), not a local wall-clock string. The
 * picker collects a local date and time — which is the right thing to ask a human —
 * and the conversion happens here, because the badge that decides "has this date
 * passed?" compares against `Date.now()`. A local string stored verbatim would flip
 * that comparison up to fourteen hours early or late depending on who is reading.
 */

import { useState } from 'react';
import {
  type CalendarDateTime,
  getLocalTimeZone,
  parseAbsoluteToLocal,
  toCalendarDateTime,
  toZoned,
} from '@internationalized/date';
import { Button, DateTimePicker, Dialog, TextArea, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { localizePreset } from '@/features/workflow-canvas/utils/localizedManifestText';
import { logger } from '@/utils/logger';
import { ApiError } from '@/shared/api';
import { useUpdatePreset } from '@/features/workflow-canvas/api/presetHooks';
import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';

export interface PresetSunsetDialogProps {
  isOpen: boolean;
  onClose: () => void;
  preset: NodePreset;
}

/**
 * Read a stored sunset back into the picker's value type.
 *
 * The API accepts a bare `2026-12-01` as well as a full instant, and a bare date is not
 * an absolute instant — `parseAbsoluteToLocal` throws on it. That is a real shape a
 * direct API caller can store (this dialog always writes an instant), so the guard is
 * about the two spellings the contract allows, not about bad data: an unparseable value
 * degrades to "no date" rather than throwing during render.
 */
function toPickerValue(stored: string | null | undefined): CalendarDateTime | null {
  if (!stored) return null;
  try {
    return toCalendarDateTime(parseAbsoluteToLocal(stored));
  } catch {
    return null;
  }
}

export function PresetSunsetDialog({ isOpen, onClose, preset }: PresetSunsetDialogProps) {
  const { t, currentLanguage } = useI18n(['workflows', 'common']);
  // Shown text in the reader's language; edits and requests use `preset` itself.
  const shown = localizePreset(preset, currentLanguage);
  const updatePreset = useUpdatePreset();

  const [date, setDate] = useState<CalendarDateTime | null>(() => toPickerValue(preset.sunsetAt));
  const [note, setNote] = useState(preset.sunsetNote ?? '');
  const [error, setError] = useState<string | null>(null);

  const alreadyAnnounced = Boolean(preset.sunsetAt);

  const submit = async (clearing: boolean) => {
    setError(null);
    try {
      await updatePreset.mutateAsync({
        nodeId: preset.nodeId,
        presetId: preset.presetId,
        data: clearing
          ? // `''` is the API's "cancel", which `undefined` cannot express — on a
            // PATCH `undefined` already means "leave unchanged".
            { sunsetAt: '', sunsetNote: '' }
          : {
              sunsetAt: toZoned(date as CalendarDateTime, getLocalTimeZone()).toAbsoluteString(),
              sunsetNote: note.trim(),
            },
      });
      toast.success(
        clearing
          ? t('PRESETS.MANAGEMENT.SUNSET_CLEAR_SUCCESS')
          : t('PRESETS.MANAGEMENT.SUNSET_SUCCESS')
      );
      onClose();
    } catch (err) {
      logger.warn('[PresetSunsetDialog] Sunset update failed', {
        presetId: preset.presetId,
        clearing,
        err,
      });
      setError(ApiError.isApiError(err) ? err.message : t('PRESETS.MANAGEMENT.ERROR_GENERIC'));
    }
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="md"
      aria-label={t('PRESETS.MANAGEMENT.SUNSET_TITLE')}
    >
      <div className="flex flex-col gap-4">
        <div className="border-b border-border pb-3">
          <h2 className="text-lg font-semibold text-text">
            {t('PRESETS.MANAGEMENT.SUNSET_TITLE')}
          </h2>
          <p className="mt-1 text-sm text-text-secondary">
            {t('PRESETS.MANAGEMENT.SUNSET_DESCRIPTION', { name: shown.name })}
          </p>
        </div>

        <DateTimePicker
          label={t('PRESETS.MANAGEMENT.SUNSET_DATE_LABEL')}
          value={date}
          onChange={setDate}
          calendarLabel={t('PRESETS.MANAGEMENT.SUNSET_DATE_LABEL')}
        />
        {/* Says out loud that the date does NOT withdraw the preset. Without it, the
            reasonable reading of "sunset date" is "it stops working then", and a
            catalog owner would set the date expecting enforcement that does not
            exist. */}
        <p className="text-xs text-text-secondary">{t('PRESETS.MANAGEMENT.SUNSET_DATE_HINT')}</p>

        <TextArea
          label={t('PRESETS.MANAGEMENT.SUNSET_NOTE_LABEL')}
          value={note}
          onChange={setNote}
          rows={3}
          maxLength={500}
          placeholder={t('PRESETS.MANAGEMENT.SUNSET_NOTE_PLACEHOLDER')}
        />

        {error && (
          <p className="text-sm text-danger" role="alert">
            {error}
          </p>
        )}

        <div className="flex justify-end gap-2 border-t border-border pt-3">
          <Button variant="ghost" onPress={onClose} isDisabled={updatePreset.isPending}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          {/* Cancelling an announcement is only offered when there IS one — and it is
              a distinct action rather than "save an empty date", because clearing the
              field and pressing Save is indistinguishable from not having filled it
              in yet. */}
          {alreadyAnnounced && (
            <Button
              variant="outline"
              onPress={() => void submit(true)}
              isDisabled={updatePreset.isPending}
            >
              {t('PRESETS.MANAGEMENT.SUNSET_CLEAR_ACTION')}
            </Button>
          )}
          <Button
            variant="primary"
            onPress={() => void submit(false)}
            isDisabled={updatePreset.isPending || date === null}
          >
            {t('PRESETS.MANAGEMENT.SUNSET_SUBMIT')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

export default PresetSunsetDialog;

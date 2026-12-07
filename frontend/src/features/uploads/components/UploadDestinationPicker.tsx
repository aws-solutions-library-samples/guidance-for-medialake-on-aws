/**
 * Upload destination picker.
 *
 * PHASE NOTE — the managed "Media Library" destination is deliberately NOT
 * offered yet. An upload into the managed bucket registers straight through the
 * registration core and emits only AssetCreated; pipeline triggers match
 * ObjectIngested from connectors, so a Media Library asset would get NO proxy,
 * thumbnail, technical/embedded metadata or embeddings. Making it first class
 * requires it to BE a selectable connector-like target (so pipelines can choose
 * it) plus per-user ownership, sharing, and team ownership — its own phase. The
 * backend `asset` context and its tests remain in place for that work; only this
 * entry point is gated.
 *
 * Lists every connector/alias target the caller is granted
 * (GET /uploads/targets — visibility == eligibility),
 * with the caller's recent locations (top 3) and favorites surfaced first.
 * Alias targets show only their display name — the underlying connector is
 * never exposed. Connector targets accept an optional destination folder,
 * validated server-side against the connector's prefix jail.
 */

import { useMemo } from 'react';
import { useI18n } from '@/i18n';
import { useUploadLocations, useUploadTargets } from '../hooks/useUploadTargets';
import type { UploadDestination, UploadLocation, UploadTarget } from '../config/types';

/** Sentinel for "nothing chosen yet" — a destination is now REQUIRED. */
const NONE = '';

interface UploadDestinationPickerProps {
  value: UploadDestination;
  onChange: (destination: UploadDestination) => void;
  disabled?: boolean;
}

function keyFor(target: UploadTarget | undefined, folder?: string): string {
  if (!target) return NONE;
  return `${target.type}:${target.id}:${folder ?? ''}`;
}

export function UploadDestinationPicker({
  value,
  onChange,
  disabled,
}: UploadDestinationPickerProps) {
  const { t } = useI18n(['uploads']);
  const { data: targets = [] } = useUploadTargets();
  const { data: locations } = useUploadLocations();

  const options = useMemo(() => {
    const byKey = new Map<
      string,
      { label: string; destination: UploadDestination; group: string }
    >();

    const targetById = new Map(targets.map((target) => [`${target.type}:${target.id}`, target]));
    const labelFor = (target: UploadTarget, folder?: string) => {
      const base =
        target.displayName ||
        (target.type === 'alias'
          ? target.id
          : t('DESTINATION.CONNECTOR_FALLBACK', {
              defaultValue: 'Connector {{id}}',
              id: target.id,
            }));
      return folder
        ? t('DESTINATION.WITH_FOLDER', {
            defaultValue: '{{base}} — {{folder}}',
            base,
            folder,
          })
        : base;
    };
    const addLocation = (location: UploadLocation, group: string) => {
      const target = targetById.get(`${location.targetType}:${location.targetId}`);
      if (!target) return; // grant was revoked — never offer an unusable location
      const key = keyFor(target, location.folder);
      if (byKey.has(key)) return;
      byKey.set(key, {
        label: location.displayName || labelFor(target, location.folder),
        destination: { target, destinationPrefix: location.folder || undefined },
        group,
      });
    };

    (locations?.favorites ?? []).forEach((location) =>
      addLocation(location, t('DESTINATION.FAVORITES', { defaultValue: 'Favorites' }))
    );
    (locations?.recent ?? []).forEach((location) =>
      addLocation(location, t('DESTINATION.RECENT', { defaultValue: 'Recent' }))
    );
    targets.forEach((target) => {
      const key = keyFor(target);
      if (!byKey.has(key)) {
        byKey.set(key, {
          label: labelFor(target),
          destination: { target },
          group: t('DESTINATION.TARGETS', { defaultValue: 'Upload targets' }),
        });
      }
    });
    // A connector and an alias into it often share a name ("Media Lake intake" twice).
    // Say which is which when two options would otherwise read the same.
    const seen = new Map<string, number>();
    byKey.forEach((option) => seen.set(option.label, (seen.get(option.label) ?? 0) + 1));
    byKey.forEach((option) => {
      if ((seen.get(option.label) ?? 0) < 2) return;
      option.label = t('DESTINATION.WITH_KIND', {
        defaultValue: '{{base}} ({{kind}})',
        base: option.label,
        kind:
          option.destination.target?.type === 'alias'
            ? t('DESTINATION.KIND_ALIAS', { defaultValue: 'upload alias' })
            : t('DESTINATION.KIND_CONNECTOR', { defaultValue: 'connector' }),
      });
    });
    return byKey;
  }, [targets, locations, t]);

  // No granted targets: uploading is impossible, so say so instead of showing
  // an empty control (there is no implicit fallback destination any more).
  if (options.size === 0) {
    return (
      <p className="text-sm text-text-secondary" role="status">
        {t('DESTINATION.NONE_AVAILABLE', {
          defaultValue:
            'No upload destinations available. Ask an administrator for access to a connector or an upload alias.',
        })}
      </p>
    );
  }

  const groups = new Map<string, { key: string; label: string }[]>();
  options.forEach((option, key) => {
    const list = groups.get(option.group) ?? [];
    list.push({ key, label: option.label });
    groups.set(option.group, list);
  });

  const currentKey = keyFor(value.target, value.destinationPrefix);

  return (
    <label className="flex flex-col gap-1 text-sm">
      <span className="text-text-secondary">
        {t('DESTINATION.LABEL', { defaultValue: 'Upload to' })}
      </span>
      <select
        className="rounded border border-border bg-surface px-3 py-2 text-text"
        value={currentKey}
        disabled={disabled}
        aria-label={t('DESTINATION.LABEL', { defaultValue: 'Upload to' })}
        onChange={(event) => {
          const selected = event.target.value;
          if (selected === NONE) {
            onChange({});
            return;
          }
          const option = options.get(selected);
          if (option) onChange(option.destination);
        }}
      >
        <option value={NONE}>
          {t('DESTINATION.SELECT', { defaultValue: 'Select a destination…' })}
        </option>
        {[...groups.entries()].map(([group, entries]) => (
          <optgroup key={group} label={group}>
            {entries.map((entry) => (
              <option key={entry.key} value={entry.key}>
                {entry.label}
              </option>
            ))}
          </optgroup>
        ))}
      </select>
    </label>
  );
}

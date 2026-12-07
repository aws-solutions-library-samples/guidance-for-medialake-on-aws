/**
 * PresetPicker — "Start from preset".
 *
 * Lists the presets applicable to the instance's pinned node version
 * (the applicability read, including the synthesized "Default"),
 * with origin badges. Selecting a preset applies its configuration:
 * complete presets replace the config wholesale; partial presets overlay
 * only the fields they set.
 *
 * Rendered only when applicable presets exist — a node type with no
 * presets shows no picker affordance at all (the "Default" synthesized
 * entry means any node with defaultValues has at least one).
 */

import { useMemo, useState } from 'react';
import { Select, SelectItem, Badge, Chip, ignoreCleared } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { localizePreset } from '@/features/workflow-canvas/utils/localizedManifestText';
import { logger } from '@/utils/logger';
import { useNodePresets } from '../../api/presetHooks';
import {
  applyPresetConfiguration,
  provenanceFromPreset,
  sunsetState,
  DEFAULT_PRESET_ID,
  type NodePreset,
  type PresetProvenance,
} from '../../api/presetTypes';

export interface PresetPickerProps {
  /** The node definition id (catalog node type). */
  nodeId: string;
  /** The instance's pinned node version — drives applicability. */
  nodeVersion: string;
  /** The instance's current field values (partial presets overlay these). */
  currentValues: Record<string, unknown>;
  /**
   * The preset the instance was configured from (its recorded provenance),
   * shown as the initial selection. Display only — the instance's values are
   * already applied; re-selecting is what re-applies.
   */
  initialPresetId?: string | null;
  /** Called with the new values + provenance when a preset is applied. */
  onApply: (values: Record<string, unknown>, provenance: PresetProvenance | null) => void;
  /**
   * A small trigger that fills its slot, with no visible label (the slot names it; the
   * accessible name stays). For the node settings panel's header.
   */
  compact?: boolean;
}

const ORIGIN_BADGE_VARIANT: Record<NodePreset['origin'], 'primary' | 'success' | 'default'> = {
  system: 'primary',
  platform: 'success',
  tenant: 'default',
};

export function PresetPicker({
  nodeId,
  nodeVersion,
  currentValues,
  initialPresetId,
  onApply,
  compact = false,
}: PresetPickerProps) {
  const { t, currentLanguage } = useI18n('workflows');
  const { data: presets, isLoading, isError } = useNodePresets(nodeId, { nodeVersion });
  const [selectedId, setSelectedId] = useState<string | null>(initialPresetId ?? null);

  // Names and descriptions in the reader's language; configuration is untouched.
  const items = useMemo(
    () => (presets ?? []).map((p) => localizePreset(p, currentLanguage)),
    [presets, currentLanguage]
  );
  // The state of the SELECTED preset, for the notice under the control. Computed from
  // `items` rather than held in state so it follows a refetch.
  const selectedSunset = useMemo(() => {
    const selected = items.find((p) => p.presetId === selectedId);
    return selected ? sunsetState(selected) : 'none';
  }, [items, selectedId]);
  const selectedNote = useMemo(
    () => items.find((p) => p.presetId === selectedId)?.sunsetNote ?? '',
    [items, selectedId]
  );

  // Three different truths, and collapsing them was the defect: `isError` used to
  // return `null` alongside empty, so a failing presets API was indistinguishable
  // from "this node type has no presets". The user had no way to tell that retrying
  // might help, and `PICKER.LOADING` / `PICKER.ERROR` were unreachable strings.
  //
  // Genuinely empty stays silent: no applicable presets means the
  // affordance is absent, not present-and-disabled. (Any node with `defaultValues`
  // has at least the synthesized Default, so empty is rare.)
  if (isLoading) {
    return (
      <span className="text-text-secondary text-xs" data-testid="preset-picker-loading">
        {t('PRESETS.PICKER.LOADING')}
      </span>
    );
  }
  if (isError) {
    return (
      <span
        className="text-wf-status-warning text-xs"
        role="status"
        data-testid="preset-picker-error"
      >
        {t('PRESETS.PICKER.ERROR')}
      </span>
    );
  }
  if (items.length === 0) {
    return null;
  }

  const selectedPreset = items.find((p) => p.presetId === selectedId);
  const selectedName = selectedPreset
    ? selectedPreset.presetId === DEFAULT_PRESET_ID
      ? t('PRESETS.DEFAULT_NAME')
      : selectedPreset.name
    : undefined;

  const handleSelect = (presetId: string) => {
    const preset = items.find((p) => p.presetId === presetId);
    if (!preset) return;
    setSelectedId(presetId);

    const nextValues = applyPresetConfiguration(preset, currentValues);
    // The synthesized Default carries no persisted identity → no provenance.
    const provenance = preset.presetId === DEFAULT_PRESET_ID ? null : provenanceFromPreset(preset);

    logger.info('[PresetPicker] Preset applied', {
      nodeId,
      presetId: preset.presetId,
      origin: preset.origin,
      partial: preset.partial,
    });
    onApply(nextValues, provenance);
  };

  return (
    <div className="flex flex-col gap-1" data-testid="preset-picker">
      {/* The compact trigger cuts a long name; hovering it shows the whole one. */}
      <div className="flex items-center gap-2" title={compact ? selectedName : undefined}>
        <Select
          aria-label={t('PRESETS.PICKER.LABEL')}
          label={compact ? undefined : t('PRESETS.PICKER.LABEL')}
          size={compact ? 'sm' : 'md'}
          items={items}
          selectedKey={selectedId}
          placeholder={t('PRESETS.PICKER.PLACEHOLDER')}
          onSelectionChange={ignoreCleared(handleSelect)}
          className={compact ? 'w-full min-w-0' : 'min-w-56'}
        >
          {(preset: NodePreset) => (
            <SelectItem key={preset.presetId} id={preset.presetId} textValue={preset.name}>
              <span className="flex items-center gap-2">
                <span className="truncate">
                  {preset.presetId === DEFAULT_PRESET_ID ? t('PRESETS.DEFAULT_NAME') : preset.name}
                </span>
                <Badge variant={ORIGIN_BADGE_VARIANT[preset.origin]}>
                  {t(`PRESETS.ORIGIN.${preset.origin.toUpperCase()}`)}
                </Badge>
                {preset.partial && (
                  <Chip size="sm" color="warning">
                    {t('PRESETS.PICKER.PARTIAL_BADGE')}
                  </Chip>
                )}
                {/* In the OPTION, not only after selection: a withdrawal date is
                    information that should change which preset you pick, and it is
                    useless once you have already picked. */}
                {sunsetState(preset) !== 'none' && (
                  <Chip size="sm" color="danger">
                    {t('PRESETS.MANAGEMENT.SUNSET_BADGE')}
                  </Chip>
                )}
              </span>
            </SelectItem>
          )}
        </Select>
      </div>
      {/* A notice, not a block. The preset still applies — that is the entire point of
          announcing a date instead of withdrawing on it — so this must not disable
          anything, only make sure the person who just chose it knows. */}
      {selectedSunset !== 'none' && (
        <p
          className="text-wf-status-warning text-xs"
          role="status"
          data-testid="preset-picker-sunset"
        >
          {t(
            selectedSunset === 'elapsed'
              ? 'PRESETS.PICKER.SUNSET_ELAPSED_WARNING'
              : 'PRESETS.PICKER.SUNSET_WARNING'
          )}
          {selectedNote ? ` ${selectedNote}` : ''}
        </p>
      )}
    </div>
  );
}

export default PresetPicker;

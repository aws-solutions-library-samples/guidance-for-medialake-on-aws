/**
 * PresetProvenanceChip — provenance display + review nudge.
 *
 * Shows "configured from {preset} v{x}" on instances carrying preset
 * provenance, with:
 * - a muted "source no longer available" state when the preset no longer
 *   resolves (deleted tenant preset — the configuration itself is
 *   untouched, snapshot semantics);
 * - a non-blocking "preset updated — review?" nudge when the source
 *   preset has a newer version (system/platform) or higher revision
 *   (tenant) than the recorded one. Apply overlays per partial semantics
 *   and updates the recorded provenance; dismiss records the seen marker
 *   and re-nudges only on the next change. Never auto-applies (AR-P2-1);
 * - an UNVERIFIABLE state for an imported pipeline's `tenant`-origin lineage, which
 *   names the preset by id alone (see below).
 *
 * ## The unverifiable case, and why it offers "Save as preset"
 *
 * A template's per-node provenance survives import verbatim, but a preset id is unique
 * only within a tenant. So an imported node saying "configured from `web-proxy`, origin
 * `tenant`" resolves, in the importing tenant, to whatever *their* `web-proxy` is — a
 * different preset. Rendering the normal chip there states a lineage that is not known to
 * be true, and offering "preset updated — review?" offers to overwrite the node with an
 * unrelated preset's configuration.
 *
 * So for that case the chip drops the link and the nudge, says the source is not in this
 * library, and offers **"Save as preset"** instead. That last part is what the original request was
 * reaching for — "materialize the bundled config as a tenant preset" — done by the person
 * looking at the node, at the moment the gap is visible, using the `from-instance` route
 * that already exists. The alternative reading of that request (materialize automatically inside
 * the templates import state machine) is a cross-domain write with an id-collision policy
 * and a rollback story, and it contradicts the design's "snapshot + reference" position
 * that an importing tenant takes no dependency on a preset they do not have.
 */

import { useMemo, useState } from 'react';
import { Button, Dialog, Tooltip } from '@/shared/components/ui/primitives';
import { sameValue } from '../node-panel/panelDraft';
import { Link } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { usePreset } from '../../api/presetHooks';
import {
  applyPresetConfiguration,
  provenanceFromPreset,
  type PresetProvenance,
} from '../../api/presetTypes';

export interface PresetProvenanceChipProps {
  /** The node definition id. */
  nodeId: string;
  /** The instance's recorded provenance (absent → renders nothing). */
  provenance: PresetProvenance | null | undefined;
  /** The instance's current configuration (for the side-by-side review). */
  currentValues: Record<string, unknown>;
  /**
   * True when the open pipeline was created from a template.
   *
   * Cannot be derived here — the chip sees a node, not a pipeline — and without it a
   * `tenant`-origin id from a template's author is indistinguishable from one of the
   * reader's own.
   */
  isImported?: boolean;
  /** Apply the reviewed update: new values + refreshed provenance. */
  onApplyUpdate?: (values: Record<string, unknown>, provenance: PresetProvenance) => void;
  /**
   * Open "Save as preset" for this instance.
   *
   * Offered only in the unverifiable case, where it is the useful action: the node's
   * configuration is right there and the preset it names is not in this library.
   */
  onSaveAsPreset?: () => void;
}

/**
 * Whether a key the preset sets now holds something else. Scalars compare as text: the
 * preset API serves numbers as strings ("2048"), so 2048 on the node is no change.
 */
function differsFromPreset(
  presetValues: Record<string, unknown> | undefined,
  current: Record<string, unknown>
): boolean {
  return Object.entries(presetValues ?? {}).some(([key, value]) => {
    const now = current[key];
    const scalar = (v: unknown) => v === null || ['string', 'number', 'boolean'].includes(typeof v);
    if (scalar(value) && scalar(now)) return String(value) !== String(now);
    return !sameValue(value, now);
  });
}

export function PresetProvenanceChip({
  nodeId,
  provenance,
  currentValues,
  isImported,
  onApplyUpdate,
  onSaveAsPreset,
}: PresetProvenanceChipProps) {
  const { t } = useI18n('workflows');
  const [isReviewOpen, setIsReviewOpen] = useState(false);
  // Dismissal marker: version/revision the user last dismissed. Re-nudges
  // only when the source moves past this marker again.
  const [dismissedMarker, setDismissedMarker] = useState<string | null>(null);

  const presetQuery = usePreset(nodeId, provenance?.sourcePresetId);

  /**
   * The lineage names a preset by an id that is only unique within a tenant, in a
   * pipeline whose provenance was written by someone else. Shared planes are exempt:
   * `system`/`platform` ids mean the same preset in every tenant.
   */
  const isUnverifiable = Boolean(isImported) && provenance?.sourcePresetOrigin === 'tenant';

  const updateInfo = useMemo(() => {
    const preset = presetQuery.data;
    if (!preset || !provenance) return null;
    // Never nudge toward a preset we cannot prove is the source. "Apply" here would
    // overwrite the node with an unrelated preset's configuration — the single most
    // destructive thing this component could offer.
    if (isUnverifiable) return null;
    // Never nudge toward a deleted preset. It still resolves (that is the point of
    // the tombstone — the chip can name it), but "updated, review?" would be
    // offering to apply config from something the owner removed.
    if (preset.deleted) return null;
    if (provenance.sourcePresetOrigin === 'tenant') {
      const recorded = provenance.sourcePresetRevision ?? 0;
      if (preset.revision > recorded) return { marker: `rev:${preset.revision}` };
      return null;
    }
    const recorded = provenance.sourcePresetVersion ?? '';
    const latest = preset.latestVersion ?? '';
    if (latest && latest !== recorded) return { marker: `v:${latest}` };
    return null;
  }, [presetQuery.data, provenance, isUnverifiable]);

  if (!provenance?.sourcePresetId) {
    return null;
  }

  const preset = presetQuery.data;
  // Two distinct states, and they read differently to a user:
  //   deleted   — the preset existed and was removed; we still know its NAME, so the
  //               chip can say which preset this node came from.
  //   unresolved — we could not read it at all (403, or a failure that outlived the
  //               retries). We know nothing but the id.
  // Before soft delete these collapsed into one "no longer available" chip, which
  // told the reader nothing about what had been applied.
  const sourceDeleted = preset?.deleted === true;
  const sourceUnavailable = presetQuery.isError;
  const showNudge = updateInfo !== null && dismissedMarker !== updateInfo.marker;

  const versionLabel =
    provenance.sourcePresetOrigin === 'tenant'
      ? t('PRESETS.PROVENANCE.REVISION', { revision: provenance.sourcePresetRevision ?? 0 })
      : t('PRESETS.PROVENANCE.VERSION', { version: provenance.sourcePresetVersion ?? '' });

  const handleApplyUpdate = () => {
    if (!preset) return;
    const nextValues = applyPresetConfiguration(preset, currentValues);
    logger.info('[PresetProvenanceChip] Preset update applied', {
      nodeId,
      presetId: preset.presetId,
    });
    onApplyUpdate?.(nextValues, provenanceFromPreset(preset));
    setIsReviewOpen(false);
  };

  const handleDismiss = () => {
    if (updateInfo) setDismissedMarker(updateInfo.marker);
    setIsReviewOpen(false);
  };

  // One short line under the Preset select (the select already names the preset): the
  // version, "Customized" once a field the preset set has changed, and, when there is
  // one, "Update available". The full sentence is the tooltip and the accessible name.
  const presetName = preset?.name ?? provenance.sourcePresetId;
  const customized =
    !!preset && !preset.deleted && differsFromPreset(preset.configuration, currentValues);
  const lineClass =
    'flex min-w-0 max-w-full items-center gap-1.5 text-xs text-[var(--color-text-secondary)]';

  if (isUnverifiable) {
    const sentence = t('PRESETS.PROVENANCE.SOURCE_NOT_IN_LIBRARY', {
      name: provenance.sourcePresetId,
    });
    return (
      <div className={lineClass} data-testid="preset-provenance" data-unverifiable="true">
        {/* No link: it would deep-link to a preset in THIS library that the node was
            probably not configured from. The id is in the sentence, because it is the
            only fact available and it is what the template's author named. */}
        <Tooltip content={sentence}>
          <span tabIndex={0} aria-label={sentence} className="truncate outline-none">
            {t('PRESETS.PROVENANCE.NOT_IN_LIBRARY_SHORT')}
          </span>
        </Tooltip>
        {/* The useful action, and the original intent: the configuration is right here, so
            offer to make it a preset of the reader's own rather than leaving them with
            a dangling reference. */}
        {onSaveAsPreset && (
          <Button
            size="sm"
            variant="ghost"
            className="h-auto shrink-0 px-1 py-0 text-xs"
            onPress={onSaveAsPreset}
          >
            {t('PRESETS.SAVE_AS.ACTION')}
          </Button>
        )}
      </div>
    );
  }

  const sentence = sourceUnavailable
    ? t('PRESETS.PROVENANCE.SOURCE_UNAVAILABLE')
    : `${
        sourceDeleted
          ? t('PRESETS.PROVENANCE.SOURCE_DELETED', { name: presetName })
          : t('PRESETS.PROVENANCE.CHIP_LABEL', { name: presetName })
      } ${versionLabel}${customized ? ` · ${t('PRESETS.PROVENANCE.CUSTOMIZED')}` : ''}`;
  const shortText = sourceUnavailable
    ? t('PRESETS.PROVENANCE.UNAVAILABLE_SHORT')
    : sourceDeleted
      ? t('PRESETS.PROVENANCE.DELETED_SHORT', { version: versionLabel })
      : customized
        ? `${versionLabel} · ${t('PRESETS.PROVENANCE.CUSTOMIZED')}`
        : versionLabel;

  return (
    <div className={lineClass} data-testid="preset-provenance">
      <Tooltip content={sentence}>
        {sourceUnavailable || sourceDeleted ? (
          <span tabIndex={0} aria-label={sentence} className="truncate opacity-80 outline-none">
            {shortText}
          </span>
        ) : (
          <Link
            to="/workflows/presets"
            search={{ nodeId, presetId: provenance.sourcePresetId }}
            aria-label={`${sentence}. ${t('PRESETS.PROVENANCE.VIEW_IN_LIBRARY')}`}
            className="truncate rounded outline-none hover:text-[var(--color-text)] hover:underline focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
          >
            {shortText}
          </Link>
        )}
      </Tooltip>

      {showNudge && (
        <Button
          size="sm"
          variant="ghost"
          className="h-auto shrink-0 px-1 py-0 text-xs text-[var(--color-primary-text)]"
          aria-label={t('PRESETS.PROVENANCE.UPDATE_AVAILABLE')}
          onPress={() => setIsReviewOpen(true)}
        >
          <span
            aria-hidden="true"
            className="mr-1 inline-block h-1.5 w-1.5 rounded-full bg-[var(--color-primary)]"
          />
          {t('PRESETS.PROVENANCE.UPDATE_SHORT')}
        </Button>
      )}

      {isReviewOpen && preset && (
        <Dialog
          isOpen={isReviewOpen}
          onClose={handleDismiss}
          size="lg"
          aria-label={t('PRESETS.PROVENANCE.UPDATE_AVAILABLE')}
        >
          <div className="flex flex-col gap-4">
            <div className="border-b border-border pb-3">
              <h2 className="text-lg font-semibold text-[var(--color-text)]">
                {t('PRESETS.PROVENANCE.UPDATE_AVAILABLE')}
              </h2>
              <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
                {t('PRESETS.PROVENANCE.UPDATE_DESCRIPTION')}
              </p>
            </div>

            <div className="grid grid-cols-2 gap-4">
              <div>
                <h3 className="text-sm font-medium text-[var(--color-text)] mb-1">
                  {t('PRESETS.PROVENANCE.CURRENT_CONFIG')}
                </h3>
                <pre className="text-xs bg-[var(--surface-bg)] border border-[var(--surface-border)] rounded-md p-2 overflow-auto max-h-72">
                  {JSON.stringify(currentValues, null, 2)}
                </pre>
              </div>
              <div>
                <h3 className="text-sm font-medium text-[var(--color-text)] mb-1">
                  {t('PRESETS.PROVENANCE.NEW_PRESET_CONFIG')}
                </h3>
                <pre className="text-xs bg-[var(--surface-bg)] border border-[var(--surface-border)] rounded-md p-2 overflow-auto max-h-72">
                  {JSON.stringify(preset.configuration, null, 2)}
                </pre>
              </div>
            </div>

            <div className="flex justify-end gap-2 border-t border-border pt-3">
              <Button variant="ghost" onPress={handleDismiss}>
                {t('PRESETS.PROVENANCE.DISMISS')}
              </Button>
              <Button variant="primary" onPress={handleApplyUpdate}>
                {t('PRESETS.PROVENANCE.APPLY_UPDATE')}
              </Button>
            </div>
          </div>
        </Dialog>
      )}
    </div>
  );
}

export default PresetProvenanceChip;

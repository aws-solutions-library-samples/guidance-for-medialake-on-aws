/**
 * Pure helpers behind `VersionProvenanceDetails`: which facts a version row
 * adds to what its header already shows, and every model behind it.
 */

import { formatDate, formatNumber, humanizeFieldLabel } from '@/shared/utils';
import { modelLabels, type ArtifactRef, type Provenance } from '@/shared/provenance/types';

export interface VersionProvenanceFact {
  key: string;
  label: string;
  value: string;
}

/** The translate function, as narrow as the builder needs it. */
type Translate = (key: string, options?: Record<string, unknown>) => string;

export interface VersionProvenanceFactInputs {
  origin?: string | null;
  /** Schema the version validated against, e.g. `descriptive · v2`. */
  schemaLabel?: string;
  confidence?: number | null;
  /** The pipeline step that wrote the version, when the run resolves. */
  stepName?: string | null;
  writtenAt?: string | null;
}

/**
 * The facts a version row adds to what the row already shows.
 *
 * The row header carries the version number, the production/candidate chip, the
 * author, the first model, the prompt and the date, so none of those repeat here.
 */
export function buildVersionProvenanceFacts(
  t: Translate,
  inputs: VersionProvenanceFactInputs
): VersionProvenanceFact[] {
  const facts: Array<VersionProvenanceFact | null> = [
    inputs.origin
      ? {
          key: 'origin',
          label: t('DETAIL.SHELL.METADATA.PROVENANCE_ORIGIN'),
          value: humanizeFieldLabel(inputs.origin),
        }
      : null,
    inputs.schemaLabel
      ? {
          key: 'schema',
          label: t('DETAIL.SHELL.METADATA.PROVENANCE_SCHEMA'),
          value: inputs.schemaLabel,
        }
      : null,
    typeof inputs.confidence === 'number' && Number.isFinite(inputs.confidence)
      ? {
          key: 'confidence',
          label: t('DETAIL.SHELL.METADATA.PROVENANCE_CONFIDENCE'),
          value: formatNumber(inputs.confidence, {
            style: 'percent',
            minimumFractionDigits: 0,
            maximumFractionDigits: 1,
          }),
        }
      : null,
    inputs.stepName
      ? {
          key: 'step',
          label: t('DETAIL.SHELL.METADATA.PROVENANCE_WRITING_STEP'),
          value: inputs.stepName,
        }
      : null,
    inputs.writtenAt
      ? {
          key: 'written',
          label: t('DETAIL.SHELL.METADATA.PROVENANCE_WRITTEN'),
          value: formatDate(inputs.writtenAt),
        }
      : null,
  ];
  return facts.filter((fact): fact is VersionProvenanceFact => Boolean(fact?.value));
}

/** Every distinct model behind a version: the record's own, then the stamp's. */
export function versionModels(
  modelId: string | null | undefined,
  stamp: Provenance | null | undefined
): string[] {
  return [modelId, ...modelLabels(stamp)].filter(
    (model, index, all): model is string => Boolean(model) && all.indexOf(model) === index
  );
}

/** Whether a row has anything to put behind its disclosure. */
export function hasVersionProvenance(
  facts: VersionProvenanceFact[],
  models: string[],
  lineage: ArtifactRef[],
  extra = false
): boolean {
  return facts.length > 0 || models.length > 0 || lineage.length > 0 || extra;
}

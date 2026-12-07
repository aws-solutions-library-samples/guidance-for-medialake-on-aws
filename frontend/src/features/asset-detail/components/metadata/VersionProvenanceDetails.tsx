/**
 * VersionProvenanceDetails — the body of a version row's "Provenance & lineage"
 * disclosure in the version history panels.
 *
 * Provenance describes ONE version: who wrote it, with which models, from which
 * source artifacts. It used to sit on the namespace card and the segment lane,
 * where it could only ever describe the version on screen. Every version record
 * carries its own stamp, so it now lives on each row of the version history, and
 * the card keeps a one-line attribution that opens the history at that version.
 *
 * Presentational only. Callers build the facts (the asset and segment planes
 * expose different contracts) with `buildVersionProvenanceFacts` and pass
 * anything plane-specific, such as a lane's segment sources, as `children`.
 */

import type { ReactNode } from 'react';
import type { ArtifactRef } from '@/shared/provenance/types';
import { useI18n } from '@/i18n';
import type { VersionProvenanceFact } from './versionProvenance';

export interface VersionProvenanceDetailsProps {
  facts: VersionProvenanceFact[];
  models: string[];
  /** Source artifacts the version was derived from (`stamp.derivedFrom`). */
  lineage: ArtifactRef[];
  /** Plane-specific extras, rendered after the lineage. */
  children?: ReactNode;
  testIdPrefix: string;
}

export function VersionProvenanceDetails({
  facts,
  models,
  lineage,
  children,
  testIdPrefix,
}: VersionProvenanceDetailsProps) {
  const { t } = useI18n(['assets']);

  return (
    <div className="flex flex-col gap-2" data-testid={`${testIdPrefix}-details`}>
      {(facts.length > 0 || models.length > 0) && (
        <dl className="grid grid-cols-2 gap-x-3 gap-y-1.5">
          {facts.map((fact) => (
            <div key={fact.key} className="min-w-0" data-provenance-fact={fact.key}>
              <dt className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
                {fact.label}
              </dt>
              <dd className="break-words text-[10px] text-text-secondary">{fact.value}</dd>
            </div>
          ))}
          {models.length > 0 && (
            <div className="col-span-2 min-w-0">
              <dt className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
                {t('DETAIL.SHELL.METADATA.GENERATED_MODEL')}
              </dt>
              <dd className="break-words font-mono text-[10px] text-text-secondary">
                {models.join(' · ')}
              </dd>
            </div>
          )}
        </dl>
      )}

      {lineage.length > 0 && (
        <div
          className={
            facts.length > 0 || models.length > 0 ? 'border-t border-primary/20 pt-2' : undefined
          }
        >
          <p className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
            {t('DETAIL.SHELL.METADATA.GENERATED_SOURCES')}
          </p>
          <ul className="mt-1 space-y-1" data-testid={`${testIdPrefix}-lineage`}>
            {lineage.map((source, index) => (
              <li
                key={`${source.kind}-${source.id}-${index}`}
                className="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5 font-mono"
              >
                <span className="font-sans text-text-tertiary">
                  {source.kind === 'asset'
                    ? t('DETAIL.SHELL.METADATA.PROVENANCE_SOURCE_ASSET')
                    : source.kind === 'representation'
                      ? t('DETAIL.SHELL.METADATA.PROVENANCE_SOURCE_REPRESENTATION')
                      : source.kind}
                </span>
                <span className="break-all text-text-secondary">{source.id}</span>
                {source.version != null && (
                  <span className="whitespace-nowrap">
                    {t('DETAIL.SHELL.METADATA.VERSION_LABEL', { version: source.version })}
                  </span>
                )}
                {source.namespace && (
                  <span className="break-all text-text-tertiary">{source.namespace}</span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {children}
    </div>
  );
}

/**
 * RenditionDeckBody — the expanded body of a source rendition's deck: the `general`
 * summary, the Technical table, the rendition's provider details and its components.
 *
 * A rendition holds no managed bytes (its locations are provider locations), so the
 * body offers no play or download per file; the asset's player plays the rendition
 * the provider descriptor names.
 */

import { memo } from 'react';
import { useI18n } from '@/i18n';
import type { AssetRepresentation } from '../../../types/asset.types';
import { ProviderDetails } from './ProviderDetails';
import { TechnicalTable } from './TechnicalTable';
import { generalRows, readTechnicalShape } from './technical-model';

export interface RenditionDeckBodyProps {
  rep: AssetRepresentation;
}

export const RenditionDeckBody = memo(function RenditionDeckBody({ rep }: RenditionDeckBodyProps) {
  const { t } = useI18n(['assets']);
  const shape = readTechnicalShape(rep.technical);
  const general = generalRows(shape?.general ?? null);
  const components = rep.components ?? [];
  const componentName = (componentId: string) => {
    const component = components.find((c) => c.componentId === componentId);
    return component?.role ?? component?.kind ?? componentId;
  };
  const rendition = rep.sourceRendition;

  return (
    <div data-testid={`rendition-body-${rep.representationId}`}>
      {general.length > 0 && (
        <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 border-t border-border/60 pt-2">
          {general.map(([key, value]) => (
            <div key={key} className="flex flex-col">
              <dt className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
                {key}
              </dt>
              <dd className="truncate text-[11px] text-text-secondary" title={value}>
                {value}
              </dd>
            </div>
          ))}
        </dl>
      )}

      {shape && <TechnicalTable shape={shape} componentName={componentName} />}

      {rendition && (
        <dl className="mt-2 border-t border-border/60 pt-2">
          <dt className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
            {t('DETAIL.SHELL.FILES.RENDITIONS.EXTERNAL_ID')}
          </dt>
          <dd className="select-all break-all font-mono text-[10px] text-text-secondary">
            {rendition.externalId}
          </dd>
        </dl>
      )}
      {rendition?.providerFacts && (
        <ProviderDetails facts={rendition.providerFacts} formats={rep.technicalFormats} />
      )}

      {components.length > 0 && (
        <section className="mt-2 border-t border-border/60 pt-2">
          <h5 className="text-[9px] font-extrabold uppercase tracking-widest text-text-tertiary">
            {t('DETAIL.SHELL.FILES.RENDITIONS.COMPONENTS')}
          </h5>
          <ul className="mt-1 flex flex-col">
            {components.map((component) => (
              <li
                key={component.componentId}
                className="flex flex-col gap-0.5 border-t border-border/40 py-1 text-[11px] first:border-t-0"
                data-testid={`rendition-component-${component.componentId}`}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-text-secondary">
                    {component.role ?? component.kind ?? component.componentId}
                  </span>
                  {component.format && (
                    <span className="font-mono text-[10px] text-text-tertiary">
                      {component.format}
                    </span>
                  )}
                  {component.sourceRendition?.externalId && (
                    <span
                      className="min-w-0 truncate font-mono text-[10px] text-text-tertiary"
                      title={component.sourceRendition.externalId}
                    >
                      {component.sourceRendition.externalId}
                    </span>
                  )}
                </div>
                {component.sourceRendition?.providerFacts && (
                  <ProviderDetails facts={component.sourceRendition.providerFacts} compact />
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
});

/**
 * EntityMetadataSection — schema-governed namespace metadata on an entity.
 *
 * The entity row carries a `metadata` map keyed by NAMESPACE (which, for a
 * governed namespace, is the bound schema's id) whose value is that namespace's
 * production payload. The detail page used to render that map with
 * `${key}: ${String(value)}`, which printed a raw schema id against
 * `[object Object]` — the workflow-written values were on screen but unreadable.
 *
 * This renders one card per namespace: its display name (resolved from the
 * namespace registry, falling back to the id), the alias state
 * (production / held candidate) and the field values.
 *
 * Who wrote the production version (the pipeline, the model and the prompt) is not
 * on the card. The Provenance & activity panel states it per namespace, and the
 * fallback page opens that panel like every other entity page.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Chip } from '@/shared/components/ui/primitives';
import { useEntityNamespaceVersions, useMetadataNamespace } from '../api';
import {
  formatMetadataValue,
  humanizeFieldName,
  isNamespacePayload,
} from './entity-metadata-model';

const cardClass = clsx(
  'surface-backdrop surface-noise border rounded-xl p-3',
  'bg-[var(--surface-bg)] border-[var(--surface-border)]'
);

function NamespaceCard({
  entityId,
  namespace,
  value,
}: {
  entityId: string;
  namespace: string;
  value: Record<string, unknown>;
}) {
  const { t } = useI18n(['entities']);
  const { data: registry } = useMetadataNamespace(namespace);
  const { data: versions } = useEntityNamespaceVersions(entityId, namespace);

  const label = registry?.displayName || namespace;
  const production = versions?.aliases?.production ?? null;
  const candidate = versions?.aliases?.candidate ?? null;

  const fields = Object.entries(value);

  return (
    <div className={clsx(cardClass, 'space-y-2')}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold text-text">{label}</h3>
        {production != null ? (
          <Chip variant="success" size="sm">
            {t('DETAIL.NAMESPACE.PRODUCTION_VERSION', { version: production })}
          </Chip>
        ) : null}
        {candidate != null && candidate !== production ? (
          <Chip variant="warning" size="sm">
            {t('DETAIL.NAMESPACE.CANDIDATE_VERSION', { version: candidate })}
          </Chip>
        ) : null}
      </div>

      {/* The id stays visible (small) — it is what the API is keyed by. */}
      {registry?.displayName ? (
        <p className="text-[11px] font-mono text-text-secondary break-all">{namespace}</p>
      ) : null}

      {fields.length > 0 ? (
        <dl className="grid grid-cols-1 gap-x-4 gap-y-1 sm:grid-cols-2">
          {fields.map(([name, fieldValue]) => (
            <div key={name} className="min-w-0">
              <dt className="text-xs uppercase tracking-wide text-text-secondary">
                {humanizeFieldName(name)}
              </dt>
              <dd className="text-text break-words">{formatMetadataValue(fieldValue)}</dd>
            </div>
          ))}
        </dl>
      ) : (
        <p className="text-sm text-text-secondary">{t('DETAIL.NAMESPACE.EMPTY')}</p>
      )}

      {/*
        No writer or prompt line: the Provenance & activity panel states who wrote
        each namespace, with which model and prompt, and this page opens it too.
      */}
    </div>
  );
}

/**
 * The entity's schema-governed metadata, one card per namespace.
 *
 * Renders nothing when the entity carries no namespace metadata, so the detail
 * page keeps its previous shape for entities that have none.
 */
export function EntityMetadataSection({
  entityId,
  metadata,
}: {
  entityId: string;
  metadata: Record<string, unknown> | undefined;
}) {
  const { t } = useI18n(['entities']);
  const entries = Object.entries(metadata ?? {}).filter(([, value]) =>
    isNamespacePayload(value)
  ) as Array<[string, Record<string, unknown>]>;

  if (entries.length === 0) return null;

  return (
    <section className="space-y-2">
      <h2 className="text-sm font-semibold text-text">{t('DETAIL.METADATA')}</h2>
      <div className="space-y-2">
        {entries.map(([namespace, value]) => (
          <NamespaceCard key={namespace} entityId={entityId} namespace={namespace} value={value} />
        ))}
      </div>
    </section>
  );
}

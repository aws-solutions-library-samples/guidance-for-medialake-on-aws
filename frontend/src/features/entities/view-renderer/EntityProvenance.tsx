/**
 * EntityProvenance — who made this entity, from its own provenance stamp.
 *
 * The entity read carries the ONE stamp recorded at creation, so this needs no
 * extra call: the writer (the pipeline as it was named when the run started,
 * or the agent) and every prompt whose output named the entity, as
 * pills that open the prompt's provenance panel — each with its name as it was
 * when written. Renders nothing for an entity created before stamping.
 */

import { memo } from 'react';
import { useI18n } from '@/i18n';
import { GenerationSource } from '@/features/asset-detail/components/metadata/GenerationSource';
import type { Provenance } from '@/shared/provenance/types';

export interface EntityProvenanceProps {
  provenance?: Provenance | null;
  className?: string;
  'data-testid'?: string;
}

/**
 * The writer's label: the pipeline or agent, by the name recorded with the stamp.
 * A person is not labelled here — the header already credits who created the
 * entity, and resolving a name would add a directory read to every page open.
 */
function writerLabel(stamp: Provenance): string | null {
  if (stamp.origin === 'pipeline') {
    return stamp.writerRun?.pipeline.nameAtWrite || stamp.writerRun?.pipeline.id || null;
  }
  if (stamp.origin === 'agent' && stamp.agentRun) {
    return stamp.agentRun.agent.nameAtWrite || stamp.agentRun.agent.id;
  }
  return null;
}

export const EntityProvenance = memo(function EntityProvenance({
  provenance,
  className,
  'data-testid': testId = 'entity-provenance',
}: EntityProvenanceProps) {
  const { t } = useI18n(['entities']);
  if (!provenance) return null;
  const writer = writerLabel(provenance);
  if (!writer && provenance.contributions.length === 0) return null;
  return (
    <div className={className} data-testid={testId}>
      {writer && (
        <p className="text-[11.5px] text-text-tertiary" data-testid={`${testId}-writer`}>
          {t('DETAIL.CREATED_BY', { writer })}
        </p>
      )}
      <GenerationSource
        provenance={provenance}
        executionId={provenance.writerRun?.executionId}
        data-testid={`${testId}-generation`}
      />
    </div>
  );
});

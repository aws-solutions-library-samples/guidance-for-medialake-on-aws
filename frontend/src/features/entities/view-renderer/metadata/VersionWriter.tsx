/**
 * VersionWriter — who wrote an entity metadata version, as a link where it can be.
 *
 * A workflow version names its pipeline (resolved from the execution) as a link
 * to that run on the canvas at the writing step, followed by the model; the
 * prompt sits on its own line (`GenerationSource`). A human version — or a
 * workflow one whose execution can no longer be resolved — keeps the text label
 * the section model already computes (`provenanceOf` / `versionAuthorLabel`).
 *
 * Shared by the view-renderer's metadata card and its version history so both
 * answer "who wrote this" the same way the asset surfaces do.
 */

import { modelLabels, promptContributions } from '@/shared/provenance/types';
import { useWorkflowWriter } from '@/features/asset-detail/api/writer-label';
import { OpenRunLink } from '@/features/asset-detail/components/panels/asset-metadata/OpenRunLink';
import { GenerationSource } from '@/features/asset-detail/components/metadata/GenerationSource';
import type { EntityMetaVersion } from '../../api';

export function VersionWriter({
  version,
  fallback,
  testIdPrefix,
}: {
  version: EntityMetaVersion | null | undefined;
  /** The text label for a human write, or while the run resolves. */
  fallback: string;
  testIdPrefix: string;
}) {
  const isWorkflow = Boolean(version?.createdByRunId);
  const writer = useWorkflowWriter(
    isWorkflow
      ? { executionId: version?.executionId, createdByRunId: version?.createdByRunId }
      : null
  );
  if (!isWorkflow || !writer.link) {
    return <span className="truncate">{fallback}</span>;
  }
  const modelId = modelLabels(version?.provenance)[0];
  return (
    <span className="flex min-w-0 items-center gap-1">
      <OpenRunLink
        writer={writer}
        fallback={fallback}
        stopPropagation
        data-testid={`${testIdPrefix}-run`}
      />
      {modelId ? <span className="truncate font-mono">· {modelId}</span> : null}
    </span>
  );
}

/** The prompt line for an entity version, as its writer recorded it. */
export function VersionPrompt({
  version,
  subtitle,
  testId,
}: {
  version: EntityMetaVersion | null | undefined;
  subtitle?: string;
  testId: string;
}) {
  if (promptContributions(version?.provenance).length === 0) return null;
  return (
    <GenerationSource
      provenance={version?.provenance}
      executionId={version?.executionId}
      subtitle={subtitle}
      data-testid={testId}
    />
  );
}

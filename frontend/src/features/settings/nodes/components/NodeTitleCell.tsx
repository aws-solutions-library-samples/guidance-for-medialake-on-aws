import type { NodeSummary } from '@/features/workflow-canvas/api/nodeTypes';
import {
  localizeSummary,
  useManifestLanguage,
} from '@/features/workflow-canvas/utils/localizedManifestText';

/** The title and one-line summary in the reader's language. */
export function NodeTitleCell({ node }: { node: NodeSummary }) {
  const { lang, appT } = useManifestLanguage();
  const shown = localizeSummary(node, lang, appT);
  return (
    <span className="flex flex-col">
      <span className="font-medium text-[var(--color-text)]">{shown.displayTitle}</span>
      {shown.summary && (
        <span className="text-xs text-[var(--color-text-secondary)]">{shown.summary}</span>
      )}
    </span>
  );
}

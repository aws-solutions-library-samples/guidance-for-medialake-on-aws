/**
 * Registers the Asset Bin's assistant tools (`agent/binAgentTools.ts`) while the app shell
 * is mounted, so the assistant can add to the bin and run a pipeline from any page.
 */
import { useEffect } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { useFrontendToolRegistry } from '@/features/chat/runtime/frontendToolRegistry';
import { runGroupKeys } from '../api/runGroups';
import { addAssetsTool, runPipelineTool } from '../agent/binAgentTools';

/** Renders nothing. */
export function AssetBinAgentTools() {
  const { t } = useI18n('assets');
  const queryClient = useQueryClient();
  useEffect(
    () =>
      useFrontendToolRegistry.getState().register({
        bin_add_assets: (args) => addAssetsTool(args),
        bin_run_pipeline: (args, { toolCallId }) =>
          runPipelineTool(args, toolCallId, t as never, () => {
            void queryClient.invalidateQueries({ queryKey: runGroupKeys.all });
          }),
      }),
    [t, queryClient]
  );
  return null;
}

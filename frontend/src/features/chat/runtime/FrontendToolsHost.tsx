/**
 * Offers the page's frontend tools to the model, inside one session's runtime.
 *
 * Rendered in every `SessionRuntimeHost`. A tool is registered only while a page has a
 * handler for it, so a chat opened anywhere but the canvas offers none.
 */
import { useAssistantTool } from '@assistant-ui/react';
import { logger } from '@/utils/logger';
import { FRONTEND_TOOL_SPECS, type FrontendToolName } from './frontendTools';
import { useFrontendToolRegistry } from './frontendToolRegistry';

function FrontendTool({ name }: { name: FrontendToolName }) {
  const spec = FRONTEND_TOOL_SPECS[name];
  useAssistantTool({
    toolName: name,
    type: 'frontend',
    description: spec.description,
    parameters: spec.parameters,
    execute: async (args: Record<string, unknown>, context: { toolCallId: string }) => {
      const handler = useFrontendToolRegistry.getState().handlers[name];
      if (!handler) {
        // The page went away between the call and now (navigated off the canvas).
        return { ok: false, error: 'The canvas is no longer open. Ask the user to reopen it.' };
      }
      try {
        return await handler(args ?? {}, { toolCallId: context.toolCallId });
      } catch (error) {
        logger.warn('[Chat] Frontend tool failed', { name, error: String(error) });
        return { ok: false, error: error instanceof Error ? error.message : String(error) };
      }
    },
  });
  return null;
}

export function FrontendTools() {
  const handlers = useFrontendToolRegistry((s) => s.handlers);
  return (
    <>
      {(Object.keys(handlers) as FrontendToolName[]).map((name) => (
        <FrontendTool key={name} name={name} />
      ))}
    </>
  );
}

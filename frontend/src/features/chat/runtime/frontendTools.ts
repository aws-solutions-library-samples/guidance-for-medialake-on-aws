/**
 * Frontend tools: tools the BROWSER runs for the agent.
 *
 * The open pipeline canvas registers `canvas_*` tools for the turn (see
 * `features/workflow-canvas/agent/canvasTools.tsx`). The runtime accepts only the names
 * listed here (its `agui_runtime.FRONTEND_TOOL_NAMES`), turns each call into a proxy, and
 * waits: the run ends on the call, the browser runs it and appends the result, and
 * assistant-ui starts the next run (a Fabric continuation, `turnController`), where the
 * model reads the real result.
 */
import type { BaseEvent } from '@ag-ui/core';

/**
 * Must match the runtime's allow-list (`agui_runtime.FRONTEND_TOOL_NAMES` in the highest
 * interface-agent version); `frontendTools.test.ts` fails when the two drift.
 */
export const FRONTEND_TOOL_NAMES = [
  'canvas_get_pipeline',
  'canvas_apply_edits',
  'canvas_save',
  'canvas_deploy',
  'bin_add_assets',
  'bin_run_pipeline',
  'results_refine',
] as const;
export type FrontendToolName = (typeof FRONTEND_TOOL_NAMES)[number];

const isFrontendTool = (name: unknown): boolean =>
  typeof name === 'string' && (FRONTEND_TOOL_NAMES as readonly string[]).includes(name);

/**
 * Placeholder result for a server tool call that ran alongside a frontend one. The next
 * run carries its real result (ag-ui-strands defers it), which replaces this one.
 */
export const DEFERRED_TOOL_RESULT = 'Result arrives with the next step.';

/**
 * A per-run event mapper that keeps a run open for the browser's answer.
 *
 * ag-ui-strands ends a run that parked on a frontend tool with `outcome: success`. The
 * assistant-ui aggregator reads that as "complete" and never resumes after the browser
 * adds the tool's result. Without an outcome, it marks the message as waiting on its tool
 * calls, runs the frontend tool, and continues once EVERY call there has a result.
 *
 * A model often calls a server tool in the same message (`list_nodes` beside
 * `canvas_get_pipeline`). The adapter defers that call's result to the next run too, so
 * the message would wait forever. Such calls get a placeholder result here, just before
 * the run ends; the next run's real `TOOL_CALL_RESULT` replaces it.
 *
 * A frontend call with no arguments (`canvas_get_pipeline`) streams no `TOOL_CALL_ARGS`,
 * and assistant-ui runs a frontend tool only once its arguments parse as JSON, which an
 * empty string never does. Such a call is given `{}` just before it ends.
 */
export function createFrontendToolHold(): (event: BaseEvent) => BaseEvent | BaseEvent[] {
  const open = new Set<string>();
  const openServer = new Set<string>();
  const withArgs = new Set<string>();
  return (event) => {
    const e = event as BaseEvent & Record<string, unknown>;
    if (e.type === 'TOOL_CALL_START') {
      (isFrontendTool(e.toolCallName) ? open : openServer).add(String(e.toolCallId));
    } else if (e.type === 'TOOL_CALL_ARGS') {
      if (typeof e.delta === 'string' && e.delta.length > 0) withArgs.add(String(e.toolCallId));
    } else if (e.type === 'TOOL_CALL_END') {
      const id = String(e.toolCallId);
      if (open.has(id) && !withArgs.has(id)) {
        return [
          { type: 'TOOL_CALL_ARGS', toolCallId: id, delta: '{}' } as unknown as BaseEvent,
          event,
        ];
      }
    } else if (e.type === 'TOOL_CALL_RESULT') {
      open.delete(String(e.toolCallId));
      openServer.delete(String(e.toolCallId));
    } else if (e.type === 'RUN_FINISHED' && open.size > 0) {
      const outcome = e.outcome as { type?: string } | undefined;
      if (!outcome || outcome.type === 'success') {
        const held = { ...e };
        delete held.outcome;
        const placeholders = [...openServer].map(
          (toolCallId) =>
            ({
              type: 'TOOL_CALL_RESULT',
              messageId: `deferred-${toolCallId}`,
              toolCallId,
              content: DEFERRED_TOOL_RESULT,
              role: 'tool',
            }) as unknown as BaseEvent
        );
        openServer.clear();
        return [...placeholders, held as BaseEvent];
      }
    }
    return event;
  };
}

/** What a frontend tool's handler receives and returns (any JSON the model can read). */
export type FrontendToolHandler = (
  args: Record<string, unknown>,
  context: { toolCallId: string }
) => Promise<unknown>;

/**
 * The model-facing contract of each frontend tool: what it does and its arguments.
 *
 * Written for the model: concrete, with the edit vocabulary spelled out, because the
 * description is all it sees. The pipeline-authoring skill adds the working method.
 */
export const FRONTEND_TOOL_SPECS: Record<
  FrontendToolName,
  { description: string; parameters: Record<string, unknown> }
> = {
  canvas_save: {
    description:
      'Save the pipeline open on the canvas as a draft (no infrastructure). The user is asked to ' +
      'approve on a card first; a decline answers declined: true, so do not retry. The pipeline ' +
      'must pass validation; a new pipeline gets its id and the canvas moves to it. Optional name.',
    parameters: {
      type: 'object',
      properties: { name: { type: 'string', description: 'Name the pipeline first' } },
      additionalProperties: false,
    },
  },
  canvas_deploy: {
    description:
      'Save and deploy the pipeline open on the canvas (creates its Lambda functions and state ' +
      'machine), then wait until the deployment finishes, usually a few minutes. The user is ' +
      'asked to approve on a card first, every time. Answers the final status (deployed or ' +
      'failed, with the error). Pass wait: false to return as soon as it starts.',
    parameters: {
      type: 'object',
      properties: { wait: { type: 'boolean' } },
      additionalProperties: false,
    },
  },
  bin_add_assets: {
    description:
      "Add assets to the user's Asset Bin (the tray of assets to run workflows on), by asset id " +
      'from search_assets or get_asset. Nothing runs; it can be undone from the bin. Answers ' +
      'how many were added and what the bin holds now.',
    parameters: {
      type: 'object',
      required: ['assetIds'],
      additionalProperties: false,
      properties: {
        assetIds: { type: 'array', items: { type: 'string' }, minItems: 1, maxItems: 100 },
        clearFirst: {
          type: 'boolean',
          description: 'Empty the bin before adding, so only these are in it',
        },
      },
    },
  },
  bin_run_pipeline: {
    description:
      'Run a deployed pipeline (workflow) with a manual or agent trigger on assets in the Asset ' +
      "Bin: one run per asset, tracked in the bin's Activity. The user is asked to approve on a " +
      'card first, every time. assetIds defaults to everything in the bin. Answers the run ' +
      'group id and how many runs started; check progress later with list_pipeline_executions.',
    parameters: {
      type: 'object',
      required: ['pipelineId'],
      additionalProperties: false,
      properties: {
        pipelineId: { type: 'string' },
        assetIds: { type: 'array', items: { type: 'string' } },
        triggerFormValues: {
          type: 'object',
          description: "Answers to the trigger's form, if it has one",
        },
      },
    },
  },
  canvas_get_pipeline: {
    description:
      'Read the pipeline open on the canvas right now, including unsaved changes: its name, ' +
      'every node (id, type, label, settings, input and output ports) and every connection, ' +
      'plus the current validation issues. Call it before editing if you have not seen the ' +
      'canvas this turn.',
    parameters: { type: 'object', properties: {}, additionalProperties: false },
  },
  results_refine: {
    description:
      'Update an open results tab in place instead of opening a new one. Call it BEFORE the ' +
      'search or asset call whose result should replace that tab, and pass tab_id, the id of ' +
      'the tab to update; the first call after it in this turn that produces a result to show ' +
      '(a search, an asset) updates that tab. Leave tab_id out, or call nothing, to open a new ' +
      'tab. Changes nothing by itself. Answers { refined: true, tab_id, tabs } when the tab was ' +
      'found, or { refined: false, reason: "no_tab_id" or "unknown_tab", tabs } when nothing ' +
      'changed; tabs lists the open results tabs as { tab_id, kind: "search" or "asset", ' +
      'title }, which is how you learn the ids.',
    parameters: {
      type: 'object',
      properties: {
        tab_id: {
          type: 'string',
          description: 'Id of the open results tab to update, from the tabs list',
        },
      },
      additionalProperties: false,
    },
  },
  canvas_apply_edits: {
    description:
      'Edit the pipeline open on the canvas. The edits apply at once, as one step the user can ' +
      'undo; nothing is saved (the user saves). Each edit is applied independently and reported ' +
      'ok or with an error. After applying, the pipeline is validated and the issues are ' +
      'returned, so fix them with further edits. Name a node by its id, by the ref you gave it ' +
      'in add_node earlier in the same call, or by its exact label. Ports: give fromHandle and ' +
      'toHandle from the node ports, or leave them out when only one pairing fits.',
    parameters: {
      type: 'object',
      required: ['edits'],
      additionalProperties: false,
      properties: {
        edits: {
          type: 'array',
          minItems: 1,
          maxItems: 50,
          items: {
            type: 'object',
            required: ['op'],
            properties: {
              op: {
                type: 'string',
                enum: [
                  'add_node',
                  'update_node',
                  'remove_node',
                  'connect',
                  'disconnect',
                  'set_name',
                ],
              },
              ref: { type: 'string', description: 'add_node: a name for later edits to use' },
              nodeId: { type: 'string', description: 'add_node: catalog node id' },
              version: { type: 'string' },
              label: { type: 'string' },
              settings: {
                type: 'object',
                description: 'add_node/update_node: setting values; null removes one',
              },
              position: {
                type: 'object',
                properties: { x: { type: 'number' }, y: { type: 'number' } },
              },
              node: { type: 'string', description: 'update_node/remove_node: which node' },
              from: { type: 'string' },
              fromHandle: { type: 'string' },
              to: { type: 'string' },
              toHandle: { type: 'string' },
              edge: { type: 'string', description: 'disconnect: the connection id' },
              name: { type: 'string', description: 'set_name: the pipeline name' },
            },
          },
        },
      },
    },
  },
};

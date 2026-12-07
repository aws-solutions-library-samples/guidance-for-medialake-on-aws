/** Step list helpers: step counts and delegation rows. */

export interface ToolPartState {
  type?: string;
  isError?: boolean;
  status?: { type?: string };
}

export function summarizeSteps(parts: readonly ToolPartState[]) {
  const tools = parts.filter((p) => p.type === 'tool-call');
  const running = tools.some(
    (p) => p.status?.type === 'running' || p.status?.type === 'requires-action'
  );
  const failed = tools.filter((p) => p.isError || p.status?.type === 'incomplete').length;
  return { count: tools.length, running, failed };
}

/**
 * A useAuiState selector must return a value that is equal for the same state,
 * or useSyncExternalStore never settles (React #185). The summary of parts
 * [start, end] as one string: "count|running|failed".
 */
export function stepSummaryKey(
  parts: readonly unknown[] | undefined,
  startIndex: number,
  endIndex: number
): string {
  const { count, running, failed } = summarizeSteps(
    (parts ?? []).slice(startIndex, endIndex + 1) as readonly ToolPartState[]
  );
  return `${count}|${running ? 1 : 0}|${failed}`;
}

export function parseStepSummary(key: string): { count: number; running: boolean; failed: number } {
  const [count, running, failed] = key.split('|');
  return { count: Number(count), running: running === '1', failed: Number(failed) };
}

const DELEGATION_TOOLS = ['delegate_to_capability', 'get_delegation_result'];

/** Whether a gateway tool name (``{target}___{tool}``) is a delegation step. */
export function isDelegationTool(toolName: string): boolean {
  return DELEGATION_TOOLS.some((name) => toolName === name || toolName.endsWith(`___${name}`));
}

interface DelegationView {
  capability?: string;
  childRunId?: string;
  status?: string;
}

function parse(value: unknown): Record<string, unknown> {
  if (typeof value === 'string') {
    try {
      return parse(JSON.parse(value));
    } catch {
      return {};
    }
  }
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {};
}

export function delegationView(args: unknown, result: unknown): DelegationView {
  const a = parse(args);
  const r = parse(result);
  const body = parse(r.data ?? r);
  return {
    capability: typeof a.capability === 'string' ? a.capability : undefined,
    childRunId: typeof body.childRunId === 'string' ? body.childRunId : undefined,
    status: typeof body.status === 'string' ? body.status : undefined,
  };
}

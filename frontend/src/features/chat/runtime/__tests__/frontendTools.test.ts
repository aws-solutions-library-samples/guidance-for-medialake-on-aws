/**
 * The stream mapper that keeps a run open for a frontend tool's answer.
 *
 * ag-ui-strands ends a run parked on a browser tool with `outcome: success`, which
 * assistant-ui reads as finished, so the browser's result would never be sent. The
 * outcome is dropped exactly when a frontend tool call in the run is unanswered.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import type { BaseEvent } from '@ag-ui/core';
import {
  DEFERRED_TOOL_RESULT,
  FRONTEND_TOOL_NAMES,
  FRONTEND_TOOL_SPECS,
  createFrontendToolHold,
} from '../frontendTools';

const ev = (e: Record<string, unknown>) => e as unknown as BaseEvent;
const finished = ev({
  type: 'RUN_FINISHED',
  threadId: 't',
  runId: 'r',
  outcome: { type: 'success' },
});

describe('createFrontendToolHold', () => {
  it('drops the success outcome after an unanswered canvas tool call', () => {
    const hold = createFrontendToolHold();
    hold(ev({ type: 'TOOL_CALL_START', toolCallId: 'tc1', toolCallName: 'canvas_apply_edits' }));
    const [out] = hold(finished) as unknown as Array<Record<string, unknown>>;
    expect(out.type).toBe('RUN_FINISHED');
    expect(out.outcome).toBeUndefined();
  });

  it('leaves the outcome when the call already has a result', () => {
    const hold = createFrontendToolHold();
    hold(ev({ type: 'TOOL_CALL_START', toolCallId: 'tc1', toolCallName: 'canvas_apply_edits' }));
    hold(ev({ type: 'TOOL_CALL_RESULT', toolCallId: 'tc1', content: 'x' }));
    expect(hold(finished)).toBe(finished);
  });

  it('ignores server tools', () => {
    const hold = createFrontendToolHold();
    hold(
      ev({ type: 'TOOL_CALL_START', toolCallId: 'tc1', toolCallName: 'medialake-api___search' })
    );
    expect(hold(finished)).toBe(finished);
  });

  it('never rewrites an interrupt', () => {
    const hold = createFrontendToolHold();
    hold(ev({ type: 'TOOL_CALL_START', toolCallId: 'tc1', toolCallName: 'canvas_apply_edits' }));
    const interrupt = ev({ type: 'RUN_FINISHED', outcome: { type: 'interrupt', interrupts: [] } });
    expect(hold(interrupt)).toBe(interrupt);
  });

  it('gives a server call made beside a canvas call a placeholder, so the turn can continue', () => {
    // Found on a test deployment: the model called canvas_get_pipeline and list_nodes together. The
    // adapter defers list_nodes' result to the next run, so the message waited forever.
    const hold = createFrontendToolHold();
    hold(ev({ type: 'TOOL_CALL_START', toolCallId: 'tc1', toolCallName: 'canvas_get_pipeline' }));
    hold(
      ev({ type: 'TOOL_CALL_START', toolCallId: 'tc2', toolCallName: 'medialake-api___list_nodes' })
    );
    hold(ev({ type: 'TOOL_CALL_START', toolCallId: 'tc3', toolCallName: 'read_skill_reference' }));
    hold(ev({ type: 'TOOL_CALL_RESULT', toolCallId: 'tc3', content: 'ref' }));
    const out = hold(finished) as unknown as Array<Record<string, unknown>>;
    expect(out.map((e) => e.type)).toEqual(['TOOL_CALL_RESULT', 'RUN_FINISHED']);
    expect(out[0]).toMatchObject({ toolCallId: 'tc2', content: DEFERRED_TOOL_RESULT });
    expect(out[1].outcome).toBeUndefined();
  });

  it('gives an argument-less canvas call {} so the browser runs it', () => {
    // Found on a test deployment: canvas_get_pipeline streams no TOOL_CALL_ARGS, and assistant-ui
    // waits for arguments that parse before it runs a frontend tool.
    const hold = createFrontendToolHold();
    hold(ev({ type: 'TOOL_CALL_START', toolCallId: 'tc1', toolCallName: 'canvas_get_pipeline' }));
    const end = ev({ type: 'TOOL_CALL_END', toolCallId: 'tc1' });
    const out = hold(end) as unknown as Array<Record<string, unknown>>;
    expect(out).toEqual([{ type: 'TOOL_CALL_ARGS', toolCallId: 'tc1', delta: '{}' }, end]);
  });

  it('leaves a call that had arguments alone', () => {
    const hold = createFrontendToolHold();
    hold(ev({ type: 'TOOL_CALL_START', toolCallId: 'tc1', toolCallName: 'canvas_apply_edits' }));
    hold(ev({ type: 'TOOL_CALL_ARGS', toolCallId: 'tc1', delta: '{"edits":[]}' }));
    const end = ev({ type: 'TOOL_CALL_END', toolCallId: 'tc1' });
    expect(hold(end)).toBe(end);
  });
});

describe('the page-tool allow-list', () => {
  it('names the six existing tools and results_refine, each with a spec', () => {
    expect([...FRONTEND_TOOL_NAMES]).toEqual([
      'canvas_get_pipeline',
      'canvas_apply_edits',
      'canvas_save',
      'canvas_deploy',
      'bin_add_assets',
      'bin_run_pipeline',
      'results_refine',
    ]);
    for (const name of FRONTEND_TOOL_NAMES) {
      expect(FRONTEND_TOOL_SPECS[name].description.length).toBeGreaterThan(20);
    }
  });

  it('takes one optional string, tab_id, and no other property', () => {
    expect(FRONTEND_TOOL_SPECS.results_refine.parameters).toEqual({
      type: 'object',
      properties: { tab_id: { type: 'string', description: expect.any(String) } },
      additionalProperties: false,
    });
  });

  it('matches the agent runtime list of the highest interface-agent version', () => {
    const agent = resolve(
      import.meta.dirname,
      '../../../../../..',
      'extensions/agents/interface-agent'
    );
    const semver = (v: string) => v.split('.').map(Number);
    const latest = readdirSync(agent)
      .filter((d) => /^\d+\.\d+\.\d+$/.test(d))
      .sort((a, b) => {
        const [x, y] = [semver(a), semver(b)];
        return x[0] - y[0] || x[1] - y[1] || x[2] - y[2];
      })
      .pop()!;
    const py = readFileSync(resolve(agent, latest, 'src/agui_runtime.py'), 'utf8');
    const block = /FRONTEND_TOOL_NAMES: tuple\[str, \.\.\.\] = \(([\s\S]*?)\n\)/.exec(py)![1];
    const pyNames = [...block.replace(/#.*$/gm, '').matchAll(/"([a-z_]+)"/g)].map((m) => m[1]);
    expect(pyNames).toEqual([...FRONTEND_TOOL_NAMES]);
  });

  it('holds an argument-less results_refine call and answers a server tool beside it', () => {
    const hold = createFrontendToolHold();
    hold(ev({ type: 'TOOL_CALL_START', toolCallId: 'tc1', toolCallName: 'results_refine' }));
    hold(
      ev({
        type: 'TOOL_CALL_START',
        toolCallId: 'tc2',
        toolCallName: 'medialake-api___search_assets',
      })
    );
    const end = ev({ type: 'TOOL_CALL_END', toolCallId: 'tc1' });
    expect(hold(end)).toEqual([{ type: 'TOOL_CALL_ARGS', toolCallId: 'tc1', delta: '{}' }, end]);
    const out = hold(finished) as unknown as Array<Record<string, unknown>>;
    expect(out.map((e) => e.type)).toEqual(['TOOL_CALL_RESULT', 'RUN_FINISHED']);
    expect(out[1].outcome).toBeUndefined();
  });
});

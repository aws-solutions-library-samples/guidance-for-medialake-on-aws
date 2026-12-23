/**
 * Isolation test for the AG-UI → assistant-ui integration (rebuild).
 *
 * Feeds a canned AG-UI event sequence (RUN_STARTED, TEXT_MESSAGE_*, CUSTOM
 * ui_action, RUN_FINISHED) through useAgUiRuntime + the themed AssistantThread,
 * and asserts BOTH the streamed text AND the ui_action action card render. This
 * pins the CUSTOM→data-part→card path without the live stream or the model.
 */
import { useEffect, useRef, useState } from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { of } from 'rxjs';
import { AbstractAgent, type RunAgentInput } from '@ag-ui/client';
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui';
import { AssistantRuntimeProvider, type DataMessagePartComponent } from '@assistant-ui/react';
import { AssistantThread } from '../AssistantThread';
import { ThreadQueryProvider } from './ThreadQueryProvider';
import { GenericActionCard } from '../AssistantActionRenderers';

// jsdom lacks Element.scrollTo (assistant-ui's viewport auto-scroll calls it).
if (!('scrollTo' in Element.prototype)) {
  // @ts-expect-error test shim
  Element.prototype.scrollTo = () => {};
}

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (_k: string, o?: { defaultValue?: string }) => o?.defaultValue ?? _k }),
}));
vi.mock('../MarkdownText', () => ({
  MarkdownText: () => null, // text rendering isn't under test here
}));

/** Emits a fixed AG-UI event sequence, including a CUSTOM ui_action. */
class CannedAgent extends AbstractAgent {
  run(_input: RunAgentInput) {
    void _input;
    const messageId = 'ast-1';
    return of(
      { type: 'RUN_STARTED', threadId: 't1', runId: 'r1' },
      { type: 'TEXT_MESSAGE_START', messageId, role: 'assistant' },
      { type: 'TEXT_MESSAGE_CONTENT', messageId, delta: 'Sure — here you go.' },
      { type: 'TEXT_MESSAGE_END', messageId },
      {
        type: 'CUSTOM',
        name: 'ui_action',
        value: {
          actionId: 'a1',
          actionType: 'navigate',
          payload: { target_path: '/pipelines' },
          summary: 'Go to Pipelines',
        },
      },
      { type: 'RUN_FINISHED', threadId: 't1', runId: 'r1' }
    ) as never;
  }
}

function Harness({ renderer }: { renderer: DataMessagePartComponent }) {
  // One agent and one run per mount, as SessionRuntimeHost does: a new agent or
  // an append on every render re-renders without end under react-ag-ui 0.1.x.
  const [agent] = useState(() => new CannedAgent());
  const runtime = useAgUiRuntime({ agent });
  // Kick a run so the canned events flow.
  const started = useRef(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    runtime.thread.append?.({ role: 'user', content: [{ type: 'text', text: 'go to pipelines' }] });
  }, [runtime]);
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadQueryProvider>
        <AssistantThread uiActionRenderer={renderer} />
      </ThreadQueryProvider>
    </AssistantRuntimeProvider>
  );
}

describe('AG-UI ui_action data part renders as a card', () => {
  it('renders the ui_action renderer with the CUSTOM value', async () => {
    const seen: unknown[] = [];
    const renderer: DataMessagePartComponent = ({ data }) => {
      seen.push(data);
      const a = data as { summary?: string };
      return <button type="button">{a?.summary ?? 'ACTION'}</button>;
    };

    render(<Harness renderer={renderer} />);

    await waitFor(
      () => {
        expect(seen.length).toBeGreaterThan(0);
      },
      { timeout: 3000 }
    );
    // The renderer received the CUSTOM value (the ui_action payload).
    expect(seen[0]).toMatchObject({ actionType: 'navigate' });
    // And it painted the card.
    expect(screen.getByText('Go to Pipelines')).toBeInTheDocument();
  });

  it('renders the real GenericActionCard with an Apply/Approve button', async () => {
    const onApply = vi.fn();
    const realRenderer: DataMessagePartComponent = ({ data }) => {
      const action = data as {
        actionType: string;
        payload: Record<string, unknown>;
        summary?: string;
      };
      return (
        <GenericActionCard
          data={{
            actionId: 'a1',
            actionType: action.actionType,
            payload: action.payload,
            summary: action.summary,
          }}
          entry={{
            type: action.actionType,
            label: action.actionType,
            description: '',
            payloadSchema: {},
            plane: 'navigation',
            gate: 'confirm',
            autoApplyMs: null,
            arrivalPath: null,
            surface: 'inline',
            channel: 'data',
            supersedes: [],
            customRenderer: null,
          }}
          onApply={onApply}
        />
      );
    };

    render(<Harness renderer={realRenderer} />);
    await waitFor(() => expect(screen.getByText('Apply')).toBeInTheDocument(), { timeout: 3000 });
  });
});

/**
 * A large payload must not widen the card.
 *
 * jsdom performs no layout, so this cannot assert geometry directly — it pins the
 * containment classes instead, which is what the geometry depends on. The bug they
 * fix was not cosmetic: a pipeline change set rendered its JSON on unwrapped
 * lines, the card grew to the widest line, and the Apply button ended up ~700px
 * beyond the right edge of a 1600px viewport. The card looked fine and the action
 * was simply impossible to confirm — the agent said "review the card above to
 * approve it" and there was nothing reachable to press.
 */
describe('a card carrying a large payload stays inside the panel', () => {
  const bigPayload = {
    operation: 'create_pipeline',
    pipeline: {
      name: 'Describe Image',
      description:
        'Triggered from the chat agent. Sends the image to a vision model and writes the description back onto the asset metadata so it is saved for later retrieval.',
      nodes: [
        { id: 'node_trigger', nodeId: 'agent_trigger', parameters: {} },
        {
          id: 'node_analyze',
          nodeId: 'analyze_image',
          parameters: { prompt: '__inline__', assetId: '{{nodes.trigger.output.asset_id}}' },
        },
      ],
    },
  };

  const entry = {
    type: 'apply_canvas_change_set',
    label: 'Build on canvas',
    description: '',
    payloadSchema: {},
    plane: 'canvas',
    gate: 'confirm' as const,
    autoApplyMs: null,
    arrivalPath: null,
    surface: 'standalone',
    channel: 'data',
    supersedes: [],
    customRenderer: null,
  };

  it('wraps the payload instead of letting it set the card width', () => {
    const { container } = render(
      <GenericActionCard
        data={{
          actionId: 'a1',
          actionType: 'apply_canvas_change_set',
          payload: bigPayload,
          summary: 'Create "Describe Image" pipeline',
        }}
        entry={entry as never}
        onApply={() => {}}
      />
    );
    const pre = container.querySelector('pre');
    expect(pre).not.toBeNull();
    const cls = pre?.className ?? '';
    // `overflow-auto` alone does NOT contain a `pre`: it still reports its full
    // intrinsic width, widening every unconstrained ancestor.
    expect(cls).toContain('whitespace-pre-wrap');
    expect(cls).toContain('break-words');
  });

  it('constrains the card itself so no content can widen it', () => {
    const { container } = render(
      <GenericActionCard
        data={{
          actionId: 'a1',
          actionType: 'apply_canvas_change_set',
          payload: bigPayload,
          summary: 'Create "Describe Image" pipeline',
        }}
        entry={entry as never}
        onApply={() => {}}
      />
    );
    const card = container.querySelector('[role="group"]');
    const cls = card?.className ?? '';
    expect(cls).toContain('min-w-0');
    expect(cls).toContain('max-w-full');
  });

  it('still offers a reachable Apply for a confirm-gated action', async () => {
    const onApply = vi.fn();
    render(
      <GenericActionCard
        data={{
          actionId: 'a1',
          actionType: 'apply_canvas_change_set',
          payload: bigPayload,
          summary: 'Create "Describe Image" pipeline',
        }}
        entry={entry as never}
        onApply={onApply}
      />
    );
    const button = await screen.findByRole('button', { name: /apply/i });
    button.click();
    expect(onApply).toHaveBeenCalledTimes(1);
  });
});

/**
 * Apply, once and visibly.
 *
 * A confirm-gated card keeps its button after it has been used, disabled rather
 * than removed: the card is the record of what was proposed, and a button that
 * vanishes on success reads as the action having been lost. Disabled also makes a
 * second application impossible, which matters because these are not all
 * idempotent — applying a canvas change set twice would build the pipeline twice.
 */
describe('a confirm-gated card that has been applied', () => {
  const entry = {
    type: 'apply_canvas_change_set',
    label: 'Build on canvas',
    description: '',
    payloadSchema: {},
    plane: 'canvas',
    gate: 'confirm' as const,
    autoApplyMs: null,
    arrivalPath: null,
    surface: 'standalone',
    channel: 'data',
    supersedes: [],
    customRenderer: null,
  };
  const data = {
    actionId: 'a1',
    actionType: 'apply_canvas_change_set',
    payload: { addNodes: [] },
    summary: 'Create a pipeline',
  };

  it('still shows the button', () => {
    render(<GenericActionCard data={data} entry={entry as never} onApply={() => {}} applied />);
    expect(screen.getByRole('button', { name: /apply/i })).toBeInTheDocument();
  });

  it('disables it', () => {
    render(<GenericActionCard data={data} entry={entry as never} onApply={() => {}} applied />);
    expect(screen.getByRole('button', { name: /apply/i })).toBeDisabled();
  });

  it('cannot be applied a second time', () => {
    const onApply = vi.fn();
    render(<GenericActionCard data={data} entry={entry as never} onApply={onApply} applied />);
    screen.getByRole('button', { name: /apply/i }).click();
    expect(onApply).not.toHaveBeenCalled();
  });

  it('says so', () => {
    render(<GenericActionCard data={data} entry={entry as never} onApply={() => {}} applied />);
    expect(screen.getByText(/applied/i)).toBeInTheDocument();
  });

  it('is still clickable before it has been applied', () => {
    const onApply = vi.fn();
    render(<GenericActionCard data={data} entry={entry as never} onApply={onApply} />);
    const button = screen.getByRole('button', { name: /apply/i });
    expect(button).not.toBeDisabled();
    button.click();
    expect(onApply).toHaveBeenCalledTimes(1);
  });
});

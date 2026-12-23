/**
 * With no allowed model left, the composer is disabled with a
 * note to ask an admin. The chat options list the models that are both allowed
 * by the tenant policy and supported by the agent; when that list is empty, a
 * message could only fail, so the composer does not take one.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { of } from 'rxjs';
import { AbstractAgent, type RunAgentInput } from '@ag-ui/client';
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui';
import { AssistantRuntimeProvider } from '@assistant-ui/react';
import { AssistantThread } from '../AssistantThread';
import { ThreadQueryProvider } from './ThreadQueryProvider';
import { composerBlockedReason } from '../../composer/modelLabel';

if (!('scrollTo' in Element.prototype)) {
  // @ts-expect-error test shim
  Element.prototype.scrollTo = () => {};
}
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (k: string, o?: { defaultValue?: string }) => o?.defaultValue ?? k }),
}));
vi.mock('../MarkdownText', () => ({ MarkdownText: () => null }));

class IdleAgent extends AbstractAgent {
  run(_input: RunAgentInput) {
    void _input;
    return of() as never;
  }
}

function Harness({ blocked }: { blocked?: string }) {
  const runtime = useAgUiRuntime({ agent: new IdleAgent() });
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadQueryProvider>
        <AssistantThread composerBlockedReason={blocked} />
      </ThreadQueryProvider>
    </AssistantRuntimeProvider>
  );
}

describe('the composer with no allowed model', () => {
  it('is disabled and says to ask an admin', () => {
    render(<Harness blocked="No model is available. Ask an admin." />);
    expect(screen.getByRole('textbox')).toHaveProperty('disabled', true);
    expect(screen.getByRole('status').textContent).toContain('Ask an admin');
  });

  it('takes a message when a model is available', () => {
    render(<Harness />);
    expect(screen.getByRole('textbox')).toHaveProperty('disabled', false);
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('is blocked only when the options are loaded and list no model', () => {
    const t = (_k: string, o?: { defaultValue?: string }) => o?.defaultValue ?? _k;
    expect(composerBlockedReason(undefined, t)).toBeUndefined();
    expect(
      composerBlockedReason(
        { defaultModelProfileId: 'm', models: [{ modelProfileId: 'm', displayName: 'M' }] },
        t
      )
    ).toBeUndefined();
    expect(composerBlockedReason({ defaultModelProfileId: '', models: [] }, t)).toMatch(/admin/i);
  });
});

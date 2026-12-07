/**
 * A `media.action` part records the proposed action, so the chat view draws its card.
 * The run contract streams proposals only as this part; a `ui_action` CUSTOM event
 * never reaches the browser.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render } from '@testing-library/react';

vi.mock('../../store/chatStore', () => ({ useActiveSessionId: () => 's1' }));

import { MlPartData } from '../MlPartData';
import { useProposedActionsStore } from '../../store/proposedActionsStore';

const actionPart = (payload: Record<string, unknown>) => ({
  id: 'act_0_1',
  type: 'media.action',
  version: '1.0.0',
  payload,
});

// MlPartData is a DataMessagePartComponent; the tests pass only what it reads.
const Part = MlPartData as unknown as (props: { data: unknown }) => React.ReactElement | null;
const renderPart = (data: unknown) => render(<Part data={data} />);

describe('media.action part', () => {
  beforeEach(() => {
    useProposedActionsStore.setState({ bySession: {} });
  });

  it('records the proposal for the active session and renders nothing itself', () => {
    const { container } = renderPart(
      actionPart({
        actionId: 'act_0_1',
        uiActionKey: 'navigate',
        mode: 'auto',
        arguments: { target_path: '/assets/a1' },
        summary: 'Open a1',
      })
    );
    expect(container.textContent).toBe('');
    const [proposal] = useProposedActionsStore.getState().bySession.s1;
    expect(proposal).toMatchObject({
      actionId: 'act_0_1',
      actionType: 'navigate',
      payload: { target_path: '/assets/a1' },
      summary: 'Open a1',
      outcome: 'pending',
    });
  });

  it('records a repeated part once', () => {
    const data = actionPart({
      actionId: 'act_0_1',
      uiActionKey: 'open_drawer',
      mode: 'auto',
      arguments: { target: 'asset', id: 'a1' },
    });
    renderPart(data);
    renderPart(data);
    expect(useProposedActionsStore.getState().bySession.s1).toHaveLength(1);
  });

  it('ignores a part without an action type', () => {
    renderPart(actionPart({ actionId: 'act_0_1', mode: 'auto', arguments: {} }));
    expect(useProposedActionsStore.getState().bySession.s1).toBeUndefined();
  });
});

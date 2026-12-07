/** Browser-run tools ask the user before they act; "don't ask again" only where offered. */
import { beforeEach, describe, expect, it } from 'vitest';
import {
  answerToolAction,
  confirmToolAction,
  resetToolConfirms,
  setConfirmSession,
} from '../toolConfirm';

const ask = (toolCallId: string, kind: 'save' | 'deploy' | 'run', allowRemember = false) =>
  confirmToolAction({
    toolCallId,
    kind,
    title: 't',
    details: [],
    approveLabel: 'Go',
    allowRemember,
  });

beforeEach(() => resetToolConfirms());

describe('confirmToolAction', () => {
  it('waits for the answer', async () => {
    const p = ask('tc1', 'deploy');
    answerToolAction('tc1', true);
    await expect(p).resolves.toBe(true);
    const q = ask('tc2', 'deploy');
    answerToolAction('tc2', false);
    await expect(q).resolves.toBe(false);
  });

  it('skips the card after "don\'t ask again", in that chat only', async () => {
    setConfirmSession('chat-a');
    const p = ask('tc1', 'save', true);
    answerToolAction('tc1', true, true);
    await p;
    await expect(ask('tc2', 'save', true)).resolves.toBe(true);
    setConfirmSession('chat-b');
    let settled = false;
    void ask('tc3', 'save', true).then(() => (settled = true));
    await Promise.resolve();
    expect(settled).toBe(false);
  });

  it('never remembers a kind that does not offer it', async () => {
    const p = ask('tc1', 'deploy');
    answerToolAction('tc1', true, true);
    await p;
    let settled = false;
    void ask('tc2', 'deploy').then(() => (settled = true));
    await Promise.resolve();
    expect(settled).toBe(false);
  });
});

/**
 * A reloaded session shows its generated media from the stored parts.
 *
 * The restored thread carries each stored `media.generated` part as the same
 * `ml.part` data part the live stream produces, so one renderer serves both.
 */
import { describe, it, expect, vi } from 'vitest';

const loadAgUiHistory = vi.fn();
vi.mock('../../api/sessionsClient', () => ({
  loadAgUiHistory: (...a: unknown[]) => loadAgUiHistory(...a),
}));
vi.mock('@/utils/logger', () => ({ logger: { debug: vi.fn(), error: vi.fn() } }));

import { loadSessionHistory } from '../sessionHistory';

const media = {
  id: 'p-1',
  type: 'media.generated',
  version: '1.0.0',
  payload: { jobId: 'j1', jobStatus: 'queued', toolCallId: 'c1', sourceAssetIds: [] },
};

describe('loadSessionHistory for a conversation that exists in the page only', () => {
  it('reads nothing from the server and restores nothing', async () => {
    loadAgUiHistory.mockReset();
    const { getChatState } = await import('../../store/chatStore');
    const id = getChatState().actions.openLaunchConversation();
    const repository = await loadSessionHistory(id);
    expect(loadAgUiHistory).not.toHaveBeenCalled();
    expect(repository.messages).toEqual([]);
  });
});

describe('loadSessionHistory', () => {
  it('restores media.generated parts as ml.part data parts, ahead of the text', async () => {
    loadAgUiHistory.mockResolvedValue([
      { id: 's:1', role: 'user', content: 'make a goal' },
      { id: 's:2', role: 'assistant', content: '', mlParts: [media] },
      { id: 's:3', role: 'assistant', content: 'Here it is.', mlParts: [media] },
    ]);
    const repository = await loadSessionHistory('s');
    const byId = new Map(repository.messages.map((m) => [m.message.id, m.message]));
    expect(byId.get('s:2')?.content).toEqual([
      expect.objectContaining({ type: 'data', name: 'ml.part', data: media }),
    ]);
    expect(byId.get('s:3')?.content).toEqual([
      expect.objectContaining({ type: 'data', name: 'ml.part', data: media }),
      expect.objectContaining({ type: 'text', text: 'Here it is.' }),
    ]);
  });
});

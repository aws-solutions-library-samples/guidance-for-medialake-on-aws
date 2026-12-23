/**
 * A Retry must leave the server holding the question exactly once, followed by the reply.
 *
 * The real turn controller, chat store and sessions client run over a fake server that keeps
 * the messages it is sent and can be read back (GET agents/sessions/{id}/messages). The fake
 * can refuse a run before it saves (422), lose the answer after it saved, or fail a read.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { RunAgentInput } from '@ag-ui/core';

interface Stored {
  role: 'user' | 'assistant';
  text: string;
}

const fake = vi.hoisted(() => {
  const state = {
    sessions: new Map<string, Stored[]>(),
    requests: [] as Array<{ method: string; url: string; body?: unknown }>,
    createFails: 0,
    readFails: 0,
    runPlan: [] as Array<'ok' | 'refuse' | 'lost'>,
    cancelFails: 0,
  };
  const fail = (status: number, message: string) =>
    Object.assign(new Error(message), { status, code: `E${status}` });
  const api = {
    get: async (url: string) => {
      state.requests.push({ method: 'GET', url });
      if (url === 'agents') {
        return {
          data: { items: [{ id: 'agent-1', displayName: 'A', status: 'ok', systemManaged: true }] },
        };
      }
      const m = /^agents\/sessions\/([^/?]+)\/messages/.exec(url);
      if (m) {
        if (state.readFails > 0) {
          state.readFails -= 1;
          throw fail(500, 'read failed');
        }
        const rows = state.sessions.get(decodeURIComponent(m[1]));
        if (!rows) throw fail(404, 'no session');
        return {
          data: {
            items: rows.map((r, i) => ({
              sequence: i + 1,
              role: r.role,
              // The server's rule (backend/src/agents/domain/sessions.py `_externalize_part`):
              // a text part over 64 KiB (UTF-8 bytes of its text) keeps no inline payload, only
              // a reference, and the messages read returns it as stored.
              parts:
                new TextEncoder().encode(r.text).length > 64 * 1024
                  ? [{ id: `p${i}`, type: 'text', version: '1.0.0', payloadRef: { ref: `b${i}` } }]
                  : [{ id: `p${i}`, type: 'text', version: '1.0.0', payload: { text: r.text } }],
              createdAt: '2026-12-20T07:00:00Z',
            })),
            pagination: { hasMore: false },
          },
        };
      }
      return { data: { items: [] } };
    },
    post: async (url: string, body: Record<string, unknown>) => {
      state.requests.push({ method: 'POST', url, body });
      if (url === 'agents/sessions') {
        if (state.createFails > 0) {
          state.createFails -= 1;
          throw fail(0, 'network down');
        }
        const id = String(body.sessionId);
        if (!state.sessions.has(id)) state.sessions.set(id, []);
        return {
          data: {
            sessionId: id,
            agentId: 'agent-1',
            title: String(body.title ?? ''),
            status: 'active',
            messageCount: 0,
            createdAt: '2026-12-20T07:00:00Z',
            updatedAt: '2026-12-20T07:00:00Z',
          },
        };
      }
      if (/^agents\/runs\/[^/]+\/cancel$/.test(url)) {
        if (state.cancelFails > 0) {
          state.cancelFails -= 1;
          throw fail(500, 'cancel failed');
        }
        return { data: {} };
      }
      if (url === 'agents/runs') {
        const plan = state.runPlan.shift() ?? 'ok';
        if (plan === 'refuse') throw fail(422, 'no healthy deployment');
        const rows = state.sessions.get(String(body.sessionId));
        if (!rows) throw fail(404, 'no session');
        const input = body.input as { parts: Array<{ payload: { text: string } }> } | undefined;
        if (input) rows.push({ role: 'user', text: input.parts[0].payload.text });
        rows.push({ role: 'assistant', text: 'Ready.' });
        if (plan === 'lost') throw fail(0, 'answer lost');
        return { data: { runId: `run-${state.requests.length}`, status: 'running' } };
      }
      return { data: {} };
    },
    patch: async () => ({ data: {} }),
    delete: async () => ({ data: {} }),
  };
  return { state, api };
});

vi.mock('@/shared/api', () => ({ api: fake.api }));
vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));
vi.mock('@/i18n', () => ({ i18n: { t: (key: string) => key } }));

/** A page: its own copy of every module, as after a reload. */
async function page() {
  vi.resetModules();
  localStorage.clear();
  const controller = await import('../turnController');
  const store = await import('../../store/chatStore');
  const context = await import('../../store/runContext');
  return { ...controller, ...store, ...context };
}
type Page = Awaited<ReturnType<typeof page>>;

type Turn = { role: 'user' | 'assistant'; content: string };
const inputOf = (turns: Turn[], retryToken?: string): RunAgentInput =>
  ({
    threadId: 't',
    runId: 'agui',
    messages: turns.map((t, i) => ({ id: `m${i}`, ...t })),
    tools: [],
    context: [],
    state: {},
    forwardedProps: retryToken ? { runConfig: { mlRetry: retryToken } } : {},
  }) as unknown as RunAgentInput;
const u = (content: string): Turn => ({ role: 'user', content });
const a = (content: string): Turn => ({ role: 'assistant', content });

const saved = (id: string) => fake.state.sessions.get(id) ?? [];
const userTexts = (id: string) =>
  saved(id)
    .filter((m) => m.role === 'user')
    .map((m) => m.text);
const runBodies = () =>
  fake.state.requests
    .filter((r) => r.method === 'POST' && r.url === 'agents/runs')
    .map((r) => r.body as Record<string, unknown>);
const lastRun = () => runBodies()[runBodies().length - 1];
const reads = () =>
  fake.state.requests.filter((r) => r.method === 'GET' && /\/messages/.test(r.url));
const creates = () => fake.state.requests.filter((r) => r.url === 'agents/sessions');

/** What the server holds for the session, as roles in order. */
const roles = (id: string) => saved(id).map((m) => m.role);

async function retry(p: Page, id: string, turns: Turn[]) {
  const c = p.createTurnController({ sessionId: id });
  return c.beginRun(inputOf(turns, p.newRetryToken()));
}

/** A conversation already on the server with one answered question. */
function seed(
  id: string,
  rows: Stored[] = [
    { role: 'user', text: 'old' },
    { role: 'assistant', text: 'old reply' },
  ]
) {
  fake.state.sessions.set(id, [...rows]);
}

beforeEach(() => {
  fake.state.sessions.clear();
  fake.state.requests.length = 0;
  fake.state.createFails = 0;
  fake.state.readFails = 0;
  fake.state.runPlan.length = 0;
  fake.state.cancelFails = 0;
});

describe('Retry after a failed first save', () => {
  it('a launcher conversation: the server holds the question once, then the reply', async () => {
    const p = await page();
    const id = p.getChatState().actions.openLaunchConversation();
    expect(fake.state.requests).toEqual([]);
    const c = p.createTurnController({ sessionId: id });
    fake.state.createFails = 1;
    await expect(c.beginRun(inputOf([u('find boats')]))).rejects.toThrow();
    expect(saved(id)).toEqual([]);

    await retry(p, id, [u('find boats')]);

    expect(userTexts(id)).toEqual(['find boats']);
    expect(roles(id)).toEqual(['user', 'assistant']);
    expect(new Set(creates().map((r) => (r.body as { sessionId: string }).sessionId))).toEqual(
      new Set([id])
    );
    // The server lacked the conversation: no read was needed to know it lacks the question.
    expect(reads()).toEqual([]);
    const last = lastRun() as { input?: unknown; continuation?: boolean };
    expect(last.input).toBeDefined();
    expect(last.continuation).toBeUndefined();
  });

  it('the Agents start box (startConversation): a refused first run, then Retry, saves it once', async () => {
    const p = await page();
    expect(await p.getChatState().actions.startConversation('plan the cut')).toBe(true);
    const id = p.getChatState().activeSessionId as string;
    expect(p.getChatState().actions.takePendingPrompt(id)).toBe('plan the cut');
    fake.state.runPlan.push('refuse');
    const c = p.createTurnController({ sessionId: id });
    await expect(c.beginRun(inputOf([u('plan the cut')]))).rejects.toThrow();
    expect(saved(id)).toEqual([]);

    await retry(p, id, [u('plan the cut')]);

    expect(userTexts(id)).toEqual(['plan the cut']);
    expect(roles(id)).toEqual(['user', 'assistant']);
  });

  it('the prompt dock with mentions: saved once; a resent question carries the text only', async () => {
    const p = await page();
    const mention = { id: 'x', kind: 'asset', title: 'boat' } as never;
    expect(
      await p.getChatState().actions.startConversation('see #boat', { mentions: [mention] })
    ).toBe(true);
    const id = p.getChatState().activeSessionId as string;
    p.getChatState().actions.takePendingPrompt(id);
    fake.state.runPlan.push('refuse');
    await expect(
      p.createTurnController({ sessionId: id }).beginRun(inputOf([u('see #boat')]))
    ).rejects.toThrow();

    await retry(p, id, [u('see #boat')]);

    expect(userTexts(id)).toEqual(['see #boat']);
    const body = lastRun() as { input: { parts: unknown[] } };
    // Compared with a normal send: one text part, no other field (mentions ride in the stream).
    expect(Object.keys(body).sort()).toEqual(['input', 'sessionId']);
    expect(body.input.parts).toHaveLength(1);
  });
});

describe('Retry after a failed run request', () => {
  it('refused before the server saved (422): the Retry saves the question once', async () => {
    const p = await page();
    seed('s1');
    fake.state.runPlan.push('refuse');
    const c = p.createTurnController({ sessionId: 's1' });
    const turns = [u('old'), a('old reply'), u('next')];
    await expect(c.beginRun(inputOf(turns))).rejects.toThrow();
    expect(userTexts('s1')).toEqual(['old']);

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual(['old', 'next']);
    expect(roles('s1')).toEqual(['user', 'assistant', 'user', 'assistant']);
    expect(reads()).toHaveLength(1);
  });

  it('the answer was lost after the server saved: the Retry adds no second copy', async () => {
    const p = await page();
    seed('s1');
    fake.state.runPlan.push('lost');
    const turns = [u('old'), a('old reply'), u('next')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();
    expect(userTexts('s1')).toEqual(['old', 'next']);

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual(['old', 'next']);
    const last = lastRun() as { input?: unknown; continuation?: boolean };
    expect(last.continuation).toBe(true);
    expect(last.input).toBeUndefined();
  });

  it('the same text sent twice on purpose: the count decides, not the text', async () => {
    const p = await page();
    seed('s1', [
      { role: 'user', text: 'again' },
      { role: 'assistant', text: 'r' },
    ]);
    fake.state.runPlan.push('refuse');
    const turns = [u('again'), a('r'), u('again')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual(['again', 'again']);
  });

  it('a lost answer for the same text sent twice: still two copies, not three', async () => {
    const p = await page();
    seed('s1', [
      { role: 'user', text: 'again' },
      { role: 'assistant', text: 'r' },
    ]);
    fake.state.runPlan.push('lost');
    const turns = [u('again'), a('r'), u('again')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual(['again', 'again']);
  });
});

describe('Retry that must stay a continuation', () => {
  it('the stream errored after a good start: no second copy, no read', async () => {
    const p = await page();
    seed('s1');
    const turns = [u('old'), a('old reply'), u('next')];
    await p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns));
    expect(userTexts('s1')).toEqual(['old', 'next']);

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual(['old', 'next']);
    expect(reads()).toEqual([]);
    expect((lastRun() as { continuation?: boolean }).continuation).toBe(true);
  });

  it('a Retry after a good first send of a launcher conversation is a continuation', async () => {
    const p = await page();
    const id = p.getChatState().actions.openLaunchConversation();
    await p.createTurnController({ sessionId: id }).beginRun(inputOf([u('q')]));
    await retry(p, id, [u('q')]);
    expect(userTexts(id)).toEqual(['q']);
    expect(creates()).toHaveLength(1);
  });
});

describe('Retry when the read of saved messages fails', () => {
  it('sends nothing, shows the error, and a second press works', async () => {
    const p = await page();
    seed('s1');
    fake.state.runPlan.push('refuse');
    const turns = [u('old'), a('old reply'), u('next')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();
    const before = runBodies().length;
    fake.state.readFails = 1;

    await expect(retry(p, 's1', turns)).rejects.toThrow('read failed');
    expect(runBodies().length).toBe(before);
    expect(userTexts('s1')).toEqual(['old']);

    await retry(p, 's1', turns);
    expect(userTexts('s1')).toEqual(['old', 'next']);
  });
});

describe('Retry pressed twice, and a token seen again', () => {
  it('two presses at once save the question once', async () => {
    const p = await page();
    seed('s1');
    fake.state.runPlan.push('refuse');
    const turns = [u('old'), a('old reply'), u('next')];
    const c = p.createTurnController({ sessionId: 's1' });
    await expect(c.beginRun(inputOf(turns))).rejects.toThrow();

    await Promise.all([
      c.beginRun(inputOf(turns, p.newRetryToken())),
      c.beginRun(inputOf(turns, p.newRetryToken())),
    ]);

    expect(userTexts('s1')).toEqual(['old', 'next']);
  });

  it('one token used again for the next question is a normal send of that question', async () => {
    const p = await page();
    seed('s1');
    fake.state.runPlan.push('refuse');
    const turns = [u('old'), a('old reply'), u('next')];
    const c = p.createTurnController({ sessionId: 's1' });
    await expect(c.beginRun(inputOf(turns))).rejects.toThrow();
    const token = p.newRetryToken();
    await c.beginRun(inputOf(turns, token));
    await c.beginRun(inputOf([...turns, a('Ready.'), u('third')], token));
    expect(userTexts('s1')).toEqual(['old', 'next', 'third']);
  });
});

describe('Retry where the thread and the server differ (found by the break-it helper)', () => {
  it('an earlier question the server never got does not make a lost-answer Retry send twice', async () => {
    const p = await page();
    seed('s1');
    fake.state.runPlan.push('refuse');
    const first = [u('old'), a('old reply'), u('A')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(first))
    ).rejects.toThrow();
    fake.state.runPlan.push('lost');
    const second = [...first, u('B')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(second))
    ).rejects.toThrow();

    await retry(p, 's1', second);

    expect(userTexts('s1')).toEqual(['old', 'B']);
  });

  it('an edited question at an earlier place is sent although the server holds later ones', async () => {
    const p = await page();
    seed('s1', [
      { role: 'user', text: 'q1' },
      { role: 'assistant', text: 'r1' },
      { role: 'user', text: 'q2' },
      { role: 'assistant', text: 'r2' },
      { role: 'user', text: 'q3' },
      { role: 'assistant', text: 'r3' },
    ]);
    fake.state.runPlan.push('refuse');
    const edited = [u('q1'), a('r1'), u('q2 edited')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(edited))
    ).rejects.toThrow();

    await retry(p, 's1', edited);

    expect(userTexts('s1').filter((t) => t === 'q2 edited')).toHaveLength(1);
  });

  it('two controllers of one session retrying at once save the question once', async () => {
    const p = await page();
    seed('s1');
    fake.state.runPlan.push('refuse');
    const turns = [u('old'), a('old reply'), u('next')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();

    await Promise.all([retry(p, 's1', turns), retry(p, 's1', turns)]);

    expect(userTexts('s1')).toEqual(['old', 'next']);
  });

  it('a newer question saved while the Retry reads does not hide that the older one is missing', async () => {
    const p = await page();
    seed('s1', [{ role: 'user', text: 'old' }]);
    fake.state.runPlan.push('refuse');
    const turns = [u('old'), u('next')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();
    // A newer question reaches the server before the Retry reads.
    fake.state.sessions.get('s1')?.push({ role: 'user', text: 'newer' });

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual(['old', 'newer', 'next']);
  });
});

describe('Retry after a reload', () => {
  it('a mark does not survive a reload: an old saved question is not sent again', async () => {
    let p = await page();
    seed('s1');
    fake.state.runPlan.push('lost');
    const turns = [u('old'), a('old reply'), u('next')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();
    expect(userTexts('s1')).toEqual(['old', 'next']);

    // Reload: a new page. The thread comes from the server and holds both questions.
    p = await page();
    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual(['old', 'next']);
    expect(reads()).toEqual([]);
  });

  it('a question that never reached the server is gone after a reload, so the user sends it fresh', async () => {
    let p = await page();
    seed('s1');
    fake.state.runPlan.push('refuse');
    const turns = [u('old'), a('old reply'), u('next')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();

    p = await page();
    // The thread now shows what the server holds; the user types the question again.
    await p
      .createTurnController({ sessionId: 's1' })
      .beginRun(inputOf([u('old'), a('old reply'), u('next')]));

    expect(userTexts('s1')).toEqual(['old', 'next']);
  });
});

/** A text of exactly this many UTF-8 bytes, made of `unit` (1, 2 or 3 bytes each) and ASCII. */
function bytesOf(n: number, unit = 'a'): string {
  const size = new TextEncoder().encode(unit).length;
  return unit.repeat(Math.floor(n / size)) + 'a'.repeat(n % size);
}
const LIMIT = 64 * 1024;
const bytes = (s: string) => new TextEncoder().encode(s).length;

describe('Retry of a question the server keeps by reference (over 64 KiB)', () => {
  it('the checker case: 70000 bytes saved, answer lost: the Retry adds no second copy', async () => {
    const p = await page();
    seed('s1');
    const big = bytesOf(70000);
    fake.state.runPlan.push('lost');
    const turns = [u('old'), a('old reply'), u(big)];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual(['old', big]);
    expect((lastRun() as { continuation?: boolean }).continuation).toBe(true);
  });

  it('a large question refused before the server saved it is sent once', async () => {
    const p = await page();
    seed('s1');
    const big = bytesOf(70000);
    fake.state.runPlan.push('refuse');
    const turns = [u('old'), a('old reply'), u(big)];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual(['old', big]);
  });

  it('an older large question is saved, the second large one is refused: the Retry sends it once', async () => {
    const p = await page();
    const first = bytesOf(70000, 'b');
    const second = bytesOf(70000, 'c');
    seed('s1', [
      { role: 'user', text: first },
      { role: 'assistant', text: 'r' },
    ]);
    fake.state.runPlan.push('refuse');
    const turns = [u(first), a('r'), u(second)];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual([first, second]);
  });

  it('an older large question is saved, the second is saved and its answer lost: still two copies, not three', async () => {
    const p = await page();
    const first = bytesOf(70000, 'b');
    const second = bytesOf(70000, 'c');
    seed('s1', [
      { role: 'user', text: first },
      { role: 'assistant', text: 'r' },
    ]);
    fake.state.runPlan.push('lost');
    const turns = [u(first), a('r'), u(second)];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual([first, second]);
  });

  it('a small question never takes an unreadable older message as its copy', async () => {
    const p = await page();
    const big = bytesOf(70000);
    seed('s1', [
      { role: 'user', text: big },
      { role: 'assistant', text: 'r' },
    ]);
    fake.state.runPlan.push('refuse');
    const turns = [u(big), a('r'), u('next')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual([big, 'next']);
  });

  // The server measures the UTF-8 bytes of the text and keeps it inline up to 65536 bytes
  // (a part of exactly 65536 stays inline; 65537 goes by reference).
  describe.each([
    ['ASCII', 'a'],
    ['2-byte characters', '\u00e9'],
    ['3-byte characters', '\u20ac'],
  ])('at the limit, %s', (_name, unit) => {
    it.each([
      ['exactly 65536 bytes', LIMIT],
      ['65537 bytes', LIMIT + 1],
    ])('%s: a lost answer gives one copy, a refusal gives one copy', async (_label, size) => {
      const text = bytesOf(size, unit);
      expect(bytes(text)).toBe(size);
      for (const mode of ['lost', 'refuse'] as const) {
        const p = await page();
        fake.state.sessions.clear();
        seed('s1');
        fake.state.runPlan.push(mode);
        const turns = [u('old'), a('old reply'), u(text)];
        await expect(
          p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
        ).rejects.toThrow();

        await retry(p, 's1', turns);

        expect(userTexts('s1')).toEqual(['old', text]);
      }
    });
  });

  it('fewer characters than the limit but more bytes is kept by reference: one copy', async () => {
    const p = await page();
    seed('s1');
    const text = '\u00e9'.repeat(32769); // 32769 characters, 65538 bytes
    expect(text.length).toBeLessThan(LIMIT);
    fake.state.runPlan.push('lost');
    const turns = [u('old'), a('old reply'), u(text)];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual(['old', text]);
  });
});

describe('Retry after a failure before the start call', () => {
  const paused = (p: Page) => {
    const c = p.createTurnController({ sessionId: 's1' });
    c.state.runId = 'run-paused';
    c.state.openInterruptId = 'int-1';
    return c;
  };

  it('the cancel of a paused run fails before the question is sent: the Retry saves it once', async () => {
    const p = await page();
    seed('s1');
    const c = paused(p);
    fake.state.cancelFails = 1;
    const turns = [u('old'), a('old reply'), u('next')];
    await expect(c.beginRun(inputOf(turns))).rejects.toThrow('cancel failed');
    expect(userTexts('s1')).toEqual(['old']);

    await c.beginRun(inputOf(turns, p.newRetryToken()));

    expect(userTexts('s1')).toEqual(['old', 'next']);
  });

  it('the cancel fails again on the Retry, then works: still once', async () => {
    const p = await page();
    seed('s1');
    const c = paused(p);
    fake.state.cancelFails = 2;
    const turns = [u('old'), a('old reply'), u('next')];
    await expect(c.beginRun(inputOf(turns))).rejects.toThrow();
    await expect(c.beginRun(inputOf(turns, p.newRetryToken()))).rejects.toThrow();

    await c.beginRun(inputOf(turns, p.newRetryToken()));

    expect(userTexts('s1')).toEqual(['old', 'next']);
  });

  it('a large question whose cancel failed is sent once by the Retry', async () => {
    const p = await page();
    seed('s1');
    const big = bytesOf(70000);
    const c = paused(p);
    fake.state.cancelFails = 1;
    const turns = [u('old'), a('old reply'), u(big)];
    await expect(c.beginRun(inputOf(turns))).rejects.toThrow();

    await c.beginRun(inputOf(turns, p.newRetryToken()));

    expect(userTexts('s1')).toEqual(['old', big]);
  });
});

describe('Retry rule pieces that no other test pins', () => {
  it('a padded question: the compare ignores the padding on both sides', async () => {
    const p = await page();
    seed('s1');
    fake.state.runPlan.push('lost');
    const turns = [u('old'), a('old reply'), u('  next  ')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();
    expect(userTexts('s1')).toHaveLength(2);

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toHaveLength(2);
  });

  it('a mark is cleared by a good send: a later stream failure Retry does not read', async () => {
    const p = await page();
    seed('s1');
    fake.state.runPlan.push('refuse');
    const turns = [u('old'), a('old reply'), u('next')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();
    await retry(p, 's1', turns);
    expect(reads()).toHaveLength(1);

    // The stream of that good send fails, and the user presses Retry again.
    await retry(p, 's1', turns);

    expect(reads()).toHaveLength(1);
    expect(userTexts('s1')).toEqual(['old', 'next']);
  });

  it('the read counts user messages only: an assistant reply equal to the question is no copy', async () => {
    const p = await page();
    seed('s1', [
      { role: 'user', text: 'old' },
      { role: 'assistant', text: 'next' },
    ]);
    fake.state.runPlan.push('refuse');
    const turns = [u('old'), a('next'), u('next')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual(['old', 'next']);
  });
});

describe('Retry of an empty-looking question (found by the second break-it helper)', () => {
  it('a message kept by reference has no text, and is no copy of a blank question', async () => {
    const p = await page();
    const big = bytesOf(70000);
    seed('s1', [
      { role: 'user', text: big },
      { role: 'assistant', text: 'r' },
    ]);
    fake.state.runPlan.push('refuse');
    const turns = [u(big), a('r'), u('  ')];
    await expect(
      p.createTurnController({ sessionId: 's1' }).beginRun(inputOf(turns))
    ).rejects.toThrow();

    await retry(p, 's1', turns);

    expect(userTexts('s1')).toEqual([big, '  ']);
  });
});

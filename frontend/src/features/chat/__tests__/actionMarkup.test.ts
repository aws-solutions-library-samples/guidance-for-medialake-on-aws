/**
 * The user must never read the agent's action markup.
 *
 * Proposals arrive as control markup in the same token stream as the prose and
 * become ResponseActionCards. Stripping only COMPLETE blocks left the
 * half-written form on screen until its closing tag arrived, so every action
 * flashed a burst of JSON through the bubble first.
 *
 * The streaming test below is the one that pins the reported bug: it replays a
 * response one character at a time and asserts the markup is never visible at
 * ANY prefix, which is what "the user doesn't see it" actually means.
 */
import { describe, it, expect } from 'vitest';

import { stripActionMarkup } from '../actionMarkup';

const XML_ACTION =
  '<response_action><action_type>navigate</action_type><parameters><target_path>/workflows/canvas</target_path><reason>Creating new pipeline</reason></parameters></response_action>';

describe('stripActionMarkup — complete blocks', () => {
  it('removes an XML action and keeps the prose around it', () => {
    const text = `Taking you to the canvas.\n\n${XML_ACTION}\n\nLet me know.`;
    expect(stripActionMarkup(text)).toBe('Taking you to the canvas.\n\nLet me know.');
  });

  it('removes several actions from one message', () => {
    expect(stripActionMarkup(`A ${XML_ACTION} B ${XML_ACTION} C`)).toBe('A  B  C');
  });

  it('removes a payload-carrying change set without leaving JSON behind', () => {
    const text = `Here is the graph.<response_action><action_type>apply_canvas_change_set</action_type><payload>{"addNodes":[{"ref":"n1","spec":{"nodeId":"transcribe"}}],"addConnections":[]}</payload></response_action>`;
    const out = stripActionMarkup(text);
    expect(out).toBe('Here is the graph.');
    expect(out).not.toContain('addNodes');
  });

  it('removes the JSON envelope forms', () => {
    expect(stripActionMarkup('Done {"actions": [{"type": "navigate"}]} ok')).toBe('Done  ok');
    expect(
      stripActionMarkup('Hi {"response": {"message": "x", "actions": [{"type": "navigate"}]}} bye')
    ).toBe('Hi  bye');
  });

  it('collapses the blank space a removal leaves behind', () => {
    expect(stripActionMarkup(`Line one\n\n\n${XML_ACTION}\n\n\n\nLine two`)).toBe(
      'Line one\n\nLine two'
    );
  });

  it('returns empty for a message that was only markup', () => {
    expect(stripActionMarkup(XML_ACTION)).toBe('');
    expect(stripActionMarkup('')).toBe('');
  });
});

describe('stripActionMarkup — blocks still arriving', () => {
  it('hides an XML block that has no closing tag yet', () => {
    const partial = 'Taking you there.<response_action><action_type>navi';
    expect(stripActionMarkup(partial)).toBe('Taking you there.');
  });

  it('hides a partly-delivered opening tag', () => {
    expect(stripActionMarkup('Taking you there.<response_')).toBe('Taking you there.');
    expect(stripActionMarkup('Taking you there.<r')).toBe('Taking you there.');
  });

  it('leaves a lone angle bracket or brace alone', () => {
    // Below the partial-sentinel floor: too weak a signal to truncate a message on.
    expect(stripActionMarkup('Compare a < b')).toBe('Compare a < b');
    expect(stripActionMarkup('An object starts with {')).toBe('An object starts with {');
  });

  it('hides a JSON envelope while its braces are unbalanced', () => {
    expect(stripActionMarkup('Working on it {"actions": [{"type": "nav')).toBe('Working on it');
  });

  it('never reveals markup at any point in a character-by-character stream', () => {
    // The reported bug: replay the whole response as it streams and assert no
    // prefix ever renders a fragment of the markup.
    const full = `I'll take you to the canvas.\n\n${XML_ACTION}\n\nAnything else?`;
    const leaks: string[] = [];

    for (let i = 1; i <= full.length; i += 1) {
      const rendered = stripActionMarkup(full.slice(0, i));
      if (
        rendered.includes('response_action') ||
        rendered.includes('action_type') ||
        rendered.includes('target_path') ||
        rendered.includes('<respons')
      ) {
        leaks.push(rendered.slice(-60));
      }
    }

    expect(leaks).toEqual([]);
  });

  it('shows the prose as it streams, before the action begins', () => {
    const full = `Taking you to the canvas.${XML_ACTION}`;
    expect(stripActionMarkup(full.slice(0, 10))).toBe('Taking you');
    expect(stripActionMarkup(full.slice(0, 25))).toBe('Taking you to the canvas.');
  });
});

describe('stripActionMarkup — what must survive', () => {
  it('keeps a complete JSON example the agent is explaining', () => {
    // Balanced, so it is an answer about a shape rather than an envelope being
    // written. Truncating here would swallow the reply permanently.
    const text = 'The endpoint returns {"response": {"status": "ok"}} on success.';
    expect(stripActionMarkup(text)).toBe(text);
  });

  it('keeps prose that merely mentions actions', () => {
    const text = 'I can propose actions like navigate or apply_canvas_change_set.';
    expect(stripActionMarkup(text)).toBe(text);
  });

  it('keeps a fenced code block unrelated to workflow actions', () => {
    const text = 'Example:\n\n```json\n{"assetId": "a-1", "tags": ["x"]}\n```';
    expect(stripActionMarkup(text)).toBe(text);
  });

  it('keeps markdown image syntax for inline results', () => {
    // ChatPanel pulls images out separately; this must not eat them.
    const text = '![Background Removed](https://example.com/x.png)';
    expect(stripActionMarkup(text)).toBe(text);
  });

  it('keeps the proposed-action summary line the transcript relies on', () => {
    const text = '📋 **Proposed Action**: Navigate to /workflows/canvas';
    expect(stripActionMarkup(text)).toBe(text);
  });
});

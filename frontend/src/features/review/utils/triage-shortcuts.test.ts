/**
 * Tests for the identity triage shortcut resolution.
 *
 * The interesting cases are all refusals. A shortcut layer's mapping is trivially right; what
 * breaks a product is the press it should have ignored.
 */

import { describe, it, expect, afterEach } from 'vitest';
import { TRIAGE_KEYS, isTypingTarget, keyForAction, resolveTriageAction } from './triage-shortcuts';

function element(html: string): Element {
  const host = document.createElement('div');
  host.innerHTML = html;
  document.body.append(host);
  return host.firstElementChild as Element;
}

afterEach(() => {
  document.body.innerHTML = '';
});

describe('resolveTriageAction — the mapping', () => {
  it('maps each bound key to its action', () => {
    expect(resolveTriageAction({ key: 'a' })).toBe('accept-suggestion');
    expect(resolveTriageAction({ key: 'd' })).toBe('defer');
    expect(resolveTriageAction({ key: 'n' })).toBe('next-candidate');
    expect(resolveTriageAction({ key: 's' })).toBe('submit');
  });

  it('is case-insensitive on the letter itself', () => {
    // A caps-lock user is still triaging.
    expect(resolveTriageAction({ key: 'A' })).toBe('accept-suggestion');
  });

  it('ignores unbound keys', () => {
    expect(resolveTriageAction({ key: 'z' })).toBeNull();
    expect(resolveTriageAction({ key: '1' })).toBeNull();
  });

  it('ignores named keys, so Enter and Space stay with the focused control', () => {
    expect(resolveTriageAction({ key: 'Enter' })).toBeNull();
    expect(resolveTriageAction({ key: ' ' })).toBeNull();
    expect(resolveTriageAction({ key: 'ArrowDown' })).toBeNull();
  });
});

describe('resolveTriageAction — modifiers are never triage', () => {
  it.each(['metaKey', 'ctrlKey', 'altKey', 'shiftKey'] as const)('ignores %s + a', (modifier) => {
    // Cmd+A is select-all and Ctrl+D is a browser binding. Swallowing them would break
    // behaviour the reviewer never opted into.
    expect(resolveTriageAction({ key: 'a', [modifier]: true })).toBeNull();
  });
});

describe('isTypingTarget — standing down while somebody types', () => {
  it('treats form fields as typing', () => {
    expect(isTypingTarget(element('<input />'))).toBe(true);
    expect(isTypingTarget(element('<textarea></textarea>'))).toBe(true);
    expect(isTypingTarget(element('<select></select>'))).toBe(true);
  });

  it('treats a listbox and its options as typing, because RAC does its own type-ahead', () => {
    expect(isTypingTarget(element('<div role="listbox"></div>'))).toBe(true);
    expect(isTypingTarget(element('<button role="combobox"></button>'))).toBe(true);
  });

  it('looks at ancestors, since the event lands on a descendant', () => {
    const option = element('<div role="listbox"><span role="option">Ada</span></div>')
      .firstElementChild as Element;
    expect(isTypingTarget(option)).toBe(true);
  });

  it('treats a contenteditable region as typing', () => {
    expect(isTypingTarget(element('<div contenteditable="true"></div>'))).toBe(true);
  });

  it('does not treat an ordinary button or the document as typing', () => {
    expect(isTypingTarget(element('<button>Submit</button>'))).toBe(false);
    expect(isTypingTarget(document.body)).toBe(false);
    expect(isTypingTarget(null)).toBe(false);
  });

  it('refuses the whole press when focus is in a text field', () => {
    // The failure this prevents: typing "Ada" into a name field and having `a` fire twice.
    expect(resolveTriageAction({ key: 'a', target: element('<input />') })).toBeNull();
  });
});

describe('keyForAction — the legend', () => {
  it('reports the key bound to each action', () => {
    expect(keyForAction('accept-suggestion')).toBe('a');
    expect(keyForAction('defer')).toBe('d');
    expect(keyForAction('next-candidate')).toBe('n');
    expect(keyForAction('submit')).toBe('s');
  });

  it('binds every action exactly once, so no legend entry is a lie', () => {
    const actions = Object.values(TRIAGE_KEYS);
    expect(new Set(actions).size).toBe(actions.length);
  });
});

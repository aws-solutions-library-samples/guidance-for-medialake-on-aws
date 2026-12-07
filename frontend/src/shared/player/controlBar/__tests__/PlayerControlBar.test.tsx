/**
 * The standalone control bar component: the template it hands the library, and the
 * lifecycle of the bar the library builds from it.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import type { ControlBarHandle, ControlBarHost } from '@/shared/player';
import { PlayerControlBar } from '../PlayerControlBar';
import { CONTROL_BAR_CLASS, controlBarIds, controlBarTemplateHtml } from '../controlBarTemplate';

afterEach(() => cleanup());

function fakeHost() {
  const handle: ControlBarHandle = { markerBarHost: {} as never, destroy: vi.fn() };
  const host: ControlBarHost = { create: vi.fn(() => handle), disposeAll: vi.fn() };
  return { host, handle };
}

describe('controlBarTemplateHtml', () => {
  const html = controlBarTemplateHtml([0.5, 1, 2]);
  const doc = new DOMParser().parseFromString(`<template>${html}</template>`, 'text/html');
  const content = doc.querySelector('template')!.content;

  it('carries every control the in-player bar offered', () => {
    for (const tag of [
      'omakase-time-range',
      'omakase-play-button',
      'omakase-time-display',
      'omakase-time-toggle',
      'omakase-mute-button',
      'omakase-captions-toggle',
      'omakase-playback-rate-selector',
      'omakase-fullscreen-button',
    ]) {
      expect(content.querySelector(tag), tag).not.toBeNull();
    }
  });

  it('has the <omakase-marker-bars> element the marker bar API requires', () => {
    expect(content.querySelectorAll('omakase-marker-bars')).toHaveLength(1);
  });

  it('groups audio and speed left, transport centre, time and fullscreen right', () => {
    const row = content.querySelector('omakase-control-bar-row')!;
    const slotOf = (tag: string) =>
      [...row.querySelectorAll(tag)].map((e) => e.getAttribute('slot'));
    expect(slotOf('omakase-mute-button')).toEqual(['left']);
    expect(slotOf('omakase-captions-toggle')).toEqual(['left']);
    expect(slotOf('omakase-playback-rate-selector')).toEqual(['left']);
    expect(slotOf('omakase-time-skip-button')).toEqual(Array(6).fill('center'));
    expect(slotOf('omakase-play-button')).toEqual(['center']);
    expect(slotOf('omakase-time-display')).toEqual(['right']);
    expect(slotOf('omakase-time-toggle')).toEqual(['right']);
    expect(slotOf('omakase-fullscreen-button')).toEqual(['right']);
    // Play sits between the two frame steps.
    const centre = [...row.children].filter(
      (e) => e.getAttribute('slot') === 'center' && !e.hasAttribute('hidden')
    );
    expect(
      centre.map(
        (e) =>
          e.tagName.toLowerCase() +
          (e.hasAttribute('amount') ? `:${e.getAttribute('unit')}${e.getAttribute('amount')}` : '')
      )
    ).toEqual([
      'omakase-time-skip-button:second-10',
      'omakase-time-skip-button:frame-1',
      'omakase-play-button',
      'omakase-time-skip-button:frame1',
      'omakase-time-skip-button:second10',
    ]);
  });

  it('steps a frame and jumps ten seconds either way around play, and passes the rates through', () => {
    const skips = [...content.querySelectorAll('omakase-time-skip-button')].map((e) => [
      e.getAttribute('unit'),
      e.getAttribute('amount'),
    ]);
    expect(skips).toEqual([
      ['second', '-10'],
      ['frame', '-1'],
      ['frame', '1'],
      ['second', '10'],
      ['frame', '-10'],
      ['frame', '10'],
    ]);
    expect(content.querySelector('omakase-playback-rate-selector')?.getAttribute('rates')).toBe(
      '0.5,1,2'
    );
  });

  it('makes the main timecode editable, so a typed timecode seeks', () => {
    const main = content.querySelector('omakase-control-bar-row omakase-time-display');
    expect(main?.hasAttribute('editable')).toBe(true);
    expect(main?.hasAttribute('withduration')).toBe(true);
  });

  it('keeps anything but positive numbers out of the rates attribute', () => {
    const markup = controlBarTemplateHtml([1, Number.NaN, -2, 0, 2, '"><script>' as never]);
    const parsed = new DOMParser().parseFromString(`<template>${markup}</template>`, 'text/html');
    const selector = parsed
      .querySelector('template')!
      .content.querySelector('omakase-playback-rate-selector');
    expect(selector?.getAttribute('rates')).toBe('1,2');
    expect(parsed.querySelector('template')!.content.querySelector('script')).toBeNull();
  });

  it('uses no visible literal text, so no locale entry is owed', () => {
    expect(content.textContent).toBe('');
  });
});

describe('controlBarTemplateHtml for audio', () => {
  const names = (html: string) => {
    const t = document.createElement('template');
    t.innerHTML = html;
    return [...t.content.querySelectorAll('*')].map((e) => [e.localName, e.getAttribute('unit')]);
  };
  const audio = names(controlBarTemplateHtml([1], 'audio'));
  const has = (name: string, unit?: string) =>
    audio.some(([n, u]) => n === name && (unit === undefined || u === unit));

  it('keeps play, ten-second skips, volume, speed, timecode readout and the marker bars', () => {
    for (const name of [
      'omakase-play-button',
      'omakase-mute-button',
      'omakase-playback-rate-selector',
      'omakase-time-display',
      'omakase-time-range',
      'omakase-marker-bars',
    ]) {
      expect(has(name)).toBe(true);
    }
    expect(has('omakase-time-skip-button', 'second')).toBe(true);
  });

  it('drops what needs frames or a picture', () => {
    expect(has('omakase-time-skip-button', 'frame')).toBe(false);
    for (const name of [
      'omakase-captions-toggle',
      'omakase-time-toggle',
      'omakase-fullscreen-button',
      'omakase-preview-thumbnail',
    ]) {
      expect(has(name)).toBe(false);
    }
  });

  it('is the video set by default', () => {
    expect(controlBarTemplateHtml([1])).toBe(controlBarTemplateHtml([1], 'video'));
  });
});

describe('controlBarIds', () => {
  it('never starts with the player id, so the player mount styles cannot match them', () => {
    // omakase-player.css positions and paints black every `[id^='omakase-player-']`.
    const { containerId, templateId } = controlBarIds('omakase-player-a-1-retry-0');
    for (const id of [containerId, templateId]) {
      expect(id.startsWith('omakase-player-')).toBe(false);
    }
    expect(containerId).not.toBe(templateId);
  });
});

describe('controlBarTemplateHtml shortcut-only controls', () => {
  const html = controlBarTemplateHtml([1]);
  const doc = new DOMParser().parseFromString(`<template>${html}</template>`, 'text/html');
  const content = doc.querySelector('template')!.content;

  it('carries hidden controls so their Omakase shortcuts are bound', () => {
    // Omakase binds a shortcut only when its control is in the bar; hidden ones keep it.
    for (const selector of [
      'omakase-time-skip-button[unit="frame"][amount="-10"]',
      'omakase-time-skip-button[unit="frame"][amount="10"]',
      'omakase-home-button',
      'omakase-end-button',
      'omakase-rewind-and-play-button',
      'omakase-play-and-rewind-button',
    ]) {
      const el = content.querySelector(selector);
      expect(el, selector).not.toBeNull();
      expect(el!.hasAttribute('hidden'), selector).toBe(true);
    }
  });
});

describe('PlayerControlBar', () => {
  it('renders the container and an inert template under ids derived from the player', () => {
    const { host } = fakeHost();
    const { containerId, templateId } = controlBarIds('player-1');
    render(
      <PlayerControlBar
        host={host}
        playerId="player-1"
        playbackRates={[1]}
        onControlBar={vi.fn()}
      />
    );
    expect(document.getElementById(containerId)).not.toBeNull();
    const template = document.getElementById(templateId) as HTMLTemplateElement;
    expect(template).toBeInstanceOf(HTMLTemplateElement);
    // Inert: the controls live in the template's content, not in the document.
    expect(document.querySelector('omakase-play-button')).toBeNull();
    expect(template.content.querySelector('omakase-play-button')).not.toBeNull();
  });

  it('renders the container with the class its stylesheet is scoped to', () => {
    const { host } = fakeHost();
    render(
      <PlayerControlBar host={host} playerId="p" playbackRates={[1]} onControlBar={vi.fn()} />
    );
    expect(screen.getByTestId('player-control-bar').classList.contains(CONTROL_BAR_CLASS)).toBe(
      true
    );
  });

  it('creates the bar from those ids once the host exists, and reports it', () => {
    const { host, handle } = fakeHost();
    const onControlBar = vi.fn();
    render(
      <PlayerControlBar host={host} playerId="p" playbackRates={[1]} onControlBar={onControlBar} />
    );
    expect(host.create).toHaveBeenCalledWith({
      ...controlBarIds('p'),
      theme: 'DEFAULT',
      keyboardShortcutsEnabled: true,
    });
    expect(onControlBar).toHaveBeenCalledWith(handle);
  });

  it('waits for the host rather than creating nothing useful', () => {
    const onControlBar = vi.fn();
    render(
      <PlayerControlBar host={null} playerId="p" playbackRates={[1]} onControlBar={onControlBar} />
    );
    expect(onControlBar).not.toHaveBeenCalled();
  });

  it('destroys the bar and reports null when unmounted', () => {
    const { host, handle } = fakeHost();
    const onControlBar = vi.fn();
    const { unmount } = render(
      <PlayerControlBar host={host} playerId="p" playbackRates={[1]} onControlBar={onControlBar} />
    );
    unmount();
    expect(handle.destroy).toHaveBeenCalledTimes(1);
    expect(onControlBar).toHaveBeenLastCalledWith(null);
  });
});

/**
 * The section link bus: page-scoped, keyed by
 * `(relationshipType, direction)`, publish/subscribe through selector hooks plus one
 * actions hook, `linking: false` off the bus in BOTH directions, reset per page, and inert
 * outside a provider.
 */

import { useEffect } from 'react';
import { act, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import {
  LinkBusProvider,
  useHasPanTarget,
  useLinkedPan,
  useLinkedPinBadge,
  usePublishPinBadges,
  useRegisterPanTarget,
  useSectionLink,
  type SectionLink,
} from '../linking/LinkBusContext';
import {
  agreedPinBadge,
  isLinkingEnabled,
  linkKeyOf,
  sectionLinkKey,
  type PinBadges,
} from '../linking/linkBus';
import type { ViewSectionDefinition } from '../types';

const section = (overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition => ({
  id: 's',
  component: 'relationship-list',
  relationshipProfile: { relationshipType: 'depicts' },
  ...overrides,
});

/** Each probe's latest link, recorded after commit so a test can publish through it. */
const links = new Map<string, SectionLink>();
const linkOf = (name: string) => links.get(name) as SectionLink;

/** One section's view of the bus, rendered as attributes. */
function Probe({ name, linkKey }: { name: string; linkKey: string | null }) {
  const link = useSectionLink(linkKey);
  const pan = useLinkedPan(linkKey);
  const listening = useHasPanTarget(linkKey);
  useEffect(() => {
    links.set(name, link);
  });
  return (
    <div
      data-testid={`probe-${name}`}
      data-hover={link.hover ?? ''}
      data-brush={link.brush ? `${link.brush.start}-${link.brush.end}` : ''}
      data-pan={pan ? `${pan.counterpartId}#${pan.seq}` : ''}
      data-listening={listening ? 'true' : 'false'}
    />
  );
}

function PanTarget({ linkKey }: { linkKey: string | null }) {
  useRegisterPanTarget(linkKey);
  return null;
}

const KEY = linkKeyOf('depicts', 'incoming');

beforeEach(() => links.clear());

describe('sectionLinkKey / isLinkingEnabled', () => {
  it('defaults linking ON in code — only an authored false opts out', () => {
    expect(isLinkingEnabled(section())).toBe(true);
    expect(isLinkingEnabled(section({ linking: true }))).toBe(true);
    expect(isLinkingEnabled(section({ linking: false }))).toBe(false);
  });

  it('keys on (relationshipType, direction), and is OFF the bus three ways', () => {
    expect(sectionLinkKey(section(), 'depicts', 'incoming', true)).toBe('depicts:incoming');
    // linking: false
    expect(sectionLinkKey(section({ linking: false }), 'depicts', 'incoming', true)).toBeNull();
    // no relationship
    expect(sectionLinkKey(section(), '', 'incoming', true)).toBeNull();
    expect(sectionLinkKey(section(), undefined, 'incoming', true)).toBeNull();
    // direction not yet decided — never publish on the placeholder half
    expect(sectionLinkKey(section(), 'depicts', 'outgoing', false)).toBeNull();
  });
});

describe('publish / subscribe', () => {
  it('a hover published by one section is read by another on the SAME key only', () => {
    render(
      <LinkBusProvider scope="page-1">
        <Probe name="cards" linkKey={KEY} />
        <Probe name="map" linkKey={KEY} />
        <Probe name="other" linkKey={linkKeyOf('depicts', 'outgoing')} />
      </LinkBusProvider>
    );
    act(() => linkOf('cards').publishHover('loc-1'));
    expect(screen.getByTestId('probe-map')).toHaveAttribute('data-hover', 'loc-1');
    // A different DIRECTION is a different group.
    expect(screen.getByTestId('probe-other')).toHaveAttribute('data-hover', '');
    act(() => linkOf('cards').publishHover(null));
    expect(screen.getByTestId('probe-map')).toHaveAttribute('data-hover', '');
  });

  it('carries a brush and a pan request; a repeated pan is a NEW request', () => {
    render(
      <LinkBusProvider scope="page-1">
        <Probe name="timeline" linkKey={KEY} />
        <Probe name="map" linkKey={KEY} />
      </LinkBusProvider>
    );
    act(() => linkOf('timeline').publishBrush({ start: 10, end: 20 }));
    expect(screen.getByTestId('probe-map')).toHaveAttribute('data-brush', '10-20');
    act(() => linkOf('timeline').publishBrush(null));
    expect(screen.getByTestId('probe-map')).toHaveAttribute('data-brush', '');

    act(() => linkOf('timeline').requestPan('loc-2'));
    const first = screen.getByTestId('probe-map').getAttribute('data-pan');
    act(() => linkOf('timeline').requestPan('loc-2'));
    const second = screen.getByTestId('probe-map').getAttribute('data-pan');
    expect(first).toMatch(/^loc-2#/);
    expect(second).toMatch(/^loc-2#/);
    expect(second).not.toBe(first);
  });

  it('a section OFF the bus (linking: false) neither publishes nor subscribes', () => {
    const offKey = sectionLinkKey(section({ linking: false }), 'depicts', 'incoming', true);
    render(
      <LinkBusProvider scope="page-1">
        <Probe name="off" linkKey={offKey} />
        <Probe name="on" linkKey={KEY} />
      </LinkBusProvider>
    );
    // Publishing from the opted-out section reaches nobody…
    act(() => linkOf('off').publishHover('loc-1'));
    act(() => linkOf('off').publishBrush({ start: 1, end: 2 }));
    expect(screen.getByTestId('probe-on')).toHaveAttribute('data-hover', '');
    expect(screen.getByTestId('probe-on')).toHaveAttribute('data-brush', '');
    // …and what the group publishes never reaches it.
    act(() => linkOf('on').publishHover('loc-9'));
    expect(screen.getByTestId('probe-off')).toHaveAttribute('data-hover', '');
  });

  it('knows whether a map is listening for pans, and forgets it on unmount', () => {
    const { rerender } = render(
      <LinkBusProvider scope="page-1">
        <Probe name="cards" linkKey={KEY} />
      </LinkBusProvider>
    );
    expect(screen.getByTestId('probe-cards')).toHaveAttribute('data-listening', 'false');
    rerender(
      <LinkBusProvider scope="page-1">
        <Probe name="cards" linkKey={KEY} />
        <PanTarget linkKey={KEY} />
      </LinkBusProvider>
    );
    expect(screen.getByTestId('probe-cards')).toHaveAttribute('data-listening', 'true');
    rerender(
      <LinkBusProvider scope="page-1">
        <Probe name="cards" linkKey={KEY} />
      </LinkBusProvider>
    );
    expect(screen.getByTestId('probe-cards')).toHaveAttribute('data-listening', 'false');
  });
});

describe('scope', () => {
  it('starts a FRESH bus when the page entity changes — no state survives navigation', () => {
    const { rerender } = render(
      <LinkBusProvider scope="page-1">
        <Probe name="map" linkKey={KEY} />
      </LinkBusProvider>
    );
    act(() => linkOf('map').publishHover('loc-1'));
    act(() => linkOf('map').publishBrush({ start: 1, end: 2 }));
    expect(screen.getByTestId('probe-map')).toHaveAttribute('data-hover', 'loc-1');

    rerender(
      <LinkBusProvider scope="page-2">
        <Probe name="map" linkKey={KEY} />
      </LinkBusProvider>
    );
    expect(screen.getByTestId('probe-map')).toHaveAttribute('data-hover', '');
    expect(screen.getByTestId('probe-map')).toHaveAttribute('data-brush', '');
  });

  it('is INERT outside a provider: publishing does nothing and nothing throws', () => {
    render(
      <>
        <Probe name="a" linkKey={KEY} />
        <Probe name="b" linkKey={KEY} />
      </>
    );
    expect(() => act(() => linkOf('a').publishHover('loc-1'))).not.toThrow();
    expect(screen.getByTestId('probe-b')).toHaveAttribute('data-hover', '');
  });
});

describe('pin badges', () => {
  /** A map publishing the pins it draws. */
  function PinPublisher({ linkKey, pins }: { linkKey: string | null; pins: PinBadges | null }) {
    usePublishPinBadges(linkKey, pins);
    return null;
  }

  /** One card's view of its counterpart's badge. */
  function BadgeProbe({ name, linkKey, id }: { name: string; linkKey: string | null; id: string }) {
    const badge = useLinkedPinBadge(linkKey, id);
    return (
      <div
        data-testid={`badge-${name}`}
        data-badge={badge === null ? '' : `${badge.index}:${badge.slot ?? ''}`}
      />
    );
  }

  const STAGE = { 'loc-1': { index: 1, slot: 1 }, 'loc-2': { index: 2, slot: null } } as const;

  it('a card reads the number a map on its key publishes, and only that key', () => {
    render(
      <LinkBusProvider scope="page-1">
        <PinPublisher linkKey={KEY} pins={STAGE} />
        <BadgeProbe name="one" linkKey={KEY} id="loc-1" />
        <BadgeProbe name="two" linkKey={KEY} id="loc-2" />
        <BadgeProbe name="unpinned" linkKey={KEY} id="loc-3" />
        <BadgeProbe name="other-key" linkKey={linkKeyOf('depicts', 'outgoing')} id="loc-1" />
        <BadgeProbe name="off-bus" linkKey={null} id="loc-1" />
      </LinkBusProvider>
    );
    expect(screen.getByTestId('badge-one')).toHaveAttribute('data-badge', '1:1');
    expect(screen.getByTestId('badge-two')).toHaveAttribute('data-badge', '2:');
    expect(screen.getByTestId('badge-unpinned')).toHaveAttribute('data-badge', '');
    expect(screen.getByTestId('badge-other-key')).toHaveAttribute('data-badge', '');
    expect(screen.getByTestId('badge-off-bus')).toHaveAttribute('data-badge', '');
  });

  it('withdraws the numbers when the map stops drawing them or unmounts', () => {
    const page = (pins: PinBadges | null, mounted = true) => (
      <LinkBusProvider scope="page-1">
        {mounted ? <PinPublisher linkKey={KEY} pins={pins} /> : null}
        <BadgeProbe name="one" linkKey={KEY} id="loc-1" />
      </LinkBusProvider>
    );
    const { rerender } = render(page(STAGE));
    expect(screen.getByTestId('badge-one')).toHaveAttribute('data-badge', '1:1');

    rerender(page({}));
    expect(screen.getByTestId('badge-one')).toHaveAttribute('data-badge', '');

    rerender(page({ 'loc-1': { index: 3, slot: 2 } }));
    expect(screen.getByTestId('badge-one')).toHaveAttribute('data-badge', '3:2');

    rerender(page(STAGE, false));
    expect(screen.getByTestId('badge-one')).toHaveAttribute('data-badge', '');
  });

  it('gives no badge when two maps number the same place differently', () => {
    render(
      <LinkBusProvider scope="page-1">
        <PinPublisher linkKey={KEY} pins={STAGE} />
        <PinPublisher
          linkKey={KEY}
          pins={{ 'loc-1': { index: 4, slot: 1 }, 'loc-2': { index: 2, slot: null } }}
        />
        <BadgeProbe name="disputed" linkKey={KEY} id="loc-1" />
        <BadgeProbe name="agreed" linkKey={KEY} id="loc-2" />
      </LinkBusProvider>
    );
    expect(screen.getByTestId('badge-disputed')).toHaveAttribute('data-badge', '');
    expect(screen.getByTestId('badge-agreed')).toHaveAttribute('data-badge', '2:');
  });

  it('agreedPinBadge is the pure rule the hook reads', () => {
    expect(agreedPinBadge(undefined, 'loc-1')).toBeNull();
    expect(agreedPinBadge({ a: STAGE }, 'loc-1')).toEqual({ index: 1, slot: 1 });
    expect(agreedPinBadge({ a: STAGE, b: { 'loc-1': { index: 1, slot: 2 } } }, 'loc-1')).toBeNull();
  });
});

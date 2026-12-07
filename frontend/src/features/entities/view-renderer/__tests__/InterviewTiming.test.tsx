/**
 * `InterviewTiming` and `InterviewTitleLink` — every time is a link to the programme hour
 * at that time, with the interview's (or the part's) range in the route search.
 */
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Entity } from '../../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

/** The router's `Link`, rendered as an anchor whose href carries params and search. */
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    to,
    params,
    search,
    children,
    ...rest
  }: {
    to: string;
    params?: Record<string, string>;
    search?: Record<string, unknown>;
    children: React.ReactNode;
  }) => {
    const path = Object.entries(params ?? {}).reduce(
      (acc, [key, value]) => acc.replace(`$${key}`, String(value)),
      to
    );
    const qs = new URLSearchParams(
      Object.entries(search ?? {})
        .filter(([, value]) => value !== undefined)
        .map(([key, value]) => [key, String(value)])
    ).toString();
    return (
      <a href={qs === '' ? path : `${path}?${qs}`} {...rest}>
        {children}
      </a>
    );
  },
}));

import { InterviewTiming, InterviewTitleLink } from '../InterviewTiming';

const TEST_ID = 'entity-view-interview-timing';

function entity(overrides: Partial<Entity> = {}): Entity {
  return {
    entityId: 'entity-1',
    entityTypeId: 'interview',
    name: 'An interview',
    metadata: {},
    primaryAssetId: 'hour-1',
    primaryAssetEdge: {
      relationshipId: 'rel-1',
      relationshipType: 'contains-interview',
      startTime: 162,
      endTime: 351,
    },
    status: 'active',
    ...overrides,
  } as Entity;
}

const joined = () =>
  entity({
    metadata: {
      interview: {
        parts: [
          { startTime: '00:02:42', endTime: '00:04:00' },
          { startTime: '00:05:00', endTime: '00:05:51' },
        ],
        breaks: [{ startTime: '00:04:00', endTime: '00:05:00' }],
      },
    },
  });

/** Decoded href, so `parts=162-240,300-351` reads as written. */
const href = (testId: string) =>
  decodeURIComponent(screen.getByTestId(testId).getAttribute('href') ?? '');

/** A story whose primary edge is its first hour's contains-story edge, with parts. */
const story = () =>
  entity({
    entityTypeId: 'story',
    name: 'A story',
    primaryAssetEdge: {
      relationshipId: 'rel-s',
      relationshipType: 'contains-story',
      startTime: 162,
      endTime: 900,
      parts: [
        { startTime: 162, endTime: 351 },
        { startTime: 600, endTime: 900 },
      ],
    },
  });

afterEach(() => cleanup());

describe('InterviewTiming', () => {
  it('renders nothing for an entity that is not an interview', () => {
    const { container } = render(
      <InterviewTiming entity={entity({ entityTypeId: 'person', primaryAssetEdge: undefined })} />
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing without an entity', () => {
    const { container } = render(<InterviewTiming entity={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('links the start, end and "open in player" to the hour with the interview range', () => {
    render(<InterviewTiming entity={entity()} />);

    expect(screen.getByRole('group', { name: 'INTERVIEW_TIMING.TITLE' })).toBeInTheDocument();
    expect(href(`${TEST_ID}-start`)).toBe('/assets/hour-1?t=162&te=351&parts=162-351');
    expect(screen.getByTestId(`${TEST_ID}-start`)).toHaveTextContent(
      'INTERVIEW_TIMING.START:00:02:42'
    );
    // The end opens at the end itself; a range cannot start where it ends.
    expect(href(`${TEST_ID}-end`)).toBe('/assets/hour-1?t=351');
    expect(screen.getByTestId(`${TEST_ID}-duration`)).toHaveTextContent(
      'INTERVIEW_TIMING.DURATION:03:09'
    );
    expect(href(`${TEST_ID}-open`)).toBe('/assets/hour-1?t=162&te=351&parts=162-351');
    // One span is not a joined interview: no part chips.
    expect(screen.queryByTestId(`${TEST_ID}-part-1`)).toBeNull();
  });

  it('renders nothing for a story (its hero shows the range, labelled as a story)', () => {
    const { container } = render(<InterviewTiming entity={story()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('gives each part of a joined interview its own chip and range, and lists the breaks', () => {
    render(<InterviewTiming entity={joined()} />);

    expect(href(`${TEST_ID}-start`)).toBe('/assets/hour-1?t=162&te=351&parts=162-240,300-351');
    expect(href(`${TEST_ID}-part-1`)).toBe('/assets/hour-1?t=162&te=240&parts=162-240');
    expect(href(`${TEST_ID}-part-2`)).toBe('/assets/hour-1?t=300&te=351&parts=300-351');
    expect(screen.getByTestId(`${TEST_ID}-part-2`)).toHaveTextContent(
      'INTERVIEW_PARTS.PART:2,00:05:00,00:05:51'
    );

    const gap = screen.getByTestId(`${TEST_ID}-break`);
    expect(gap.tagName).toBe('SPAN');
    expect(gap).toHaveTextContent('INTERVIEW_PARTS.BREAK:00:04:00,00:05:00');
  });
});

describe('InterviewTitleLink', () => {
  it('links the title to the interview start for a timed interview', () => {
    render(<InterviewTitleLink entity={entity()}>An interview</InterviewTitleLink>);
    const link = screen.getByTestId('entity-view-title-link');
    expect(link).toHaveTextContent('An interview');
    expect(decodeURIComponent(link.getAttribute('href') ?? '')).toBe(
      '/assets/hour-1?t=162&te=351&parts=162-351'
    );
  });

  it('returns the plain title otherwise', () => {
    render(
      <InterviewTitleLink entity={entity({ entityTypeId: 'person', primaryAssetEdge: undefined })}>
        A person
      </InterviewTitleLink>
    );
    expect(screen.queryByTestId('entity-view-title-link')).toBeNull();
    expect(screen.getByText('A person')).toBeInTheDocument();
  });

  it('returns the plain title for a story', () => {
    render(<InterviewTitleLink entity={story()}>A story</InterviewTitleLink>);
    expect(screen.queryByTestId('entity-view-title-link')).toBeNull();
    expect(screen.getByText('A story')).toBeInTheDocument();
  });
});

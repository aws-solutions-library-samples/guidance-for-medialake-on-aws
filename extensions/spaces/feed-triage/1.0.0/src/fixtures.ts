/** Sample posts. Fixture data: nothing here comes from a service. */
export interface FeedPost {
  id: string;
  author: string;
  initials: string;
  postedAt: string;
  text: string;
}

export const FIXTURE_POSTS: FeedPost[] = [
  {
    id: 'p-1',
    author: 'Harbor Desk',
    initials: 'HD',
    postedAt: '2025-06-15T08:05:00Z',
    text: 'Raw footage from the morning ferry crossing is ready for review.',
  },
  {
    id: 'p-2',
    author: 'Studio Nine',
    initials: 'SN',
    postedAt: '2025-06-15T09:30:00Z',
    text: 'Behind the scenes: the lighting rig for tonight’s broadcast.',
  },
  {
    id: 'p-3',
    author: 'Archive Team',
    initials: 'AT',
    postedAt: '2025-06-15T10:12:00Z',
    text: 'Throwback: a 1998 interview, newly digitised.',
  },
  {
    id: 'p-4',
    author: 'Field Unit 4',
    initials: 'F4',
    postedAt: '2025-06-15T11:47:00Z',
    text: 'Drone shots of the flood barrier, three angles.',
  },
];

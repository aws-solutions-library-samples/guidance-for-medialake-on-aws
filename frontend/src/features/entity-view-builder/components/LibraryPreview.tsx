/**
 * The schematic preview drawn on every library row: a tiny wireframe of what the widget
 * looks like on a page, so an author can tell `relationship-list` from `relationship-table`
 * before dropping it.
 *
 * Built from divs and theme tokens only: no image, no icon set, no raw colour. Lines are the
 * surface border token, the accent marks use the editor's selection token. The whole drawing
 * is `aria-hidden` (the row's label and description are its accessible name), and it is
 * keyed by {@link ViewComponentKey} as a `Record`, so a component added to the registry
 * cannot compile without a preview.
 */

import type { ReactNode } from 'react';
import { clsx } from 'clsx';
import type { ViewComponentKey } from '@/features/entities/view-renderer';

const LINE = 'bg-[var(--surface-border)]';
const ACCENT = 'bg-[var(--ev-selection)]';
const BOX = 'border border-[var(--surface-border)] bg-[var(--surface-bg)]';

/** A horizontal bar `w` percent wide. */
function Bar({ w, accent = false, h = 'h-1' }: { w: number; accent?: boolean; h?: string }) {
  return (
    <span
      className={clsx('block rounded-full', h, accent ? ACCENT : LINE)}
      style={{ width: `${w}%` }}
    />
  );
}

/** A square-ish block, optionally accented. */
function Block({ className }: { className?: string }) {
  return <span className={clsx('block rounded-[3px]', BOX, className)} />;
}

const Rows = ({ children }: { children: ReactNode }) => (
  <span className="flex h-full flex-col justify-center gap-1">{children}</span>
);

/** A label-over-value pair, used by the details widgets. */
function KeyValueRows({ count, label }: { count: number; label: number }) {
  return (
    <Rows>
      {Array.from({ length: count }, (_, index) => (
        <span key={index} className="flex items-center gap-1.5">
          <span className="block w-[28%]">
            <Bar w={label} />
          </span>
          <span className="block flex-1">
            <Bar w={index % 2 === 0 ? 80 : 55} accent={index === 0} />
          </span>
        </span>
      ))}
    </Rows>
  );
}

function TableRows({ columns }: { columns: number }) {
  return (
    <Rows>
      <span
        className={clsx('grid gap-1 pb-0.5')}
        style={{ gridTemplateColumns: `repeat(${columns}, 1fr)` }}
      >
        {Array.from({ length: columns }, (_, index) => (
          <Bar key={index} w={70} accent />
        ))}
      </span>
      {[0, 1, 2].map((row) => (
        <span
          key={row}
          className="grid gap-1 border-t border-[var(--surface-border)] pt-0.5"
          style={{ gridTemplateColumns: `repeat(${columns}, 1fr)` }}
        >
          {Array.from({ length: columns }, (_, index) => (
            <Bar key={index} w={index === 0 ? 85 : 55} />
          ))}
        </span>
      ))}
    </Rows>
  );
}

function CardGrid({ count, ratio }: { count: number; ratio: string }) {
  return (
    <span className="flex h-full items-center justify-center gap-1">
      {Array.from({ length: count }, (_, index) => (
        <span key={index} className={clsx('block h-full rounded-[3px]', BOX, ratio)} />
      ))}
    </span>
  );
}

/** One wireframe per registered component. Exhaustive by type. */
const PREVIEWS: Record<ViewComponentKey, () => ReactNode> = {
  'metadata-table': () => <KeyValueRows count={4} label={60} />,
  'field-group': () => <KeyValueRows count={3} label={75} />,
  'facts-strip': () => (
    <span className="flex h-full items-center gap-3">
      {[0, 1, 2].map((index) => (
        <span key={index} className="flex w-[26%] flex-col gap-1">
          <Bar w={55} />
          <Bar w={85} accent={index === 0} h="h-1.5" />
        </span>
      ))}
    </span>
  ),
  'asset-gallery': () => <CardGrid count={4} ratio="aspect-video" />,
  'asset-table': () => <TableRows columns={3} />,
  'relationship-list': () => (
    <Rows>
      {[0, 1, 2].map((index) => (
        <span key={index} className="flex items-center gap-1.5">
          <span className={clsx('block size-2 rounded-full', index === 0 ? ACCENT : LINE)} />
          <Bar w={index === 1 ? 50 : 70} />
        </span>
      ))}
    </Rows>
  ),
  'relationship-table': () => <TableRows columns={4} />,
  'sequence-strip': () => (
    <span className="flex h-full items-center justify-center gap-1.5">
      <Block className="h-3/5 w-[26%]" />
      <span className={clsx('block h-3/4 w-[30%] rounded-[3px]', ACCENT)} />
      <Block className="h-3/5 w-[26%]" />
    </span>
  ),
  timeline: () => (
    <Rows>
      {[10, 35, 20].map((offset, index) => (
        <span
          key={index}
          className="relative block h-1.5 rounded-full bg-[var(--surface-bg-hover)]"
        >
          <span
            className={clsx('absolute top-0 block h-full rounded-full', ACCENT)}
            style={{ left: `${offset}%`, width: `${index === 1 ? 45 : 30}%` }}
          />
        </span>
      ))}
    </Rows>
  ),
  'segment-bar': () => (
    <Rows>
      {[
        [5, 30],
        [38, 25],
        [70, 22],
      ].map(([offset, width], index) => (
        <span key={index} className="flex items-center gap-1.5">
          <span className="block w-[20%]">
            <Bar w={80} />
          </span>
          <span className="relative block h-2 flex-1 rounded-sm bg-[var(--surface-bg-hover)]">
            <span
              className={clsx('absolute top-0 block h-full rounded-sm', ACCENT)}
              style={{ left: `${offset}%`, width: `${width}%` }}
            />
          </span>
        </span>
      ))}
    </Rows>
  ),
  'hierarchy-cards': () => (
    <span className="flex h-full items-center justify-center gap-1">
      <Block className="h-3/5 w-[24%]" />
      <Bar w={6} />
      <Block className="h-3/5 w-[24%]" />
      <Bar w={6} />
      <span className={clsx('block h-3/5 w-[24%] rounded-[3px]', ACCENT)} />
    </span>
  ),
  map: () => (
    <span className={clsx('relative block h-full overflow-hidden rounded-[3px]', BOX)}>
      {[
        [22, 35],
        [55, 60],
        [72, 25],
      ].map(([x, y], index) => (
        <span
          key={index}
          className={clsx('absolute block size-2 rounded-full', ACCENT)}
          style={{ left: `${x}%`, top: `${y}%` }}
        />
      ))}
    </span>
  ),
  'graph-launcher': () => (
    <span className="flex h-full items-center justify-center">
      <span className={clsx('block h-3.5 w-1/2 rounded-md', BOX)}>
        <span className="mx-auto mt-[5px] block">
          <Bar w={60} accent />
        </span>
      </span>
    </span>
  ),
  'entity-graph': () => (
    <span className="relative block h-full">
      {[
        [45, 40, 'size-3'],
        [12, 20, 'size-2'],
        [78, 22, 'size-2'],
        [20, 70, 'size-2'],
        [74, 68, 'size-2'],
      ].map(([x, y, size], index) => (
        <span
          key={index}
          className={clsx('absolute block rounded-full', String(size), index === 0 ? ACCENT : LINE)}
          style={{ left: `${x}%`, top: `${y}%` }}
        />
      ))}
    </span>
  ),
  'help-block': () => (
    <Rows>
      <Bar w={35} accent />
      <Bar w={90} />
      <Bar w={70} />
    </Rows>
  ),
};

/** The wireframe for one component. Decorative: `aria-hidden`, never announced. */
export function LibraryPreview({
  component,
  testId,
}: {
  component: ViewComponentKey;
  testId: string;
}) {
  return (
    <span
      aria-hidden="true"
      data-testid={testId}
      data-preview={component}
      className={clsx('block h-9 w-full rounded-md px-2 py-1', BOX)}
    >
      {PREVIEWS[component]()}
    </span>
  );
}

/**
 * Dragging a conversation row onto a folder, with the mouse. The mouse only: one sensor, no touch
 * and no keyboard sensor (the row menu is the keyboard and phone path), and a folder cannot be
 * dragged.
 *
 * What is different from the usual @dnd-kit setup, and why:
 * - The row is a React Aria button, which stops the mouse down it receives. The sensor listens in
 *   the CAPTURE phase on the row's `li` (`onMouseDownCapture`), so it still sees the press. Proved
 *   in a real browser; jsdom has no geometry and cannot prove it.
 * - The attributes `useDraggable` offers (`tabIndex`, `role="button"`, `aria-describedby`, the
 *   role description) are NOT put on the row: they would add a Tab stop per row and a "press
 *   space" text. Only the ref and the mouse listeners are used. The context's own announcements
 *   and instructions are empty; the page says what moved in its own polite line.
 * - Collision is by pointer position (`pointerWithin`), not rectangle overlap: a row-sized card
 *   overlaps a folder header, its body and a day group at once.
 * - Without a `FolderDrag` around it (the rail, the phone drawer, a test) `DragSource` and
 *   `DropZone` draw their children plainly and no hook of the library runs.
 */
import { createContext, useContext, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import {
  DndContext,
  DragOverlay,
  MouseSensor,
  pointerWithin,
  useDraggable,
  useDroppable,
  useSensor,
  useSensors,
  type Announcements,
  type MouseSensorOptions,
} from '@dnd-kit/core';
import { handleDragEnd, type Drop } from './sessionFolders';

/** The pixels the mouse moves with the button down before a drag starts (a click is not one). */
const START_DISTANCE = 8;

type MouseDownHandler = (
  event: { nativeEvent: MouseEvent },
  options: MouseSensorOptions
) => boolean;

/**
 * The library's mouse sensor, started from the capture phase of the mouse down. Its handler is
 * the library's own (left button only).
 * shortcut: the activators are set on a subclass of the library's mouse sensor, which its types
 * do not allow, so the property is defined by hand; drop this when a row is not a React Aria
 * button.
 */
class CaptureMouseSensor extends MouseSensor {}
const startOnCapture: MouseDownHandler = ({ nativeEvent: event }, { onActivation }) => {
  if (event.button !== 0) return false;
  onActivation?.({ event });
  return true;
};
Object.defineProperty(CaptureMouseSensor, 'activators', {
  value: [{ eventName: 'onMouseDownCapture', handler: startOnCapture }],
});

const SILENT: Announcements = {
  onDragStart: () => undefined,
  onDragMove: () => undefined,
  onDragOver: () => undefined,
  onDragEnd: () => undefined,
  onDragCancel: () => undefined,
};

interface DragContextValue {
  /** Rows cannot be picked up (the folders could not be read). */
  disabled: boolean;
}
const DragContext = createContext<DragContextValue | null>(null);

export interface FolderDragProps {
  /** Rows cannot be picked up; the drop places stay. */
  disabled: boolean;
  titleOf: (sessionId: string) => string;
  onDrop: (sessionId: string, drop: Drop) => void;
  children: ReactNode;
}

export function FolderDrag({ disabled, titleOf, onDrop, children }: FolderDragProps) {
  const sensors = useSensors(
    useSensor(CaptureMouseSensor, { activationConstraint: { distance: START_DISTANCE } })
  );
  const [dragging, setDragging] = useState<string | null>(null);
  return (
    <DragContext.Provider value={{ disabled }}>
      <DndContext
        sensors={sensors}
        collisionDetection={pointerWithin}
        accessibility={{ announcements: SILENT, screenReaderInstructions: { draggable: '' } }}
        onDragStart={({ active }) => setDragging(String(active.id))}
        onDragCancel={() => setDragging(null)}
        onDragEnd={(event) => {
          setDragging(null);
          handleDragEnd(event, onDrop);
        }}
      >
        {children}
        {createPortal(
          <DragOverlay dropAnimation={null}>
            {dragging !== null ? (
              <div
                data-drag-card
                className="pointer-events-none max-w-60 truncate rounded-lg border border-[var(--color-primary)] bg-[var(--surface-bg-solid,var(--surface-bg))] px-3 py-1.5 text-sm font-medium text-[var(--color-text)] shadow-lg"
              >
                {titleOf(dragging)}
              </div>
            ) : null}
          </DragOverlay>,
          document.body
        )}
      </DndContext>
    </DragContext.Provider>
  );
}

/** What a draggable row's `li` takes: the library's ref and mouse listeners, nothing else. */
export type SourceProps = Record<string, unknown> & {
  ref: (node: HTMLElement | null) => void;
};

export function DragSource({
  id,
  children,
}: {
  id: string;
  children: (props: SourceProps | undefined) => ReactNode;
}) {
  const context = useContext(DragContext);
  if (!context) return <>{children(undefined)}</>;
  return (
    <ActiveSource id={id} disabled={context.disabled}>
      {children}
    </ActiveSource>
  );
}

function ActiveSource({
  id,
  disabled,
  children,
}: {
  id: string;
  disabled: boolean;
  children: (props: SourceProps | undefined) => ReactNode;
}) {
  // `attributes` is deliberately not used (see the file's note).
  const { setNodeRef, listeners, isDragging } = useDraggable({ id, disabled });
  return (
    <>
      {children({
        ...listeners,
        ref: setNodeRef,
        'data-draggable': disabled ? undefined : 'true',
        'data-dragging': isDragging ? 'true' : undefined,
      })}
    </>
  );
}

export interface ZoneProps {
  ref: (node: HTMLElement | null) => void;
  'data-drop-over'?: 'true';
}

/** A place a row can be dropped on; `children` draws it with the ref and the "over" mark. */
export function DropZone({
  id,
  children,
}: {
  id: string;
  children: (zone: ZoneProps | undefined) => ReactNode;
}) {
  const context = useContext(DragContext);
  if (!context) return <>{children(undefined)}</>;
  return <ActiveZone id={id}>{children}</ActiveZone>;
}

function ActiveZone({
  id,
  children,
}: {
  id: string;
  children: (zone: ZoneProps | undefined) => ReactNode;
}) {
  const { setNodeRef, isOver } = useDroppable({ id });
  return <>{children({ ref: setNodeRef, 'data-drop-over': isOver ? 'true' : undefined })}</>;
}

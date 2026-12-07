/**
 * paletteDragGhost — a drag image matching the slim-rail node face.
 *
 * Builds a detached DOM element styled like the node chassis (accent
 * rail + icon header + type@version subline) and hands it to
 * `DataTransfer.setDragImage`. The element is removed on the next frame —
 * the browser snapshots it synchronously during dragstart.
 */

import { getCategoryColor } from '../config/categoryColors';

export interface DragGhostSpec {
  title: string;
  category: string;
  nodeId: string;
  version: string;
}

/** Attach a chassis-shaped drag ghost to an in-flight dragstart event. */
export function setPaletteDragGhost(event: React.DragEvent, spec: DragGhostSpec): void {
  // setDragImage is unavailable in some test environments (jsdom).
  if (typeof event.dataTransfer.setDragImage !== 'function') return;

  const accent = getCategoryColor(spec.category);
  const surface = getComputedStyle(document.documentElement);
  const bg = surface.getPropertyValue('--surface-bg').trim() || '#1f2937';
  const border = surface.getPropertyValue('--surface-border').trim() || '#374151';
  const text = surface.getPropertyValue('--color-text').trim() || '#f9fafb';
  const textSecondary = surface.getPropertyValue('--color-text-secondary').trim() || '#9ca3af';

  const ghost = document.createElement('div');
  ghost.setAttribute('aria-hidden', 'true');
  ghost.style.cssText = [
    'position:fixed',
    'top:-1000px',
    'left:-1000px',
    'width:180px',
    'padding:6px 8px 6px 11px',
    `background:${bg}`,
    `border:2px solid ${border}`,
    'border-radius:12px',
    'box-shadow:0 8px 24px rgba(0,0,0,0.35)',
    'pointer-events:none',
    'font-family:inherit',
    'overflow:hidden',
  ].join(';');

  const rail = document.createElement('div');
  rail.style.cssText = `position:absolute;top:0;bottom:0;left:0;width:3px;background:${accent};`;
  ghost.appendChild(rail);

  const header = document.createElement('div');
  header.style.cssText = 'display:flex;align-items:center;gap:6px;';
  const icon = document.createElement('div');
  icon.style.cssText = `width:20px;height:20px;border-radius:4px;background:${accent};flex-shrink:0;`;
  const title = document.createElement('span');
  title.textContent = spec.title;
  title.style.cssText = `font-size:12px;font-weight:500;color:${text};white-space:nowrap;overflow:hidden;text-overflow:ellipsis;`;
  header.appendChild(icon);
  header.appendChild(title);
  ghost.appendChild(header);

  const subline = document.createElement('div');
  subline.textContent = `${spec.nodeId}@${spec.version}`;
  subline.style.cssText = `margin-top:2px;font-size:9px;font-family:monospace;color:${textSecondary};white-space:nowrap;overflow:hidden;text-overflow:ellipsis;`;
  ghost.appendChild(subline);

  document.body.appendChild(ghost);
  event.dataTransfer.setDragImage(ghost, 90, 20);

  // The browser snapshots the drag image synchronously; safe to remove next frame.
  requestAnimationFrame(() => {
    ghost.remove();
  });
}

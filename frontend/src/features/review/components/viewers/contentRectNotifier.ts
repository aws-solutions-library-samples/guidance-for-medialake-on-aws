/**
 * Tiny listener set backing {@link AssetViewerHandle.subscribeContentRect}.
 *
 * Created once per viewer instance (in a ref) so the handle stays stable; the
 * viewer calls `notify()` from an effect whenever its content rect changes for
 * a reason the DOM cannot observe (CSS transform, media load, page render).
 */
export interface ContentRectNotifier {
  subscribe: (listener: () => void) => () => void;
  notify: () => void;
}

export function createContentRectNotifier(): ContentRectNotifier {
  const listeners = new Set<() => void>();
  return {
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    notify() {
      for (const listener of [...listeners]) listener();
    },
  };
}

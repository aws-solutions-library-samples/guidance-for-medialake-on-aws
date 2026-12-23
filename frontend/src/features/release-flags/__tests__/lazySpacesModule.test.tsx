/**
 * `lazySpacesModule` loads a module on first use, draws nothing until it is there, adds no
 * Suspense boundary, throws a failed load to the nearest error boundary, and tries again on the
 * next mount.
 */
import { Component, Suspense, type ReactNode } from 'react';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { lazySpacesModule } from '../lazySpacesModule';

class Boundary extends Component<{ children: ReactNode }, { error: string | null }> {
  state = { error: null as string | null };
  static getDerivedStateFromError(error: Error) {
    return { error: error.message };
  }
  render() {
    return this.state.error ? <p>error: {this.state.error}</p> : this.props.children;
  }
}

describe('lazySpacesModule', () => {
  it('does not load until used, then draws the module', async () => {
    const load = vi.fn(async () => ({ Screen: () => <p>loaded screen</p> }));
    const useScreen = lazySpacesModule(load);
    expect(load).not.toHaveBeenCalled();
    function Host() {
      const mod = useScreen();
      return mod ? <mod.Screen /> : <p>nothing yet</p>;
    }
    const view = render(<Host />);
    expect(screen.getByText('nothing yet')).toBeInTheDocument();
    expect(await screen.findByText('loaded screen')).toBeInTheDocument();
    view.unmount();
    // Later mounts draw at once and load nothing more.
    render(<Host />);
    expect(screen.getByText('loaded screen')).toBeInTheDocument();
    expect(load).toHaveBeenCalledTimes(1);
  });

  it('leaves a suspend inside the module to the boundary above it, as without the loader', async () => {
    const never = new Promise<never>(() => undefined);
    function Suspends(): ReactNode {
      throw never;
    }
    const useScreen = lazySpacesModule(async () => ({ Screen: Suspends }));
    function Host() {
      const mod = useScreen();
      return mod ? <mod.Screen /> : null;
    }
    render(
      <Suspense fallback={<p>outer fallback</p>}>
        <p>sibling</p>
        <Host />
      </Suspense>
    );
    expect(await screen.findByText('outer fallback')).toBeInTheDocument();
  });

  it('throws a failed load to the error boundary, and tries again on the next mount', async () => {
    const load = vi
      .fn<() => Promise<{ Screen: () => ReactNode }>>()
      .mockRejectedValueOnce(new Error('chunk failed'))
      .mockResolvedValueOnce({ Screen: () => <p>loaded screen</p> });
    const useScreen = lazySpacesModule(load);
    function Host() {
      const mod = useScreen();
      return mod ? <mod.Screen /> : null;
    }
    const error = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const view = render(
      <Boundary>
        <Host />
      </Boundary>
    );
    expect(await screen.findByText('error: chunk failed')).toBeInTheDocument();
    view.unmount();
    render(
      <Boundary>
        <Host />
      </Boundary>
    );
    expect(await screen.findByText('loaded screen')).toBeInTheDocument();
    expect(load).toHaveBeenCalledTimes(2);
    error.mockRestore();
  });
});

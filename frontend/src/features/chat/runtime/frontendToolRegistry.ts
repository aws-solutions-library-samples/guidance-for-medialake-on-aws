/**
 * Which frontend tools the current page offers, and who runs them.
 *
 * A page that can act for the agent (the pipeline canvas) registers handlers while it is
 * mounted; `FrontendTools` offers exactly those to the model on the next run. Kept in the
 * chat runtime so the chat never imports the canvas: the canvas imports this.
 */
import { create } from 'zustand';
import type { FrontendToolHandler, FrontendToolName } from './frontendTools';

interface FrontendToolRegistryState {
  handlers: Partial<Record<FrontendToolName, FrontendToolHandler>>;
  register: (handlers: Partial<Record<FrontendToolName, FrontendToolHandler>>) => () => void;
}

export const useFrontendToolRegistry = create<FrontendToolRegistryState>((set, get) => ({
  handlers: {},
  register: (handlers) => {
    set({ handlers: { ...get().handlers, ...handlers } });
    return () => {
      const next = { ...get().handlers };
      for (const [name, handler] of Object.entries(handlers)) {
        if (next[name as FrontendToolName] === handler) delete next[name as FrontendToolName];
      }
      set({ handlers: next });
    };
  },
}));

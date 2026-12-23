/**
 * Rendered by the Space route for a Space whose entry module exports `fullHeight = true`. While
 * mounted, the frame's area gives up its `main` role (the Space draws its own). A layout effect,
 * so no paint shows two `main` landmarks.
 */
import { useLayoutEffect } from 'react';
import { setFullHeightFrame } from '../frameRoom';

export function ClaimFullHeight() {
  useLayoutEffect(() => {
    setFullHeightFrame(true);
    return () => setFullHeightFrame(false);
  }, []);
  return null;
}

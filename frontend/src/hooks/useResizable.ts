import { useState, useEffect, useCallback, useRef } from 'react';

interface UseResizableOptions {
  initialWidth: number;
  minWidth?: number;
  maxWidth?: number;
  onWidthChange?: (width: number) => void;
  side?: 'left' | 'right';
}

interface UseResizableReturn {
  width: number;
  setWidth: (width: number) => void;
  isResizing: boolean;
  resizeHandleProps: {
    onMouseDown: (event: React.MouseEvent) => void;
    className: string;
    style?: React.CSSProperties;
  };
}

export function useResizable({
  initialWidth,
  minWidth = 50,
  maxWidth = 400,
  onWidthChange,
  side = 'left',
}: UseResizableOptions): UseResizableReturn {
  const [width, setWidth] = useState(initialWidth);
  const [isResizing, setIsResizing] = useState(false);
  const startXRef = useRef<number>(0);
  const startWidthRef = useRef<number>(initialWidth);

  // Handle mouse move during resize
  const handleMouseMove = useCallback(
    (event: MouseEvent) => {
      if (!isResizing) return;

      const deltaX = event.clientX - startXRef.current;
      let newWidth: number;

      if (side === 'left') {
        newWidth = startWidthRef.current + deltaX;
      } else {
        newWidth = startWidthRef.current - deltaX;
      }

      // Apply constraints
      newWidth = Math.max(minWidth, Math.min(maxWidth, newWidth));
      setWidth(newWidth);
      onWidthChange?.(newWidth);
    },
    [isResizing, minWidth, maxWidth, onWidthChange, side]
  );

  // Handle mouse up to end resize
  const handleMouseUp = useCallback(() => {
    setIsResizing(false);
    document.body.style.cursor = '';
    document.body.style.userSelect = '';
  }, []);

  // Handle mouse down to start resize
  const handleMouseDown = useCallback(
    (event: React.MouseEvent) => {
      event.preventDefault();
      event.stopPropagation();

      setIsResizing(true);
      startXRef.current = event.clientX;
      startWidthRef.current = width;

      document.body.style.cursor = 'col-resize';
      document.body.style.userSelect = 'none';
    },
    [width]
  );

  // Set up global event listeners
  useEffect(() => {
    if (isResizing) {
      document.addEventListener('mousemove', handleMouseMove);
      document.addEventListener('mouseup', handleMouseUp);

      return () => {
        document.removeEventListener('mousemove', handleMouseMove);
        document.removeEventListener('mouseup', handleMouseUp);
      };
    }
  }, [isResizing, handleMouseMove, handleMouseUp]);

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
    };
  }, []);

  const resizeHandleProps = {
    onMouseDown: handleMouseDown,
    className: `absolute top-0 ${side === 'left' ? 'right-0' : 'left-0'} w-1 h-full cursor-col-resize group hover:w-2 transition-all duration-200 z-30`,
    style: {
      background: isResizing
        ? 'linear-gradient(to bottom, rgba(59, 130, 246, 0.6), rgba(139, 92, 246, 0.6))'
        : 'transparent',
    },
  };

  return {
    width,
    setWidth,
    isResizing,
    resizeHandleProps,
  };
}

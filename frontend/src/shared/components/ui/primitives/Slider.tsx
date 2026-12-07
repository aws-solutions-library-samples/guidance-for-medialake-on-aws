/**
 * Slider — RAC wrapper with theme-aware Tailwind classes.
 *
 * Composes RAC's Slider + SliderTrack + SliderThumb + Label + SliderOutput
 * for a fully accessible range slider. Keyboard navigation (Arrow keys to
 * adjust value, Home/End for min/max) is handled by RAC automatically.
 *
 * Focus-visible ring appears only on keyboard navigation (not mouse click),
 * powered by RAC's built-in `isFocusVisible` render prop.
 */

import {
  Slider as RACSlider,
  SliderTrack as RACSliderTrack,
  SliderThumb as RACSliderThumb,
  SliderOutput as RACSliderOutput,
  Label,
  type SliderProps as RACSliderProps,
} from 'react-aria-components';
import { clsx } from 'clsx';

// Types

export interface SliderProps extends RACSliderProps {
  /** Optional label displayed above the slider. */
  label?: string;
}

// Class constants

const trackOuterClasses = clsx('relative w-full h-6 cursor-pointer');

const trackBarClasses = clsx(
  'absolute top-1/2 -translate-y-1/2 w-full h-1.5 rounded-full',
  'bg-[var(--surface-bg)] border border-[var(--surface-border)]'
);

const trackFillClasses = clsx(
  'absolute top-1/2 -translate-y-1/2 h-1.5 rounded-full',
  'bg-[var(--color-primary)]'
);

const thumbClasses = clsx(
  'h-5 w-5 rounded-full top-1/2',
  // Background-colored ring reads as a cutout against the track on every
  // theme — hardcoded white disappeared on light themes.
  'bg-[var(--color-primary)] border-2 border-[var(--color-background)]',
  'shadow-sm transition-transform duration-150',
  'cursor-grab active:cursor-grabbing'
);

// Slider

export function Slider({ label, className, ...props }: SliderProps) {
  return (
    <RACSlider
      {...props}
      className={(renderProps) =>
        clsx(
          'grid w-full gap-1',
          label ? 'grid-cols-[1fr_auto] grid-rows-[auto_auto]' : 'grid-cols-1',
          renderProps.isDisabled && 'opacity-50',
          typeof className === 'function' ? className(renderProps) : className
        )
      }
    >
      {() => (
        <>
          {label && <Label className="text-sm font-medium text-[var(--color-text)]">{label}</Label>}
          {label && (
            <RACSliderOutput className="text-sm tabular-nums text-[var(--color-text-secondary)]" />
          )}
          <RACSliderTrack
            className={(trackRenderProps) =>
              clsx(
                trackOuterClasses,
                label && 'col-span-2',
                trackRenderProps.isDisabled && 'cursor-not-allowed'
              )
            }
          >
            {({ state }) => (
              <>
                {/* Background track */}
                <div className={trackBarClasses} />
                {/* Filled portion */}
                <div
                  className={trackFillClasses}
                  style={{
                    width: `${state.getThumbPercent(0) * 100}%`,
                  }}
                />
                <RACSliderThumb
                  className={(thumbRenderProps) =>
                    clsx(
                      thumbClasses,
                      thumbRenderProps.isDragging && 'scale-110',
                      thumbRenderProps.isFocusVisible &&
                        'ring-2 ring-[var(--color-primary)] ring-offset-2 outline-none'
                    )
                  }
                />
              </>
            )}
          </RACSliderTrack>
        </>
      )}
    </RACSlider>
  );
}

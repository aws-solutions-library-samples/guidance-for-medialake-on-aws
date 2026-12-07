/**
 * Switch — RAC wrapper with theme-aware Tailwind classes.
 *
 * A custom toggle track + thumb built on React Aria Components.
 * Primary color when selected, surface border when not.
 *
 * Focus-visible ring appears only on keyboard navigation (not mouse click),
 * powered by RAC's built-in `isFocusVisible` render prop.
 */

import { Switch as RACSwitch, type SwitchProps as RACSwitchProps } from 'react-aria-components';
import { clsx } from 'clsx';

// Types

export type SwitchProps = RACSwitchProps;

// Note: unlike Checkbox, Switch needs NO mouse-activation repair. React Aria's own
// press path does toggle it on mouse input (verified in Chrome: one click → one
// onChange). Adding the Checkbox forwarder here made every mouse click fire onChange
// twice. Playwright's locator.click() fails its hit-test against the hidden input;
// drive it with page.mouse.click on the label instead.

// Switch

export function Switch({ children, className, ...props }: SwitchProps) {
  return (
    <RACSwitch
      {...props}
      className={(renderProps) =>
        clsx(
          'group inline-flex items-center gap-2 cursor-pointer',
          'text-sm text-[var(--color-text)]',
          renderProps.isDisabled && 'opacity-50 cursor-not-allowed',
          typeof className === 'function' ? className(renderProps) : className
        )
      }
    >
      {(renderProps) => (
        <>
          <span
            className={clsx(
              'relative inline-flex h-6 w-10 shrink-0 rounded-full border transition-colors duration-200',
              renderProps.isSelected
                ? 'bg-[var(--color-primary)] border-[var(--color-primary)]'
                : 'bg-[var(--surface-raised-bg)] border-[var(--surface-raised-border)]',
              renderProps.isFocusVisible &&
                'ring-2 ring-[var(--color-primary)] ring-offset-2 outline-none'
            )}
          >
            <span
              className={clsx(
                // Knob color follows the track state — hardcoded white was
                // invisible on light themes / light-primary fills.
                'inline-block h-5 w-5 rounded-full shadow-sm transition-transform duration-200',
                renderProps.isSelected
                  ? 'translate-x-4 bg-[var(--color-text-on-primary)]'
                  : 'translate-x-0 bg-[var(--color-text-secondary)]'
              )}
            />
          </span>
          {typeof children === 'function' ? children(renderProps) : children}
        </>
      )}
    </RACSwitch>
  );
}

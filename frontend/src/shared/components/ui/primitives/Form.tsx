/**
 * Form — RAC wrapper with theme-aware Tailwind classes.
 *
 * Thin wrapper around RAC Form providing accessible form validation
 * and submission handling. RAC Form automatically manages validation
 * messages and prevents submission when invalid.
 */

import { Form as RACForm, type FormProps as RACFormProps } from 'react-aria-components';
import { clsx } from 'clsx';

// Types

export type FormProps = RACFormProps;

// Form

export function Form({ className, ...props }: FormProps) {
  return <RACForm {...props} className={clsx('flex flex-col gap-4', className)} />;
}

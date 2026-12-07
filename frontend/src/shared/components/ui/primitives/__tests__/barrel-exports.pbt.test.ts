/**
 * Property-based test: Barrel file export validity.
 *
 * Verifies all named exports from the primitives barrel file are defined
 * and are callable (functions/components). Uses fast-check to randomly
 * sample exports and verify they are valid.
 *
 * For all named exports in the barrel file, each export
 * shall resolve to a defined, importable component (not undefined).
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import * as Primitives from '../index';

// Expected exports — every component and utility the barrel must provide

/** Exports that are plain functions (standard components). */
const EXPECTED_FUNCTION_EXPORTS_LIST = [
  // Interactive RAC wrappers
  'Button',
  'ButtonGroup',
  'Dialog',
  'Select',
  'SelectItem',
  'Tooltip',
  'Popover',
  'Menu',
  'MenuItem',
  'MenuSeparator',
  'Tabs',
  'TabList',
  'Tab',
  'TabPanel',
  'Switch',
  'Checkbox',
  'CheckboxGroup',
  'Radio',
  'RadioGroup',
  'Slider',
  'Accordion',
  'AccordionItem',
  'NumberField',
  'Stepper',
  'Input',
  'TextArea',
  'TextField',
  'Form',
  'ToggleButton',
  'ToggleButtonGroup',
  'Toolbar',
  'Meter',
  'ProgressBar',
  'Pagination',
  'ListBox',
  'ListBoxItem',
  'Toaster',
  // Non-interactive surface components (plain functions)
  'Badge',
  'Chip',
  'StatusChip',
  'FieldBox',
  'FieldBoxStack',
  'ClampedText',
  'StickyFooter',
  'Avatar',
  'Spinner',
  'Skeleton',
  'Separator',
  'Kbd',
  // Utility
  'toast',
] as const;

/**
 * Exports that are objects with callable $$typeof (forwardRef components
 * augmented with sub-components via Object.assign).
 */
const EXPECTED_OBJECT_EXPORTS = ['Surface'] as const;

/** All expected export names combined. */
const ALL_EXPECTED_EXPORTS = [
  ...EXPECTED_FUNCTION_EXPORTS_LIST,
  ...EXPECTED_OBJECT_EXPORTS,
] as const;

// Barrel file export validity

describe('Barrel file export validity', () => {
  /**
   * Every expected function export is defined and is a function.
   */
  it('all expected function exports are defined and callable', () => {
    for (const name of EXPECTED_FUNCTION_EXPORTS_LIST) {
      const exported = (Primitives as Record<string, unknown>)[name];
      expect(exported, `Export "${name}" should be defined`).toBeDefined();
      expect(typeof exported, `Export "${name}" should be a function`).toBe('function');
    }
  });

  /**
   * Object exports (forwardRef + sub-components) are defined and
   * are objects with a callable render method (React.forwardRef).
   */
  it('all expected object exports are defined and are valid React elements', () => {
    for (const name of EXPECTED_OBJECT_EXPORTS) {
      const exported = (Primitives as Record<string, unknown>)[name];
      expect(exported, `Export "${name}" should be defined`).toBeDefined();
      expect(typeof exported, `Export "${name}" should be an object`).toBe('object');
      // forwardRef components have $$typeof and a render function
      expect(
        (exported as Record<string, unknown>)['$$typeof'],
        `Export "${name}" should have $$typeof (React element)`
      ).toBeDefined();
    }
  });

  /**
   * For a randomly selected export from the barrel, it is defined
   * and is either a function or a valid React object.
   */
  it('randomly sampled exports are all valid', () => {
    const exportNameArb = fc.constantFrom(...ALL_EXPECTED_EXPORTS);

    fc.assert(
      fc.property(exportNameArb, (name) => {
        const exported = (Primitives as Record<string, unknown>)[name];
        expect(exported).toBeDefined();
        expect(exported).not.toBeNull();
        // Must be either a function or an object (forwardRef)
        const t = typeof exported;
        expect(t === 'function' || t === 'object').toBe(true);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * No expected export resolves to undefined — the barrel has no
   * broken re-exports.
   */
  it('no expected export is undefined', () => {
    fc.assert(
      fc.property(fc.constantFrom(...ALL_EXPECTED_EXPORTS), (name) => {
        const exported = (Primitives as Record<string, unknown>)[name];
        return exported !== undefined && exported !== null;
      }),
      { numRuns: 100 }
    );
  });
});

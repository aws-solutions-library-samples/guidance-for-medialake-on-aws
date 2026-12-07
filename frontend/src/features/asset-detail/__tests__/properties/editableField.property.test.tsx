/**
 * EditableField Property Tests
 *
 * Property-based tests for metadata field validation and revert behavior.
 *
 * Metadata Field Validation and Revert
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import * as fc from 'fast-check';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';
import { EditableField } from '../../components/panels/EditableField';

describe('EditableField Property Tests', () => {
  /**
   * Metadata Field Validation and Revert
   *
   * For any edited field that fails validation, the field SHALL revert to
   * its previous value and display an error message.
   */
  describe('Metadata Field Validation and Revert', () => {
    afterEach(() => {
      cleanup();
    });

    // Generate simple alphanumeric strings
    const safeStringArb = fc
      .string({ minLength: 3, maxLength: 15 })
      .map((s) => s.replace(/[^a-zA-Z0-9]/g, 'x') || 'test');

    it('should display error when validation fails', async () => {
      await fc.assert(
        fc.asyncProperty(
          safeStringArb,
          safeStringArb,
          safeStringArb,
          async (originalValue, invalidValue, errorMessage) => {
            // Ensure values are different
            fc.pre(originalValue !== invalidValue);

            cleanup();

            const onSave = vi.fn();
            const validate = vi.fn().mockReturnValue(errorMessage);

            render(
              <EditableField
                label="Test Field"
                value={originalValue}
                isEditable={true}
                onSave={onSave}
                validate={validate}
              />
            );

            // Click to enter edit mode
            const editButton = screen.getByRole('button', { name: /edit/i });
            fireEvent.click(editButton);

            // Type invalid value
            const input = screen.getByRole('textbox');
            fireEvent.change(input, { target: { value: invalidValue } });

            // Try to save
            const saveButton = screen.getByRole('button', { name: /save/i });
            fireEvent.click(saveButton);

            // Validation should have been called
            expect(validate).toHaveBeenCalledWith(invalidValue);

            // Error message should be displayed
            expect(screen.getByText(errorMessage)).toBeInTheDocument();

            // onSave should NOT have been called
            expect(onSave).not.toHaveBeenCalled();
          }
        ),
        { numRuns: 100 }
      );
    }, 30000);

    it('should save successfully when validation passes', async () => {
      await fc.assert(
        fc.asyncProperty(safeStringArb, safeStringArb, async (originalValue, newValue) => {
          // Ensure values are different
          fc.pre(originalValue !== newValue);

          cleanup();

          const onSave = vi.fn().mockResolvedValue(undefined);
          const validate = vi.fn().mockReturnValue(null); // No error

          render(
            <EditableField
              label="Test Field"
              value={originalValue}
              isEditable={true}
              onSave={onSave}
              validate={validate}
            />
          );

          // Click to enter edit mode
          const editButton = screen.getByRole('button', { name: /edit/i });
          fireEvent.click(editButton);

          // Type new value
          const input = screen.getByRole('textbox');
          fireEvent.change(input, { target: { value: newValue } });

          // Save
          const saveButton = screen.getByRole('button', { name: /save/i });
          fireEvent.click(saveButton);

          // Validation should have been called
          expect(validate).toHaveBeenCalledWith(newValue);

          // onSave should have been called with new value
          await waitFor(() => {
            expect(onSave).toHaveBeenCalledWith(newValue);
          });
        }),
        { numRuns: 100 }
      );
    }, 30000);

    it('should display error when save fails', async () => {
      await fc.assert(
        fc.asyncProperty(safeStringArb, safeStringArb, async (originalValue, newValue) => {
          // Ensure values are different
          fc.pre(originalValue !== newValue);

          cleanup();

          const saveError = new Error('Save failed');
          const onSave = vi.fn().mockRejectedValue(saveError);

          render(
            <EditableField
              label="Test Field"
              value={originalValue}
              isEditable={true}
              onSave={onSave}
            />
          );

          // Click to enter edit mode
          const editButton = screen.getByRole('button', { name: /edit/i });
          fireEvent.click(editButton);

          // Type new value
          const input = screen.getByRole('textbox');
          fireEvent.change(input, { target: { value: newValue } });

          // Try to save
          const saveButton = screen.getByRole('button', { name: /save/i });
          fireEvent.click(saveButton);

          // Wait for error to be displayed
          await waitFor(() => {
            expect(screen.getByText('Save failed')).toBeInTheDocument();
          });
        }),
        { numRuns: 100 }
      );
    }, 30000);

    it('should not call onSave when value unchanged', async () => {
      await fc.assert(
        fc.asyncProperty(safeStringArb, async (value) => {
          cleanup();

          const onSave = vi.fn();

          render(
            <EditableField label="Test Field" value={value} isEditable={true} onSave={onSave} />
          );

          // Click to enter edit mode
          const editButton = screen.getByRole('button', { name: /edit/i });
          fireEvent.click(editButton);

          // Don't change the value, just save
          const saveButton = screen.getByRole('button', { name: /save/i });
          fireEvent.click(saveButton);

          // onSave should NOT have been called since value didn't change
          expect(onSave).not.toHaveBeenCalled();
        }),
        { numRuns: 100 }
      );
    }, 30000);

    it('should cancel edit on Escape key', async () => {
      await fc.assert(
        fc.asyncProperty(safeStringArb, safeStringArb, async (originalValue, newValue) => {
          fc.pre(originalValue !== newValue);

          cleanup();

          const onSave = vi.fn();

          render(
            <EditableField
              label="Test Field"
              value={originalValue}
              isEditable={true}
              onSave={onSave}
            />
          );

          // Click to enter edit mode
          const editButton = screen.getByRole('button', { name: /edit/i });
          fireEvent.click(editButton);

          // Type new value
          const input = screen.getByRole('textbox');
          fireEvent.change(input, { target: { value: newValue } });

          // Press Escape to cancel
          fireEvent.keyDown(input, { key: 'Escape' });

          // Should exit edit mode without saving
          expect(onSave).not.toHaveBeenCalled();

          // Should show original value (after edit mode exits)
          await waitFor(() => {
            expect(screen.getByText(originalValue)).toBeInTheDocument();
          });
        }),
        { numRuns: 100 }
      );
    }, 30000);
  });
});

/**
 * Unit Tests for WidgetHeader Component
 */

import '@testing-library/jest-dom';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { Heart } from 'lucide-react';
import { WidgetHeader } from '../components/WidgetHeader';

// No provider wrapper needed for RAC primitives
const renderWithProvider = (ui: React.ReactElement) => {
  return render(ui);
};

describe('WidgetHeader', () => {
  const defaultProps = {
    title: 'Test Widget',
    icon: <Heart className="w-5 h-5" />,
  };

  it('renders title and icon', () => {
    renderWithProvider(<WidgetHeader {...defaultProps} />);

    expect(screen.getByText('Test Widget')).toBeInTheDocument();
  });

  it('renders refresh button when onRefresh is provided', () => {
    const onRefresh = vi.fn();
    renderWithProvider(<WidgetHeader {...defaultProps} onRefresh={onRefresh} />);

    const refreshButton = screen.getByLabelText('Refresh widget');
    expect(refreshButton).toBeInTheDocument();
  });

  it('calls onRefresh when refresh button is clicked', () => {
    const onRefresh = vi.fn();
    renderWithProvider(<WidgetHeader {...defaultProps} onRefresh={onRefresh} />);

    const refreshButton = screen.getByLabelText('Refresh widget');
    fireEvent.click(refreshButton);

    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it('renders expand button when onExpand is provided', () => {
    const onExpand = vi.fn();
    renderWithProvider(<WidgetHeader {...defaultProps} onExpand={onExpand} />);

    const expandButton = screen.getByLabelText('Expand widget');
    expect(expandButton).toBeInTheDocument();
  });

  it('calls onExpand when expand button is clicked', () => {
    const onExpand = vi.fn();
    renderWithProvider(<WidgetHeader {...defaultProps} onExpand={onExpand} />);

    const expandButton = screen.getByLabelText('Expand widget');
    fireEvent.click(expandButton);

    expect(onExpand).toHaveBeenCalledTimes(1);
  });

  it('renders remove button when onRemove is provided', () => {
    const onRemove = vi.fn();
    renderWithProvider(<WidgetHeader {...defaultProps} onRemove={onRemove} />);

    const removeButton = screen.getByLabelText('Remove widget');
    expect(removeButton).toBeInTheDocument();
  });

  it('calls onRemove when remove button is clicked', () => {
    const onRemove = vi.fn();
    renderWithProvider(<WidgetHeader {...defaultProps} onRemove={onRemove} />);

    const removeButton = screen.getByLabelText('Remove widget');
    fireEvent.click(removeButton);

    expect(onRemove).toHaveBeenCalledTimes(1);
  });

  it('shows loading spinner when isLoading is true', () => {
    renderWithProvider(<WidgetHeader {...defaultProps} isLoading={true} />);

    // Spinner uses role="status" (CSS-only spinner component)
    const spinner = document.querySelector('[role="status"]');
    expect(spinner).toBeInTheDocument();
  });

  it('disables refresh button when isLoading is true', () => {
    const onRefresh = vi.fn();
    renderWithProvider(<WidgetHeader {...defaultProps} onRefresh={onRefresh} isLoading={true} />);

    const refreshButton = screen.getByLabelText('Refresh widget');
    expect(refreshButton).toBeDisabled();
  });

  it('does not render action buttons when handlers are not provided', () => {
    renderWithProvider(<WidgetHeader {...defaultProps} />);

    expect(screen.queryByLabelText('Refresh widget')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Expand widget')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Remove widget')).not.toBeInTheDocument();
  });

  it('applies cursor-move class when isDraggable is true (default)', () => {
    const { container } = renderWithProvider(<WidgetHeader {...defaultProps} />);

    // isDraggable defaults to true, so cursor-move should be applied
    // Look for the div with the flex class that contains the header content
    const header = container.querySelector('.flex.items-center.justify-between');
    expect(header).toBeInTheDocument();
    expect(header?.classList.contains('cursor-move')).toBe(true);
  });

  it('does not apply cursor-move class when isDraggable is false', () => {
    const { container } = renderWithProvider(
      <WidgetHeader {...defaultProps} isDraggable={false} />
    );

    const header = container.querySelector('.flex.items-center.justify-between');
    expect(header).toBeInTheDocument();
    expect(header?.classList.contains('cursor-move')).toBe(false);
  });
});

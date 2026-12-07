/**
 * Unit Tests for WidgetContainer Component
 */

import '@testing-library/jest-dom';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { Heart } from 'lucide-react';
import { WidgetContainer } from '../components/WidgetContainer';

// No provider wrapper needed for RAC primitives
const renderWithProvider = (ui: React.ReactElement) => {
  return render(ui);
};

describe('WidgetContainer', () => {
  const defaultProps = {
    widgetId: 'test-widget-1',
    title: 'Test Widget',
    icon: <Heart className="w-5 h-5" />,
    children: <div data-testid="widget-content">Widget Content</div>,
  };

  it('renders widget with title and content', () => {
    renderWithProvider(<WidgetContainer {...defaultProps} />);

    expect(screen.getByText('Test Widget')).toBeInTheDocument();
    expect(screen.getByTestId('widget-content')).toBeInTheDocument();
  });

  it('sets data-widget-id attribute', () => {
    const { container } = renderWithProvider(<WidgetContainer {...defaultProps} />);

    const card = container.querySelector('[data-widget-id="test-widget-1"]');
    expect(card).toBeInTheDocument();
  });

  it('renders action buttons when handlers are provided', () => {
    const onExpand = vi.fn();
    const onRefresh = vi.fn();
    const onRemove = vi.fn();

    renderWithProvider(
      <WidgetContainer
        {...defaultProps}
        onExpand={onExpand}
        onRefresh={onRefresh}
        onRemove={onRemove}
      />
    );

    expect(screen.getByLabelText('Expand widget')).toBeInTheDocument();
    expect(screen.getByLabelText('Refresh widget')).toBeInTheDocument();
    expect(screen.getByLabelText('Remove widget')).toBeInTheDocument();
  });

  it('calls onExpand when expand button is clicked', () => {
    const onExpand = vi.fn();
    renderWithProvider(<WidgetContainer {...defaultProps} onExpand={onExpand} />);

    const expandButton = screen.getByLabelText('Expand widget');
    fireEvent.click(expandButton);

    expect(onExpand).toHaveBeenCalledTimes(1);
  });

  it('calls onRefresh when refresh button is clicked', () => {
    const onRefresh = vi.fn();
    renderWithProvider(<WidgetContainer {...defaultProps} onRefresh={onRefresh} />);

    const refreshButton = screen.getByLabelText('Refresh widget');
    fireEvent.click(refreshButton);

    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it('calls onRemove when remove button is clicked', () => {
    const onRemove = vi.fn();
    renderWithProvider(<WidgetContainer {...defaultProps} onRemove={onRemove} />);

    const removeButton = screen.getByLabelText('Remove widget');
    fireEvent.click(removeButton);

    expect(onRemove).toHaveBeenCalledTimes(1);
  });

  it('shows loading state in header', () => {
    renderWithProvider(<WidgetContainer {...defaultProps} isLoading={true} />);

    // Spinner uses animate-spin class (CSS-only spinner)
    const spinner = document.querySelector('[role="status"]');
    expect(spinner).toBeInTheDocument();
  });

  it('applies surface styling', () => {
    const { container } = renderWithProvider(<WidgetContainer {...defaultProps} />);

    const card = container.querySelector('[data-widget-id]');
    expect(card).toHaveClass('surface-backdrop');
  });

  it('applies custom className', () => {
    const { container } = renderWithProvider(
      <WidgetContainer {...defaultProps} className="custom-class" />
    );

    const card = container.querySelector('[data-widget-id]');
    expect(card).toHaveClass('custom-class');
  });

  it('renders children in card body', () => {
    renderWithProvider(
      <WidgetContainer {...defaultProps}>
        <div data-testid="custom-content">Custom Content</div>
      </WidgetContainer>
    );

    expect(screen.getByTestId('custom-content')).toBeInTheDocument();
  });
});

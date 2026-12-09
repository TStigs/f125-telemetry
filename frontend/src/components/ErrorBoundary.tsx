import { Component, type ErrorInfo, type ReactNode } from 'react';

interface ErrorBoundaryProps {
  resetKey: string;
  children: ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
  message: string;
  lastResetKey: string;
}

export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, message: '', lastResetKey: props.resetKey };
  }

  static getDerivedStateFromError(error: Error): Partial<ErrorBoundaryState> {
    return {
      hasError: true,
      message: error?.message || 'Unexpected rendering error.',
    };
  }

  static getDerivedStateFromProps(
    props: ErrorBoundaryProps,
    state: ErrorBoundaryState,
  ): ErrorBoundaryState | null {
    if (props.resetKey !== state.lastResetKey) {
      return { hasError: false, message: '', lastResetKey: props.resetKey };
    }
    return null;
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error('UI ErrorBoundary caught error:', error, info.componentStack);
  }

  render(): ReactNode {
    if (this.state.hasError) {
      return (
        <div className="empty-state-panel error-boundary-panel" role="alert">
          <h2>Something went wrong rendering this view</h2>
          <p>{this.state.message}</p>
          <div className="error-boundary-actions">
            <button
              type="button"
              className="btn-primary-link"
              onClick={() => this.setState({ hasError: false, message: '' })}
            >
              Retry View
            </button>
            <a
              href="#/sessions"
              className="btn-secondary-link"
              onClick={() => this.setState({ hasError: false, message: '' })}
            >
              Back to Sessions
            </a>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

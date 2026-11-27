import { Component, type ReactNode } from "react";
import { EmptyState } from "../ui/empty-state";

/** Contains rendering failures to the page area so navigation stays usable. */
export class ErrorBoundary extends Component<{ children: ReactNode; resetKey?: string }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  componentDidUpdate(prev: { resetKey?: string }) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) this.setState({ error: null });
  }
  render() {
    if (this.state.error) {
      return (
        <EmptyState variant="error" title="This page could not be displayed"
          action={<button className="text-xs font-medium text-accent hover:underline" onClick={() => window.location.reload()}>Reload</button>}>
          An unexpected error occurred while rendering. No data has been changed. ({this.state.error.message})
        </EmptyState>
      );
    }
    return this.props.children;
  }
}

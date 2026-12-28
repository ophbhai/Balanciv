import React from "react";

export interface PanelErrorBoundaryProps {
  panelName: string;
  children: React.ReactNode;
}

interface PanelErrorBoundaryState {
  hasError: boolean;
  incidentId: string;
}

/**
 * Reusable Obsidian Liquid-Glass error boundary keeping sibling panels alive
 * when a single panel throws (never displays raw stack traces to the user).
 */
export class PanelErrorBoundary extends React.Component<
  PanelErrorBoundaryProps,
  PanelErrorBoundaryState
> {
  constructor(props: PanelErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, incidentId: "" };
  }

  static getDerivedStateFromError(): PanelErrorBoundaryState {
    const id = `ui_${Date.now().toString(36)}`;
    return { hasError: true, incidentId: id };
  }

  override componentDidCatch(): void {
    // Error details intentionally suppressed from UI; local incident ID shown instead.
  }

  private handleReset = (): void => {
    this.setState({ hasError: false, incidentId: "" });
  };

  override render(): React.ReactNode {
    if (this.state.hasError) {
      return (
        <div
          role="alert"
          style={{
            padding: 16,
            borderRadius: 14,
            border: "1px solid rgba(255,255,255,0.14)",
            background: "linear-gradient(165deg, rgba(16,16,16,0.96), rgba(6,6,6,0.98))",
            color: "#f5f5f5",
            fontSize: 13,
          }}
        >
          <strong>{this.props.panelName} paused safely</strong>
          <div style={{ marginTop: 6, opacity: 0.78 }}>
            Your financial records were preserved. Incident reference: {this.state.incidentId}
          </div>
          <button
            type="button"
            onClick={this.handleReset}
            style={{
              marginTop: 10,
              padding: "6px 12px",
              borderRadius: 10,
              border: "1px solid rgba(255,255,255,0.18)",
              background: "rgba(255,255,255,0.08)",
              color: "#f5f5f5",
              cursor: "pointer",
            }}
          >
            Retry panel
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

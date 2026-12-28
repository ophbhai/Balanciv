import React from "react";
import { motion } from "framer-motion";
import { TAP_SCALE } from "../motion";

export interface OcrPanelErrorBoundaryState {
  hasError: boolean;
  message: string;
}

export class OcrErrorBoundary extends React.Component<
  { panelName: string; children: React.ReactNode },
  OcrPanelErrorBoundaryState
> {
  constructor(props: { panelName: string; children: React.ReactNode }) {
    super(props);
    this.state = { hasError: false, message: "" };
  }

  static getDerivedStateFromError(error: Error): OcrPanelErrorBoundaryState {
    return { hasError: true, message: error.message };
  }

  override render(): React.ReactNode {
    if (this.state.hasError) {
      return (
        <div
          style={{
            padding: 14,
            borderRadius: 12,
            border: "1px solid rgba(251,113,133,0.4)",
            background: "rgba(251,113,133,0.08)",
            color: "#f5f5f5",
            fontSize: 13,
          }}
        >
          <strong>{this.props.panelName} encountered an error.</strong>
          <div style={{ marginTop: 4, opacity: 0.8 }}>{this.state.message}</div>
        </div>
      );
    }
    return this.props.children;
  }
}

export interface OcrJobProgressPanelProps {
  jobId: string;
  jobState: string;
  pages: Record<string, string>;
  v2Count: number;
  v1Count: number;
  v0Count: number;
  mCount: number;
  tesseractAvailable: boolean;
  onPause?: () => void;
  onResume?: () => void;
  onCancel?: () => void;
  onApprove?: () => void;
}

export const OcrJobProgressPanel: React.FC<OcrJobProgressPanelProps> = ({
  jobId,
  jobState,
  pages,
  v2Count,
  v1Count,
  v0Count,
  mCount,
  tesseractAvailable,
  onPause,
  onResume,
  onCancel,
  onApprove,
}) => {
  const pausedLowMem = jobState === "PAUSED_LOW_MEMORY";
  const approveBlocked = v0Count > 0;

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 10,
        padding: 14,
        borderRadius: 14,
        border: "1px solid rgba(255,255,255,0.14)",
        background: "linear-gradient(165deg, rgba(16,16,16,0.96), rgba(6,6,6,0.98))",
        color: "#f5f5f5",
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <strong style={{ fontSize: 13 }}>OCR Job {jobId}</strong>
          <span
            style={{
              padding: "2px 8px",
              borderRadius: 999,
              fontSize: 11,
              border: "1px solid rgba(255,255,255,0.22)",
              background: "rgba(255,255,255,0.06)",
            }}
          >
            {jobState}
          </span>
        </div>
        <div style={{ display: "flex", gap: 6 }}>
          {onPause && (
            <motion.button
              type="button"
              whileTap={TAP_SCALE}
              onClick={onPause}
              style={{
                padding: "4px 10px",
                borderRadius: 8,
                border: "1px solid rgba(255,255,255,0.16)",
                background: "rgba(255,255,255,0.06)",
                color: "#fff",
                fontSize: 12,
              }}
            >
              Pause
            </motion.button>
          )}
          {onResume && (
            <motion.button
              type="button"
              whileTap={TAP_SCALE}
              onClick={onResume}
              style={{
                padding: "4px 10px",
                borderRadius: 8,
                border: "1px solid rgba(255,255,255,0.16)",
                background: "rgba(255,255,255,0.06)",
                color: "#fff",
                fontSize: 12,
              }}
            >
              Resume
            </motion.button>
          )}
          {onCancel && (
            <motion.button
              type="button"
              whileTap={TAP_SCALE}
              onClick={onCancel}
              style={{
                padding: "4px 10px",
                borderRadius: 8,
                border: "1px solid rgba(251,113,133,0.35)",
                background: "rgba(251,113,133,0.08)",
                color: "#fecdd3",
                fontSize: 12,
              }}
            >
              Cancel
            </motion.button>
          )}
        </div>
      </div>

      {pausedLowMem && (
        <div
          style={{
            padding: "8px 10px",
            borderRadius: 10,
            border: "1px solid rgba(245,158,11,0.45)",
            background: "rgba(245,158,11,0.1)",
            fontSize: 12,
          }}
        >
          Your computer is low on memory. Close some apps or continue later. Nothing was lost.
        </div>
      )}

      {!tesseractAvailable && (
        <div
          style={{
            padding: "8px 10px",
            borderRadius: 10,
            border: "1px solid rgba(255,255,255,0.16)",
            background: "rgba(255,255,255,0.05)",
            fontSize: 12,
          }}
        >
          Second-opinion engine unavailable: {v0Count} more cells need review
        </div>
      )}

      <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
        {Object.entries(pages).map(([pageNo, pageState]) => (
          <span
            key={pageNo}
            style={{
              padding: "2px 8px",
              borderRadius: 999,
              fontSize: 11,
              border: "1px solid rgba(255,255,255,0.16)",
              background: "rgba(255,255,255,0.04)",
            }}
          >
            P{pageNo}: {pageState}
          </span>
        ))}
      </div>

      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <div style={{ display: "flex", gap: 10, fontSize: 12, color: "rgba(255,255,255,0.8)" }}>
          <span>V2: {v2Count}</span>
          <span>V1: {v1Count}</span>
          <span>V0: {v0Count}</span>
          <span>M: {mCount}</span>
        </div>
        {onApprove && (
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            {approveBlocked && (
              <span style={{ fontSize: 11, color: "rgba(251,113,133,0.9)" }}>
                Resolve {v0Count} V0 cell(s) before approving
              </span>
            )}
            <motion.button
              type="button"
              disabled={approveBlocked}
              whileTap={TAP_SCALE}
              onClick={onApprove}
              style={{
                padding: "6px 14px",
                borderRadius: 10,
                border: "1px solid rgba(255,255,255,0.22)",
                background: approveBlocked ? "rgba(255,255,255,0.04)" : "rgba(255,255,255,0.14)",
                color: approveBlocked ? "rgba(255,255,255,0.4)" : "#fff",
                fontSize: 12,
              }}
            >
              Approve
            </motion.button>
          </div>
        )}
      </div>
    </div>
  );
};

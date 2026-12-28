import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { motion } from "framer-motion";
import { MICRO_TRANSITION, TAP_SCALE } from "../motion";

export interface OcrFlagItem {
  id: string;
  scope: "JOB" | "PAGE" | "TABLE" | "CELL" | "CONSTRAINT";
  target_id: string;
  code: string;
  severity: "ERROR" | "WARNING" | "INFO";
  detail: Record<string, unknown>;
  created_at: string;
  state: "OPEN" | "RESOLVED" | "WAIVED";
  resolved_by: string | null;
}

export interface OcrCellCandidateItem {
  engine: string;
  text: string;
  confidence: number;
}

export interface OcrCellItem {
  cell_id: string;
  row: number;
  col: number;
  bbox: [number, number, number, number] | null;
  text_top1: string | null;
  conf_top1: number | null;
  candidates: OcrCellCandidateItem[];
  verification_level: "V0" | "V1" | "V2" | "V3" | "M";
  final_text: string | null;
  final_source: string | null;
}

export interface OcrConstraintDelta {
  constraint_id: string;
  kind: string;
  computed_minor: number;
  printed_minor: number;
  delta_minor: number;
  tolerance_minor: number;
  hypothesis: boolean;
  satisfied: boolean;
}

export interface OcrTableItem {
  table_id: string;
  page_no: number;
  bbox: [number, number, number, number] | null;
  structure_confidence: number | null;
  round: number;
  version: number;
  cells: OcrCellItem[];
  constraints: OcrConstraintDelta[];
}

export interface PendingMakerCheckerItem {
  entry_id: string;
  flag_id: string;
  table_id: string | null;
  cell_id: string | null;
  value_text: string;
  maker: string;
  ts: string;
}

export interface OcrWorkbenchPayload {
  job_id: string;
  document_id: string;
  state: string;
  profile: string;
  priority: string;
  flags: OcrFlagItem[];
  tables: OcrTableItem[];
  pending_maker_checker: PendingMakerCheckerItem[];
}

export interface OcrReviewWorkbenchProps {
  jobId: string;
  pageNo: number;
  currentUser: string;
  apiBaseUrl?: string;
  onClose?: () => void;
}

function formatPaise(minor: number): string {
  const neg = minor < 0;
  const abs = Math.abs(minor);
  const rupees = Math.floor(abs / 100);
  const paise = String(abs % 100).padStart(2, "0");
  return `${neg ? "-" : ""}${rupees.toLocaleString("en-IN")}.${paise}`;
}

export const OcrReviewWorkbench: React.FC<OcrReviewWorkbenchProps> = ({
  jobId,
  pageNo,
  currentUser,
  apiBaseUrl = "",
  onClose,
}) => {
  const [workbench, setWorkbench] = useState<OcrWorkbenchPayload | null>(null);
  const [selectedFlagIdx, setSelectedFlagIdx] = useState<number>(0);
  const [inputValue, setInputValue] = useState<string>("");
  const [undoStack, setUndoStack] = useState<string[]>([]);
  const [pasteGrid, setPasteGrid] = useState<string>("");
  const [zoom, setZoom] = useState<number>(1);
  const [liveDeltas, setLiveDeltas] = useState<OcrConstraintDelta[]>([]);
  const [confirmUser, setConfirmUser] = useState<string>("");
  const [retypeValue, setRetypeValue] = useState<string>("");
  const [statusMessage, setStatusMessage] = useState<string>("");
  const [errorMessage, setErrorMessage] = useState<string>("");
  const [busy, setBusy] = useState<boolean>(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const loadWorkbench = useCallback(async () => {
    try {
      const resp = await fetch(`${apiBaseUrl}/api/ocr/jobs/${encodeURIComponent(jobId)}/workbench`);
      if (!resp.ok) {
        setErrorMessage(`Could not load OCR workbench (${resp.status}).`);
        return;
      }
      const data = (await resp.json()) as OcrWorkbenchPayload;
      setWorkbench(data);
      const firstTable = data.tables.find((t) => t.page_no === pageNo) ?? data.tables[0];
      if (firstTable) {
        setLiveDeltas(firstTable.constraints);
      }
    } catch (err: unknown) {
      setErrorMessage(err instanceof Error ? err.message : "Failed to load OCR workbench.");
    }
  }, [apiBaseUrl, jobId, pageNo]);

  useEffect(() => {
    void loadWorkbench();
  }, [loadWorkbench]);

  const openFlags = useMemo(
    () => (workbench ? workbench.flags.filter((f) => f.state === "OPEN") : []),
    [workbench]
  );
  const activeFlag = openFlags[selectedFlagIdx] ?? null;
  const activeTable = useMemo(() => {
    if (!workbench) return null;
    return workbench.tables.find((t) => t.page_no === pageNo) ?? workbench.tables[0] ?? null;
  }, [workbench, pageNo]);

  const activeCell = useMemo(() => {
    if (!activeTable || !activeFlag) return null;
    const targetCellId =
      typeof activeFlag.detail.cell_id === "string"
        ? activeFlag.detail.cell_id
        : activeFlag.target_id;
    return activeTable.cells.find((c) => c.cell_id === targetCellId) ?? null;
  }, [activeTable, activeFlag]);

  // Live arithmetic preview as user types.
  useEffect(() => {
    if (!activeTable || !activeCell || !inputValue.trim()) return;
    const timer = window.setTimeout(() => {
      void (async () => {
        try {
          const resp = await fetch(
            `${apiBaseUrl}/api/ocr/tables/${encodeURIComponent(activeTable.table_id)}/live-delta`,
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ overrides: { [activeCell.cell_id]: inputValue } }),
            }
          );
          if (resp.ok) {
            const data = (await resp.json()) as { constraints: OcrConstraintDelta[] };
            setLiveDeltas(data.constraints);
          }
        } catch {
          // Non-blocking preview error.
        }
      })();
    }, 180);
    return () => window.clearTimeout(timer);
  }, [apiBaseUrl, activeTable, activeCell, inputValue]);

  const applyValue = useCallback(
    async (valueText: string) => {
      if (!activeFlag) return;
      setBusy(true);
      setErrorMessage("");
      setStatusMessage("");
      try {
        const resp = await fetch(
          `${apiBaseUrl}/api/ocr/flags/${encodeURIComponent(activeFlag.id)}/manual`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ value_text: valueText, user: currentUser }),
          }
        );
        if (!resp.ok) {
          setErrorMessage(`Could not save manual entry (${resp.status}).`);
          return;
        }
        setUndoStack((prev) => [...prev.slice(-19), inputValue]);
        setStatusMessage("Manual entry recorded.");
        setInputValue("");
        await loadWorkbench();
        setSelectedFlagIdx((idx) => (idx + 1 < openFlags.length ? idx : 0));
        inputRef.current?.focus();
      } catch (err: unknown) {
        setErrorMessage(err instanceof Error ? err.message : "Failed to save manual entry.");
      } finally {
        setBusy(false);
      }
    },
    [activeFlag, apiBaseUrl, currentUser, inputValue, loadWorkbench, openFlags.length]
  );

  const handleSavePastedGrid = async () => {
    const parsedRows = pasteGrid
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean)
      .map((line) => line.split(/\t|,/).map((cell) => cell.trim()));
    if (parsedRows.length === 0) {
      setErrorMessage("Paste at least one row from Excel (tab or comma separated).");
      return;
    }
    setBusy(true);
    setErrorMessage("");
    try {
      const resp = await fetch(
        `${apiBaseUrl}/api/ocr/jobs/${encodeURIComponent(jobId)}/pages/${pageNo}/manual-table`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ rows: parsedRows, user: currentUser }),
        }
      );
      if (!resp.ok) {
        setErrorMessage(`Could not save manual table (${resp.status}).`);
        return;
      }
      setPasteGrid("");
      setStatusMessage("Manual grid saved and arithmetic constraints evaluated.");
      await loadWorkbench();
    } catch (err: unknown) {
      setErrorMessage(err instanceof Error ? err.message : "Failed to save manual grid.");
    } finally {
      setBusy(false);
    }
  };

  const handleConfirmEntry = async (entry: PendingMakerCheckerItem) => {
    setBusy(true);
    setErrorMessage("");
    try {
      const confirmer = confirmUser.trim() || currentUser;
      const sameUser = confirmer === entry.maker;
      const resp = await fetch(
        `${apiBaseUrl}/api/ocr/manual-entries/${encodeURIComponent(entry.entry_id)}/confirm`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            confirmer,
            single_user_blind_retype: sameUser,
            retyped_value: sameUser ? retypeValue : undefined,
          }),
        }
      );
      if (!resp.ok) {
        const body = (await resp.json().catch(() => null)) as {
          error?: { message?: string };
        } | null;
        setErrorMessage(body?.error?.message ?? `Confirmation rejected (${resp.status}).`);
        return;
      }
      setRetypeValue("");
      setStatusMessage("Material manual entry confirmed.");
      await loadWorkbench();
    } catch (err: unknown) {
      setErrorMessage(err instanceof Error ? err.message : "Confirmation failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter" && activeFlag && inputValue.trim()) {
      event.preventDefault();
      void applyValue(inputValue);
      return;
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
      event.preventDefault();
      const prev = undoStack[undoStack.length - 1];
      if (prev !== undefined) {
        setUndoStack((s) => s.slice(0, -1));
        setInputValue(prev);
      }
      return;
    }
    if (event.altKey && event.key.toLowerCase() === "n") {
      event.preventDefault();
      setInputValue("NIL");
      return;
    }
    if (event.altKey && event.key.toLowerCase() === "f") {
      event.preventDefault();
      setStatusMessage("Marked current flag for source-error review.");
    }
  };

  const badgeStyle = (level: string): React.CSSProperties => {
    const border =
      level === "V3"
        ? "rgba(255,255,255,0.45)"
        : level === "M"
          ? "rgba(245,158,11,0.55)"
          : "rgba(255,255,255,0.18)";
    return {
      border: `1px solid ${border}`,
      borderRadius: 999,
      padding: "2px 8px",
      fontSize: 11,
      letterSpacing: "0.06em",
      color: "rgba(255,255,255,0.92)",
      background: "rgba(255,255,255,0.06)",
    };
  };

  const imageUrl = `${apiBaseUrl}/api/ocr/jobs/${encodeURIComponent(jobId)}/pages/${pageNo}/image`;

  return (
    <motion.div
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={MICRO_TRANSITION}
      style={{
        display: "grid",
        gridTemplateColumns: "1.15fr 1fr",
        gap: 16,
        padding: 18,
        borderRadius: 18,
        background: "linear-gradient(165deg, rgba(16,16,16,0.96), rgba(4,4,4,0.99))",
        border: "1px solid rgba(255,255,255,0.14)",
        backdropFilter: "blur(24px)",
        color: "#f5f5f5",
        minHeight: 520,
      }}
    >
      {/* Left Pane: Zoomable Rendered Page Image + Highlighted Cell Overlay */}
      <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span style={{ fontSize: 13, color: "rgba(255,255,255,0.82)" }}>
            Page {pageNo} Scan Preview
          </span>
          <div style={{ display: "flex", gap: 6 }}>
            <motion.button
              type="button"
              whileTap={TAP_SCALE}
              onClick={() => setZoom((z) => Math.max(0.5, Number((z - 0.25).toFixed(2))))}
              style={{
                padding: "4px 10px",
                borderRadius: 8,
                border: "1px solid rgba(255,255,255,0.14)",
                background: "rgba(255,255,255,0.05)",
                color: "#fff",
              }}
            >
              -
            </motion.button>
            <motion.button
              type="button"
              whileTap={TAP_SCALE}
              onClick={() => setZoom(1)}
              style={{
                padding: "4px 10px",
                borderRadius: 8,
                border: "1px solid rgba(255,255,255,0.14)",
                background: "rgba(255,255,255,0.05)",
                color: "#fff",
              }}
            >
              {Math.round(zoom * 100)}%
            </motion.button>
            <motion.button
              type="button"
              whileTap={TAP_SCALE}
              onClick={() => setZoom((z) => Math.min(3, Number((z + 0.25).toFixed(2))))}
              style={{
                padding: "4px 10px",
                borderRadius: 8,
                border: "1px solid rgba(255,255,255,0.14)",
                background: "rgba(255,255,255,0.05)",
                color: "#fff",
              }}
            >
              +
            </motion.button>
          </div>
        </div>
        <div
          style={{
            position: "relative",
            overflow: "auto",
            borderRadius: 12,
            border: "1px solid rgba(255,255,255,0.12)",
            background: "#000",
            minHeight: 420,
            maxHeight: 560,
          }}
        >
          <div style={{ position: "relative", transform: `scale(${zoom})`, transformOrigin: "0 0" }}>
            <img src={imageUrl} alt={`Prepared scan page ${pageNo}`} style={{ maxWidth: "100%" }} />
            {activeCell?.bbox && (
              <div
                style={{
                  position: "absolute",
                  left: activeCell.bbox[0],
                  top: activeCell.bbox[1],
                  width: Math.max(8, activeCell.bbox[2] - activeCell.bbox[0]),
                  height: Math.max(8, activeCell.bbox[3] - activeCell.bbox[1]),
                  border: "2px solid rgba(245,158,11,0.9)",
                  background: "rgba(245,158,11,0.15)",
                  pointerEvents: "none",
                }}
              />
            )}
          </div>
        </div>
      </div>

      {/* Right Pane: Flag Review, Paste-from-Excel Grid, Live Arithmetic Delta & Maker-Checker */}
      <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <strong style={{ fontSize: 14 }}>Manual Review Workbench</strong>
            {activeCell && (
              <span style={badgeStyle(activeCell.verification_level)}>
                {activeCell.verification_level}
              </span>
            )}
          </div>
          {onClose && (
            <motion.button
              type="button"
              whileTap={TAP_SCALE}
              onClick={onClose}
              style={{
                padding: "4px 12px",
                borderRadius: 999,
                border: "1px solid rgba(255,255,255,0.14)",
                background: "rgba(255,255,255,0.06)",
                color: "#fff",
                fontSize: 12,
              }}
            >
              Close
            </motion.button>
          )}
        </div>

        <div style={{ fontSize: 12, color: "rgba(255,255,255,0.62)" }}>
          Open flags: {openFlags.length} | Shortcuts: Enter save, Tab next, Ctrl+Z undo, Alt+N NIL,
          Alt+F source error
        </div>

        {activeFlag ? (
          <div
            style={{
              padding: 12,
              borderRadius: 12,
              border: "1px solid rgba(255,255,255,0.12)",
              background: "rgba(255,255,255,0.03)",
              display: "flex",
              flexDirection: "column",
              gap: 8,
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }}>
              <span>{activeFlag.code}</span>
              <span style={{ color: "rgba(255,255,255,0.65)" }}>{activeFlag.severity}</span>
            </div>
            {activeCell && activeCell.candidates.length > 0 && (
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                {activeCell.candidates.map((cand) => (
                  <motion.button
                    key={`${cand.engine}:${cand.text}`}
                    type="button"
                    whileTap={TAP_SCALE}
                    onClick={() => setInputValue(cand.text)}
                    style={{
                      padding: "4px 10px",
                      borderRadius: 999,
                      border: "1px solid rgba(255,255,255,0.18)",
                      background: "rgba(255,255,255,0.06)",
                      color: "#fff",
                      fontSize: 12,
                    }}
                  >
                    {cand.text} ({Math.round(cand.confidence * 100)}%)
                  </motion.button>
                ))}
              </div>
            )}
            <div style={{ display: "flex", gap: 8 }}>
              <input
                ref={inputRef}
                value={inputValue}
                onChange={(e) => setInputValue(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder="Enter exact value or NIL"
                style={{
                  flex: 1,
                  padding: "8px 10px",
                  borderRadius: 10,
                  border: "1px solid rgba(255,255,255,0.18)",
                  background: "#0a0a0a",
                  color: "#fff",
                  fontSize: 13,
                }}
              />
              <motion.button
                type="button"
                disabled={busy || !inputValue.trim()}
                whileTap={TAP_SCALE}
                onClick={() => void applyValue(inputValue)}
                style={{
                  padding: "8px 14px",
                  borderRadius: 10,
                  border: "1px solid rgba(255,255,255,0.22)",
                  background: "rgba(255,255,255,0.12)",
                  color: "#fff",
                  fontSize: 13,
                }}
              >
                Save
              </motion.button>
            </div>
          </div>
        ) : (
          <div style={{ fontSize: 13, color: "rgba(255,255,255,0.75)" }}>
            All flags cleared for this job.
          </div>
        )}

        {/* Paste-from-Excel Manual Table Grid */}
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <label style={{ fontSize: 12, color: "rgba(255,255,255,0.72)" }}>
            Paste Manual Grid (tab/comma separated)
          </label>
          <textarea
            value={pasteGrid}
            onChange={(e) => setPasteGrid(e.target.value)}
            rows={4}
            placeholder={"Particulars\tFY 2024-25\nRevenue\t1,000.00"}
            style={{
              width: "100%",
              padding: 8,
              borderRadius: 10,
              border: "1px solid rgba(255,255,255,0.14)",
              background: "#0a0a0a",
              color: "#fff",
              fontSize: 12,
              fontFamily: "monospace",
            }}
          />
          <motion.button
            type="button"
            disabled={busy || !pasteGrid.trim()}
            whileTap={TAP_SCALE}
            onClick={() => void handleSavePastedGrid()}
            style={{
              alignSelf: "flex-start",
              padding: "6px 14px",
              borderRadius: 10,
              border: "1px solid rgba(255,255,255,0.18)",
              background: "rgba(255,255,255,0.08)",
              color: "#fff",
              fontSize: 12,
            }}
          >
            Save Manual Table
          </motion.button>
        </div>

        {/* Live Arithmetic Delta Panel */}
        {liveDeltas.length > 0 && (
          <div
            style={{
              padding: 10,
              borderRadius: 10,
              border: "1px solid rgba(255,255,255,0.12)",
              background: "rgba(255,255,255,0.02)",
              display: "flex",
              flexDirection: "column",
              gap: 6,
            }}
          >
            <strong style={{ fontSize: 12 }}>Live Arithmetic Gate</strong>
            {liveDeltas.map((d) => (
              <div
                key={d.constraint_id}
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  fontSize: 12,
                  color: d.satisfied ? "rgba(255,255,255,0.88)" : "rgba(251,113,133,0.95)",
                }}
              >
                <span>
                  {d.kind} · {d.constraint_id}
                </span>
                <span>
                  {formatPaise(d.computed_minor)} vs {formatPaise(d.printed_minor)} →{" "}
                  {formatPaise(d.delta_minor)}
                </span>
              </div>
            ))}
          </div>
        )}

        {/* Maker-Checker Pending Queue */}
        {workbench && workbench.pending_maker_checker.length > 0 && (
          <div
            style={{
              padding: 10,
              borderRadius: 10,
              border: "1px solid rgba(245,158,11,0.35)",
              background: "rgba(245,158,11,0.06)",
              display: "flex",
              flexDirection: "column",
              gap: 8,
            }}
          >
            <strong style={{ fontSize: 12 }}>Maker-Checker Second Confirmation Required</strong>
            {workbench.pending_maker_checker.map((entry) => (
              <div key={entry.entry_id} style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <span style={{ fontSize: 12 }}>
                  Value: {entry.value_text} (maker: {entry.maker})
                </span>
                <div style={{ display: "flex", gap: 6 }}>
                  <input
                    value={confirmUser}
                    onChange={(e) => setConfirmUser(e.target.value)}
                    placeholder="Confirmer username"
                    style={{
                      flex: 1,
                      padding: "6px 8px",
                      borderRadius: 8,
                      border: "1px solid rgba(255,255,255,0.18)",
                      background: "#0a0a0a",
                      color: "#fff",
                      fontSize: 12,
                    }}
                  />
                  <input
                    value={retypeValue}
                    onChange={(e) => setRetypeValue(e.target.value)}
                    placeholder="Blind retype (if same user)"
                    style={{
                      flex: 1,
                      padding: "6px 8px",
                      borderRadius: 8,
                      border: "1px solid rgba(255,255,255,0.18)",
                      background: "#0a0a0a",
                      color: "#fff",
                      fontSize: 12,
                    }}
                  />
                  <motion.button
                    type="button"
                    whileTap={TAP_SCALE}
                    onClick={() => void handleConfirmEntry(entry)}
                    style={{
                      padding: "6px 12px",
                      borderRadius: 8,
                      border: "1px solid rgba(255,255,255,0.22)",
                      background: "rgba(255,255,255,0.12)",
                      color: "#fff",
                      fontSize: 12,
                    }}
                  >
                    Confirm
                  </motion.button>
                </div>
              </div>
            ))}
          </div>
        )}

        {statusMessage && <div style={{ fontSize: 12, color: "rgba(255,255,255,0.8)" }}>{statusMessage}</div>}
        {errorMessage && <div style={{ fontSize: 12, color: "rgba(251,113,133,0.95)" }}>{errorMessage}</div>}
      </div>
    </motion.div>
  );
};

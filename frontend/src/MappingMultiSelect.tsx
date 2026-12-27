import { useEffect, useId, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import type { MappingAllocationInput } from "./api";
import { LIQUID_EASE, LIQUID_SPRING, TAP_SCALE } from "./motion";

interface MappingMultiSelectProps {
  ariaLabel: string;
  canonicalCodes: string[];
  disabled?: boolean;
  value: MappingAllocationInput[];
  onApply: (allocations: MappingAllocationInput[]) => void;
}

interface PopoverPosition {
  left: number;
  top: number;
  width: number;
}

function formatCodeShort(code: string): string {
  const words = code.split("_").filter(Boolean);
  if (words.length <= 2) {
    return words.map((w) => w.charAt(0) + w.slice(1).toLowerCase()).join(" ");
  }
  if (code === "COST_OF_GOODS_SOLD") return "COGS";
  if (code === "OTHER_OPERATING_EXPENSES") return "Other OpEx";
  if (code === "CASH_AND_CASH_EQUIVALENTS") return "Cash";
  if (code === "DEPRECIATION_AMORTIZATION") return "D&A";
  if (code === "FIXED_ASSETS_PPE") return "PPE";
  return words.map((w) => w.charAt(0)).join("");
}

/** Exact integer basis-point (0.01%) equal distribution totaling exact 100%. */
function equalSplitPercentages(count: number): string[] {
  if (count <= 0) return [];
  const totalBp = 10000;
  const base = Math.floor(totalBp / count);
  const remainder = totalBp - base * count;
  return Array.from({ length: count }, (_, idx) => {
    const bp = idx === count - 1 ? base + remainder : base;
    if (bp % 100 === 0) return String(bp / 100);
    const whole = Math.floor(bp / 100);
    const frac = String(bp % 100).padStart(2, "0").replace(/0+$/, "");
    return frac ? `${whole}.${frac}` : String(whole);
  });
}

/** Sum percentage strings cleanly via integer scaling (zero float money math). */
function sumPercentageStrings(values: string[]): { display: string; isZero: boolean; isExact100: boolean; isOver: boolean } {
  let maxDecimals = 0;
  const parsed: Array<{ sign: number; digits: string; decimals: number }> = [];
  for (const raw of values) {
    const trimmed = raw.trim();
    if (!trimmed) continue;
    const match = /^(\d+)(?:\.(\d+))?$/.exec(trimmed);
    if (!match) continue;
    const whole = match[1] ?? "0";
    const frac = match[2] ?? "";
    maxDecimals = Math.max(maxDecimals, frac.length);
    parsed.push({ sign: 1, digits: whole, decimals: frac.length });
  }
  const scale = 10 ** Math.min(maxDecimals, 4);
  let totalScaled = 0;
  for (const raw of values) {
    const trimmed = raw.trim();
    const match = /^(\d+)(?:\.(\d+))?$/.exec(trimmed);
    if (!match) continue;
    const whole = match[1] ?? "0";
    const frac = (match[2] ?? "").slice(0, 4).padEnd(Math.min(maxDecimals, 4), "0");
    totalScaled += Number(whole) * scale + Number(frac || "0");
  }
  void parsed;
  const exact100 = totalScaled === 100 * scale;
  const isZero = totalScaled === 0;
  const isOver = totalScaled > 100 * scale;
  if (scale === 1) {
    return { display: String(totalScaled), isZero, isExact100: exact100, isOver };
  }
  const wholePart = Math.floor(totalScaled / scale);
  const fracPart = String(totalScaled % scale)
    .padStart(Math.min(maxDecimals, 4), "0")
    .replace(/0+$/, "");
  return {
    display: fracPart ? `${wholePart}.${fracPart}` : String(wholePart),
    isZero,
    isExact100: exact100,
    isOver,
  };
}

function isValidPctInput(raw: string): boolean {
  return raw === "" || /^\d*(\.\d{0,4})?$/.test(raw);
}

export function MappingMultiSelect({
  ariaLabel,
  canonicalCodes,
  disabled = false,
  value,
  onApply,
}: MappingMultiSelectProps) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const instanceId = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [draft, setDraft] = useState<MappingAllocationInput[]>(value);
  const [customized, setCustomized] = useState(false);
  const [hoveredCode, setHoveredCode] = useState<string | null>(null);
  const [position, setPosition] = useState<PopoverPosition>({ left: 0, top: 0, width: 360 });

  useEffect(() => {
    if (!open) {
      setDraft(value);
      setCustomized(false);
    }
  }, [open, value]);

  const filteredCodes = useMemo(() => {
    const normalized = query.trim().toLocaleLowerCase();
    return normalized.length === 0
      ? canonicalCodes
      : canonicalCodes.filter((code) => code.toLocaleLowerCase().includes(normalized));
  }, [canonicalCodes, query]);

  const draftByCode = useMemo(() => {
    const map = new Map<string, string>();
    for (const item of draft) map.set(item.canonical_key, item.percentage);
    return map;
  }, [draft]);

  const pctSummary = useMemo(
    () => sumPercentageStrings(draft.map((item) => item.percentage)),
    [draft],
  );

  function updatePosition() {
    const trigger = triggerRef.current;
    if (!trigger) return;
    const bounds = trigger.getBoundingClientRect();
    const width = Math.min(Math.max(bounds.width, 370), window.innerWidth - 24);
    const maxHeight = Math.min(440, window.innerHeight - 24);
    const preferredTop = bounds.bottom + 8;
    const top =
      preferredTop + maxHeight <= window.innerHeight - 12
        ? preferredTop
        : Math.max(12, bounds.top - maxHeight - 8);
    setPosition({
      left: Math.min(Math.max(bounds.left, 12), window.innerWidth - width - 12),
      top,
      width,
    });
  }

  function openMenu() {
    if (disabled) return;
    setDraft(value.map((item) => ({ ...item })));
    setCustomized(false);
    setQuery("");
    updatePosition();
    setOpen(true);
  }

  function closeMenu(restoreFocus = false) {
    setOpen(false);
    setHoveredCode(null);
    setQuery("");
    if (restoreFocus) window.requestAnimationFrame(() => triggerRef.current?.focus());
  }

  useEffect(() => {
    if (!open) return undefined;
    const reposition = () => updatePosition();
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Node)) return;
      if (triggerRef.current?.contains(target) || popoverRef.current?.contains(target)) return;
      closeMenu();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeMenu(true);
      }
    };
    window.addEventListener("resize", reposition);
    window.addEventListener("scroll", reposition, true);
    window.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    window.requestAnimationFrame(() => searchRef.current?.focus());
    return () => {
      window.removeEventListener("resize", reposition);
      window.removeEventListener("scroll", reposition, true);
      window.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  function toggleCode(code: string) {
    const exists = draft.some((item) => item.canonical_key === code);
    const nextKeys = exists
      ? draft.filter((item) => item.canonical_key !== code).map((item) => item.canonical_key)
      : [...draft.map((item) => item.canonical_key), code];

    if (nextKeys.length === 0) {
      setDraft([]);
      setCustomized(false);
      return;
    }

    if (!customized) {
      const pcts = equalSplitPercentages(nextKeys.length);
      setDraft(nextKeys.map((key, idx) => ({ canonical_key: key, percentage: pcts[idx] ?? "0" })));
    } else if (exists) {
      setDraft((current) => current.filter((item) => item.canonical_key !== code));
    } else {
      setDraft((current) => [...current, { canonical_key: code, percentage: "0" }]);
    }
  }

  function handleEqualSplit() {
    if (draft.length === 0) return;
    const pcts = equalSplitPercentages(draft.length);
    setDraft((current) =>
      current.map((item, idx) => ({ ...item, percentage: pcts[idx] ?? "0" })),
    );
    setCustomized(false);
  }

  function handleSelectAll() {
    const targetCodes = query.trim().length > 0 ? filteredCodes : canonicalCodes;
    const merged = Array.from(new Set([...draft.map((d) => d.canonical_key), ...targetCodes]));
    const pcts = equalSplitPercentages(merged.length);
    setDraft(merged.map((key, idx) => ({ canonical_key: key, percentage: pcts[idx] ?? "0" })));
    setCustomized(false);
  }

  function handleDeselectAll() {
    setDraft([]);
    setCustomized(false);
  }

  function handlePercentageChange(code: string, raw: string) {
    if (!isValidPctInput(raw)) return;
    setCustomized(true);
    setDraft((current) =>
      current.map((item) => (item.canonical_key === code ? { ...item, percentage: raw } : item)),
    );
  }

  function handleApply() {
    const cleaned = draft.map((item) => ({
      canonical_key: item.canonical_key,
      percentage: item.percentage.trim() === "" ? "0" : item.percentage.trim(),
    }));
    onApply(cleaned);
    closeMenu(true);
  }

  const visibleChips = value.slice(0, 2);
  const extraCount = Math.max(0, value.length - visibleChips.length);

  return (
    <>
      <motion.button
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-label={ariaLabel}
        className="glass-select mapping-select mapping-multi-trigger"
        disabled={disabled}
        onClick={() => (open ? closeMenu() : openMenu())}
        type="button"
        whileTap={TAP_SCALE}
      >
        <span className="mapping-chips-wrap">
          {value.length === 0 ? (
            <span className="mapping-unmapped-text">Unmapped · 0%</span>
          ) : value.length === 1 ? (
            <span className="glass-select-value">
              {value[0]?.canonical_key}
              {value[0]?.percentage !== "100" && ` · ${value[0]?.percentage}%`}
            </span>
          ) : (
            <>
              {visibleChips.map((item) => (
                <span className="mapping-split-chip" key={item.canonical_key}>
                  <span>{formatCodeShort(item.canonical_key)}</span>
                  <strong>{item.percentage}%</strong>
                </span>
              ))}
              {extraCount > 0 && <span className="mapping-split-chip more">+{extraCount} more</span>}
            </>
          )}
        </span>
        <span aria-hidden="true" className="glass-select-chevron">⌄</span>
      </motion.button>
      {createPortal(
        <AnimatePresence>
          {open && (
            <motion.div
              animate={{ opacity: 1, scale: 1, y: 0 }}
              aria-label={ariaLabel}
              className="glass-select-popover mapping-multi-popover"
              exit={{
                opacity: 0,
                scale: 0.97,
                y: -4,
                transition: { duration: 0.14, ease: LIQUID_EASE },
              }}
              initial={{ opacity: 0, scale: 0.96, y: -6 }}
              ref={popoverRef}
              role="dialog"
              style={{
                left: position.left,
                top: position.top,
                transformOrigin: "top",
                width: position.width,
              }}
              transition={LIQUID_SPRING}
            >
              <input
                aria-label="Filter canonical accounts"
                className="glass-select-search"
                onChange={(event) => setQuery(event.currentTarget.value)}
                placeholder="Filter options…"
                ref={searchRef}
                value={query}
              />
              <div className="mapping-action-bar">
                <motion.button
                  className="mapping-action-chip"
                  disabled={draft.length === 0}
                  onClick={handleEqualSplit}
                  type="button"
                  whileTap={TAP_SCALE}
                >
                  Equal 100%
                </motion.button>
                <motion.button
                  className="mapping-action-chip"
                  onClick={handleSelectAll}
                  type="button"
                  whileTap={TAP_SCALE}
                >
                  Select all
                </motion.button>
                <motion.button
                  className="mapping-action-chip"
                  onClick={handleDeselectAll}
                  type="button"
                  whileTap={TAP_SCALE}
                >
                  Deselect all
                </motion.button>
              </div>
              <div
                className="glass-select-options mapping-multi-options"
                onMouseLeave={() => setHoveredCode(null)}
                role="listbox"
              >
                {filteredCodes.map((code) => {
                  const selectedPct = draftByCode.get(code);
                  const isSelected = selectedPct !== undefined;
                  const isHovered = hoveredCode === code;
                  return (
                    <div
                      className={[
                        "mapping-multi-row",
                        isSelected ? "selected" : "",
                        isHovered && !isSelected ? "active" : "",
                      ]
                        .filter(Boolean)
                        .join(" ")}
                      key={code}
                      onMouseEnter={() => setHoveredCode(code)}
                    >
                      {isHovered && !isSelected && (
                        <motion.span
                          aria-hidden="true"
                          className="glass-select-hover-pill"
                          layoutId={`mapping-multi-hover-${instanceId}`}
                          transition={LIQUID_SPRING}
                        />
                      )}
                      <button
                        aria-selected={isSelected}
                        className="mapping-multi-toggle"
                        onClick={() => toggleCode(code)}
                        role="option"
                        type="button"
                      >
                        <span aria-hidden="true" className={isSelected ? "studio-check checked" : "studio-check"}>
                          {isSelected && (
                            <svg viewBox="0 0 14 14">
                              <path d="M3 7.3 5.8 10 11 4" />
                            </svg>
                          )}
                        </span>
                        <span className="glass-select-option-label">{code}</span>
                      </button>
                      {isSelected && (
                        <label className="mapping-pct-field">
                          <input
                            aria-label={`Allocation percentage for ${code}`}
                            className="mapping-pct-input"
                            inputMode="decimal"
                            onChange={(event) => handlePercentageChange(code, event.currentTarget.value)}
                            onClick={(event) => event.stopPropagation()}
                            value={selectedPct}
                          />
                          <span>%</span>
                        </label>
                      )}
                    </div>
                  );
                })}
                {filteredCodes.length === 0 && (
                  <p className="glass-select-empty">No matching canonical accounts.</p>
                )}
              </div>
              <div className="mapping-multi-footer">
                <span
                  className={[
                    "mapping-total-pill",
                    draft.length === 0
                      ? "unmapped"
                      : pctSummary.isExact100
                        ? "exact"
                        : "warning",
                  ].join(" ")}
                >
                  {draft.length === 0
                    ? "Unmapped · 0%"
                    : pctSummary.isExact100
                      ? "Total: 100%"
                      : pctSummary.isOver
                        ? `Total: ${pctSummary.display}% · Double-counting will affect BS tally`
                        : `Total: ${pctSummary.display}% · Partial allocation`}
                </span>
                <div className="mapping-footer-actions">
                  <motion.button
                    className="mapping-action-chip"
                    onClick={() => closeMenu(true)}
                    type="button"
                    whileTap={TAP_SCALE}
                  >
                    Cancel
                  </motion.button>
                  <motion.button
                    className="mapping-action-chip primary"
                    onClick={handleApply}
                    type="button"
                    whileTap={TAP_SCALE}
                  >
                    Apply
                  </motion.button>
                </div>
              </div>
            </motion.div>
          )}
        </AnimatePresence>,
        document.body,
      )}
    </>
  );
}

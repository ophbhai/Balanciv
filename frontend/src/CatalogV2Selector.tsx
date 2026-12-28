import { useEffect, useId, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import type { CatalogV2Family, CatalogV2Item } from "./api";
import { LIQUID_EASE, TAP_SCALE } from "./motion";

interface CatalogV2SelectorProps {
  ariaLabel: string;
  families: CatalogV2Family[];
  enabledIndustries: string[];
  selectedCode: string | null;
  disabled?: boolean;
  onConfirm: (item: CatalogV2Item) => void;
}

interface PopoverCoords {
  left: number;
  top: number;
  width: number;
}

const SHORT_FAMILY_LABEL: Record<string, string> = {
  equity: "Equity",
  non_current_liabilities: "NCL",
  current_liabilities: "CL",
  non_current_assets: "NCA",
  current_assets: "CA",
  revenue_and_income: "Revenue",
  expenses: "Expenses",
  cash_flow: "Cash Flow",
};

export function CatalogV2Selector({
  ariaLabel,
  families,
  enabledIndustries,
  selectedCode,
  disabled = false,
  onConfirm,
}: CatalogV2SelectorProps) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const idPrefix = useId();

  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [activeFamily, setActiveFamily] = useState<string>("all");
  const [showAdvanced, setShowAdvanced] = useState(true);
  const [pendingItem, setPendingItem] = useState<CatalogV2Item | null>(null);
  const [validationError, setValidationError] = useState<string | null>(null);
  const [coords, setCoords] = useState<PopoverCoords>({ left: 0, top: 0, width: 460 });

  const allItems = useMemo<CatalogV2Item[]>(() => {
    const out: CatalogV2Item[] = [];
    for (const fam of families) {
      for (const sec of fam.sections) {
        for (const item of sec.items) {
          if (item.selectable && !item.derived && item.code.trim().length > 0) {
            out.push(item);
          }
        }
      }
    }
    return out;
  }, [families]);

  const currentItem = useMemo(
    () => (selectedCode ? allItems.find((item) => item.code === selectedCode) ?? null : null),
    [allItems, selectedCode],
  );

  useEffect(() => {
    if (!open) return;
    setPendingItem(currentItem);
    setValidationError(null);
    const updatePos = () => {
      const rect = triggerRef.current?.getBoundingClientRect();
      if (!rect) return;
      const desiredW = Math.min(520, window.innerWidth - 24);
      const left = Math.max(12, Math.min(rect.left, window.innerWidth - desiredW - 12));
      const approxH = 440;
      const below = rect.bottom + 8;
      const top =
        below + approxH > window.innerHeight - 12
          ? Math.max(12, rect.top - approxH - 8)
          : below;
      setCoords({ left, top, width: desiredW });
    };
    updatePos();
    const timer = window.setTimeout(() => searchRef.current?.focus(), 20);
    window.addEventListener("resize", updatePos);
    window.addEventListener("scroll", updatePos, true);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("resize", updatePos);
      window.removeEventListener("scroll", updatePos, true);
    };
  }, [open, currentItem]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (
        !popoverRef.current?.contains(target) &&
        !triggerRef.current?.contains(target)
      ) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const enabledSet = useMemo(
    () => new Set(enabledIndustries.map((i) => i.toLowerCase())),
    [enabledIndustries],
  );

  const groupedResults = useMemo(() => {
    const q = query.trim().toLowerCase();
    const groups: Array<{ familyLabel: string; sectionLabel: string; items: CatalogV2Item[] }> = [];
    for (const fam of families) {
      if (activeFamily !== "all" && fam.id !== activeFamily) continue;
      for (const sec of fam.sections) {
        const items = sec.items.filter((item) => {
          if (!item.selectable || item.derived || item.code.trim().length === 0) return false;
          const packOn = item.industry.some((ind) => enabledSet.has(ind.toLowerCase()));
          // Search always finds industry-pack codes even if pack is off (C11).
          if (!q && !packOn) return false;
          if (!q && !showAdvanced && activeFamily === "all" && !item.popular) return false;
          if (!q) return true;
          const hay = [
            item.code,
            item.label,
            ...item.aliases,
            ...item.tally_groups,
            item.schedule_iii.div2,
          ]
            .join(" ")
            .toLowerCase();
          return hay.includes(q);
        });
        if (items.length > 0) {
          groups.push({
            familyLabel: fam.label,
            sectionLabel: sec.label,
            items,
          });
        }
      }
    }
    return groups;
  }, [activeFamily, enabledSet, families, query, showAdvanced]);

  const handleConfirmClick = () => {
    if (!pendingItem || !pendingItem.code.trim() || pendingItem.derived || !pendingItem.selectable) {
      setValidationError("Select a selectable canonical account before saving (no blank or derived lines).");
      return;
    }
    onConfirm(pendingItem);
    setOpen(false);
  };

  const previewItem = pendingItem ?? currentItem;
  const previewPackOff =
    previewItem !== null &&
    !previewItem.industry.some((ind) => enabledSet.has(ind.toLowerCase()));

  return (
    <div className="catalog-v2-wrap">
      <button
        aria-expanded={open}
        aria-haspopup="listbox"
        aria-label={ariaLabel}
        className="glass-select mapping-select catalog-v2-trigger"
        disabled={disabled}
        onClick={() => setOpen((prev) => !prev)}
        ref={triggerRef}
        type="button"
      >
        <span className="glass-select-value">
          {currentItem ? (
            <>
              <strong className="catalog-v2-code-chip">{currentItem.label}</strong>
              <small className="catalog-v2-sub-code">{currentItem.code}</small>
            </>
          ) : selectedCode ? (
            <strong className="catalog-v2-code-chip">{selectedCode}</strong>
          ) : (
            <span className="catalog-v2-placeholder">Select an account…</span>
          )}
        </span>
        <span aria-hidden="true" className="glass-select-chevron">
          ⌄
        </span>
      </button>

      {currentItem && (
        <div className="catalog-v2-inline-preview">
          {currentItem.report_preview}
        </div>
      )}

      {createPortal(
        <AnimatePresence>
          {open && (
            <motion.div
              animate={{ opacity: 1, scale: 1, y: 0 }}
              aria-label="Canonical Mapping Catalog v2.0 selector"
              className="glass-select-popover catalog-v2-popover"
              exit={{ opacity: 0, scale: 0.97, y: -4 }}
              initial={{ opacity: 0, scale: 0.97, y: -6 }}
              ref={popoverRef}
              role="dialog"
              style={{ left: coords.left, top: coords.top, width: coords.width }}
              transition={{ duration: 0.16, ease: LIQUID_EASE }}
            >
              <div className="catalog-v2-search-row">
                <input
                  aria-label="Search catalog v2 codes, labels, aliases, or Tally groups"
                  className="glass-select-search"
                  onChange={(e) => setQuery(e.currentTarget.value)}
                  placeholder="Search label, code, alias, or Tally group (e.g. MSME, spectrum, gratuity)…"
                  ref={searchRef}
                  value={query}
                />
                <motion.button
                  className={showAdvanced ? "catalog-v2-mode-btn active" : "catalog-v2-mode-btn"}
                  onClick={() => setShowAdvanced((prev) => !prev)}
                  type="button"
                  whileTap={TAP_SCALE}
                >
                  {showAdvanced ? "All 232" : "Popular"}
                </motion.button>
              </div>

              <div className="catalog-v2-family-bar" role="tablist">
                <button
                  className={activeFamily === "all" ? "catalog-v2-fam-pill active" : "catalog-v2-fam-pill"}
                  onClick={() => setActiveFamily("all")}
                  role="tab"
                  type="button"
                >
                  All
                </button>
                {families.map((fam) => (
                  <button
                    className={
                      activeFamily === fam.id ? "catalog-v2-fam-pill active" : "catalog-v2-fam-pill"
                    }
                    key={fam.id}
                    onClick={() => setActiveFamily(fam.id)}
                    role="tab"
                    type="button"
                  >
                    {SHORT_FAMILY_LABEL[fam.id] ?? fam.label}
                  </button>
                ))}
              </div>

              <div className="catalog-v2-tree" role="listbox">
                {/* Disabled non-submittable placeholder guaranteeing zero blank rows */}
                <div aria-disabled="true" className="catalog-v2-disabled-placeholder">
                  Select an account (derived totals are read-only &amp; excluded)
                </div>

                {groupedResults.map((group) => (
                  <div className="catalog-v2-group" key={`${group.familyLabel}-${group.sectionLabel}`}>
                    <div className="catalog-v2-group-header">
                      {group.familyLabel} › {group.sectionLabel}
                    </div>
                    <div className="catalog-v2-group-items">
                      {group.items.map((item) => {
                        const isPicked = pendingItem?.code === item.code;
                        const packEnabled = item.industry.some((ind) =>
                          enabledSet.has(ind.toLowerCase()),
                        );
                        return (
                          <button
                            aria-selected={isPicked}
                            className={
                              isPicked
                                ? "glass-select-option selected catalog-v2-option"
                                : "glass-select-option catalog-v2-option"
                            }
                            id={`${idPrefix}-${item.code}`}
                            key={item.code}
                            onClick={() => {
                              setPendingItem(item);
                              setValidationError(null);
                            }}
                            onDoubleClick={() => {
                              setPendingItem(item);
                              onConfirm(item);
                              setOpen(false);
                            }}
                            role="option"
                            type="button"
                          >
                            <span className="catalog-v2-option-main">
                              <span className="catalog-v2-option-label">{item.label}</span>
                              <small className="catalog-v2-option-meta">
                                {item.code} · {item.normal_balance}
                                {!packEnabled && ` · ${item.industry.join("/")} pack off`}
                              </small>
                            </span>
                            {isPicked && (
                              <span aria-hidden="true" className="glass-select-check-badge">
                                <svg viewBox="0 0 12 12">
                                  <path d="M2.5 6.2 5 8.7 9.5 3.5" />
                                </svg>
                              </span>
                            )}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                ))}

                {groupedResults.length === 0 && (
                  <p className="glass-select-empty">
                    No matching selectable account. Derived totals cannot be mapped.
                  </p>
                )}
              </div>

              {previewItem && (
                <div className="catalog-v2-preview-box">
                  <span className="catalog-v2-preview-eyebrow">Destination preview</span>
                  <div className="catalog-v2-preview-path">{previewItem.report_preview}</div>
                  <div className="catalog-v2-preview-meta">
                    <span>Normal: {previewItem.normal_balance}</span>
                    <span>CF: {previewItem.cashflow_bucket}</span>
                    <span>XBRL: {previewItem.xbrl_concept}</span>
                  </div>
                  {previewPackOff && (
                    <div className="catalog-v2-warning">
                      C11: Requires [{previewItem.industry.join(", ")}] pack (currently hidden in default view).
                    </div>
                  )}
                </div>
              )}

              {validationError && <div className="catalog-v2-error">{validationError}</div>}

              <div className="catalog-v2-footer">
                <button
                  className="catalog-v2-cancel-btn"
                  onClick={() => setOpen(false)}
                  type="button"
                >
                  Cancel
                </button>
                <motion.button
                  className="glass-button primary-button catalog-v2-confirm-btn"
                  disabled={!pendingItem || pendingItem.derived || !pendingItem.selectable}
                  onClick={handleConfirmClick}
                  type="button"
                  whileTap={TAP_SCALE}
                >
                  Confirm mapping
                </motion.button>
              </div>
            </motion.div>
          )}
        </AnimatePresence>,
        document.body,
      )}
    </div>
  );
}

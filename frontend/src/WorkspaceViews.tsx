import { useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import type {
  AuditException,
  CheckResult,
  Figure,
  MappingAllocationInput,
  MappingItem,
  MoneyValue,
  RatioResult,
  RunSnapshot,
  SourceRef,
  Statement,
  StatementLine,
} from "./api";
import {
  formatMoney,
  formatRatioValue,
  sourceLocation,
  statementLabel,
} from "./format";
import { GlassSegmentedControl } from "./GlassSegmentedControl";
import { MappingMultiSelect } from "./MappingMultiSelect";
import { LIQUID_SPRING, MICRO_TRANSITION, TAP_SCALE } from "./motion";

export type WorkspaceTab = "Statements" | "Ratios" | "Checks & Exceptions" | "Ledger Mapping";

export interface AuditSelection {
  line: StatementLine;
  period: string;
  currency: string;
  scale: string;
}

interface StatementsViewProps {
  statements: Statement[];
  onInspect: (selection: AuditSelection) => void;
}

interface StatementCell {
  statement: Statement;
  line: StatementLine;
}

interface UnifiedStatementLine {
  section: string;
  line: StatementLine;
  cells: Map<string, StatementCell>;
}

function mergeStatementLines(statements: Statement[]): UnifiedStatementLine[] {
  const rows: UnifiedStatementLine[] = [];
  const rowsByCode = new Map<string, UnifiedStatementLine>();

  for (const statement of statements) {
    for (const line of statement.lines) {
      let row = rowsByCode.get(line.code);
      if (!row) {
        row = { section: line.section || "Statement detail", line, cells: new Map() };
        rowsByCode.set(line.code, row);
        rows.push(row);
      }
      row.cells.set(statement.period, { statement, line });
    }
  }

  return rows;
}

function groupUnifiedLines(lines: UnifiedStatementLine[]): Array<{ section: string; lines: UnifiedStatementLine[] }> {
  const groups: Array<{ section: string; lines: UnifiedStatementLine[] }> = [];
  const groupsBySection = new Map<string, { section: string; lines: UnifiedStatementLine[] }>();
  for (const line of lines) {
    let group = groupsBySection.get(line.section);
    if (!group) {
      group = { section: line.section, lines: [] };
      groupsBySection.set(line.section, group);
      groups.push(group);
    }
    group.lines.push(line);
  }
  return groups;
}

function AmountCell({ value, currency }: { value: MoneyValue | null; currency: string }) {
  if (value === null) return <span className="missing-value">—</span>;
  return (
    <span className="amount-value">
      {formatMoney(value, currency === "INR")}
    </span>
  );
}

export function StatementsView({ statements, onInspect }: StatementsViewProps) {
  const [selectedPeriod, setSelectedPeriod] = useState("ALL");
  const [selectedType, setSelectedType] = useState<Statement["statement_type"]>("PROFIT_AND_LOSS");
  const periods = useMemo(
    () => [...new Set(statements.filter((statement) => statement.statement_type === selectedType).map((statement) => statement.period))],
    [selectedType, statements],
  );

  useEffect(() => {
    setSelectedPeriod("ALL");
    setSelectedType("PROFIT_AND_LOSS");
  }, [statements]);

  useEffect(() => {
    if (selectedPeriod !== "ALL" && !periods.includes(selectedPeriod)) setSelectedPeriod("ALL");
  }, [periods, selectedPeriod]);

  const visibleStatements = statements.filter(
    (statement) =>
      statement.statement_type === selectedType &&
      (selectedPeriod === "ALL" || statement.period === selectedPeriod),
  );
  const periodColumns = selectedPeriod === "ALL" ? periods : [selectedPeriod];
  const unifiedLines = mergeStatementLines(visibleStatements);
  const statementGroups = groupUnifiedLines(unifiedLines);
  const statementTitle = visibleStatements[0] ? statementLabel(visibleStatements[0].statement_type) : "Statement";
  const metadataLabels = [...new Set(visibleStatements.map((statement) => `${statement.currency} · ${statement.scale}`))];
  const statementMetadata = metadataLabels.length === 1
    ? `${visibleStatements.length > 1 ? `${visibleStatements.length} periods · ` : `${visibleStatements[0]?.period ?? ""} · `}${metadataLabels[0]}`
    : `${visibleStatements.length} reporting periods`;

  function inspect(cell: StatementCell) {
    onInspect({ line: cell.line, period: cell.statement.period, currency: cell.statement.currency, scale: cell.statement.scale });
  }

  return (
    <section className="view-stack">
      <div className="view-heading-row">
        <div>
          <p className="eyebrow">Financial statements</p>
          <h2>Statement workspace</h2>
        </div>
        <GlassSegmentedControl
          ariaLabel="Reporting period"
          className="statement-periods"
          onChange={setSelectedPeriod}
          options={[
            { value: "ALL", label: "All periods" },
            ...periods.map((period) => ({ value: period, label: period })),
          ]}
          role="group"
          size="sm"
          value={selectedPeriod}
        />
      </div>

      <GlassSegmentedControl<Statement["statement_type"]>
        ariaLabel="Statement type"
        className="sub-tabs"
        onChange={setSelectedType}
        options={[
          { value: "PROFIT_AND_LOSS", label: "P&L" },
          { value: "BALANCE_SHEET", label: "Balance Sheet" },
          { value: "CASH_FLOW", label: "Cash Flow" },
        ]}
        role="tablist"
        size="sm"
        value={selectedType}
      />

      <AnimatePresence mode="wait" initial={false}>
      {visibleStatements.length === 0 ? (
        <motion.div className="glass-panel empty-panel" key="empty" initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -4 }} transition={MICRO_TRANSITION}>No statement data is available for this period.</motion.div>
      ) : (
        <motion.article className="glass-panel statement-card" key={`${selectedType}-${selectedPeriod}`} initial={{ opacity: 0, y: 7, filter: "blur(3px)" }} animate={{ opacity: 1, y: 0, filter: "blur(0px)" }} exit={{ opacity: 0, y: -4, filter: "blur(2px)" }} transition={MICRO_TRANSITION}>
          <div className="statement-card-heading">
            <div>
              <h3>{statementTitle}</h3>
              <p>{statementMetadata}</p>
            </div>
            <span className="table-hint">Select a line or period value for its audit trail</span>
          </div>
          <div className="table-scroll">
            <table className="statement-table">
              <thead>
                <tr>
                  <th scope="col">Line item</th>
                  {periodColumns.map((period) => (
                    <th className="numeric period-column-heading" key={period} scope="col">{period}</th>
                  ))}
                </tr>
              </thead>
              {statementGroups.map((group) => (
                <tbody key={group.section}>
                  <tr className="section-row"><th colSpan={periodColumns.length + 1} scope="rowgroup">{group.section}</th></tr>
                  {group.lines.map((row) => {
                    const firstCell = periodColumns
                      .map((period) => row.cells.get(period))
                      .find((cell): cell is StatementCell => cell !== undefined);
                    return (
                      <tr className={row.line.is_subtotal ? "statement-line subtotal" : "statement-line"} key={row.line.code}>
                        <td>
                          {firstCell && (
                            <motion.button className="line-inspect-button" onClick={() => inspect(firstCell)} type="button" whileTap={TAP_SCALE}>
                              <span>{row.line.label}</span><span className="line-code">{row.line.code}</span>
                            </motion.button>
                          )}
                        </td>
                        {periodColumns.map((period) => {
                          const cell = row.cells.get(period);
                          return (
                            <td className="numeric" key={period}>
                              {cell ? (
                                <motion.button
                                  aria-label={`Inspect ${cell.line.label}, ${period}`}
                                  className="statement-value-button"
                                  onClick={() => inspect(cell)}
                                  type="button"
                                  whileTap={TAP_SCALE}
                                >
                                  <AmountCell value={cell.line.figure.value} currency={cell.statement.currency} />
                                </motion.button>
                              ) : <span aria-label={`No value for ${period}`} className="missing-value">—</span>}
                            </td>
                          );
                        })}
                      </tr>
                    );
                  })}
                </tbody>
              ))}
            </table>
          </div>
        </motion.article>
      )}
      </AnimatePresence>
    </section>
  );
}

function ratioDisplay(value: string | null, unit: "%" | "x"): string {
  return value === null ? "—" : formatRatioValue(value, unit);
}

export function RatiosView({ ratios }: { ratios: RatioResult[] }) {
  const periods = useMemo(() => [...new Set(ratios.map((ratio) => ratio.period))], [ratios]);
  const [selectedPeriod, setSelectedPeriod] = useState("");

  useEffect(() => setSelectedPeriod(periods[periods.length - 1] ?? ""), [periods]);

  const categories = ["Profitability", "Liquidity", "Leverage / Solvency", "Efficiency", "Cash Flow"] as const;
  const selectedRatios = ratios.filter((ratio) => ratio.period === selectedPeriod);

  return (
    <section className="view-stack">
      <div className="view-heading-row">
        <div>
          <p className="eyebrow">Performance indicators</p>
          <h2>Core ratios</h2>
          <p className="view-subtitle">A focused view of profitability, liquidity, and operating strength.</p>
        </div>
        {periods.length > 0 && (
          <GlassSegmentedControl
            ariaLabel="Ratio period"
            className="statement-periods"
            onChange={setSelectedPeriod}
            options={periods.map((period) => ({ value: period, label: period }))}
            role="group"
            size="sm"
            value={selectedPeriod}
          />
        )}
      </div>

      {selectedRatios.length === 0 ? (
        <div className="glass-panel empty-panel">No ratio data is available.</div>
      ) : categories.map((category) => {
        const categoryRatios = selectedRatios.filter((ratio) => ratio.category === category);
        if (categoryRatios.length === 0) return null;
        return (
          <section className="ratio-category" key={category}>
            <div className="category-heading"><h3>{category}</h3><span>{categoryRatios.length} ratios</span></div>
            <div className="ratio-grid">
              {categoryRatios.map((ratio) => (
                <motion.article className="glass-panel ratio-card" key={ratio.code} initial={{ opacity: 0, y: 9, scale: 0.985 }} animate={{ opacity: 1, y: 0, scale: 1 }} transition={{ ...LIQUID_SPRING, delay: Math.min(categoryRatios.indexOf(ratio) * 0.03, 0.24) }}>
                  <div className="ratio-card-top">
                    <div>
                      <h4>{ratio.name}</h4>
                      <span className="ratio-code">{ratio.code}</span>
                    </div>
                    {ratio.value === null ? (
                      <span className="status-pill exception">Unavailable</span>
                    ) : <span className="ratio-value tabular-nums">
                      {ratioDisplay(ratio.value, ratio.unit)}
                    </span>}
                  </div>
                  <p className="ratio-formula">{ratio.formula}</p>
                  {ratio.value === null && (
                    <p className="ratio-exception-message">
                      {ratio.exceptions[0]?.message ?? "The ratio could not be computed from available inputs."}
                    </p>
                  )}
                  <div className="ratio-operands">
                    <span>{ratio.numerator_ref}</span><span className="ratio-divider">÷</span><span>{ratio.denominator_ref}</span>
                  </div>
                </motion.article>
              ))}
            </div>
          </section>
        );
      })}
    </section>
  );
}

function CheckCard({ check, highlighted = false }: { check: CheckResult; highlighted?: boolean }) {
  return (
    <article className={highlighted ? "check-row highlighted" : "check-row"}>
      <div className="check-status-cell">
        <span className={check.passed ? "status-pill pass" : "status-pill fail"}>{check.passed ? "PASS" : "FAIL"}</span>
      </div>
      <div className="check-copy">
        <div className="check-title"><strong>{check.code}</strong>{check.difference ? <span>{formatMoney(check.difference, check.difference.currency === "INR")} <small className="scale-note">· {check.difference.scale_label}</small></span> : <span>No variance</span>}</div>
        <p>{check.message}</p>
        {check.source_refs.length > 0 && <small>{check.source_refs.map(sourceLocation).join(" · ")}</small>}
      </div>
    </article>
  );
}

function ExceptionTable({ exceptions }: { exceptions: AuditException[] }) {
  if (exceptions.length === 0) {
    return <div className="exception-clear"><span className="status-pill pass">CLEAR</span><span>No audit exceptions were returned for this run.</span></div>;
  }
  return (
    <div className="table-scroll">
      <table className="data-table exception-table">
        <thead><tr><th scope="col">Severity</th><th scope="col">Code</th><th scope="col">Message</th><th scope="col">Source</th></tr></thead>
        <tbody>
          {exceptions.map((exception, index) => (
            <tr key={`${exception.code}-${exception.source_ref?.file_name ?? "none"}-${index}`}>
              <td><span className={`status-pill severity-${exception.severity.toLowerCase()}`}>{exception.severity}</span></td>
              <td className="mono-cell">{exception.code}</td>
              <td>{exception.message}</td>
              <td className="source-cell">{exception.source_ref ? sourceLocation(exception.source_ref) : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ChecksView({
  run,
  showFailedOnly: controlledShowFailedOnly,
  onToggleFailedOnly,
  focusTrigger = 0,
}: {
  run: RunSnapshot;
  showFailedOnly?: boolean;
  onToggleFailedOnly?: (next: boolean) => void;
  focusTrigger?: number;
}) {
  const [internalShowFailedOnly, setInternalShowFailedOnly] = useState(false);
  const [highlightPulseKey, setHighlightPulseKey] = useState(0);
  const [highlightingFailed, setHighlightingFailed] = useState(false);
  const checksPanelRef = useRef<HTMLElement>(null);
  const isControlled = controlledShowFailedOnly !== undefined && onToggleFailedOnly !== undefined;
  const showFailedOnly = isControlled ? controlledShowFailedOnly : internalShowFailedOnly;
  const failedChecks = run.checks.filter((check) => !check.passed).length;
  const failedLabel = failedChecks === 1 ? "1 failed check" : `${failedChecks} failed checks`;
  const visibleChecks = showFailedOnly && failedChecks > 0
    ? run.checks.filter((check) => !check.passed)
    : run.checks;

  function triggerFailedReveal() {
    setHighlightPulseKey((current) => current + 1);
    setHighlightingFailed(true);
    window.requestAnimationFrame(() => {
      checksPanelRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    });
  }

  function setFilter(next: boolean) {
    if (isControlled) {
      onToggleFailedOnly(next);
    } else {
      setInternalShowFailedOnly(next);
    }
    if (next && failedChecks > 0) {
      triggerFailedReveal();
    } else {
      setHighlightingFailed(false);
    }
  }

  useEffect(() => {
    setInternalShowFailedOnly(false);
    setHighlightingFailed(false);
  }, [run.run.id, run.run.project_id]);

  useEffect(() => {
    if (focusTrigger === 0 || failedChecks === 0) return;
    triggerFailedReveal();
  }, [failedChecks, focusTrigger]);

  useEffect(() => {
    if (!highlightingFailed) return undefined;
    const timeout = window.setTimeout(() => setHighlightingFailed(false), 1600);
    return () => window.clearTimeout(timeout);
  }, [highlightPulseKey, highlightingFailed]);

  return (
    <section className="view-stack">
      <div className="view-heading-row">
        <div><p className="eyebrow">Integrity review</p><h2>Checks &amp; exceptions</h2></div>
        {failedChecks === 0 ? (
          <span className="status-pill pass">All checks passed</span>
        ) : (
          <motion.button
            aria-pressed={showFailedOnly}
            className={showFailedOnly ? "failed-checks-trigger active" : "failed-checks-trigger"}
            onClick={() => setFilter(!showFailedOnly)}
            type="button"
            whileTap={TAP_SCALE}
          >
            <span aria-hidden="true" className="failed-checks-dot" />
            <span>{failedLabel}</span>
            <svg
              aria-hidden="true"
              className="failed-checks-trigger-chevron"
              viewBox="0 0 12 12"
            >
              <path d="M2.5 4.5 6 8l3.5-3.5" />
            </svg>
          </motion.button>
        )}
      </div>
      <article className="glass-panel checks-panel" ref={checksPanelRef}>
        <div className="panel-heading">
          <div>
            <h3>Sanity checks</h3>
            <p>Every balance checked against its source data</p>
          </div>
          <div className="panel-heading-meta">
            <AnimatePresence initial={false}>
              {showFailedOnly && failedChecks > 0 && (
                <motion.button
                  animate={{ opacity: 1, scale: 1 }}
                  className="checks-filter-reset"
                  exit={{ opacity: 0, scale: 0.94 }}
                  initial={{ opacity: 0, scale: 0.94 }}
                  key="failed-filter-reset"
                  onClick={() => setFilter(false)}
                  transition={MICRO_TRANSITION}
                  type="button"
                  whileTap={TAP_SCALE}
                >
                  <span>Showing failed only</span>
                  <span className="checks-filter-reset-sep" aria-hidden="true">·</span>
                  <strong>Show all</strong>
                </motion.button>
              )}
            </AnimatePresence>
            <span className="panel-count">
              {showFailedOnly && failedChecks > 0
                ? `${visibleChecks.length} / ${run.checks.length}`
                : run.checks.length}
            </span>
          </div>
        </div>
        {run.checks.length === 0 ? (
          <div className="empty-inline">No checks are available for this run.</div>
        ) : (
          <AnimatePresence initial={false} mode="popLayout">
            {visibleChecks.map((check, index) => (
              <motion.div
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -6 }}
                initial={{ opacity: 0, y: 6 }}
                key={`${check.code}-${check.message}-${!check.passed && highlightingFailed ? highlightPulseKey : "base"}`}
                layout
                transition={{ ...LIQUID_SPRING, delay: Math.min(index * 0.02, 0.14) }}
              >
                <CheckCard check={check} highlighted={!check.passed && highlightingFailed} />
              </motion.div>
            ))}
          </AnimatePresence>
        )}
      </article>
      <article className="glass-panel checks-panel">
        <div className="panel-heading"><div><h3>Review notes</h3><p>Items to resolve before relying on this report</p></div><span className="panel-count">{run.audit_exceptions.length}</span></div>
        <ExceptionTable exceptions={run.audit_exceptions} />
      </article>
    </section>
  );
}

interface MappingViewProps {
  mappings: MappingItem[];
  canonicalCodes: string[];
  saving: boolean;
  onSave: (allocations: Record<string, MappingAllocationInput[]>) => void;
}

function initialAllocationsFor(mapping: MappingItem): MappingAllocationInput[] {
  if (mapping.allocations && mapping.allocations.length > 0) {
    return mapping.allocations.map((item) => ({
      canonical_key: item.canonical_key || item.canonical_code,
      percentage: item.percentage,
    }));
  }
  if (mapping.canonical_code !== null) {
    return [{ canonical_key: mapping.canonical_code, percentage: "100" }];
  }
  return [];
}

function allocationsEqual(a: MappingAllocationInput[], b: MappingAllocationInput[]): boolean {
  if (a.length !== b.length) return false;
  return a.every(
    (item, idx) => item.canonical_key === b[idx]?.canonical_key && item.percentage === b[idx]?.percentage,
  );
}

export function MappingView({ mappings, canonicalCodes, saving, onSave }: MappingViewProps) {
  const [search, setSearch] = useState("");
  const [unmappedOnly, setUnmappedOnly] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, MappingAllocationInput[]>>({});

  useEffect(() => {
    const initialDrafts: Record<string, MappingAllocationInput[]> = {};
    for (const mapping of mappings) {
      initialDrafts[mapping.source_account_name] = initialAllocationsFor(mapping);
    }
    setDrafts(initialDrafts);
  }, [mappings]);

  const filteredMappings = mappings.filter((mapping) => {
    const query = search.trim().toLocaleLowerCase();
    const allocs = drafts[mapping.source_account_name] ?? initialAllocationsFor(mapping);
    const allocText = allocs.map((a) => `${a.canonical_key} ${a.percentage}%`).join(" ");
    const matchesSearch = query.length === 0 ||
      mapping.source_account_name.toLocaleLowerCase().includes(query) ||
      mapping.source_account_code.toLocaleLowerCase().includes(query) ||
      (mapping.canonical_code ?? "").toLocaleLowerCase().includes(query) ||
      allocText.toLocaleLowerCase().includes(query);
    return matchesSearch && (!unmappedOnly || mapping.status === "UNMAPPED");
  });

  const changedAllocations = mappings.reduce<Record<string, MappingAllocationInput[]>>(
    (changed, mapping) => {
      const base = initialAllocationsFor(mapping);
      const draft = drafts[mapping.source_account_name] ?? base;
      if (!allocationsEqual(draft, base)) {
        changed[mapping.source_account_name] = draft;
      }
      return changed;
    },
    {},
  );

  return (
    <section className="view-stack">
      <div className="view-heading-row mapping-heading">
        <div><p className="eyebrow">Account classification</p><h2>Ledger mapping</h2><p className="view-subtitle">Supports multi-target percentage splits — all math is computed deterministically by the backend engine.</p></div>
        <motion.button className="glass-button primary-button" disabled={saving || Object.keys(changedAllocations).length === 0} onClick={() => onSave(changedAllocations)} type="button" whileTap={TAP_SCALE}>
          {saving ? <><span className="button-spinner" /> Recomputing…</> : "Save & Recompute"}
        </motion.button>
      </div>
      <article className="glass-panel mapping-panel">
        <div className="mapping-toolbar">
          <label className="search-control"><span className="search-icon" aria-hidden="true">⌕</span><input aria-label="Search ledger accounts" onChange={(event) => setSearch(event.currentTarget.value)} placeholder="Search accounts or codes" value={search} /></label>
          <motion.button className={unmappedOnly ? "filter-pill selected" : "filter-pill"} onClick={() => setUnmappedOnly((value) => !value)} type="button" whileTap={TAP_SCALE}>
            <span className="filter-dot" />Unmapped only <span className="filter-count">{mappings.filter((mapping) => mapping.status === "UNMAPPED").length}</span>
          </motion.button>
        </div>
        <div className="table-scroll">
          <table className="data-table mapping-table">
            <thead><tr><th scope="col">Source account</th><th scope="col">Source code</th><th scope="col">Status</th><th scope="col">Canonical mapping</th><th className="numeric" scope="col">Confidence</th></tr></thead>
            <tbody>
              {filteredMappings.map((mapping, index) => {
                const currentAllocations = drafts[mapping.source_account_name] ?? initialAllocationsFor(mapping);
                return (
                  <tr key={`${mapping.source_account_name}-${mapping.source_account_code}-${index}`}>
                    <td><strong>{mapping.source_account_name}</strong><small className="mobile-source-code">{mapping.source_account_code}</small></td>
                    <td className="mono-cell">{mapping.source_account_code}</td>
                    <td><span className={`status-pill mapping-${mapping.status.toLowerCase()}`}>{mapping.status}</span></td>
                    <td>
                      <MappingMultiSelect
                        ariaLabel={`Canonical mapping for ${mapping.source_account_name}`}
                        canonicalCodes={canonicalCodes}
                        disabled={saving}
                        onApply={(next) => {
                          setDrafts((current) => ({ ...current, [mapping.source_account_name]: next }));
                          onSave({ [mapping.source_account_name]: next });
                        }}
                        value={currentAllocations}
                      />
                    </td>
                    <td className="numeric tabular-nums">{mapping.confidence}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {filteredMappings.length === 0 && <div className="empty-inline">No ledger accounts match this filter.</div>}
        </div>
      </article>
    </section>
  );
}

function FigureValue({ figure, currency, scale }: { figure: Figure; currency: string; scale: string }) {
  const scaleLabel = figure.value?.scale_label ?? scale;
  return <span className="tabular-nums">{formatMoney(figure.value, currency === "INR")} <small className="scale-note">· {scaleLabel}</small></span>;
}

function SourceList({ sources }: { sources: SourceRef[] }) {
  if (sources.length === 0) return <p className="drawer-empty">No source reference was attached.</p>;
  return <ul className="source-list">{sources.map((source, index) => <li key={`${source.file_name}-${source.sheet}-${source.cell}-${source.row}-${index}`}>{sourceLocation(source)}</li>)}</ul>;
}

export function AuditDrawer({ selection, onClose }: { selection: AuditSelection | null; onClose: () => void }) {
  useEffect(() => {
    if (!selection) return undefined;
    const onKeyDown = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose, selection]);

  return (
    <AnimatePresence>
      {selection && (() => {
        const { line, period } = selection;
        const figure = line.figure;
        const trace = figure.trace;
        return (
          <motion.div className="drawer-backdrop" onClick={onClose} role="presentation" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
            <motion.aside aria-label={`${line.label} audit inspector`} aria-modal="true" className="audit-drawer glass-panel" onClick={(event) => event.stopPropagation()} role="dialog" initial={{ opacity: 0, x: 28, filter: "blur(5px)" }} animate={{ opacity: 1, x: 0, filter: "blur(0px)" }} exit={{ opacity: 0, x: 18, filter: "blur(3px)" }} transition={LIQUID_SPRING}>
              <div className="drawer-header">
                <div><p className="eyebrow">Audit inspector · {period}</p><h2>{line.label}</h2><span className="drawer-code">{line.code}</span></div>
                <motion.button aria-label="Close audit inspector" className="icon-button close-button" onClick={onClose} type="button" whileTap={TAP_SCALE}>×</motion.button>
              </div>
              <div className="drawer-value-block"><span>Reported figure</span><strong><FigureValue figure={figure} currency={figure.value?.currency ?? selection.currency} scale={figure.value?.scale_label ?? selection.scale} /></strong></div>
              <section className="drawer-section"><h3>Computation trace</h3>{trace ? <><div className="trace-formula"><span>Formula</span><p>{trace.formula_label}</p></div><div className="trace-list"><span>Contributing ledgers</span>{trace.input_refs.length > 0 ? <ul>{trace.input_refs.map((reference, index) => {
                const splitMatch = /\s·\s(\d+(?:\.\d+)?%\s*split)$/.exec(reference);
                const mainRef = splitMatch ? reference.slice(0, splitMatch.index) : reference;
                return (
                  <li className="trace-ref-item" key={`${reference}-${index}`}>
                    <span>{mainRef}</span>
                    {splitMatch?.[1] && <span className="allocation-split-badge">{splitMatch[1]}</span>}
                  </li>
                );
              })}</ul> : <p className="drawer-empty">No ledger inputs recorded.</p>}</div>{trace.input_values.length > 0 && <div className="trace-values"><span>Trace inputs</span>{trace.input_values.map((value, index) => <div key={`${value.amount}-${index}`}><span>{value.currency} · {value.scale_label}</span><strong>{formatMoney(value, value.currency === "INR")}</strong></div>)}</div>}</> : <p className="drawer-empty">No computation trace was returned for this figure.</p>}</section>
              <section className="drawer-section"><h3>Source provenance</h3><SourceList sources={figure.source_refs} /></section>
              {figure.exceptions.length > 0 && <section className="drawer-section"><h3>Figure exceptions</h3>{figure.exceptions.map((exception, index) => <div className="drawer-exception" key={`${exception.code}-${index}`}><span className={`status-pill severity-${exception.severity.toLowerCase()}`}>{exception.severity}</span><strong>{exception.code}</strong><p>{exception.message}</p></div>)}</section>}
            </motion.aside>
          </motion.div>
        );
      })()}
    </AnimatePresence>
  );
}

export function selectedRunSummary(run: RunSnapshot): { passed: boolean; exceptionCount: number } {
  return {
    passed: run.checks.length > 0 && run.checks.every((check) => check.passed),
    exceptionCount: run.audit_exceptions.length,
  };
}

import { useEffect, useMemo, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  ApiError,
  exportRunExcel,
  exportRunPowerBI,
} from "./api";
import type {
  ExcelOptions,
  ExportConfig,
  ExportFramework,
  ExportTarget,
  Framework,
  NumberFormatStyle,
  PowerBIOptions,
  PowerBITable,
  Project,
  RatioResult,
  RunSnapshot,
  Statement,
  StatementKey,
} from "./api";
import { GlassSelect } from "./GlassSelect";

export interface ExportCompletionSummary {
  target: ExportTarget;
  filename: string;
  frameworkLabel: string;
  periods: string[];
  detail: string;
}

interface ExportStudioModalProps {
  initialTarget: ExportTarget;
  project: Project;
  run: RunSnapshot;
  onClose: () => void;
  onComplete: (summary: ExportCompletionSummary) => void;
}

interface StatementLineOption {
  code: string;
  label: string;
  isSubtotal: boolean;
}

interface RatioOption {
  code: string;
  name: string;
  category: RatioResult["category"];
}

interface SuggestionItem {
  id: string;
  label: string;
  preset: PresetId;
}

type PresetId = "full_audit" | "investor_deck" | "bank_credit" | "bi_star_schema" | "audit_attention";

const STATEMENT_META: Array<{
  key: StatementKey;
  type: Statement["statement_type"];
  label: string;
}> = [
  { key: "pnl", type: "PROFIT_AND_LOSS", label: "Profit & Loss" },
  { key: "balance_sheet", type: "BALANCE_SHEET", label: "Balance Sheet" },
  { key: "cash_flow", type: "CASH_FLOW", label: "Cash Flow" },
];

const POWERBI_TABLE_META: Array<{ key: PowerBITable; label: string; description: string }> = [
  { key: "fact_statements", label: "fact_statements", description: "Filtered statement lines & exact Decimal amounts" },
  { key: "fact_ratios", label: "fact_ratios", description: "Selected ratios with numerator & denominator" },
  { key: "dim_accounts", label: "dim_accounts", description: "Canonical keys, framework labels & sections" },
  { key: "dim_periods", label: "dim_periods", description: "Reporting periods in chronological order" },
  { key: "fact_audit_trail", label: "fact_audit_trail", description: "Source file, row, ledger & mapped key" },
];

const FRAMEWORK_OPTIONS: Array<{ value: ExportFramework; label: string }> = [
  { value: "IND_AS", label: "Ind AS · Schedule III" },
  { value: "US_GAAP", label: "US GAAP" },
  { value: "IFRS", label: "IFRS" },
];

const GOVERNANCE_META = [
  { key: "sanity_checks" as const, label: "Sanity Checks", description: "TB balance, BS tally, and cash tie-out checks" },
  { key: "exceptions" as const, label: "Audit Exceptions", description: "Missing values, imbalances, and unmapped flags" },
  { key: "ledger_mapping" as const, label: "Ledger Mapping", description: "Source account to canonical line mapping table" },
  { key: "audit_trail" as const, label: "Source Audit Trail", description: "Row-level provenance and debit/credit balances" },
];

function toExportFramework(framework: Framework): ExportFramework {
  return framework === "IND_AS_SCH_III" ? "IND_AS" : framework;
}

function frameworkDisplayLabel(framework: ExportFramework): string {
  return FRAMEWORK_OPTIONS.find((item) => item.value === framework)?.label ?? framework;
}

function extractErrorMessage(error: unknown): string {
  if (error instanceof ApiError) return `${error.message} (${error.status})`;
  if (error instanceof Error) return error.message;
  return "Could not generate export. Please verify your selection and try again.";
}

function CheckboxMark({ checked }: { checked: boolean }) {
  return (
    <span aria-hidden="true" className={checked ? "studio-check checked" : "studio-check"}>
      {checked && (
        <svg viewBox="0 0 14 14">
          <path d="M3 7.3 5.8 10 11 4" />
        </svg>
      )}
    </span>
  );
}

export function ExportStudioModal({
  initialTarget,
  project,
  run,
  onClose,
  onComplete,
}: ExportStudioModalProps) {
  const availablePeriods = useMemo(
    () => [...new Set(run.statements.map((statement) => statement.period))].sort(),
    [run.statements],
  );

  const statementCatalog = useMemo(() => {
    const catalog: Record<StatementKey, StatementLineOption[]> = {
      pnl: [],
      balance_sheet: [],
      cash_flow: [],
    };
    for (const meta of STATEMENT_META) {
      const seen = new Set<string>();
      for (const statement of run.statements) {
        if (statement.statement_type !== meta.type) continue;
        for (const line of statement.lines) {
          if (seen.has(line.code)) continue;
          seen.add(line.code);
          catalog[meta.key].push({
            code: line.code,
            label: line.label,
            isSubtotal: line.is_subtotal,
          });
        }
      }
    }
    return catalog;
  }, [run.statements]);

  const ratioCatalog = useMemo<RatioOption[]>(() => {
    const seen = new Set<string>();
    const items: RatioOption[] = [];
    for (const ratio of run.ratios) {
      if (seen.has(ratio.code)) continue;
      seen.add(ratio.code);
      items.push({ code: ratio.code, name: ratio.name, category: ratio.category });
    }
    return items;
  }, [run.ratios]);

  const ratioGroups = useMemo(() => {
    const groups = new Map<RatioResult["category"], RatioOption[]>();
    for (const ratio of ratioCatalog) {
      const list = groups.get(ratio.category) ?? [];
      list.push(ratio);
      groups.set(ratio.category, list);
    }
    return [...groups.entries()];
  }, [ratioCatalog]);

  const suggestions = useMemo<SuggestionItem[]>(() => {
    const base: SuggestionItem[] = [
      {
        id: "investor",
        label: "Recommended: Investor Pack — P&L, Balance Sheet & Profitability Ratios",
        preset: "investor_deck",
      },
      {
        id: "credit",
        label: "Recommended: Bank Credit Pack — Balance Sheet, Cash Flow & Liquidity/Leverage Ratios",
        preset: "bank_credit",
      },
      {
        id: "audit",
        label: "Recommended: Full Audit Pack — All Statements, Sanity Checks & Source Trail",
        preset: "full_audit",
      },
      {
        id: "bi",
        label: "Recommended: BI Star Schema — All 5 CSV Tables & Power BI DAX Guide",
        preset: "bi_star_schema",
      },
    ];
    if (run.audit_exceptions.length > 0) {
      base.unshift({
        id: "exceptions",
        label: `Recommended: Include ${run.audit_exceptions.length} Audit Exception${run.audit_exceptions.length === 1 ? "" : "s"} & Ledger Mapping`,
        preset: "audit_attention",
      });
    }
    return base;
  }, [run.audit_exceptions.length]);

  const [step, setStep] = useState<"select" | "confirm">("select");
  const [target, setTarget] = useState<ExportTarget>(initialTarget);
  const [framework, setFramework] = useState<ExportFramework>(() => toExportFramework(run.framework));
  const [selectedPeriods, setSelectedPeriods] = useState<string[]>(() => availablePeriods);
  const [selectedLines, setSelectedLines] = useState<Record<StatementKey, string[]>>(() => ({
    pnl: statementCatalog.pnl.map((line) => line.code),
    balance_sheet: statementCatalog.balance_sheet.map((line) => line.code),
    cash_flow: statementCatalog.cash_flow.map((line) => line.code),
  }));
  const [statementEnabled, setStatementEnabled] = useState<Record<StatementKey, boolean>>({
    pnl: true,
    balance_sheet: true,
    cash_flow: true,
  });
  const [selectedRatios, setSelectedRatios] = useState<string[]>(() => ratioCatalog.map((r) => r.code));
  const [ratiosEnabled, setRatiosEnabled] = useState(true);
  const [governance, setGovernance] = useState({
    sanity_checks: true,
    exceptions: true,
    ledger_mapping: true,
    audit_trail: true,
  });
  const [hideZeroRows, setHideZeroRows] = useState(false);
  const [excelOptions, setExcelOptions] = useState<ExcelOptions>({
    include_cover_sheet: true,
    include_formulas: true,
    number_format: run.statements[0]?.currency === "INR" ? "INDIAN" : "INTERNATIONAL",
    freeze_panes: true,
  });
  const [powerbiOptions, setPowerbiOptions] = useState<PowerBIOptions>({
    tables: POWERBI_TABLE_META.map((item) => item.key),
    include_dax_guide: true,
    include_schema_json: true,
  });

  const [searchQuery, setSearchQuery] = useState("");
  const [expandedSections, setExpandedSections] = useState<Record<string, boolean>>({
    scope: true,
    statements: true,
    ratios: true,
    governance: true,
    options: true,
    stmt_pnl: false,
    stmt_balance_sheet: false,
    stmt_cash_flow: false,
  });
  const [suggestionIndex, setSuggestionIndex] = useState(0);
  const [suggestionPaused, setSuggestionPaused] = useState(false);
  const [isGenerating, setIsGenerating] = useState(false);
  const [submitError, setSubmitError] = useState("");

  useEffect(() => {
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !isGenerating) {
        event.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", handleKey);
    return () => window.removeEventListener("keydown", handleKey);
  }, [isGenerating, onClose]);

  useEffect(() => {
    if (suggestionPaused || step !== "select" || suggestions.length <= 1) return undefined;
    const timer = window.setInterval(() => {
      setSuggestionIndex((current) => (current + 1) % suggestions.length);
    }, 3500);
    return () => window.clearInterval(timer);
  }, [step, suggestionPaused, suggestions.length]);

  const query = searchQuery.trim().toLocaleLowerCase();

  function matches(text: string): boolean {
    return query.length === 0 || text.toLocaleLowerCase().includes(query);
  }

  const activeSuggestion = suggestions[suggestionIndex % suggestions.length];

  function toggleSection(id: string) {
    setExpandedSections((current) => ({ ...current, [id]: !current[id] }));
  }

  function togglePeriod(period: string) {
    setSelectedPeriods((current) =>
      current.includes(period) ? current.filter((item) => item !== period) : [...current, period],
    );
  }

  function toggleStatementWhole(key: StatementKey) {
    const nextEnabled = !statementEnabled[key];
    setStatementEnabled((current) => ({ ...current, [key]: nextEnabled }));
    setSelectedLines((current) => ({
      ...current,
      [key]: nextEnabled ? statementCatalog[key].map((line) => line.code) : [],
    }));
  }

  function toggleStatementLine(key: StatementKey, code: string) {
    setSelectedLines((current) => {
      const existing = current[key];
      const next = existing.includes(code)
        ? existing.filter((item) => item !== code)
        : [...existing, code];
      setStatementEnabled((enabled) => ({ ...enabled, [key]: next.length > 0 }));
      return { ...current, [key]: next };
    });
  }

  function toggleRatio(code: string) {
    setSelectedRatios((current) => {
      const next = current.includes(code)
        ? current.filter((item) => item !== code)
        : [...current, code];
      setRatiosEnabled(next.length > 0);
      return next;
    });
  }

  function toggleRatiosCategory(category: RatioResult["category"]) {
    const categoryCodes = ratioCatalog.filter((r) => r.category === category).map((r) => r.code);
    const allSelected = categoryCodes.every((code) => selectedRatios.includes(code));
    setSelectedRatios((current) => {
      const next = allSelected
        ? current.filter((code) => !categoryCodes.includes(code))
        : [...new Set([...current, ...categoryCodes])];
      setRatiosEnabled(next.length > 0);
      return next;
    });
  }

  function togglePowerBITable(table: PowerBITable) {
    setPowerbiOptions((current) => ({
      ...current,
      tables: current.tables.includes(table)
        ? current.tables.filter((item) => item !== table)
        : [...current.tables, table],
    }));
  }

  function handleSelectAll() {
    setSubmitError("");
    setSelectedPeriods(availablePeriods);
    setStatementEnabled({ pnl: true, balance_sheet: true, cash_flow: true });
    setSelectedLines({
      pnl: statementCatalog.pnl.map((line) => line.code),
      balance_sheet: statementCatalog.balance_sheet.map((line) => line.code),
      cash_flow: statementCatalog.cash_flow.map((line) => line.code),
    });
    setRatiosEnabled(true);
    setSelectedRatios(ratioCatalog.map((ratio) => ratio.code));
    setGovernance({
      sanity_checks: true,
      exceptions: true,
      ledger_mapping: true,
      audit_trail: true,
    });
    if (target === "excel") {
      setExcelOptions((current) => ({
        ...current,
        include_cover_sheet: true,
        include_formulas: true,
        freeze_panes: true,
      }));
    } else {
      setPowerbiOptions({
        tables: POWERBI_TABLE_META.map((item) => item.key),
        include_dax_guide: true,
        include_schema_json: true,
      });
    }
  }

  function handleDeselectAll() {
    setSubmitError("");
    setStatementEnabled({ pnl: false, balance_sheet: false, cash_flow: false });
    setSelectedLines({ pnl: [], balance_sheet: [], cash_flow: [] });
    setRatiosEnabled(false);
    setSelectedRatios([]);
    setGovernance({
      sanity_checks: false,
      exceptions: false,
      ledger_mapping: false,
      audit_trail: false,
    });
    if (target === "excel") {
      setExcelOptions((current) => ({
        ...current,
        include_cover_sheet: false,
      }));
    } else {
      setPowerbiOptions({
        tables: [],
        include_dax_guide: false,
        include_schema_json: false,
      });
    }
  }

  function applyPreset(preset: PresetId) {
    setSubmitError("");
    setSelectedPeriods(availablePeriods);
    if (preset === "full_audit") {
      setStatementEnabled({ pnl: true, balance_sheet: true, cash_flow: true });
      setSelectedLines({
        pnl: statementCatalog.pnl.map((line) => line.code),
        balance_sheet: statementCatalog.balance_sheet.map((line) => line.code),
        cash_flow: statementCatalog.cash_flow.map((line) => line.code),
      });
      setRatiosEnabled(true);
      setSelectedRatios(ratioCatalog.map((r) => r.code));
      setGovernance({ sanity_checks: true, exceptions: true, ledger_mapping: true, audit_trail: true });
      setExcelOptions((current) => ({ ...current, include_cover_sheet: true, include_formulas: true }));
    } else if (preset === "investor_deck") {
      setTarget("excel");
      setStatementEnabled({ pnl: true, balance_sheet: true, cash_flow: false });
      setSelectedLines({
        pnl: statementCatalog.pnl.map((line) => line.code),
        balance_sheet: statementCatalog.balance_sheet.map((line) => line.code),
        cash_flow: [],
      });
      const profitability = ratioCatalog.filter((r) => r.category === "Profitability").map((r) => r.code);
      setRatiosEnabled(profitability.length > 0);
      setSelectedRatios(profitability);
      setGovernance({ sanity_checks: false, exceptions: false, ledger_mapping: false, audit_trail: false });
      setExcelOptions((current) => ({ ...current, include_cover_sheet: true }));
    } else if (preset === "bank_credit") {
      setTarget("excel");
      setStatementEnabled({ pnl: false, balance_sheet: true, cash_flow: true });
      setSelectedLines({
        pnl: [],
        balance_sheet: statementCatalog.balance_sheet.map((line) => line.code),
        cash_flow: statementCatalog.cash_flow.map((line) => line.code),
      });
      const creditRatios = ratioCatalog
        .filter((r) => r.category === "Liquidity" || r.category === "Leverage / Solvency")
        .map((r) => r.code);
      setRatiosEnabled(creditRatios.length > 0);
      setSelectedRatios(creditRatios);
      setGovernance({ sanity_checks: true, exceptions: true, ledger_mapping: false, audit_trail: false });
      setExcelOptions((current) => ({ ...current, include_cover_sheet: true }));
    } else if (preset === "bi_star_schema") {
      setTarget("powerbi");
      setStatementEnabled({ pnl: true, balance_sheet: true, cash_flow: true });
      setSelectedLines({
        pnl: statementCatalog.pnl.map((line) => line.code),
        balance_sheet: statementCatalog.balance_sheet.map((line) => line.code),
        cash_flow: statementCatalog.cash_flow.map((line) => line.code),
      });
      setRatiosEnabled(true);
      setSelectedRatios(ratioCatalog.map((r) => r.code));
      setGovernance({ sanity_checks: false, exceptions: false, ledger_mapping: false, audit_trail: true });
      setPowerbiOptions({
        tables: POWERBI_TABLE_META.map((item) => item.key),
        include_dax_guide: true,
        include_schema_json: true,
      });
    } else if (preset === "audit_attention") {
      setGovernance((current) => ({
        ...current,
        exceptions: true,
        ledger_mapping: true,
        sanity_checks: true,
        audit_trail: true,
      }));
      if (target === "powerbi") {
        setPowerbiOptions((current) => ({
          ...current,
          tables: [...new Set<PowerBITable>([...current.tables, "fact_audit_trail"])],
        }));
      }
      setExpandedSections((current) => ({ ...current, governance: true }));
    }
  }

  const enabledStatementsCount = STATEMENT_META.filter((m) => statementEnabled[m.key]).length;
  const selectedRowsCount = STATEMENT_META.reduce(
    (count, meta) => count + (statementEnabled[meta.key] ? selectedLines[meta.key].length : 0),
    0,
  );
  const selectedRatiosCount = ratiosEnabled ? selectedRatios.length : 0;
  const anyCustomRowFilter = STATEMENT_META.some(
    (meta) =>
      statementEnabled[meta.key] &&
      selectedLines[meta.key].length > 0 &&
      selectedLines[meta.key].length < statementCatalog[meta.key].length,
  ) || hideZeroRows;

  const hasExcelSelection =
    enabledStatementsCount > 0 ||
    selectedRatiosCount > 0 ||
    governance.sanity_checks ||
    governance.exceptions ||
    governance.ledger_mapping ||
    governance.audit_trail ||
    excelOptions.include_cover_sheet;

  const hasPowerBISelection =
    powerbiOptions.tables.length > 0 ||
    powerbiOptions.include_dax_guide ||
    powerbiOptions.include_schema_json;

  const canContinue =
    selectedPeriods.length > 0 &&
    (target === "excel" ? hasExcelSelection : hasPowerBISelection);

  const includedExcelSheets = useMemo(() => {
    const sheets: string[] = [];
    if (excelOptions.include_cover_sheet) sheets.push("Executive Summary");
    if (statementEnabled.pnl) sheets.push("P&L");
    if (statementEnabled.balance_sheet) sheets.push("Balance Sheet");
    if (statementEnabled.cash_flow) sheets.push("Cash Flow");
    if (ratiosEnabled && selectedRatios.length > 0) sheets.push("Ratios");
    if (governance.sanity_checks) sheets.push("Sanity Checks");
    if (governance.exceptions) sheets.push("Audit Exceptions");
    if (governance.ledger_mapping) sheets.push("Ledger Mapping");
    if (governance.audit_trail) sheets.push("Audit Trail");
    return sheets;
  }, [excelOptions.include_cover_sheet, governance, ratiosEnabled, selectedRatios.length, statementEnabled]);

  const includedPowerBIArtifacts = useMemo(() => {
    const items: string[] = powerbiOptions.tables.map((t) => `${t}.csv`);
    if (powerbiOptions.include_dax_guide) items.push("dax_measures_guide.txt");
    if (powerbiOptions.include_schema_json) items.push("schema_manifest.json");
    return items;
  }, [powerbiOptions]);

  function buildExportConfig(): ExportConfig {
    const selectedLineItems: Partial<Record<StatementKey, string[]>> = {};
    for (const meta of STATEMENT_META) {
      if (statementEnabled[meta.key]) {
        const picked = selectedLines[meta.key];
        if (picked.length > 0 && picked.length < statementCatalog[meta.key].length) {
          selectedLineItems[meta.key] = picked;
        }
      }
    }
    return {
      target,
      framework,
      periods: selectedPeriods,
      include_sections: {
        pnl: statementEnabled.pnl,
        balance_sheet: statementEnabled.balance_sheet,
        cash_flow: statementEnabled.cash_flow,
        ratios: ratiosEnabled && selectedRatios.length > 0,
        sanity_checks: governance.sanity_checks,
        exceptions: governance.exceptions,
        ledger_mapping: governance.ledger_mapping,
        audit_trail: governance.audit_trail,
      },
      selected_line_items: selectedLineItems,
      selected_ratios: ratiosEnabled ? selectedRatios : [],
      hide_zero_rows: hideZeroRows,
      excel_options: excelOptions,
      powerbi_options: powerbiOptions,
    };
  }

  async function handleGenerateReport() {
    setIsGenerating(true);
    setSubmitError("");
    const config = buildExportConfig();
    const stem = run.run.source_filename.replace(/\.[^.]+$/, "");
    const filename = target === "excel" ? `${stem}-custom.xlsx` : `${stem}-powerbi.zip`;
    try {
      const blob =
        target === "excel"
          ? await exportRunExcel(run.run.id, config)
          : await exportRunPowerBI(run.run.id, config);
      const objectUrl = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = objectUrl;
      link.download = filename;
      link.click();
      URL.revokeObjectURL(objectUrl);
      onComplete({
        target,
        filename,
        frameworkLabel: frameworkDisplayLabel(framework),
        periods: selectedPeriods,
        detail:
          target === "excel"
            ? `${includedExcelSheets.length} sheet${includedExcelSheets.length === 1 ? "" : "s"} · ${selectedRowsCount} rows · ${selectedRatiosCount} ratios`
            : `${includedPowerBIArtifacts.length} artifact${includedPowerBIArtifacts.length === 1 ? "" : "s"} · Star-Schema ZIP`,
      });
      onClose();
    } catch (error) {
      setSubmitError(extractErrorMessage(error));
    } finally {
      setIsGenerating(false);
    }
  }

  return (
    <motion.div
      animate={{ opacity: 1 }}
      className="modal-backdrop studio-backdrop"
      exit={{ opacity: 0 }}
      initial={{ opacity: 0 }}
      onClick={() => { if (!isGenerating) onClose(); }}
      role="presentation"
    >
      <motion.section
        animate={{ opacity: 1, scale: 1, y: 0 }}
        aria-labelledby="export-studio-title"
        aria-modal="true"
        className="glass-panel export-studio-modal"
        exit={{ opacity: 0, scale: 0.97, y: 10 }}
        initial={{ opacity: 0, scale: 0.95, y: 16 }}
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        transition={{ type: "spring", stiffness: 360, damping: 32, mass: 0.85 }}
      >
        {/* Header */}
        <header className="studio-header">
          <div className="studio-header-copy">
            <p className="eyebrow">{project.entity_name} · {run.run.source_filename}</p>
            <h2 id="export-studio-title">Export Studio</h2>
          </div>

          <div className="studio-target-tabs" role="tablist" aria-label="Export target format">
            {(["excel", "powerbi"] as const).map((item) => {
              const active = target === item;
              return (
                <motion.button
                  aria-selected={active}
                  className={active ? "studio-target-tab active" : "studio-target-tab"}
                  key={item}
                  onClick={() => { setTarget(item); setSubmitError(""); }}
                  role="tab"
                  type="button"
                  whileTap={{ scale: 0.97 }}
                >
                  {active && (
                    <motion.span
                      className="liquid-pill-indicator"
                      layoutId="studio-target-pill"
                      transition={{ type: "spring", stiffness: 450, damping: 35, mass: 0.7 }}
                    />
                  )}
                  <span className="studio-target-label">
                    {item === "excel" ? "Excel (.xlsx)" : "Power BI (.zip)"}
                  </span>
                </motion.button>
              );
            })}
            <button
              aria-disabled="true"
              className="studio-target-tab disabled"
              disabled
              type="button"
            >
              <span className="studio-target-label">PDF / Board Pack</span>
              <span className="studio-soon-badge">Soon</span>
            </button>
          </div>

          <motion.button
            aria-label="Close Export Studio"
            className="icon-button"
            disabled={isGenerating}
            onClick={onClose}
            type="button"
            whileTap={{ scale: 0.92 }}
          >
            ×
          </motion.button>
        </header>

        <AnimatePresence initial={false} mode="wait">
          {step === "select" ? (
            <motion.div
              animate={{ opacity: 1, x: 0 }}
              className="studio-step"
              exit={{ opacity: 0, x: -18 }}
              initial={{ opacity: 0, x: -12 }}
              key="step-select"
              transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
            >
              {/* Smart Search + Animated Suggestions */}
              <div className="studio-search-area">
                <label className="studio-search-bar">
                  <span aria-hidden="true" className="search-icon">⌕</span>
                  <input
                    aria-label="Filter sections, statement rows, ratios, or options"
                    onBlur={() => setSuggestionPaused(false)}
                    onChange={(event) => setSearchQuery(event.currentTarget.value)}
                    onFocus={() => setSuggestionPaused(true)}
                    placeholder="Search statements, line items, ratios, or export options…"
                    value={searchQuery}
                  />
                  {searchQuery && (
                    <button
                      aria-label="Clear search"
                      className="studio-search-clear"
                      onClick={() => setSearchQuery("")}
                      type="button"
                    >
                      ×
                    </button>
                  )}
                </label>

                {activeSuggestion && (
                  <div
                    className="studio-suggestion-wrap"
                    onMouseEnter={() => setSuggestionPaused(true)}
                    onMouseLeave={() => setSuggestionPaused(false)}
                  >
                    <AnimatePresence mode="wait">
                      <motion.button
                        animate={{ opacity: 1, y: 0 }}
                        className="studio-suggestion-pill"
                        exit={{ opacity: 0, y: -8 }}
                        initial={{ opacity: 0, y: 8 }}
                        key={activeSuggestion.id}
                        onClick={() => applyPreset(activeSuggestion.preset)}
                        transition={{ duration: 0.26, ease: [0.22, 1, 0.36, 1] }}
                        type="button"
                        whileTap={{ scale: 0.985 }}
                      >
                        <span aria-hidden="true" className="studio-spark">✦</span>
                        <span>{activeSuggestion.label}</span>
                        <span className="studio-suggestion-cta">Apply ↵</span>
                      </motion.button>
                    </AnimatePresence>
                  </div>
                )}
              </div>

              {/* Quick Toolbar */}
              <div className="studio-toolbar">
                <div className="studio-toolbar-left">
                  <motion.button className="studio-chip" onClick={handleSelectAll} type="button" whileTap={{ scale: 0.96 }}>
                    Select All
                  </motion.button>
                  <motion.button className="studio-chip" onClick={handleDeselectAll} type="button" whileTap={{ scale: 0.96 }}>
                    Deselect All
                  </motion.button>
                  <span aria-hidden="true" className="studio-toolbar-divider" />
                  <motion.button className="studio-chip preset" onClick={() => applyPreset("full_audit")} type="button" whileTap={{ scale: 0.96 }}>
                    Full Audit
                  </motion.button>
                  <motion.button className="studio-chip preset" onClick={() => applyPreset("investor_deck")} type="button" whileTap={{ scale: 0.96 }}>
                    Investor Deck
                  </motion.button>
                  <motion.button className="studio-chip preset" onClick={() => applyPreset("bank_credit")} type="button" whileTap={{ scale: 0.96 }}>
                    Bank Credit
                  </motion.button>
                  <motion.button className="studio-chip preset" onClick={() => applyPreset("bi_star_schema")} type="button" whileTap={{ scale: 0.96 }}>
                    BI Star Schema
                  </motion.button>
                </div>
                <span className="studio-counter-pill">
                  {enabledStatementsCount} statement{enabledStatementsCount === 1 ? "" : "s"} · {selectedRowsCount} rows · {selectedRatiosCount} ratios
                </span>
              </div>

              {/* Scrollable Checklist Body */}
              <div className="studio-body">
                {/* Scope */}
                <section className="studio-card">
                  <button
                    aria-expanded={Boolean(expandedSections.scope)}
                    className="studio-card-header"
                    onClick={() => toggleSection("scope")}
                    type="button"
                  >
                    <div>
                      <h3>Scope</h3>
                      <span>Reporting framework and periods</span>
                    </div>
                    <span className="studio-chevron">{expandedSections.scope ? "⌃" : "⌄"}</span>
                  </button>
                  {expandedSections.scope && (
                    <div className="studio-card-content studio-scope-grid">
                      <div className="studio-field">
                        <span className="studio-field-label">Reporting framework</span>
                        <GlassSelect
                          ariaLabel="Export reporting framework"
                          className="framework-select"
                          onChange={(value) => setFramework(value as ExportFramework)}
                          options={FRAMEWORK_OPTIONS}
                          value={framework}
                        />
                      </div>
                      <div className="studio-field">
                        <span className="studio-field-label">Reporting periods</span>
                        <div className="studio-pill-row">
                          {availablePeriods.map((period) => {
                            const active = selectedPeriods.includes(period);
                            return (
                              <motion.button
                                className={active ? "studio-check-pill active" : "studio-check-pill"}
                                key={period}
                                onClick={() => togglePeriod(period)}
                                type="button"
                                whileTap={{ scale: 0.97 }}
                              >
                                <CheckboxMark checked={active} />
                                <span>{period}</span>
                              </motion.button>
                            );
                          })}
                        </div>
                      </div>
                    </div>
                  )}
                </section>

                {/* Statements & Row Picker */}
                <section className="studio-card">
                  <button
                    aria-expanded={Boolean(expandedSections.statements)}
                    className="studio-card-header"
                    onClick={() => toggleSection("statements")}
                    type="button"
                  >
                    <div>
                      <h3>Financial Statements &amp; Row Picker</h3>
                      <span>Expand any statement to pick exact line items — engine totals stay unchanged</span>
                    </div>
                    <span className="studio-chevron">{expandedSections.statements ? "⌃" : "⌄"}</span>
                  </button>
                  {expandedSections.statements && (
                    <div className="studio-card-content">
                      <div className="studio-inline-toggle">
                        <button
                          aria-pressed={hideZeroRows}
                          className={hideZeroRows ? "studio-check-pill active" : "studio-check-pill"}
                          onClick={() => setHideZeroRows((current) => !current)}
                          type="button"
                        >
                          <CheckboxMark checked={hideZeroRows} />
                          <span>Hide zero-value rows</span>
                        </button>
                      </div>
                      <div className="studio-statement-list">
                        {STATEMENT_META.map((meta) => {
                          const allLines = statementCatalog[meta.key];
                          const visibleLines = allLines.filter((line) =>
                            matches(`${meta.label} ${line.label} ${line.code}`),
                          );
                          if (query.length > 0 && visibleLines.length === 0 && !matches(meta.label)) {
                            return null;
                          }
                          const isExpanded = Boolean(expandedSections[`stmt_${meta.key}`]) || query.length > 0;
                          const pickedCount = statementEnabled[meta.key] ? selectedLines[meta.key].length : 0;
                          return (
                            <div className="studio-statement-group" key={meta.key}>
                              <div className="studio-statement-head">
                                <button
                                  className="studio-check-row"
                                  onClick={() => toggleStatementWhole(meta.key)}
                                  type="button"
                                >
                                  <CheckboxMark checked={statementEnabled[meta.key]} />
                                  <strong>{meta.label}</strong>
                                </button>
                                <span className="studio-subcount">
                                  {pickedCount} / {allLines.length} rows
                                </span>
                                <button
                                  aria-expanded={isExpanded}
                                  className="studio-expand-btn"
                                  onClick={() => toggleSection(`stmt_${meta.key}`)}
                                  type="button"
                                >
                                  {isExpanded ? "Hide rows ⌃" : "Pick rows ⌄"}
                                </button>
                              </div>
                              {isExpanded && (
                                <div className="studio-line-grid">
                                  {(visibleLines.length > 0 ? visibleLines : allLines).map((line) => {
                                    const checked =
                                      statementEnabled[meta.key] && selectedLines[meta.key].includes(line.code);
                                    return (
                                      <button
                                        className={checked ? "studio-line-item active" : "studio-line-item"}
                                        key={line.code}
                                        onClick={() => toggleStatementLine(meta.key, line.code)}
                                        type="button"
                                      >
                                        <CheckboxMark checked={checked} />
                                        <span className="studio-line-label">
                                          <strong className={line.isSubtotal ? "subtotal" : ""}>{line.label}</strong>
                                          <small>{line.code}</small>
                                        </span>
                                      </button>
                                    );
                                  })}
                                </div>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </section>

                {/* Ratios */}
                <section className="studio-card">
                  <button
                    aria-expanded={Boolean(expandedSections.ratios)}
                    className="studio-card-header"
                    onClick={() => toggleSection("ratios")}
                    type="button"
                  >
                    <div>
                      <h3>Financial Ratios</h3>
                      <span>Grouped by category from the active run</span>
                    </div>
                    <span className="studio-chevron">{expandedSections.ratios ? "⌃" : "⌄"}</span>
                  </button>
                  {expandedSections.ratios && (
                    <div className="studio-card-content studio-ratio-groups">
                      {ratioGroups.map(([category, items]) => {
                        const visibleItems = items.filter((item) =>
                          matches(`${category} ${item.name} ${item.code}`),
                        );
                        if (query.length > 0 && visibleItems.length === 0) return null;
                        const allCatSelected = items.every((item) => selectedRatios.includes(item.code));
                        return (
                          <div className="studio-ratio-group" key={category}>
                            <button
                              className="studio-cat-toggle"
                              onClick={() => toggleRatiosCategory(category)}
                              type="button"
                            >
                              <CheckboxMark checked={allCatSelected} />
                              <span>{category}</span>
                              <small>
                                {items.filter((i) => selectedRatios.includes(i.code)).length}/{items.length}
                              </small>
                            </button>
                            <div className="studio-pill-row">
                              {visibleItems.map((ratio) => {
                                const checked = selectedRatios.includes(ratio.code);
                                return (
                                  <motion.button
                                    className={checked ? "studio-check-pill active" : "studio-check-pill"}
                                    key={ratio.code}
                                    onClick={() => toggleRatio(ratio.code)}
                                    type="button"
                                    whileTap={{ scale: 0.97 }}
                                  >
                                    <CheckboxMark checked={checked} />
                                    <span>{ratio.name}</span>
                                  </motion.button>
                                );
                              })}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </section>

                {/* Governance & Audit */}
                <section className="studio-card">
                  <button
                    aria-expanded={Boolean(expandedSections.governance)}
                    className="studio-card-header"
                    onClick={() => toggleSection("governance")}
                    type="button"
                  >
                    <div>
                      <h3>Governance &amp; Audit</h3>
                      <span>Traceability tables and verification checks</span>
                    </div>
                    <span className="studio-chevron">{expandedSections.governance ? "⌃" : "⌄"}</span>
                  </button>
                  {expandedSections.governance && (
                    <div className="studio-card-content studio-option-grid">
                      {GOVERNANCE_META.filter((item) => matches(`${item.label} ${item.description}`)).map((item) => {
                        const checked = governance[item.key];
                        const countBadge =
                          item.key === "sanity_checks"
                            ? `${run.checks.length} checks`
                            : item.key === "exceptions"
                              ? `${run.audit_exceptions.length} flagged`
                              : item.key === "ledger_mapping"
                                ? `${run.mappings.length} accounts`
                                : `${run.trial_balance.length} rows`;
                        return (
                          <button
                            className={checked ? "studio-option-card active" : "studio-option-card"}
                            key={item.key}
                            onClick={() =>
                              setGovernance((current) => ({ ...current, [item.key]: !current[item.key] }))
                            }
                            type="button"
                          >
                            <CheckboxMark checked={checked} />
                            <span className="studio-option-copy">
                              <strong>{item.label}</strong>
                              <small>{item.description}</small>
                            </span>
                            <span className="studio-badge">{countBadge}</span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </section>

                {/* Software-Specific Options */}
                <section className="studio-card">
                  <button
                    aria-expanded={Boolean(expandedSections.options)}
                    className="studio-card-header"
                    onClick={() => toggleSection("options")}
                    type="button"
                  >
                    <div>
                      <h3>{target === "excel" ? "Excel Workbook Preferences" : "Power BI Star-Schema Pack Options"}</h3>
                      <span>
                        {target === "excel"
                          ? "Layout, formulas, and number presentation"
                          : "Select star-schema CSV tables and companion guides"}
                      </span>
                    </div>
                    <span className="studio-chevron">{expandedSections.options ? "⌃" : "⌄"}</span>
                  </button>
                  {expandedSections.options && (
                    <div className="studio-card-content">
                      {target === "excel" ? (
                        <div className="studio-option-grid">
                          {matches("executive cover sheet") && (
                            <button
                              className={excelOptions.include_cover_sheet ? "studio-option-card active" : "studio-option-card"}
                              onClick={() =>
                                setExcelOptions((current) => ({
                                  ...current,
                                  include_cover_sheet: !current.include_cover_sheet,
                                }))
                              }
                              type="button"
                            >
                              <CheckboxMark checked={excelOptions.include_cover_sheet} />
                              <span className="studio-option-copy">
                                <strong>Executive Cover Sheet</strong>
                                <small>Summary metadata, framework, periods, and filter notes</small>
                              </span>
                            </button>
                          )}
                          {matches("live excel formulas") && (
                            <button
                              className={excelOptions.include_formulas ? "studio-option-card active" : "studio-option-card"}
                              onClick={() =>
                                setExcelOptions((current) => ({
                                  ...current,
                                  include_formulas: !current.include_formulas,
                                }))
                              }
                              type="button"
                            >
                              <CheckboxMark checked={excelOptions.include_formulas} />
                              <span className="studio-option-copy">
                                <strong>Live Excel Formulas</strong>
                                <small>Enabled for unfiltered sheets; filtered sheets keep exact values</small>
                              </span>
                            </button>
                          )}
                          {matches("freeze panes") && (
                            <button
                              className={excelOptions.freeze_panes ? "studio-option-card active" : "studio-option-card"}
                              onClick={() =>
                                setExcelOptions((current) => ({
                                  ...current,
                                  freeze_panes: !current.freeze_panes,
                                }))
                              }
                              type="button"
                            >
                              <CheckboxMark checked={excelOptions.freeze_panes} />
                              <span className="studio-option-copy">
                                <strong>Freeze Panes</strong>
                                <small>Lock table headers and line labels while scrolling</small>
                              </span>
                            </button>
                          )}
                          {matches("number format indian international") && (
                            <div className="studio-format-control">
                              <span className="studio-field-label">Number format</span>
                              <div className="studio-format-pills">
                                {(["INDIAN", "INTERNATIONAL"] as NumberFormatStyle[]).map((style) => (
                                  <button
                                    className={
                                      excelOptions.number_format === style
                                        ? "studio-check-pill active"
                                        : "studio-check-pill"
                                    }
                                    key={style}
                                    onClick={() =>
                                      setExcelOptions((current) => ({ ...current, number_format: style }))
                                    }
                                    type="button"
                                  >
                                    <span>{style === "INDIAN" ? "Indian (##,##,##0)" : "International (#,##0)"}</span>
                                  </button>
                                ))}
                              </div>
                            </div>
                          )}
                        </div>
                      ) : (
                        <div className="studio-pbi-wrap">
                          <div className="studio-option-grid">
                            {POWERBI_TABLE_META.filter((item) => matches(`${item.label} ${item.description}`)).map((item) => {
                              const checked = powerbiOptions.tables.includes(item.key);
                              return (
                                <button
                                  className={checked ? "studio-option-card active" : "studio-option-card"}
                                  key={item.key}
                                  onClick={() => togglePowerBITable(item.key)}
                                  type="button"
                                >
                                  <CheckboxMark checked={checked} />
                                  <span className="studio-option-copy">
                                    <strong className="mono">{item.label}.csv</strong>
                                    <small>{item.description}</small>
                                  </span>
                                </button>
                              );
                            })}
                          </div>
                          <div className="studio-pill-row studio-pbi-companions">
                            <button
                              className={powerbiOptions.include_dax_guide ? "studio-check-pill active" : "studio-check-pill"}
                              onClick={() =>
                                setPowerbiOptions((current) => ({
                                  ...current,
                                  include_dax_guide: !current.include_dax_guide,
                                }))
                              }
                              type="button"
                            >
                              <CheckboxMark checked={powerbiOptions.include_dax_guide} />
                              <span>DAX Measures Guide (.txt)</span>
                            </button>
                            <button
                              className={powerbiOptions.include_schema_json ? "studio-check-pill active" : "studio-check-pill"}
                              onClick={() =>
                                setPowerbiOptions((current) => ({
                                  ...current,
                                  include_schema_json: !current.include_schema_json,
                                }))
                              }
                              type="button"
                            >
                              <CheckboxMark checked={powerbiOptions.include_schema_json} />
                              <span>Schema Manifest (.json)</span>
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                </section>
              </div>

              {/* Footer */}
              <footer className="studio-footer">
                <span className="studio-footer-hint">
                  {canContinue
                    ? anyCustomRowFilter
                      ? "Custom row selection active — official engine subtotals will be preserved."
                      : "Ready to review your export configuration."
                    : selectedPeriods.length === 0
                      ? "Select at least 1 reporting period to continue."
                      : "Select at least 1 item to continue."}
                </span>
                <div className="studio-footer-actions">
                  <motion.button className="glass-button" onClick={onClose} type="button" whileTap={{ scale: 0.97 }}>
                    Cancel
                  </motion.button>
                  <motion.button
                    className="glass-button primary-button"
                    disabled={!canContinue}
                    onClick={() => { setSubmitError(""); setStep("confirm"); }}
                    type="button"
                    whileTap={{ scale: 0.97 }}
                  >
                    Continue →
                  </motion.button>
                </div>
              </footer>
            </motion.div>
          ) : (
            <motion.div
              animate={{ opacity: 1, x: 0 }}
              className="studio-step studio-confirm-step"
              exit={{ opacity: 0, x: 18 }}
              initial={{ opacity: 0, x: 18 }}
              key="step-confirm"
              transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
            >
              <div className="studio-confirm-body">
                <p className="eyebrow">Step 2 of 2 · Review export</p>
                <h3>Apply changes and generate report?</h3>
                <p className="studio-confirm-subtitle">
                  Confirm the exact scope below before generating your deterministic export package.
                </p>

                <div className="studio-summary-grid">
                  <div className="studio-summary-item">
                    <span>Target software</span>
                    <strong>{target === "excel" ? "Excel Workbook (.xlsx)" : "Power BI Pack (.zip)"}</strong>
                  </div>
                  <div className="studio-summary-item">
                    <span>Reporting framework</span>
                    <strong>{frameworkDisplayLabel(framework)}</strong>
                  </div>
                  <div className="studio-summary-item">
                    <span>Selected periods</span>
                    <strong>{selectedPeriods.join(", ")}</strong>
                  </div>
                  <div className="studio-summary-item">
                    <span>Included rows &amp; ratios</span>
                    <strong>{selectedRowsCount} statement rows · {selectedRatiosCount} ratios</strong>
                  </div>
                  <div className="studio-summary-item wide">
                    <span>{target === "excel" ? "Included worksheets" : "Included pack artifacts"}</span>
                    <strong>
                      {(target === "excel" ? includedExcelSheets : includedPowerBIArtifacts).join(" · ")}
                    </strong>
                  </div>
                  <div className="studio-summary-item wide">
                    <span>Active options</span>
                    <strong>
                      {target === "excel"
                        ? [
                            excelOptions.number_format === "INDIAN" ? "Indian format" : "International format",
                            excelOptions.include_formulas ? "Live formulas" : "Exact values",
                            excelOptions.freeze_panes ? "Freeze panes" : "No freeze panes",
                            hideZeroRows ? "Hide zero rows" : "Show zero rows",
                          ].join(" · ")
                        : [
                            `${powerbiOptions.tables.length} CSV tables`,
                            powerbiOptions.include_dax_guide ? "DAX guide" : "No DAX guide",
                            powerbiOptions.include_schema_json ? "Schema JSON" : "No schema JSON",
                            hideZeroRows ? "Hide zero rows" : "Show zero rows",
                          ].join(" · ")}
                    </strong>
                  </div>
                </div>

                {anyCustomRowFilter && (
                  <p className="studio-preserve-note">
                    Custom row selection applied — official engine subtotals and totals are preserved without recalculation.
                  </p>
                )}

                {submitError && (
                  <p className="form-error studio-submit-error" role="alert">
                    {submitError}
                  </p>
                )}
              </div>

              <footer className="studio-footer">
                <span className="studio-footer-hint">
                  Going back preserves every checkbox, search filter, and option.
                </span>
                <div className="studio-footer-actions">
                  <motion.button
                    className="glass-button"
                    disabled={isGenerating}
                    onClick={() => { setSubmitError(""); setStep("select"); }}
                    type="button"
                    whileTap={{ scale: 0.97 }}
                  >
                    No, Edit Selection
                  </motion.button>
                  <motion.button
                    className="glass-button primary-button"
                    disabled={isGenerating}
                    onClick={() => { void handleGenerateReport(); }}
                    type="button"
                    whileTap={{ scale: 0.97 }}
                  >
                    {isGenerating ? (
                      <>
                        <span className="button-spinner" /> Generating…
                      </>
                    ) : (
                      "Yes, Generate Report"
                    )}
                  </motion.button>
                </div>
              </footer>
            </motion.div>
          )}
        </AnimatePresence>
      </motion.section>
    </motion.div>
  );
}

import { useEffect, useMemo, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  ApiError,
  exportRunBundle,
  exportRunExcel,
  exportRunPowerBI,
  exportRunPowerBIPro,
} from "./api";
import type {
  DisplayScale,
  ExportConfig,
  ExportFramework,
  ExportTarget,
  Framework,
  PowerBITable,
  Project,
  RatioResult,
  RunSnapshot,
  Statement,
  StatementKey,
} from "./api";
import { GlassSegmentedControl } from "./GlassSegmentedControl";
import { GlassSelect } from "./GlassSelect";
import { LIQUID_SPRING, MICRO_TRANSITION, TAP_SCALE } from "./motion";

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

type ActivePanel = "excel" | "powerbi";
type ViewTab = "all" | "reports" | "native";
type ExcelPresetId = "full_audit" | "investor_deck" | "bank_credit" | "audit_attention";
type PowerBIPresetId = "bi_star_schema" | "exec_dashboard" | "audit_variance_bi";
type PresetId = ExcelPresetId | PowerBIPresetId | "complete_bundle";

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

interface SharedReportState {
  framework: ExportFramework;
  periods: string[];
  includePnl: boolean;
  includeBalanceSheet: boolean;
  includeCashFlow: boolean;
  includeRatios: boolean;
  includeChecks: boolean;
  includeAuditTrail: boolean;
  selectedLines: Record<StatementKey, string[]>;
  selectedRatios: string[];
  hideZeroRows: boolean;
}

interface ExcelPanelConfig extends SharedReportState {
  includeDupontAnalysis: boolean;
  includeWorkingCapital: boolean;
  includeExecutiveSummary: boolean;
  useLiveFormulas: boolean;
  numberFormatStyle: "indian" | "international";
  includePrintHeadersFooters: boolean;
  freezePanes: boolean;
  includeYoyVariance: boolean;
  includeCommonSize: boolean;
  includeCharts: boolean;
  wallStreetColorCoding: boolean;
  displayScale: DisplayScale;
  enableRowGrouping: boolean;
  enableConditionalFormatting: boolean;
  protectFormulas: boolean;
}

interface PowerBiPanelConfig extends SharedReportState {
  includeStarSchemaDims: boolean;
  includeDaxMeasures: boolean;
  includePowerQueryScript: boolean;
  includeRelationshipsManifest: boolean;
  includeSemanticModelTmdl: boolean;
  includeReport: boolean;
  fyStartMonth: number;
}

const EXCEL_STORAGE_KEY = "balanciv.export-studio.excel.v1";
const POWERBI_STORAGE_KEY = "balanciv.export-studio.powerbi.v1";

const STATEMENT_META: Array<{
  key: StatementKey;
  type: Statement["statement_type"];
  label: string;
  shortLabel: string;
  excelTabName: string;
  pbiTableName: PowerBITable;
  description: string;
}> = [
  {
    key: "pnl",
    type: "PROFIT_AND_LOSS",
    label: "Profit & Loss (P&L)",
    shortLabel: "Profit & Loss",
    excelTabName: "Profit & Loss",
    pbiTableName: "fact_pnl",
    description: "Revenue, direct costs, operating expenses, and net profit",
  },
  {
    key: "balance_sheet",
    type: "BALANCE_SHEET",
    label: "Balance Sheet",
    shortLabel: "Balance Sheet",
    excelTabName: "Balance Sheet",
    pbiTableName: "fact_balance_sheet",
    description: "Assets, liabilities, and equity position by period",
  },
  {
    key: "cash_flow",
    type: "CASH_FLOW",
    label: "Cash Flow Statement",
    shortLabel: "Cash Flow",
    excelTabName: "Cash Flow",
    pbiTableName: "fact_cash_flow",
    description: "Operating, investing, and financing cash movements",
  },
];

const DISPLAY_SCALE_OPTIONS: Array<{ value: DisplayScale; label: string }> = [
  { value: "units", label: "Exact Units" },
  { value: "thousands", label: "Thousands (K)" },
  { value: "lakhs", label: "Lakhs" },
  { value: "millions", label: "Millions (M)" },
  { value: "crores", label: "Crores" },
];

const FRAMEWORK_OPTIONS: Array<{ value: ExportFramework; label: string }> = [
  { value: "IND_AS", label: "Ind AS · Schedule III" },
  { value: "US_GAAP", label: "US GAAP" },
  { value: "IFRS", label: "IFRS" },
];

const FY_START_MONTH_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "1", label: "1 — January (Calendar Year)" },
  { value: "2", label: "2 — February" },
  { value: "3", label: "3 — March" },
  { value: "4", label: "4 — April (Indian FY)" },
  { value: "5", label: "5 — May" },
  { value: "6", label: "6 — June" },
  { value: "7", label: "7 — July" },
  { value: "8", label: "8 — August" },
  { value: "9", label: "9 — September" },
  { value: "10", label: "10 — October" },
  { value: "11", label: "11 — November" },
  { value: "12", label: "12 — December" },
];

function fyStartMonthLabel(month: number): string {
  return (
    FY_START_MONTH_OPTIONS.find((item) => Number(item.value) === month)?.label ??
    "4 — April (Indian FY)"
  );
}

function sanitizeFyStartMonth(value: unknown, fallback: number): number {
  if (typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= 12) {
    return value;
  }
  return fallback;
}

const TARGET_OPTIONS: Array<{ key: ExportTarget; label: string }> = [
  { key: "excel", label: "Excel (.xlsx)" },
  { key: "powerbi", label: "Power BI (.zip)" },
  { key: "both", label: "Both (Excel + Power BI)" },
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

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function readStoredConfig(key: string): Record<string, unknown> | null {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    return isRecord(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

function sanitizeBoolean(value: unknown, fallback: boolean): boolean {
  return typeof value === "boolean" ? value : fallback;
}

function sanitizeDisplayScale(value: unknown, fallback: DisplayScale): DisplayScale {
  if (
    value === "units" ||
    value === "thousands" ||
    value === "lakhs" ||
    value === "millions" ||
    value === "crores"
  ) {
    return value;
  }
  return fallback;
}

function sanitizeFramework(value: unknown, fallback: ExportFramework): ExportFramework {
  if (value === "IND_AS" || value === "US_GAAP" || value === "IFRS") return value;
  return fallback;
}

function sanitizePeriods(value: unknown, available: string[]): string[] {
  if (!Array.isArray(value)) return available;
  const allowed = new Set(available);
  const kept = value.filter((item): item is string => typeof item === "string" && allowed.has(item));
  return kept.length > 0 ? [...new Set(kept)] : available;
}

function sanitizeCodeList(value: unknown, available: string[]): string[] {
  if (!Array.isArray(value)) return available;
  const allowed = new Set(available);
  return [...new Set(value.filter((item): item is string => typeof item === "string" && allowed.has(item)))];
}

function buildInitialExcelConfig(
  run: RunSnapshot,
  availablePeriods: string[],
  statementCatalog: Record<StatementKey, StatementLineOption[]>,
  ratioCatalog: RatioOption[],
): ExcelPanelConfig {
  const defaultFramework = toExportFramework(run.framework);
  const defaultFormat: "indian" | "international" =
    run.statements[0]?.currency === "INR" ? "indian" : "international";
  const allPnl = statementCatalog.pnl.map((line) => line.code);
  const allBs = statementCatalog.balance_sheet.map((line) => line.code);
  const allCf = statementCatalog.cash_flow.map((line) => line.code);
  const allRatios = ratioCatalog.map((ratio) => ratio.code);
  const stored = readStoredConfig(EXCEL_STORAGE_KEY);
  const storedLines = stored && isRecord(stored.selectedLines) ? stored.selectedLines : null;

  return {
    framework: sanitizeFramework(stored?.framework, defaultFramework),
    periods: sanitizePeriods(stored?.periods, availablePeriods),
    includePnl: sanitizeBoolean(stored?.includePnl, true),
    includeBalanceSheet: sanitizeBoolean(stored?.includeBalanceSheet, true),
    includeCashFlow: sanitizeBoolean(stored?.includeCashFlow, true),
    includeRatios: sanitizeBoolean(stored?.includeRatios, true),
    includeChecks: sanitizeBoolean(stored?.includeChecks, true),
    includeAuditTrail: sanitizeBoolean(stored?.includeAuditTrail, true),
    includeDupontAnalysis: sanitizeBoolean(stored?.includeDupontAnalysis, false),
    includeWorkingCapital: sanitizeBoolean(stored?.includeWorkingCapital, false),
    includeExecutiveSummary: sanitizeBoolean(stored?.includeExecutiveSummary, true),
    useLiveFormulas: sanitizeBoolean(stored?.useLiveFormulas, true),
    numberFormatStyle:
      stored?.numberFormatStyle === "indian" || stored?.numberFormatStyle === "international"
        ? stored.numberFormatStyle
        : defaultFormat,
    includePrintHeadersFooters: sanitizeBoolean(stored?.includePrintHeadersFooters, true),
    freezePanes: sanitizeBoolean(stored?.freezePanes, true),
    includeYoyVariance: sanitizeBoolean(stored?.includeYoyVariance, true),
    includeCommonSize: sanitizeBoolean(stored?.includeCommonSize, false),
    includeCharts: sanitizeBoolean(stored?.includeCharts, true),
    wallStreetColorCoding: sanitizeBoolean(stored?.wallStreetColorCoding, true),
    displayScale: sanitizeDisplayScale(stored?.displayScale, "units"),
    enableRowGrouping: sanitizeBoolean(stored?.enableRowGrouping, true),
    enableConditionalFormatting: sanitizeBoolean(stored?.enableConditionalFormatting, true),
    protectFormulas: sanitizeBoolean(stored?.protectFormulas, false),
    selectedLines: {
      pnl: storedLines ? sanitizeCodeList(storedLines.pnl, allPnl) : allPnl,
      balance_sheet: storedLines ? sanitizeCodeList(storedLines.balance_sheet, allBs) : allBs,
      cash_flow: storedLines ? sanitizeCodeList(storedLines.cash_flow, allCf) : allCf,
    },
    selectedRatios: stored ? sanitizeCodeList(stored.selectedRatios, allRatios) : allRatios,
    hideZeroRows: sanitizeBoolean(stored?.hideZeroRows, false),
  };
}

function buildInitialPowerBiConfig(
  run: RunSnapshot,
  availablePeriods: string[],
  statementCatalog: Record<StatementKey, StatementLineOption[]>,
  ratioCatalog: RatioOption[],
): PowerBiPanelConfig {
  const defaultFramework = toExportFramework(run.framework);
  const allPnl = statementCatalog.pnl.map((line) => line.code);
  const allBs = statementCatalog.balance_sheet.map((line) => line.code);
  const allCf = statementCatalog.cash_flow.map((line) => line.code);
  const allRatios = ratioCatalog.map((ratio) => ratio.code);
  const stored = readStoredConfig(POWERBI_STORAGE_KEY);
  const storedLines = stored && isRecord(stored.selectedLines) ? stored.selectedLines : null;

  return {
    framework: sanitizeFramework(stored?.framework, defaultFramework),
    periods: sanitizePeriods(stored?.periods, availablePeriods),
    includePnl: sanitizeBoolean(stored?.includePnl, true),
    includeBalanceSheet: sanitizeBoolean(stored?.includeBalanceSheet, true),
    includeCashFlow: sanitizeBoolean(stored?.includeCashFlow, true),
    includeRatios: sanitizeBoolean(stored?.includeRatios, true),
    includeChecks: sanitizeBoolean(stored?.includeChecks, true),
    includeAuditTrail: sanitizeBoolean(stored?.includeAuditTrail, true),
    includeStarSchemaDims: sanitizeBoolean(stored?.includeStarSchemaDims, true),
    includeDaxMeasures: sanitizeBoolean(stored?.includeDaxMeasures, true),
    includePowerQueryScript: sanitizeBoolean(stored?.includePowerQueryScript, true),
    includeRelationshipsManifest: sanitizeBoolean(stored?.includeRelationshipsManifest, true),
    includeSemanticModelTmdl: sanitizeBoolean(stored?.includeSemanticModelTmdl, true),
    includeReport: sanitizeBoolean(stored?.includeReport, true),
    fyStartMonth: sanitizeFyStartMonth(stored?.fyStartMonth, 4),
    selectedLines: {
      pnl: storedLines ? sanitizeCodeList(storedLines.pnl, allPnl) : allPnl,
      balance_sheet: storedLines ? sanitizeCodeList(storedLines.balance_sheet, allBs) : allBs,
      cash_flow: storedLines ? sanitizeCodeList(storedLines.cash_flow, allCf) : allCf,
    },
    selectedRatios: stored ? sanitizeCodeList(stored.selectedRatios, allRatios) : allRatios,
    hideZeroRows: sanitizeBoolean(stored?.hideZeroRows, false),
  };
}

function getStatementEnabled(config: SharedReportState, key: StatementKey): boolean {
  if (key === "pnl") return config.includePnl;
  if (key === "balance_sheet") return config.includeBalanceSheet;
  return config.includeCashFlow;
}

function setStatementEnabledFlag<T extends SharedReportState>(
  config: T,
  key: StatementKey,
  value: boolean,
): T {
  if (key === "pnl") return { ...config, includePnl: value };
  if (key === "balance_sheet") return { ...config, includeBalanceSheet: value };
  return { ...config, includeCashFlow: value };
}

function listExcelTabs(config: ExcelPanelConfig): string[] {
  const tabs: string[] = [];
  if (config.includeExecutiveSummary) tabs.push("Executive Summary");
  if (config.includePnl) tabs.push("Profit & Loss");
  if (config.includeBalanceSheet) tabs.push("Balance Sheet");
  if (config.includeCashFlow) tabs.push("Cash Flow");
  if (config.includeRatios && config.selectedRatios.length > 0) tabs.push("Financial Ratios");
  if (config.includeDupontAnalysis) tabs.push("DuPont Analysis");
  if (config.includeWorkingCapital) tabs.push("Working Capital & CCC");
  if (config.includeChecks) tabs.push("Sanity Checks");
  if (config.includeAuditTrail) tabs.push("Audit Trail");
  return tabs;
}

function listPowerBiArtifacts(config: PowerBiPanelConfig): {
  tables: PowerBITable[];
  files: string[];
} {
  const tables: PowerBITable[] = [];
  const files: string[] = [];
  if (config.includePnl) {
    tables.push("fact_pnl");
    files.push("fact_pnl.csv");
  }
  if (config.includeBalanceSheet) {
    tables.push("fact_balance_sheet");
    files.push("fact_balance_sheet.csv");
  }
  if (config.includeCashFlow) {
    tables.push("fact_cash_flow");
    files.push("fact_cash_flow.csv");
  }
  if (config.includeRatios && config.selectedRatios.length > 0) {
    tables.push("fact_ratios");
    files.push("fact_ratios.csv");
  }
  if (config.includeChecks) {
    tables.push("fact_checks");
    files.push("fact_checks.csv");
  }
  if (config.includeAuditTrail) {
    tables.push("fact_audit_trail");
    files.push("fact_audit_trail.csv");
  }
  if (config.includeStarSchemaDims) {
    tables.push("dim_accounts", "dim_periods", "dim_statement_lines");
    files.push("dim_accounts.csv", "dim_periods.csv", "dim_statement_lines.csv");
  }
  if (config.includeDaxMeasures) files.push("dax_measures.dax");
  if (config.includePowerQueryScript) files.push("load_balanciv.pq");
  if (config.includeRelationshipsManifest) files.push("relationships.json", "README_POWERBI.txt");
  if (config.includeSemanticModelTmdl) {
    files.push("dim_calendar.tmdl", "dim_statement_layout.tmdl", "_measures.tmdl");
  }
  if (config.includeSemanticModelTmdl && config.includeReport) {
    files.push("pbip/Balanciv.pbip");
  }
  return { tables, files };
}

function buildFilteredLineItems(
  config: SharedReportState,
  statementCatalog: Record<StatementKey, StatementLineOption[]>,
): Partial<Record<StatementKey, string[]>> {
  const result: Partial<Record<StatementKey, string[]>> = {};
  for (const meta of STATEMENT_META) {
    if (!getStatementEnabled(config, meta.key)) continue;
    const picked = config.selectedLines[meta.key];
    if (picked.length > 0 && picked.length < statementCatalog[meta.key].length) {
      result[meta.key] = picked;
    }
  }
  return result;
}

function hasCustomRowSelection(
  config: SharedReportState,
  statementCatalog: Record<StatementKey, StatementLineOption[]>,
): boolean {
  return (
    config.hideZeroRows ||
    STATEMENT_META.some(
      (meta) =>
        getStatementEnabled(config, meta.key) &&
        config.selectedLines[meta.key].length > 0 &&
        config.selectedLines[meta.key].length < statementCatalog[meta.key].length,
    )
  );
}

function countSelectedRows(config: SharedReportState): number {
  return STATEMENT_META.reduce(
    (sum, meta) =>
      sum + (getStatementEnabled(config, meta.key) ? config.selectedLines[meta.key].length : 0),
    0,
  );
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

  const [step, setStep] = useState<"select" | "confirm">("select");
  const [target, setTarget] = useState<ExportTarget>(initialTarget);
  const [bothSubPanel, setBothSubPanel] = useState<ActivePanel>("excel");
  const [viewTab, setViewTab] = useState<ViewTab>("all");

  // Completely independent persistent configs — zero reset when switching tabs or reopening.
  const [excelConfig, setExcelConfig] = useState<ExcelPanelConfig>(() =>
    buildInitialExcelConfig(run, availablePeriods, statementCatalog, ratioCatalog),
  );
  const [powerBiConfig, setPowerBiConfig] = useState<PowerBiPanelConfig>(() =>
    buildInitialPowerBiConfig(run, availablePeriods, statementCatalog, ratioCatalog),
  );

  const [searchQuery, setSearchQuery] = useState("");
  const [expandedStatements, setExpandedStatements] = useState<Record<StatementKey, boolean>>({
    pnl: false,
    balance_sheet: false,
    cash_flow: false,
  });
  const [suggestionIndex, setSuggestionIndex] = useState(0);
  const [suggestionPaused, setSuggestionPaused] = useState(false);
  const [isGenerating, setIsGenerating] = useState(false);
  const [isGeneratingPro, setIsGeneratingPro] = useState(false);
  const [submitError, setSubmitError] = useState("");
  const [pbiProError, setPbiProError] = useState("");

  const activePanel: ActivePanel = target === "both" ? bothSubPanel : target;
  const activeConfig: SharedReportState = activePanel === "excel" ? excelConfig : powerBiConfig;

  useEffect(() => {
    try {
      window.localStorage.setItem(EXCEL_STORAGE_KEY, JSON.stringify(excelConfig));
    } catch {
      // Ignore storage quota/privacy mode errors silently.
    }
  }, [excelConfig]);

  useEffect(() => {
    try {
      window.localStorage.setItem(POWERBI_STORAGE_KEY, JSON.stringify(powerBiConfig));
    } catch {
      // Ignore storage quota/privacy mode errors silently.
    }
  }, [powerBiConfig]);

  const suggestions = useMemo<SuggestionItem[]>(() => {
    if (target === "excel") {
      const list: SuggestionItem[] = [
        {
          id: "excel-investor",
          label: "Recommended: Investor Deck — P&L, Balance Sheet & Profitability Ratios",
          preset: "investor_deck",
        },
        {
          id: "excel-credit",
          label: "Recommended: Bank Credit — Balance Sheet, Cash Flow & Liquidity Ratios",
          preset: "bank_credit",
        },
        {
          id: "excel-audit",
          label: "Recommended: Full Audit — All 7 Tabs, Formulas & Print Headers",
          preset: "full_audit",
        },
      ];
      if (run.audit_exceptions.length > 0) {
        list.unshift({
          id: "excel-exceptions",
          label: `Recommended: Include Sanity Checks & ${run.audit_exceptions.length} Audit Exception${run.audit_exceptions.length === 1 ? "" : "s"}`,
          preset: "audit_attention",
        });
      }
      return list;
    }
    if (target === "powerbi") {
      return [
        {
          id: "pbi-star",
          label: "Recommended: BI Star Schema — All Fact/Dim CSVs, DAX, Power Query & Relationships",
          preset: "bi_star_schema",
        },
        {
          id: "pbi-exec",
          label: "Recommended: Executive Dashboard — P&L, Balance Sheet, Ratios & DAX Measures",
          preset: "exec_dashboard",
        },
        {
          id: "pbi-audit",
          label: "Recommended: Audit & Variance BI — All Statements, Checks & Audit Trail CSVs",
          preset: "audit_variance_bi",
        },
      ];
    }
    return [
      {
        id: "both-audit",
        label: "Recommended: Complete Audit Bundle — Full Excel Workbook + Power BI Star Schema",
        preset: "complete_bundle",
      },
    ];
  }, [run.audit_exceptions.length, target]);

  useEffect(() => {
    setSuggestionIndex(0);
  }, [target]);

  useEffect(() => {
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented && !isGenerating) {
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
  const matches = (text: string): boolean =>
    query.length === 0 || text.toLocaleLowerCase().includes(query);

  const activeSuggestion = suggestions[suggestionIndex % suggestions.length];

  function updateActiveConfig(updater: (current: SharedReportState) => SharedReportState) {
    if (activePanel === "excel") {
      setExcelConfig((current) => ({ ...current, ...updater(current) }));
    } else {
      setPowerBiConfig((current) => ({ ...current, ...updater(current) }));
    }
  }

  function togglePeriod(period: string) {
    updateActiveConfig((current) => ({
      ...current,
      periods: current.periods.includes(period)
        ? current.periods.filter((item) => item !== period)
        : [...current.periods, period],
    }));
  }

  function toggleStatementWhole(key: StatementKey) {
    const nextEnabled = !getStatementEnabled(activeConfig, key);
    updateActiveConfig((current) => ({
      ...setStatementEnabledFlag(current, key, nextEnabled),
      selectedLines: {
        ...current.selectedLines,
        [key]: nextEnabled ? statementCatalog[key].map((line) => line.code) : [],
      },
    }));
  }

  function toggleStatementLine(key: StatementKey, code: string) {
    updateActiveConfig((current) => {
      const existing = current.selectedLines[key];
      const next = existing.includes(code)
        ? existing.filter((item) => item !== code)
        : [...existing, code];
      return {
        ...setStatementEnabledFlag(current, key, next.length > 0),
        selectedLines: { ...current.selectedLines, [key]: next },
      };
    });
  }

  function toggleRatio(code: string) {
    updateActiveConfig((current) => {
      const next = current.selectedRatios.includes(code)
        ? current.selectedRatios.filter((item) => item !== code)
        : [...current.selectedRatios, code];
      return { ...current, includeRatios: next.length > 0, selectedRatios: next };
    });
  }

  function toggleRatiosCategory(category: RatioResult["category"]) {
    const categoryCodes = ratioCatalog.filter((r) => r.category === category).map((r) => r.code);
    const allSelected = categoryCodes.every((code) => activeConfig.selectedRatios.includes(code));
    updateActiveConfig((current) => {
      const next = allSelected
        ? current.selectedRatios.filter((code) => !categoryCodes.includes(code))
        : [...new Set([...current.selectedRatios, ...categoryCodes])];
      return { ...current, includeRatios: next.length > 0, selectedRatios: next };
    });
  }

  function allLinesMap(): Record<StatementKey, string[]> {
    return {
      pnl: statementCatalog.pnl.map((line) => line.code),
      balance_sheet: statementCatalog.balance_sheet.map((line) => line.code),
      cash_flow: statementCatalog.cash_flow.map((line) => line.code),
    };
  }

  function handleSelectAll() {
    setSubmitError("");
    const allRatios = ratioCatalog.map((r) => r.code);
    const applyExcel = () =>
      setExcelConfig((current) => ({
        ...current,
        periods: availablePeriods,
        includePnl: true,
        includeBalanceSheet: true,
        includeCashFlow: true,
        includeRatios: true,
        includeChecks: true,
        includeAuditTrail: true,
        includeDupontAnalysis: true,
        includeWorkingCapital: true,
        includeExecutiveSummary: true,
        useLiveFormulas: true,
        includePrintHeadersFooters: true,
        freezePanes: true,
        includeYoyVariance: true,
        includeCommonSize: true,
        includeCharts: true,
        wallStreetColorCoding: true,
        enableRowGrouping: true,
        enableConditionalFormatting: true,
        selectedLines: allLinesMap(),
        selectedRatios: allRatios,
      }));
    const applyPowerBi = () =>
      setPowerBiConfig((current) => ({
        ...current,
        periods: availablePeriods,
        includePnl: true,
        includeBalanceSheet: true,
        includeCashFlow: true,
        includeRatios: true,
        includeChecks: true,
        includeAuditTrail: true,
        includeStarSchemaDims: true,
        includeDaxMeasures: true,
        includePowerQueryScript: true,
        includeRelationshipsManifest: true,
        includeSemanticModelTmdl: true,
        selectedLines: allLinesMap(),
        selectedRatios: allRatios,
      }));

    if (target === "excel") applyExcel();
    else if (target === "powerbi") applyPowerBi();
    else {
      applyExcel();
      applyPowerBi();
    }
  }

  function handleDeselectAll() {
    setSubmitError("");
    const clearExcel = () =>
      setExcelConfig((current) => ({
        ...current,
        includePnl: false,
        includeBalanceSheet: false,
        includeCashFlow: false,
        includeRatios: false,
        includeChecks: false,
        includeAuditTrail: false,
        includeDupontAnalysis: false,
        includeWorkingCapital: false,
        includeExecutiveSummary: false,
        selectedLines: { pnl: [], balance_sheet: [], cash_flow: [] },
        selectedRatios: [],
      }));
    const clearPowerBi = () =>
      setPowerBiConfig((current) => ({
        ...current,
        includePnl: false,
        includeBalanceSheet: false,
        includeCashFlow: false,
        includeRatios: false,
        includeChecks: false,
        includeAuditTrail: false,
        includeStarSchemaDims: false,
        includeDaxMeasures: false,
        includePowerQueryScript: false,
        includeRelationshipsManifest: false,
        includeSemanticModelTmdl: false,
        selectedLines: { pnl: [], balance_sheet: [], cash_flow: [] },
        selectedRatios: [],
      }));

    if (target === "excel") clearExcel();
    else if (target === "powerbi") clearPowerBi();
    else {
      clearExcel();
      clearPowerBi();
    }
  }

  function applyPreset(preset: PresetId) {
    setSubmitError("");
    const allLines = allLinesMap();
    const allRatios = ratioCatalog.map((r) => r.code);

    if (preset === "full_audit") {
      setExcelConfig((current) => ({
        ...current,
        periods: availablePeriods,
        includePnl: true,
        includeBalanceSheet: true,
        includeCashFlow: true,
        includeRatios: true,
        includeChecks: true,
        includeAuditTrail: true,
        includeDupontAnalysis: true,
        includeWorkingCapital: true,
        includeExecutiveSummary: true,
        useLiveFormulas: true,
        includePrintHeadersFooters: true,
        freezePanes: true,
        includeYoyVariance: true,
        includeCommonSize: true,
        includeCharts: true,
        wallStreetColorCoding: true,
        enableRowGrouping: true,
        enableConditionalFormatting: true,
        selectedLines: allLines,
        selectedRatios: allRatios,
      }));
    } else if (preset === "investor_deck") {
      setExcelConfig((current) => ({
        ...current,
        periods: availablePeriods,
        includePnl: true,
        includeBalanceSheet: true,
        includeCashFlow: true,
        includeRatios: allRatios.length > 0,
        includeChecks: false,
        includeAuditTrail: false,
        includeDupontAnalysis: true,
        includeWorkingCapital: false,
        includeExecutiveSummary: true,
        includeCharts: true,
        includeYoyVariance: true,
        includeCommonSize: true,
        wallStreetColorCoding: true,
        includePrintHeadersFooters: true,
        selectedLines: allLines,
        selectedRatios: allRatios,
      }));
    } else if (preset === "bank_credit") {
      setExcelConfig((current) => ({
        ...current,
        periods: availablePeriods,
        includePnl: true,
        includeBalanceSheet: true,
        includeCashFlow: true,
        includeRatios: allRatios.length > 0,
        includeChecks: true,
        includeAuditTrail: false,
        includeDupontAnalysis: false,
        includeWorkingCapital: true,
        includeExecutiveSummary: true,
        includeCharts: true,
        includeYoyVariance: true,
        includePrintHeadersFooters: true,
        selectedLines: allLines,
        selectedRatios: allRatios,
      }));
    } else if (preset === "audit_attention") {
      setExcelConfig((current) => ({
        ...current,
        includeChecks: true,
        includeAuditTrail: true,
      }));
    } else if (preset === "bi_star_schema") {
      setPowerBiConfig((current) => ({
        ...current,
        periods: availablePeriods,
        includePnl: true,
        includeBalanceSheet: true,
        includeCashFlow: true,
        includeRatios: true,
        includeChecks: false,
        includeAuditTrail: true,
        includeStarSchemaDims: true,
        includeDaxMeasures: true,
        includePowerQueryScript: true,
        includeRelationshipsManifest: true,
        includeSemanticModelTmdl: true,
        selectedLines: allLines,
        selectedRatios: allRatios,
      }));
    } else if (preset === "exec_dashboard") {
      const keyRatios = ratioCatalog
        .filter((r) => r.category === "Profitability" || r.category === "Liquidity")
        .map((r) => r.code);
      setPowerBiConfig((current) => ({
        ...current,
        periods: availablePeriods,
        includePnl: true,
        includeBalanceSheet: true,
        includeCashFlow: false,
        includeRatios: keyRatios.length > 0,
        includeChecks: false,
        includeAuditTrail: false,
        includeStarSchemaDims: true,
        includeDaxMeasures: true,
        includePowerQueryScript: false,
        includeRelationshipsManifest: true,
        selectedLines: { pnl: allLines.pnl, balance_sheet: allLines.balance_sheet, cash_flow: [] },
        selectedRatios: keyRatios,
      }));
    } else if (preset === "audit_variance_bi") {
      setPowerBiConfig((current) => ({
        ...current,
        periods: availablePeriods,
        includePnl: true,
        includeBalanceSheet: true,
        includeCashFlow: true,
        includeRatios: true,
        includeChecks: true,
        includeAuditTrail: true,
        includeStarSchemaDims: true,
        includeDaxMeasures: true,
        includePowerQueryScript: true,
        includeRelationshipsManifest: true,
        selectedLines: allLines,
        selectedRatios: allRatios,
      }));
    } else if (preset === "complete_bundle") {
      handleSelectAll();
    }
  }

  const excelTabs = useMemo(() => listExcelTabs(excelConfig), [excelConfig]);
  const pbiAssets = useMemo(() => listPowerBiArtifacts(powerBiConfig), [powerBiConfig]);

  const isIngestionFailed =
    run.run.status === "INGESTION_FAILED" || run.status === "INGESTION_FAILED";
  const ingestionFailureMessage =
    run.audit_exceptions.find((exc) => exc.code === "INGESTION_FAILED")?.message ??
    "Exports are blocked because this run failed ingestion (critical amount parse errors or zero non-zero numeric rows).";

  const excelReady = excelConfig.periods.length > 0 && excelTabs.length > 0;
  const pbiReady = powerBiConfig.periods.length > 0 && pbiAssets.files.length > 0;
  const canContinue =
    !isIngestionFailed &&
    (target === "excel" ? excelReady : target === "powerbi" ? pbiReady : excelReady && pbiReady);

  const activeRowsCount = countSelectedRows(activeConfig);
  const activeRatiosCount = activeConfig.includeRatios ? activeConfig.selectedRatios.length : 0;
  const activeCustomRowFilter = hasCustomRowSelection(activeConfig, statementCatalog);
  const anyCustomRowFilter =
    (target !== "powerbi" && hasCustomRowSelection(excelConfig, statementCatalog)) ||
    (target !== "excel" && hasCustomRowSelection(powerBiConfig, statementCatalog));

  const pbiShortSummary = useMemo(() => {
    const extras: string[] = [];
    if (powerBiConfig.includeSemanticModelTmdl) extras.push("TMDL");
    if (powerBiConfig.includeDaxMeasures) extras.push("DAX");
    if (powerBiConfig.includePowerQueryScript) extras.push("PQ");
    const base = `${pbiAssets.files.length} BI file${pbiAssets.files.length === 1 ? "" : "s"}`;
    return extras.length > 0 ? `${base} + ${extras.join("/")}` : base;
  }, [
    pbiAssets.files.length,
    powerBiConfig.includeDaxMeasures,
    powerBiConfig.includePowerQueryScript,
    powerBiConfig.includeSemanticModelTmdl,
  ]);

  const footerSummary = useMemo(() => {
    if (target === "excel") {
      return `${excelTabs.length} Excel tab${excelTabs.length === 1 ? "" : "s"} selected`;
    }
    if (target === "powerbi") {
      return pbiShortSummary;
    }
    return `Excel (${excelTabs.length} tab${excelTabs.length === 1 ? "" : "s"}) + Power BI (${pbiAssets.files.length} file${pbiAssets.files.length === 1 ? "" : "s"})`;
  }, [excelTabs.length, pbiAssets.files.length, pbiShortSummary, target]);

  function buildExcelApiConfig(): ExportConfig {
    return {
      target: "excel",
      framework: excelConfig.framework,
      periods: excelConfig.periods,
      include_sections: {
        pnl: excelConfig.includePnl,
        balance_sheet: excelConfig.includeBalanceSheet,
        cash_flow: excelConfig.includeCashFlow,
        ratios: excelConfig.includeRatios && excelConfig.selectedRatios.length > 0,
        sanity_checks: excelConfig.includeChecks,
        exceptions: excelConfig.includeChecks,
        ledger_mapping: excelConfig.includeAuditTrail,
        audit_trail: excelConfig.includeAuditTrail,
        dupont_analysis: excelConfig.includeDupontAnalysis,
        working_capital: excelConfig.includeWorkingCapital,
      },
      selected_line_items: buildFilteredLineItems(excelConfig, statementCatalog),
      selected_ratios: excelConfig.includeRatios ? excelConfig.selectedRatios : [],
      hide_zero_rows: excelConfig.hideZeroRows,
      excel_options: {
        include_cover_sheet: excelConfig.includeExecutiveSummary,
        include_formulas: excelConfig.useLiveFormulas,
        number_format: excelConfig.numberFormatStyle === "indian" ? "INDIAN" : "INTERNATIONAL",
        freeze_panes: excelConfig.freezePanes,
        include_print_headers_footers: excelConfig.includePrintHeadersFooters,
        professional_sheet_names: true,
        include_yoy_variance: excelConfig.includeYoyVariance,
        include_common_size: excelConfig.includeCommonSize,
        include_charts: excelConfig.includeCharts,
        wall_street_color_coding: excelConfig.wallStreetColorCoding,
        display_scale: excelConfig.displayScale,
        enable_row_grouping: excelConfig.enableRowGrouping,
        enable_conditional_formatting: excelConfig.enableConditionalFormatting,
        protect_formulas: excelConfig.protectFormulas,
      },
      powerbi_options: {
        tables: [],
        include_dax_guide: false,
        include_schema_json: false,
      },
    };
  }

  function buildPowerBiApiConfig(): ExportConfig {
    return {
      target: "powerbi",
      framework: powerBiConfig.framework,
      periods: powerBiConfig.periods,
      include_sections: {
        pnl: powerBiConfig.includePnl,
        balance_sheet: powerBiConfig.includeBalanceSheet,
        cash_flow: powerBiConfig.includeCashFlow,
        ratios: powerBiConfig.includeRatios && powerBiConfig.selectedRatios.length > 0,
        sanity_checks: powerBiConfig.includeChecks,
        exceptions: powerBiConfig.includeChecks,
        ledger_mapping: powerBiConfig.includeAuditTrail,
        audit_trail: powerBiConfig.includeAuditTrail,
      },
      selected_line_items: buildFilteredLineItems(powerBiConfig, statementCatalog),
      selected_ratios: powerBiConfig.includeRatios ? powerBiConfig.selectedRatios : [],
      hide_zero_rows: powerBiConfig.hideZeroRows,
      excel_options: {
        include_cover_sheet: false,
        include_formulas: false,
        number_format: "INDIAN",
        freeze_panes: false,
      },
      powerbi_options: {
        tables: pbiAssets.tables,
        include_dax_guide: false,
        include_schema_json: false,
        include_star_schema_dims: powerBiConfig.includeStarSchemaDims,
        include_dax_measures: powerBiConfig.includeDaxMeasures,
        include_power_query_script: powerBiConfig.includePowerQueryScript,
        include_relationships_manifest: powerBiConfig.includeRelationshipsManifest,
        include_semantic_model_tmdl: powerBiConfig.includeSemanticModelTmdl,
        include_report: powerBiConfig.includeSemanticModelTmdl && powerBiConfig.includeReport,
        fy_start_month: powerBiConfig.fyStartMonth,
      },
    };
  }

  function triggerBlobDownload(blob: Blob, filename: string) {
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = filename;
    link.click();
    URL.revokeObjectURL(objectUrl);
  }

  async function handleDownloadPowerBIPro() {
    setIsGeneratingPro(true);
    setPbiProError("");
    const stem = run.run.source_filename.replace(/\.[^.]+$/, "");
    const fallbackFilename = `${stem}-powerbi-pro.zip`;
    try {
      const apiConfig =
        powerBiConfig.periods.length > 0 ? buildPowerBiApiConfig() : undefined;
      const result = await exportRunPowerBIPro(
        run.run.id,
        powerBiConfig.fyStartMonth,
        apiConfig,
        powerBiConfig.includeReport,
      );
      const filename = result.filename ?? fallbackFilename;
      triggerBlobDownload(result.blob, filename);
      onComplete({
        target: "powerbi",
        filename,
        frameworkLabel: frameworkDisplayLabel(powerBiConfig.framework),
        periods: powerBiConfig.periods.length > 0 ? powerBiConfig.periods : availablePeriods,
        detail: `Power BI Studio Pro${powerBiConfig.includeReport ? " + Executive Dashboard" : " (Model only)"} · FY starts ${fyStartMonthLabel(powerBiConfig.fyStartMonth)}`,
      });
    } catch (error) {
      setPbiProError(extractErrorMessage(error));
    } finally {
      setIsGeneratingPro(false);
    }
  }

  async function handleGenerateReport() {
    setIsGenerating(true);
    setSubmitError("");
    const stem = run.run.source_filename.replace(/\.[^.]+$/, "");
    let filename =
      target === "excel"
        ? `${stem}-custom.xlsx`
        : target === "powerbi"
          ? powerBiConfig.includeSemanticModelTmdl
            ? `${stem}-powerbi-pro.zip`
            : `${stem}-powerbi.zip`
          : `${stem}-bundle.zip`;
    try {
      let blob: Blob;
      if (target === "excel") {
        blob = await exportRunExcel(run.run.id, buildExcelApiConfig());
      } else if (target === "powerbi") {
        if (powerBiConfig.includeSemanticModelTmdl) {
          const proResult = await exportRunPowerBIPro(
            run.run.id,
            powerBiConfig.fyStartMonth,
            buildPowerBiApiConfig(),
            powerBiConfig.includeReport,
          );
          blob = proResult.blob;
          filename = proResult.filename ?? filename;
        } else {
          blob = await exportRunPowerBI(run.run.id, buildPowerBiApiConfig());
        }
      } else {
        blob = await exportRunBundle(run.run.id, {
          excel: {
            framework: excelConfig.framework,
            periods: excelConfig.periods,
            include_pnl: excelConfig.includePnl,
            include_balance_sheet: excelConfig.includeBalanceSheet,
            include_cash_flow: excelConfig.includeCashFlow,
            include_ratios: excelConfig.includeRatios && excelConfig.selectedRatios.length > 0,
            include_checks: excelConfig.includeChecks,
            include_audit_trail: excelConfig.includeAuditTrail,
            include_dupont_analysis: excelConfig.includeDupontAnalysis,
            include_working_capital: excelConfig.includeWorkingCapital,
            include_executive_summary: excelConfig.includeExecutiveSummary,
            use_live_formulas: excelConfig.useLiveFormulas,
            number_format_style: excelConfig.numberFormatStyle,
            include_print_headers_footers: excelConfig.includePrintHeadersFooters,
            freeze_panes: excelConfig.freezePanes,
            include_yoy_variance: excelConfig.includeYoyVariance,
            include_common_size: excelConfig.includeCommonSize,
            include_charts: excelConfig.includeCharts,
            wall_street_color_coding: excelConfig.wallStreetColorCoding,
            display_scale: excelConfig.displayScale,
            enable_row_grouping: excelConfig.enableRowGrouping,
            enable_conditional_formatting: excelConfig.enableConditionalFormatting,
            protect_formulas: excelConfig.protectFormulas,
            selected_line_items: buildFilteredLineItems(excelConfig, statementCatalog),
            selected_ratios: excelConfig.includeRatios ? excelConfig.selectedRatios : [],
            hide_zero_rows: excelConfig.hideZeroRows,
          },
          powerbi: {
            framework: powerBiConfig.framework,
            periods: powerBiConfig.periods,
            include_pnl: powerBiConfig.includePnl,
            include_balance_sheet: powerBiConfig.includeBalanceSheet,
            include_cash_flow: powerBiConfig.includeCashFlow,
            include_ratios: powerBiConfig.includeRatios && powerBiConfig.selectedRatios.length > 0,
            include_checks: powerBiConfig.includeChecks,
            include_audit_trail: powerBiConfig.includeAuditTrail,
            include_star_schema_dims: powerBiConfig.includeStarSchemaDims,
            include_dax_measures: powerBiConfig.includeDaxMeasures,
            include_power_query_script: powerBiConfig.includePowerQueryScript,
            include_relationships_manifest: powerBiConfig.includeRelationshipsManifest,
            include_semantic_model_tmdl: powerBiConfig.includeSemanticModelTmdl,
            include_report: powerBiConfig.includeSemanticModelTmdl && powerBiConfig.includeReport,
            fy_start_month: powerBiConfig.fyStartMonth,
            selected_line_items: buildFilteredLineItems(powerBiConfig, statementCatalog),
            selected_ratios: powerBiConfig.includeRatios ? powerBiConfig.selectedRatios : [],
            hide_zero_rows: powerBiConfig.hideZeroRows,
          },
        });
      }

      triggerBlobDownload(blob, filename);

      const summaryPeriods =
        target === "powerbi"
          ? powerBiConfig.periods
          : target === "excel"
            ? excelConfig.periods
            : [...new Set([...excelConfig.periods, ...powerBiConfig.periods])].sort();

      onComplete({
        target,
        filename,
        frameworkLabel:
          target === "powerbi"
            ? frameworkDisplayLabel(powerBiConfig.framework)
            : target === "excel"
              ? frameworkDisplayLabel(excelConfig.framework)
              : excelConfig.framework === powerBiConfig.framework
                ? frameworkDisplayLabel(excelConfig.framework)
                : `${frameworkDisplayLabel(excelConfig.framework)} / ${frameworkDisplayLabel(powerBiConfig.framework)}`,
        periods: summaryPeriods,
        detail: footerSummary,
      });
      onClose();
    } catch (error) {
      setSubmitError(extractErrorMessage(error));
    } finally {
      setIsGenerating(false);
    }
  }

  const showReports = viewTab === "all" || viewTab === "reports";
  const showNative = viewTab === "all" || viewTab === "native";
  const nativeTabLabel = activePanel === "excel" ? "Excel Options" : "Power BI Model";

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
        transition={LIQUID_SPRING}
      >
        {/* Header */}
        <header className="studio-header">
          <div className="studio-header-copy">
            <p className="eyebrow">{project.entity_name} · {run.run.source_filename}</p>
            <h2 id="export-studio-title">Export Studio</h2>
          </div>

          <GlassSegmentedControl<ExportTarget>
            ariaLabel="Export target format"
            onChange={(nextTarget) => {
              setTarget(nextTarget);
              setSubmitError("");
            }}
            options={TARGET_OPTIONS.map((item) => ({
              value: item.key,
              label: item.label,
            }))}
            role="tablist"
            size="md"
            value={target}
          />

          <motion.button
            aria-label="Close Export Studio"
            className="icon-button"
            disabled={isGenerating}
            onClick={onClose}
            type="button"
            whileTap={TAP_SCALE}
          >
            ×
          </motion.button>
        </header>

        {isIngestionFailed && (
          <div className="ingestion-failed-banner" role="alert" style={{ margin: "12px 24px 0" }}>
            <span className="status-pill ingestion-failed">BLOCKED</span>
            <div>
              <strong>Ingestion failed — Excel, Power BI, and Bundle exports disabled</strong>
              <p>{ingestionFailureMessage}</p>
            </div>
          </div>
        )}

        <AnimatePresence initial={false} mode="wait">
          {step === "select" ? (
            <motion.div
              animate={{ opacity: 1, x: 0 }}
              className="studio-step"
              exit={{ opacity: 0, x: -18 }}
              initial={{ opacity: 0, x: -12 }}
              key="step-select"
              transition={MICRO_TRANSITION}
            >
              {/* Smart Search + Animated Suggestions */}
              <div className="studio-search-area">
                <label className="studio-search-bar">
                  <span aria-hidden="true" className="search-icon">⌕</span>
                  <input
                    aria-label="Filter reports, statement rows, ratios, or options"
                    onBlur={() => setSuggestionPaused(false)}
                    onChange={(event) => setSearchQuery(event.currentTarget.value)}
                    onFocus={() => setSuggestionPaused(true)}
                    placeholder={
                      activePanel === "excel"
                        ? "Search reports, rows, ratios, formulas, or print options…"
                        : "Search fact tables, rows, ratios, DAX, or Power Query options…"
                    }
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
                        transition={MICRO_TRANSITION}
                        type="button"
                        whileTap={TAP_SCALE}
                      >
                        <span aria-hidden="true" className="studio-spark">✦</span>
                        <span>{activeSuggestion.label}</span>
                        <span className="studio-suggestion-cta">Apply ↵</span>
                      </motion.button>
                    </AnimatePresence>
                  </div>
                )}
              </div>

              {/* Software-Relevant Presets Toolbar */}
              <div className="studio-toolbar">
                <div className="studio-toolbar-left">
                  <motion.button className="studio-chip" onClick={handleSelectAll} type="button" whileTap={TAP_SCALE}>
                    Select All
                  </motion.button>
                  <motion.button className="studio-chip" onClick={handleDeselectAll} type="button" whileTap={TAP_SCALE}>
                    Deselect All
                  </motion.button>
                  <span aria-hidden="true" className="studio-toolbar-divider" />
                  {target === "excel" && (
                    <>
                      <motion.button className="studio-chip preset" onClick={() => applyPreset("full_audit")} type="button" whileTap={TAP_SCALE}>
                        Full Audit
                      </motion.button>
                      <motion.button className="studio-chip preset" onClick={() => applyPreset("investor_deck")} type="button" whileTap={TAP_SCALE}>
                        Investor Deck
                      </motion.button>
                      <motion.button className="studio-chip preset" onClick={() => applyPreset("bank_credit")} type="button" whileTap={TAP_SCALE}>
                        Bank Credit
                      </motion.button>
                    </>
                  )}
                  {target === "powerbi" && (
                    <>
                      <motion.button className="studio-chip preset" onClick={() => applyPreset("bi_star_schema")} type="button" whileTap={TAP_SCALE}>
                        BI Star Schema
                      </motion.button>
                      <motion.button className="studio-chip preset" onClick={() => applyPreset("exec_dashboard")} type="button" whileTap={TAP_SCALE}>
                        Executive Dashboard
                      </motion.button>
                      <motion.button className="studio-chip preset" onClick={() => applyPreset("audit_variance_bi")} type="button" whileTap={TAP_SCALE}>
                        Audit &amp; Variance BI
                      </motion.button>
                    </>
                  )}
                  {target === "both" && (
                    <motion.button className="studio-chip preset" onClick={() => applyPreset("complete_bundle")} type="button" whileTap={TAP_SCALE}>
                      Complete Audit Bundle
                    </motion.button>
                  )}
                </div>
                <span className="studio-counter-pill">
                  {activeRowsCount} rows · {activeRatiosCount} ratios
                </span>
              </div>

              {/* Category View Switcher (+ Both Sub-Switcher) */}
              <div className="studio-subnav-row">
                <GlassSegmentedControl<ViewTab>
                  ariaLabel="Customization view"
                  onChange={setViewTab}
                  options={[
                    { value: "all", label: "All" },
                    { value: "reports", label: "Reports" },
                    { value: "native", label: nativeTabLabel },
                  ]}
                  role="tablist"
                  size="sm"
                  value={viewTab}
                />

                {target === "both" && (
                  <div className="studio-both-bar">
                    <span className="studio-both-badge">Editing</span>
                    <GlassSegmentedControl<ActivePanel>
                      ariaLabel="Bundle target settings"
                      onChange={setBothSubPanel}
                      options={[
                        { value: "excel", label: `Excel (${excelTabs.length})` },
                        { value: "powerbi", label: `Power BI (${pbiAssets.files.length})` },
                      ]}
                      role="tablist"
                      size="sm"
                      value={bothSubPanel}
                    />
                  </div>
                )}
              </div>

              {/* Scrollable Customization Body */}
              <div className="studio-body">
                {/* Scope (shown in All and Reports views) */}
                {viewTab === "all" && (
                  <section className="studio-card">
                    <div className="studio-card-header">
                      <div>
                        <h3>Scope · {activePanel === "excel" ? "Excel Workbook" : "Power BI Pack"}</h3>
                        <span>Reporting framework and periods preserved independently per target</span>
                      </div>
                    </div>
                    <div className="studio-card-content studio-scope-grid">
                      <div className="studio-field">
                        <span className="studio-field-label">Reporting framework</span>
                        <GlassSelect
                          ariaLabel="Export reporting framework"
                          className="framework-select"
                          onChange={(value) =>
                            updateActiveConfig((current) => ({
                              ...current,
                              framework: value as ExportFramework,
                            }))
                          }
                          options={FRAMEWORK_OPTIONS}
                          value={activeConfig.framework}
                        />
                      </div>
                      <div className="studio-field">
                        <span className="studio-field-label">Reporting periods</span>
                        <div className="studio-pill-row">
                          {availablePeriods.map((period) => {
                            const active = activeConfig.periods.includes(period);
                            return (
                              <motion.button
                                className={active ? "studio-check-pill active" : "studio-check-pill"}
                                key={period}
                                onClick={() => togglePeriod(period)}
                                type="button"
                                whileTap={TAP_SCALE}
                              >
                                <CheckboxMark checked={active} />
                                <span>{period}</span>
                              </motion.button>
                            );
                          })}
                        </div>
                      </div>
                    </div>
                  </section>
                )}

                {/* Dedicated "What reports do you want?" Section */}
                {showReports && (
                  <section className="studio-card">
                    <div className="studio-card-header">
                      <div>
                        <h3>What reports do you want?</h3>
                        <span>
                          {activePanel === "excel"
                            ? "Each selected report becomes its own cleanly formatted Excel worksheet tab"
                            : "Each selected report becomes a clean star-schema CSV fact table"}
                        </span>
                      </div>
                    </div>
                    <div className="studio-card-content">
                      <div className="studio-option-grid">
                        {STATEMENT_META.filter((meta) =>
                          matches(`${meta.label} ${meta.description} ${meta.excelTabName} ${meta.pbiTableName}`),
                        ).map((meta) => {
                          const checked = getStatementEnabled(activeConfig, meta.key);
                          return (
                            <motion.button
                              aria-pressed={checked}
                              className={checked ? "studio-option-card active" : "studio-option-card"}
                              key={meta.key}
                              onClick={() => toggleStatementWhole(meta.key)}
                              type="button"
                              whileTap={TAP_SCALE}
                            >
                              <CheckboxMark checked={checked} />
                              <span className="studio-option-copy">
                                <strong>{meta.label}</strong>
                                <small>{meta.description}</small>
                              </span>
                              <span className="studio-report-badge">
                                {activePanel === "excel" ? meta.excelTabName : `${meta.pbiTableName}.csv`}
                              </span>
                            </motion.button>
                          );
                        })}

                        {matches("financial ratios profitability liquidity leverage efficiency fact_ratios") && (
                          <motion.button
                            aria-pressed={activeConfig.includeRatios}
                            className={activeConfig.includeRatios ? "studio-option-card active" : "studio-option-card"}
                            onClick={() =>
                              updateActiveConfig((current) => {
                                const next = !current.includeRatios;
                                return {
                                  ...current,
                                  includeRatios: next,
                                  selectedRatios: next
                                    ? current.selectedRatios.length > 0
                                      ? current.selectedRatios
                                      : ratioCatalog.map((r) => r.code)
                                    : [],
                                };
                              })
                            }
                            type="button"
                            whileTap={TAP_SCALE}
                          >
                            <CheckboxMark checked={activeConfig.includeRatios} />
                            <span className="studio-option-copy">
                              <strong>Financial Ratios</strong>
                              <small>Deterministic margins, liquidity, leverage, and efficiency ratios</small>
                            </span>
                            <span className="studio-report-badge">
                              {activePanel === "excel" ? "Financial Ratios" : "fact_ratios.csv"}
                            </span>
                          </motion.button>
                        )}

                        {activePanel === "excel" && matches("dupont roe analysis margin turnover leverage equity multiplier") && (
                          <motion.button
                            aria-pressed={excelConfig.includeDupontAnalysis}
                            className={excelConfig.includeDupontAnalysis ? "studio-option-card active" : "studio-option-card"}
                            onClick={() =>
                              setExcelConfig((current) => ({
                                ...current,
                                includeDupontAnalysis: !current.includeDupontAnalysis,
                              }))
                            }
                            type="button"
                            whileTap={TAP_SCALE}
                          >
                            <CheckboxMark checked={excelConfig.includeDupontAnalysis} />
                            <span className="studio-option-copy">
                              <strong>DuPont ROE Analysis</strong>
                              <small>ROE breakdown into Margin × Turnover × Leverage</small>
                            </span>
                            <span className="studio-report-badge">DUPONT ANALYSIS</span>
                          </motion.button>
                        )}

                        {activePanel === "excel" && matches("working capital ccc dso dio dpo cash conversion cycle nwc") && (
                          <motion.button
                            aria-pressed={excelConfig.includeWorkingCapital}
                            className={excelConfig.includeWorkingCapital ? "studio-option-card active" : "studio-option-card"}
                            onClick={() =>
                              setExcelConfig((current) => ({
                                ...current,
                                includeWorkingCapital: !current.includeWorkingCapital,
                              }))
                            }
                            type="button"
                            whileTap={TAP_SCALE}
                          >
                            <CheckboxMark checked={excelConfig.includeWorkingCapital} />
                            <span className="studio-option-copy">
                              <strong>Working Capital &amp; CCC</strong>
                              <small>NWC, DSO, DIO, DPO &amp; Cash Conversion Cycle</small>
                            </span>
                            <span className="studio-report-badge">WORKING CAPITAL</span>
                          </motion.button>
                        )}

                        {activePanel === "excel" && matches("executive summary cover sheet kpi") && (
                          <motion.button
                            aria-pressed={excelConfig.includeExecutiveSummary}
                            className={excelConfig.includeExecutiveSummary ? "studio-option-card active" : "studio-option-card"}
                            onClick={() =>
                              setExcelConfig((current) => ({
                                ...current,
                                includeExecutiveSummary: !current.includeExecutiveSummary,
                              }))
                            }
                            type="button"
                            whileTap={TAP_SCALE}
                          >
                            <CheckboxMark checked={excelConfig.includeExecutiveSummary} />
                            <span className="studio-option-copy">
                              <strong>Executive Summary</strong>
                              <small>Cover tab with company details, audit status, and linked KPI block</small>
                            </span>
                            <span className="studio-report-badge">Cover tab</span>
                          </motion.button>
                        )}

                        {matches("sanity checks exceptions fact_checks") && (
                          <motion.button
                            aria-pressed={activeConfig.includeChecks}
                            className={activeConfig.includeChecks ? "studio-option-card active" : "studio-option-card"}
                            onClick={() =>
                              updateActiveConfig((current) => ({
                                ...current,
                                includeChecks: !current.includeChecks,
                              }))
                            }
                            type="button"
                            whileTap={TAP_SCALE}
                          >
                            <CheckboxMark checked={activeConfig.includeChecks} />
                            <span className="studio-option-copy">
                              <strong>Sanity Checks &amp; Exceptions</strong>
                              <small>{run.checks.length} model checks · {run.audit_exceptions.length} flagged exceptions</small>
                            </span>
                            <span className="studio-report-badge">
                              {activePanel === "excel" ? "Sanity Checks" : "fact_checks.csv"}
                            </span>
                          </motion.button>
                        )}

                        {matches("ledger mapping audit trail fact_audit_trail split allocations") && (
                          <motion.button
                            aria-pressed={activeConfig.includeAuditTrail}
                            className={activeConfig.includeAuditTrail ? "studio-option-card active" : "studio-option-card"}
                            onClick={() =>
                              updateActiveConfig((current) => ({
                                ...current,
                                includeAuditTrail: !current.includeAuditTrail,
                              }))
                            }
                            type="button"
                            whileTap={TAP_SCALE}
                          >
                            <CheckboxMark checked={activeConfig.includeAuditTrail} />
                            <span className="studio-option-copy">
                              <strong>Ledger Mapping &amp; Audit Trail</strong>
                              <small>{run.trial_balance.length} trial balance rows including overrides &amp; splits</small>
                            </span>
                            <span className="studio-report-badge">
                              {activePanel === "excel" ? "Audit Trail" : "fact_audit_trail.csv"}
                            </span>
                          </motion.button>
                        )}
                      </div>
                    </div>
                  </section>
                )}

                {/* Statement Row Picker (All & Reports views) */}
                {viewTab === "all" && (
                  <section className="studio-card">
                    <div className="studio-card-header">
                      <div>
                        <h3>Fine-Tune Statement Rows</h3>
                        <span>Optional row-level filter — official engine subtotals and totals stay unchanged</span>
                      </div>
                    </div>
                    <div className="studio-card-content">
                      <div className="studio-inline-toggle">
                        <button
                          aria-pressed={activeConfig.hideZeroRows}
                          className={activeConfig.hideZeroRows ? "studio-check-pill active" : "studio-check-pill"}
                          onClick={() =>
                            updateActiveConfig((current) => ({
                              ...current,
                              hideZeroRows: !current.hideZeroRows,
                            }))
                          }
                          type="button"
                        >
                          <CheckboxMark checked={activeConfig.hideZeroRows} />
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
                          const isExpanded = expandedStatements[meta.key] || query.length > 0;
                          const enabled = getStatementEnabled(activeConfig, meta.key);
                          const pickedCount = enabled ? activeConfig.selectedLines[meta.key].length : 0;
                          return (
                            <div className="studio-statement-group" key={meta.key}>
                              <div className="studio-statement-head">
                                <button
                                  className="studio-check-row"
                                  onClick={() => toggleStatementWhole(meta.key)}
                                  type="button"
                                >
                                  <CheckboxMark checked={enabled} />
                                  <strong>{meta.shortLabel}</strong>
                                </button>
                                <span className="studio-subcount">
                                  {pickedCount} / {allLines.length} rows
                                </span>
                                <button
                                  aria-expanded={isExpanded}
                                  className="studio-expand-btn"
                                  onClick={() =>
                                    setExpandedStatements((current) => ({
                                      ...current,
                                      [meta.key]: !current[meta.key],
                                    }))
                                  }
                                  type="button"
                                >
                                  {isExpanded ? "Hide rows ⌃" : "Pick rows ⌄"}
                                </button>
                              </div>
                              {isExpanded && (
                                <div className="studio-line-grid">
                                  {(visibleLines.length > 0 ? visibleLines : allLines).map((line) => {
                                    const checked =
                                      enabled && activeConfig.selectedLines[meta.key].includes(line.code);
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
                  </section>
                )}

                {/* Individual Ratios Picker (All view) */}
                {viewTab === "all" && ratioGroups.length > 0 && (
                  <section className="studio-card">
                    <div className="studio-card-header">
                      <div>
                        <h3>Fine-Tune Financial Ratios</h3>
                        <span>Select specific ratios by category from the active run</span>
                      </div>
                    </div>
                    <div className="studio-card-content studio-ratio-groups">
                      {ratioGroups.map(([category, items]) => {
                        const visibleItems = items.filter((item) =>
                          matches(`${category} ${item.name} ${item.code}`),
                        );
                        if (query.length > 0 && visibleItems.length === 0) return null;
                        const allCatSelected = items.every((item) =>
                          activeConfig.selectedRatios.includes(item.code),
                        );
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
                                {items.filter((i) => activeConfig.selectedRatios.includes(i.code)).length}/{items.length}
                              </small>
                            </button>
                            <div className="studio-pill-row">
                              {visibleItems.map((ratio) => {
                                const checked = activeConfig.selectedRatios.includes(ratio.code);
                                return (
                                  <motion.button
                                    className={checked ? "studio-check-pill active" : "studio-check-pill"}
                                    key={ratio.code}
                                    onClick={() => toggleRatio(ratio.code)}
                                    type="button"
                                    whileTap={TAP_SCALE}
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
                  </section>
                )}

                {/* Software-Native Options (ONLY Excel options in Excel; ONLY Power BI model assets in Power BI) */}
                {showNative && (
                  <section className="studio-card">
                    <div className="studio-card-header">
                      <div>
                        <h3>
                          {activePanel === "excel"
                            ? "Excel Workbook Options"
                            : "Power BI Star-Schema Model Assets"}
                        </h3>
                        <span>
                          {activePanel === "excel"
                            ? "Native Excel formatting, live formulas, print layout, and number presentation"
                            : "Native Power BI dimensions, DAX measures, Power Query M script, and model manifest"}
                        </span>
                      </div>
                    </div>
                    <div className="studio-card-content">
                      {activePanel === "excel" ? (
                        <>
                          <div className="studio-option-group">
                            <span className="studio-option-group-label">Analytical Columns</span>
                            <div className="studio-option-grid grid-2col">
                              {matches("yoy variance change percent delta") && (
                                <motion.button
                                  aria-pressed={excelConfig.includeYoyVariance}
                                  className={excelConfig.includeYoyVariance ? "studio-option-card active" : "studio-option-card"}
                                  onClick={() =>
                                    setExcelConfig((current) => ({
                                      ...current,
                                      includeYoyVariance: !current.includeYoyVariance,
                                    }))
                                  }
                                  type="button"
                                  whileTap={TAP_SCALE}
                                >
                                  <CheckboxMark checked={excelConfig.includeYoyVariance} />
                                  <span className="studio-option-copy">
                                    <strong>YoY Variance (Δ &amp; %)</strong>
                                    <small>Adds change &amp; % columns on 2+ period statements</small>
                                  </span>
                                </motion.button>
                              )}
                              {matches("common size percent of revenue assets vertical") && (
                                <motion.button
                                  aria-pressed={excelConfig.includeCommonSize}
                                  className={excelConfig.includeCommonSize ? "studio-option-card active" : "studio-option-card"}
                                  onClick={() =>
                                    setExcelConfig((current) => ({
                                      ...current,
                                      includeCommonSize: !current.includeCommonSize,
                                    }))
                                  }
                                  type="button"
                                  whileTap={TAP_SCALE}
                                >
                                  <CheckboxMark checked={excelConfig.includeCommonSize} />
                                  <span className="studio-option-copy">
                                    <strong>Common-Size (% of Rev / Assets)</strong>
                                    <small>Vertical IFERROR % columns on P&amp;L &amp; Balance Sheet</small>
                                  </span>
                                </motion.button>
                              )}
                            </div>
                          </div>

                          <div className="studio-option-group">
                            <span className="studio-option-group-label">Visuals &amp; Institutional Styling</span>
                            <div className="studio-option-grid grid-2col">
                              {matches("executive cover summary sheet kpi") && (
                                <motion.button
                                  aria-pressed={excelConfig.includeExecutiveSummary}
                                  className={excelConfig.includeExecutiveSummary ? "studio-option-card active" : "studio-option-card"}
                                  onClick={() =>
                                    setExcelConfig((current) => ({
                                      ...current,
                                      includeExecutiveSummary: !current.includeExecutiveSummary,
                                    }))
                                  }
                                  type="button"
                                  whileTap={TAP_SCALE}
                                >
                                  <CheckboxMark checked={excelConfig.includeExecutiveSummary} />
                                  <span className="studio-option-copy">
                                    <strong>Executive Cover / Summary</strong>
                                    <small>Company header, framework, audit status, and linked KPI block</small>
                                  </span>
                                </motion.button>
                              )}
                              {matches("embedded excel charts bar line performance margin") && (
                                <motion.button
                                  aria-pressed={excelConfig.includeCharts}
                                  className={excelConfig.includeCharts ? "studio-option-card active" : "studio-option-card"}
                                  onClick={() =>
                                    setExcelConfig((current) => ({
                                      ...current,
                                      includeCharts: !current.includeCharts,
                                    }))
                                  }
                                  type="button"
                                  whileTap={TAP_SCALE}
                                >
                                  <CheckboxMark checked={excelConfig.includeCharts} />
                                  <span className="studio-option-copy">
                                    <strong>Embedded Excel Charts</strong>
                                    <small>
                                      {excelConfig.includeExecutiveSummary
                                        ? "Native openpyxl performance & margin charts on Cover tab"
                                        : "Enable Executive Summary tab to display embedded charts"}
                                    </small>
                                  </span>
                                </motion.button>
                              )}
                              {matches("wall street color coding blue black green font") && (
                                <motion.button
                                  aria-pressed={excelConfig.wallStreetColorCoding}
                                  className={excelConfig.wallStreetColorCoding ? "studio-option-card active" : "studio-option-card"}
                                  onClick={() =>
                                    setExcelConfig((current) => ({
                                      ...current,
                                      wallStreetColorCoding: !current.wallStreetColorCoding,
                                    }))
                                  }
                                  type="button"
                                  whileTap={TAP_SCALE}
                                >
                                  <CheckboxMark checked={excelConfig.wallStreetColorCoding} />
                                  <span className="studio-option-copy">
                                    <strong>Wall Street Color Coding</strong>
                                    <small>Blue inputs · Black formulas · Green cross-sheet links</small>
                                  </span>
                                </motion.button>
                              )}
                              {matches("conditional formatting yoy positive negative pass fail") && (
                                <motion.button
                                  aria-pressed={excelConfig.enableConditionalFormatting}
                                  className={excelConfig.enableConditionalFormatting ? "studio-option-card active" : "studio-option-card"}
                                  onClick={() =>
                                    setExcelConfig((current) => ({
                                      ...current,
                                      enableConditionalFormatting: !current.enableConditionalFormatting,
                                    }))
                                  }
                                  type="button"
                                  whileTap={TAP_SCALE}
                                >
                                  <CheckboxMark checked={excelConfig.enableConditionalFormatting} />
                                  <span className="studio-option-copy">
                                    <strong>Conditional Formatting</strong>
                                    <small>Green/rose YoY % cues and PASS/FAIL status highlights</small>
                                  </span>
                                </motion.button>
                              )}
                            </div>
                          </div>

                          <div className="studio-option-group">
                            <span className="studio-option-group-label">Formulas, Scale &amp; Layout</span>
                            <div className="studio-option-grid grid-2col">
                              {matches("live excel formulas dynamic") && (
                                <motion.button
                                  aria-pressed={excelConfig.useLiveFormulas}
                                  className={excelConfig.useLiveFormulas ? "studio-option-card active" : "studio-option-card"}
                                  onClick={() =>
                                    setExcelConfig((current) => ({
                                      ...current,
                                      useLiveFormulas: !current.useLiveFormulas,
                                    }))
                                  }
                                  type="button"
                                  whileTap={TAP_SCALE}
                                >
                                  <CheckboxMark checked={excelConfig.useLiveFormulas} />
                                  <span className="studio-option-copy">
                                    <strong>Live Excel Formulas</strong>
                                    <small>Dynamic formulas where tabs exist; exact Decimal fallback otherwise</small>
                                  </span>
                                </motion.button>
                              )}
                              {matches("print headers footers page setup landscape") && (
                                <motion.button
                                  aria-pressed={excelConfig.includePrintHeadersFooters}
                                  className={excelConfig.includePrintHeadersFooters ? "studio-option-card active" : "studio-option-card"}
                                  onClick={() =>
                                    setExcelConfig((current) => ({
                                      ...current,
                                      includePrintHeadersFooters: !current.includePrintHeadersFooters,
                                    }))
                                  }
                                  type="button"
                                  whileTap={TAP_SCALE}
                                >
                                  <CheckboxMark checked={excelConfig.includePrintHeadersFooters} />
                                  <span className="studio-option-copy">
                                    <strong>Print Headers &amp; Footers</strong>
                                    <small>Company/sheet/period top header &amp; confidential Page X of Y footer</small>
                                  </span>
                                </motion.button>
                              )}
                              {matches("freeze panes headers lock") && (
                                <motion.button
                                  aria-pressed={excelConfig.freezePanes}
                                  className={excelConfig.freezePanes ? "studio-option-card active" : "studio-option-card"}
                                  onClick={() =>
                                    setExcelConfig((current) => ({
                                      ...current,
                                      freezePanes: !current.freezePanes,
                                    }))
                                  }
                                  type="button"
                                  whileTap={TAP_SCALE}
                                >
                                  <CheckboxMark checked={excelConfig.freezePanes} />
                                  <span className="studio-option-copy">
                                    <strong>Freeze Panes</strong>
                                    <small>Lock table headers and statement labels while scrolling</small>
                                  </span>
                                </motion.button>
                              )}
                              {matches("collapsible row groups outline level") && (
                                <motion.button
                                  aria-pressed={excelConfig.enableRowGrouping}
                                  className={excelConfig.enableRowGrouping ? "studio-option-card active" : "studio-option-card"}
                                  onClick={() =>
                                    setExcelConfig((current) => ({
                                      ...current,
                                      enableRowGrouping: !current.enableRowGrouping,
                                    }))
                                  }
                                  type="button"
                                  whileTap={TAP_SCALE}
                                >
                                  <CheckboxMark checked={excelConfig.enableRowGrouping} />
                                  <span className="studio-option-copy">
                                    <strong>Collapsible Row Groups</strong>
                                    <small>Excel outline levels on detail rows &amp; Audit Trail</small>
                                  </span>
                                </motion.button>
                              )}
                              {matches("protect formula cells lock sheet") && (
                                <motion.button
                                  aria-pressed={excelConfig.protectFormulas}
                                  className={excelConfig.protectFormulas ? "studio-option-card active" : "studio-option-card"}
                                  onClick={() =>
                                    setExcelConfig((current) => ({
                                      ...current,
                                      protectFormulas: !current.protectFormulas,
                                    }))
                                  }
                                  type="button"
                                  whileTap={TAP_SCALE}
                                >
                                  <CheckboxMark checked={excelConfig.protectFormulas} />
                                  <span className="studio-option-copy">
                                    <strong>Protect Formula Cells</strong>
                                    <small>Locks formula cells while keeping filters &amp; inputs editable</small>
                                  </span>
                                </motion.button>
                              )}
                              {matches("display scale exact units thousands lakhs millions crores") && (
                                <div className="studio-scale-control">
                                  <span className="studio-field-label">Display scale</span>
                                  <GlassSelect
                                    ariaLabel="Excel monetary display scale"
                                    className="framework-select"
                                    onChange={(value) =>
                                      setExcelConfig((current) => ({
                                        ...current,
                                        displayScale: value as DisplayScale,
                                      }))
                                    }
                                    options={DISPLAY_SCALE_OPTIONS}
                                    value={excelConfig.displayScale}
                                  />
                                </div>
                              )}
                            </div>
                            {matches("number format indian international") && (
                              <div className="studio-format-control">
                                <span className="studio-field-label">Number format</span>
                                <GlassSegmentedControl<"indian" | "international">
                                  ariaLabel="Number format style"
                                  onChange={(style) =>
                                    setExcelConfig((current) => ({
                                      ...current,
                                      numberFormatStyle: style,
                                    }))
                                  }
                                  options={[
                                    { value: "indian", label: "Indian (##,##,##0)" },
                                    { value: "international", label: "International (#,##0)" },
                                  ]}
                                  role="radiogroup"
                                  size="sm"
                                  value={excelConfig.numberFormatStyle}
                                />
                              </div>
                            )}
                          </div>
                        </>
                      ) : (
                        <div className="studio-option-grid grid-2col">
                          {matches("star schema dimensions dim_accounts dim_periods dim_statement_lines") && (
                            <motion.button
                              aria-pressed={powerBiConfig.includeStarSchemaDims}
                              className={powerBiConfig.includeStarSchemaDims ? "studio-option-card active" : "studio-option-card"}
                              onClick={() =>
                                setPowerBiConfig((current) => ({
                                  ...current,
                                  includeStarSchemaDims: !current.includeStarSchemaDims,
                                }))
                              }
                              type="button"
                              whileTap={TAP_SCALE}
                            >
                              <CheckboxMark checked={powerBiConfig.includeStarSchemaDims} />
                              <span className="studio-option-copy">
                                <strong>Star Schema Dimension Tables</strong>
                                <small>dim_accounts.csv, dim_periods.csv, and dim_statement_lines.csv</small>
                              </span>
                            </motion.button>
                          )}
                          {matches("dax measures pack dax_measures.dax revenue margin roe roa") && (
                            <motion.button
                              aria-pressed={powerBiConfig.includeDaxMeasures}
                              className={powerBiConfig.includeDaxMeasures ? "studio-option-card active" : "studio-option-card"}
                              onClick={() =>
                                setPowerBiConfig((current) => ({
                                  ...current,
                                  includeDaxMeasures: !current.includeDaxMeasures,
                                }))
                              }
                              type="button"
                              whileTap={TAP_SCALE}
                            >
                              <CheckboxMark checked={powerBiConfig.includeDaxMeasures} />
                              <span className="studio-option-copy">
                                <strong className="mono">dax_measures.dax</strong>
                                <small>Ready-to-paste DAX for margins, ROE, ROA, Current Ratio &amp; YoY %</small>
                              </span>
                            </motion.button>
                          )}
                          {matches("power query m script load_balanciv.pq") && (
                            <motion.button
                              aria-pressed={powerBiConfig.includePowerQueryScript}
                              className={powerBiConfig.includePowerQueryScript ? "studio-option-card active" : "studio-option-card"}
                              onClick={() =>
                                setPowerBiConfig((current) => ({
                                  ...current,
                                  includePowerQueryScript: !current.includePowerQueryScript,
                                }))
                              }
                              type="button"
                              whileTap={TAP_SCALE}
                            >
                              <CheckboxMark checked={powerBiConfig.includePowerQueryScript} />
                              <span className="studio-option-copy">
                                <strong className="mono">load_balanciv.pq</strong>
                                <small>Power Query M-script template referencing exported UTF-8 CSVs</small>
                              </span>
                            </motion.button>
                          )}
                          {matches("relationships manifest relationships.json readme") && (
                            <motion.button
                              aria-pressed={powerBiConfig.includeRelationshipsManifest}
                              className={powerBiConfig.includeRelationshipsManifest ? "studio-option-card active" : "studio-option-card"}
                              onClick={() =>
                                setPowerBiConfig((current) => ({
                                  ...current,
                                  includeRelationshipsManifest: !current.includeRelationshipsManifest,
                                }))
                              }
                              type="button"
                              whileTap={TAP_SCALE}
                            >
                              <CheckboxMark checked={powerBiConfig.includeRelationshipsManifest} />
                              <span className="studio-option-copy">
                                <strong className="mono">relationships.json + README</strong>
                                <small>1:* star-schema cardinality map and step-by-step load guide</small>
                              </span>
                            </motion.button>
                          )}
                          {matches("power bi studio pro tmdl dax semantic model dim_calendar dim_statement_layout _measures financial year indian fy") && (
                            <div className="studio-pbi-pro-card">
                              <motion.button
                                aria-pressed={powerBiConfig.includeSemanticModelTmdl}
                                className={powerBiConfig.includeSemanticModelTmdl ? "studio-option-card active" : "studio-option-card"}
                                onClick={() =>
                                  setPowerBiConfig((current) => ({
                                    ...current,
                                    includeSemanticModelTmdl: !current.includeSemanticModelTmdl,
                                  }))
                                }
                                type="button"
                                whileTap={TAP_SCALE}
                              >
                                <CheckboxMark checked={powerBiConfig.includeSemanticModelTmdl} />
                                <span className="studio-option-copy">
                                  <strong>Power BI Studio Pro (TMDL + DAX)</strong>
                                  <small>
                                    Adds dim_calendar.tmdl, dim_statement_layout.tmdl &amp; _measures.tmdl under semantic_model/definition/tables/
                                  </small>
                                </span>
                                <span className="studio-report-badge">TMDL</span>
                              </motion.button>

                              <motion.button
                                aria-checked={powerBiConfig.includeReport}
                                className={
                                  powerBiConfig.includeReport
                                    ? "studio-pbi-switch-row active"
                                    : "studio-pbi-switch-row"
                                }
                                onClick={() =>
                                  setPowerBiConfig((current) => ({
                                    ...current,
                                    includeReport: !current.includeReport,
                                  }))
                                }
                                role="switch"
                                type="button"
                                whileTap={TAP_SCALE}
                              >
                                <span className="studio-option-copy">
                                  <strong>Include Pre-built Executive Dashboard</strong>
                                  <small>
                                    Adds a ready-to-open PBIP + PBIR 3-page report pack with executive theme (turn off for Semantic Model only)
                                  </small>
                                </span>
                                <span
                                  aria-hidden="true"
                                  className={
                                    powerBiConfig.includeReport
                                      ? "studio-glass-switch on"
                                      : "studio-glass-switch"
                                  }
                                >
                                  <motion.span
                                    animate={{ x: powerBiConfig.includeReport ? 16 : 0 }}
                                    className="studio-glass-switch-thumb"
                                    initial={false}
                                    transition={LIQUID_SPRING}
                                  />
                                </span>
                              </motion.button>

                              <div className="studio-pbi-pro-row">
                                <div className="studio-pbi-pro-field">
                                  <span className="studio-field-label">Financial Year Start Month</span>
                                  <GlassSelect
                                    ariaLabel="Financial year start month"
                                    className="framework-select"
                                    onChange={(value) => {
                                      setPbiProError("");
                                      setPowerBiConfig((current) => ({
                                        ...current,
                                        fyStartMonth: sanitizeFyStartMonth(Number(value), 4),
                                      }));
                                    }}
                                    options={FY_START_MONTH_OPTIONS}
                                    value={String(powerBiConfig.fyStartMonth)}
                                  />
                                </div>
                                <motion.button
                                  className="glass-button primary-button studio-pbi-pro-btn"
                                  disabled={isIngestionFailed || isGeneratingPro || isGenerating}
                                  onClick={() => { void handleDownloadPowerBIPro(); }}
                                  type="button"
                                  whileTap={TAP_SCALE}
                                >
                                  {isGeneratingPro ? (
                                    <>
                                      <span className="button-spinner" /> Building TMDL ZIP…
                                    </>
                                  ) : (
                                    "Download Pro (.zip)"
                                  )}
                                </motion.button>
                              </div>

                              {pbiProError && (
                                <p className="form-error studio-pbi-pro-error" role="alert">
                                  {pbiProError}
                                </p>
                              )}
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  </section>
                )}
              </div>

              {/* Footer */}
              <footer className="studio-footer">
                <div className="studio-footer-left">
                  <span className="studio-footer-summary">{footerSummary}</span>
                  <span className="studio-footer-hint">
                    {canContinue
                      ? activeCustomRowFilter
                        ? "Custom row filter active — engine subtotals preserved."
                        : "Selections persist automatically when switching formats."
                      : !excelReady && target !== "powerbi"
                        ? "Select at least 1 Excel report or option and 1 period."
                        : "Select at least 1 Power BI table or asset and 1 period."}
                  </span>
                </div>
                <div className="studio-footer-actions">
                  <motion.button className="glass-button" onClick={onClose} type="button" whileTap={TAP_SCALE}>
                    Cancel
                  </motion.button>
                  <motion.button
                    className="glass-button primary-button"
                    disabled={!canContinue}
                    onClick={() => { setSubmitError(""); setStep("confirm"); }}
                    type="button"
                    whileTap={TAP_SCALE}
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
              transition={MICRO_TRANSITION}
            >
              <div className="studio-confirm-body">
                <p className="eyebrow">Step 2 of 2 · Review export</p>
                <h3>Apply changes and generate report?</h3>
                <p className="studio-confirm-subtitle">
                  Confirm your exact package configuration before generating your deterministic export.
                </p>

                {target === "both" ? (
                  <div className="studio-dual-summary">
                    <div className="studio-dual-card">
                      <span>Excel Workbook (.xlsx)</span>
                      <strong>{excelTabs.length} worksheet tab{excelTabs.length === 1 ? "" : "s"}</strong>
                      <small>{excelTabs.join(" · ")}</small>
                      <small>
                        {frameworkDisplayLabel(excelConfig.framework)} · {excelConfig.periods.join(", ")}
                      </small>
                      <small>
                        {excelConfig.numberFormatStyle === "indian" ? "Indian format" : "International format"} ·{" "}
                        {excelConfig.useLiveFormulas ? "Live formulas" : "Exact values"} ·{" "}
                        {excelConfig.includePrintHeadersFooters ? "Print headers/footers" : "No print headers"}
                      </small>
                    </div>
                    <div className="studio-dual-card">
                      <span>Power BI Analytics Pack (.zip)</span>
                      <strong>{pbiAssets.files.length} artifact file{pbiAssets.files.length === 1 ? "" : "s"}</strong>
                      <small>{pbiAssets.files.join(" · ")}</small>
                      <small>
                        {frameworkDisplayLabel(powerBiConfig.framework)} · {powerBiConfig.periods.join(", ")}
                      </small>
                      <small>
                        Raw unformatted Decimal CSV columns ready for Fixed Decimal import
                      </small>
                    </div>
                  </div>
                ) : (
                  <div className="studio-summary-grid">
                    <div className="studio-summary-item">
                      <span>Target software</span>
                      <strong>
                        {target === "excel" ? "Excel Workbook (.xlsx)" : "Power BI Pack (.zip)"}
                      </strong>
                    </div>
                    <div className="studio-summary-item">
                      <span>Reporting framework</span>
                      <strong>{frameworkDisplayLabel(activeConfig.framework)}</strong>
                    </div>
                    <div className="studio-summary-item">
                      <span>Selected periods</span>
                      <strong>{activeConfig.periods.join(", ")}</strong>
                    </div>
                    <div className="studio-summary-item">
                      <span>Selected items</span>
                      <strong>{footerSummary}</strong>
                    </div>
                    <div className="studio-summary-item wide">
                      <span>{target === "excel" ? "Included worksheet tabs" : "Included pack artifacts"}</span>
                      <strong>
                        {(target === "excel" ? excelTabs : pbiAssets.files).join(" · ")}
                      </strong>
                    </div>
                    <div className="studio-summary-item wide">
                      <span>Native options</span>
                      <strong>
                        {target === "excel"
                          ? [
                              excelConfig.numberFormatStyle === "indian"
                                ? "Indian format"
                                : "International format",
                              DISPLAY_SCALE_OPTIONS.find((d) => d.value === excelConfig.displayScale)?.label ?? "Exact Units",
                              excelConfig.useLiveFormulas ? "Live formulas" : "Exact values",
                              excelConfig.includeYoyVariance ? "YoY Variance" : "No YoY",
                              excelConfig.includeCommonSize ? "Common-Size" : "No Common-Size",
                              excelConfig.includeCharts ? "Charts" : "No charts",
                              excelConfig.wallStreetColorCoding ? "Wall St colors" : "Neutral colors",
                              excelConfig.protectFormulas ? "Protected formulas" : "Editable sheets",
                            ].join(" · ")
                          : [
                              powerBiConfig.includeStarSchemaDims
                                ? "Star schema dims"
                                : "No dim tables",
                              powerBiConfig.includeDaxMeasures
                                ? "DAX measures (.dax)"
                                : "No DAX measures",
                              powerBiConfig.includePowerQueryScript
                                ? "Power Query (.pq)"
                                : "No Power Query script",
                              powerBiConfig.includeRelationshipsManifest
                                ? "Relationships JSON"
                                : "No relationships JSON",
                              powerBiConfig.includeSemanticModelTmdl
                                ? `TMDL Semantic Model${powerBiConfig.includeReport ? " + PBIP Dashboard" : " (Model only)"} (FY start: ${fyStartMonthLabel(powerBiConfig.fyStartMonth)})`
                                : "No TMDL model",
                            ].join(" · ")}
                      </strong>
                    </div>
                  </div>
                )}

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
                  Going back preserves 100% of your Excel and Power BI selections.
                </span>
                <div className="studio-footer-actions">
                  <motion.button
                    className="glass-button"
                    disabled={isGenerating}
                    onClick={() => { setSubmitError(""); setStep("select"); }}
                    type="button"
                    whileTap={TAP_SCALE}
                  >
                    No, Edit Selection
                  </motion.button>
                  <motion.button
                    className="glass-button primary-button"
                    disabled={isIngestionFailed || isGenerating}
                    onClick={() => { void handleGenerateReport(); }}
                    type="button"
                    whileTap={TAP_SCALE}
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
